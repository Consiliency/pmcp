"""What a ``prompts/get`` answer passes on from a downstream server.

A prompt message holds one of the five content types of the protocol: text,
image, audio, a resource link or an embedded resource. Three steps, in order:

- :func:`admit_prompt_result`: every base64 payload (an image's or audio's
  ``data``, an embedded resource's ``blob``) gets the same check as a blob of
  ``resources/read``: size limits, strict base64, and a scan for registered
  secrets. It is passed on unchanged or the whole prompt is refused, because a
  shortened or edited image is a broken image.
- :func:`redact_prompt_result`: registered secret values are redacted in
  everything else, the text of an embedded resource included.
- :func:`build_prompt_result`: the protocol model, or an error that says which
  message is wrong. Nothing becomes an empty text. An embedded resource must
  pass the policy as a read of it would, and the policy's own redaction
  patterns are applied to the text.

A tool result has the same content types, but it stays the server's own data:
`ToolResultResources` changes only its resource links and embedded
resources, by the same two rules, and never refuses it. The tool already ran.
"""

from __future__ import annotations

import functools
import json
import re
from collections.abc import Callable, Collection
from typing import Any

import pydantic
from mcp.shared.exceptions import MCPError
from mcp.types import (
    INTERNAL_ERROR,
    AudioContent,
    EmbeddedResource,
    GetPromptResult,
    ImageContent,
    PromptMessage,
    ResourceLink,
    TextContent,
    TextResourceContents,
)

from pmcp import secret_registry
from pmcp.argument_errors import describe_model_error
from pmcp.parsing import encodable, load_json
from pmcp.resource_routing import (
    ResourceReadRefused,
    admit_resource_contents,
    content_resource_uri,
    has_utf8_encoding,
    with_safe_meta,
)

_CONTENT_MODELS: dict[
    str,
    type[TextContent]
    | type[ImageContent]
    | type[AudioContent]
    | type[ResourceLink]
    | type[EmbeddedResource],
] = {
    "text": TextContent,
    "image": ImageContent,
    "audio": AudioContent,
    "resource_link": ResourceLink,
    "resource": EmbeddedResource,
}

#: Fields a client can do without. One the protocol model rejects is left out,
#: as in `resources/list`, rather than failing the prompt.
_OPTIONAL_FIELDS = frozenset(
    {"annotations", "icons", "title", "description", "size", "_meta"}
)

#: What a refused payload is refused for, by the reason of the resource check.
_BINARY_REFUSALS = {
    "invalid_blob": "it holds binary data that is not valid base64",
    "blob_limit": (
        "its binary data is over the limit (64 items, 8 MiB of base64 text or "
        "6 MiB decoded in total)"
    ),
    "secret_match": "its binary data holds a secret value",
}


_NOT_REDACTED = "its secrets could not be redacted"


class PromptContentError(MCPError):
    """A downstream prompt pmcp does not pass on. The text is pmcp's own: it
    may give the number of a message and a field name of the protocol, never
    anything the server sent. A protocol error, so that it reaches clients of
    every protocol version."""

    def __init__(self, reason: str) -> None:
        super().__init__(
            INTERNAL_ERROR, f"The server's prompt cannot be passed on: {reason}"
        )


def _binary_path(message: Any) -> tuple[str, ...] | None:
    """Where ``message`` holds base64 text, or ``None``."""
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, dict):
        return None
    if content.get("type") in ("image", "audio"):
        return ("content", "data") if isinstance(content.get("data"), str) else None
    resource = content.get("resource")
    if (
        content.get("type") == "resource"
        and isinstance(resource, dict)
        and isinstance(resource.get("blob"), str)
    ):
        return ("content", "resource", "blob")
    return None


def _at(value: Any, path: tuple[str, ...]) -> Any:
    for key in path:
        value = value[key]
    return value


def _with_value(value: Any, path: tuple[str, ...], new: str) -> Any:
    """A copy of ``value`` with ``new`` at ``path``."""
    if not path:
        return new
    if not isinstance(value, dict):
        raise PromptContentError(_NOT_REDACTED)
    return {**value, path[0]: _with_value(value.get(path[0]), path[1:], new)}


def _with_safe_metas(message: Any) -> Any:
    """``message`` with the ``_meta`` of its content, and of the resource
    embedded in it, reduced to the entries that can be passed on."""
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, dict):
        return message
    content = with_safe_meta(content)
    if "resource" in content:
        content = {**content, "resource": with_safe_meta(content["resource"])}
    return {**message, "content": content}


async def admit_prompt_result(result: Any) -> None:
    """Check every base64 payload of a prompt, or raise
    :class:`PromptContentError`. Run before :func:`redact_prompt_result`."""
    messages = result.get("messages") if isinstance(result, dict) else None
    if not isinstance(messages, list):
        return
    payloads = [
        {"blob": _at(message, path)}
        for message in messages
        if (path := _binary_path(message)) is not None
    ]
    reason: str | None = None
    try:
        await admit_resource_contents({"contents": payloads})
    except ResourceReadRefused as refused:
        reason = refused.reason
    if reason is not None:
        raise PromptContentError(
            _BINARY_REFUSALS.get(
                reason, "its binary data could not be checked for secret values"
            )
        )


def redact_prompt_result(result: Any) -> Any:
    """Registered-secret redaction of a prompt, base64 payloads excepted:
    they were checked by :func:`admit_prompt_result` and are kept unchanged."""
    messages = result.get("messages") if isinstance(result, dict) else None
    if not isinstance(messages, list):
        return secret_registry.redact_registered_in(result)
    paths = [_binary_path(message) for message in messages]
    redacted = secret_registry.redact_registered_in(
        {
            **result,
            "messages": [
                _with_safe_metas(
                    message if path is None else _with_value(message, path, "")
                )
                for message, path in zip(messages, paths)
            ],
        }
    )
    redacted_messages = redacted.get("messages")
    if not isinstance(redacted_messages, list):  # a secret that is this very word
        raise PromptContentError(_NOT_REDACTED)
    return {
        **redacted,
        "messages": [
            clean if path is None else _with_value(clean, path, _at(message, path))
            for clean, message, path in zip(redacted_messages, messages, paths)
        ],
    }


def _own_uri(
    server_name: str,
    uri: Any,
    listed: dict[tuple[str, str], str],
    listed_uris: Collection[str],
) -> str | None:
    """The URI under which a client can read this resource through the gateway.

    The form ``resources/list`` gives it, else qualified with the server that
    sent it: a bare URI that another server lists would read that server's
    resource. A web address that no server lists stays as it is; a client may
    open it itself. ``listed_uris`` are the URIs in ``listed``. ``None`` for a
    value that is no usable URI."""
    if not isinstance(uri, str) or not uri:
        return None
    if uri not in listed_uris and uri[:8].lower().startswith(("https://", "http://")):
        return uri
    try:
        return content_resource_uri(server_name, uri, listed)
    except ResourceReadRefused:
        return None


def _with_usable_mime_type(resource: dict[str, Any]) -> dict[str, Any]:
    """``resource`` without a ``mimeType`` that is no text, which a resource
    can do without (an image or audio cannot)."""
    return {
        key: item
        for key, item in resource.items()
        if key != "mimeType" or isinstance(item, str)
    }


def _validated(model: Any, fields: dict[str, Any]) -> Any:
    """The protocol's field names only. The SDK's models also accept their
    Python names, and a ``meta`` that became ``_meta`` would have skipped the
    checks of ``_meta``."""
    return model.model_validate(fields, by_alias=True, by_name=False)


def _redact_texts(answer: GetPromptResult, redact: Callable[[str], str]) -> None:
    """Apply ``redact`` to the texts a person or a model reads."""
    if answer.description:
        answer.description = redact(answer.description)
    for message in answer.messages:
        content = message.content
        if isinstance(content, TextContent):
            content.text = redact(content.text)
        elif isinstance(content, EmbeddedResource):
            if isinstance(content.resource, TextResourceContents):
                content.resource.text = redact(content.resource.text)
        elif isinstance(content, ResourceLink):
            content.name = redact(content.name)
            if content.title:
                content.title = redact(content.title)
            if content.description:
                content.description = redact(content.description)


def _build_message(
    message: Any,
    server_name: str,
    listed: dict[tuple[str, str], str],
    listed_uris: Collection[str],
    may_read: Callable[[str, bool], bool],
) -> PromptMessage | str:
    """One message, or what is wrong with it."""
    if not isinstance(message, dict):
        return "is not an object"
    role = message.get("role", "user")
    if role not in ("user", "assistant"):
        return "has an unknown role"
    content = message.get("content")
    if not isinstance(content, dict):
        return "has no content object"
    # A server that leaves out `type` but sends `text` has always worked.
    kind = content.get("type", "text")
    model = _CONTENT_MODELS.get(kind) if isinstance(kind, str) else None
    if model is None:
        return "has an unknown content type"
    fields = {**content, "type": kind}
    if kind == "resource_link":
        fields["uri"] = uri = _own_uri(
            server_name, content.get("uri"), listed, listed_uris
        )
        if uri is None:
            return "has a resource link without a usable URI"
        fields = _with_usable_mime_type(fields)
    elif kind == "resource":
        resource = content.get("resource")
        if not isinstance(resource, dict) or ("text" in resource) == (
            "blob" in resource
        ):
            return "has an embedded resource without exactly one of text and blob"
        uri = _own_uri(server_name, resource.get("uri"), listed, listed_uris)
        if uri is None:
            return "has an embedded resource without a usable URI"
        if not may_read(resource["uri"], (server_name, resource["uri"]) in listed):
            return "has an embedded resource that the policy denies"
        if not isinstance(resource.get("text", resource.get("blob")), str):
            return "has an embedded resource whose text or blob is not a string"
        fields["resource"] = _with_usable_mime_type({**resource, "uri": uri})
    kept = {key: item for key, item in fields.items() if key not in _OPTIONAL_FIELDS}
    try:
        built = _validated(model, kept)
    except pydantic.ValidationError as error:
        # Names the field and never the value, as for a tool's arguments.
        described = describe_model_error(error, model.model_json_schema(), kept)
        return f"has {kind} content that is not valid ({described})"
    for name in _OPTIONAL_FIELDS & fields.keys():
        try:
            built = _validated(model, {**kept, name: fields[name]})
        except pydantic.ValidationError:
            continue
        kept[name] = fields[name]
    return PromptMessage(role=role, content=built)


def build_prompt_result(
    result: Any,
    server_name: str,
    listed: dict[tuple[str, str], str],
    *,
    may_read: Callable[[str, bool], bool],
    redact: Callable[[str], str],
) -> GetPromptResult:
    """The answer to the client, or :class:`PromptContentError`.

    ``listed`` is :func:`pmcp.resource_routing.listed_resource_uris` of the
    whole catalog. ``may_read`` says whether the policy lets a client read the
    server's resource with this URI (the server's own spelling), given whether
    the server lists it. ``redact`` applies the policy's redaction patterns."""
    messages = result.get("messages") if isinstance(result, dict) else None
    if not isinstance(messages, list):
        raise PromptContentError("it has no list of messages")
    description = result.get("description")
    if not isinstance(description, (str, type(None))):
        raise PromptContentError("its description is not text")
    listed_uris = {uri for _server, uri in listed}
    built: list[PromptMessage] = []
    for number, message in enumerate(messages, start=1):
        converted = _build_message(message, server_name, listed, listed_uris, may_read)
        if isinstance(converted, str):
            raise PromptContentError(f"message {number} {converted}")
        built.append(converted)
    answer = GetPromptResult(description=description, messages=built)
    text = json.dumps(answer.model_dump(), ensure_ascii=False, default=str)
    if not has_utf8_encoding(text):
        # A lone surrogate. The SDK could not write the answer, and a client
        # of a handshake version would wait for it in vain.
        raise PromptContentError("it holds text that is not valid Unicode")
    _redact_texts(answer, redact)
    return answer


#: What stands in for an embedded resource the policy denies.
RESOURCE_WITHHELD = (
    "[An embedded resource was withheld: the gateway's policy does not allow it]"
)


#: How deep a tool result can sit in an answer: `task`, then `result`.
_MAX_RESULT_DEPTH = 3

#: A `uri` member in JSON text: the text of an answer that was cut, or whose
#: redaction broke the JSON. Group 1 is a quote as it is written there (JSON
#: text inside JSON text has backslashes before it), group 2 the value, and
#: group 3 is missing when the text ends in the value.
_URI_IN_TEXT = re.compile(
    r"""(?<!\\)(\\{0,3}")uri\1\s*:\s*\1((?:[^\\\n]|\\[^\n])*?)(?:(\1)|(?=\\?(?:\n|\Z)))"""
)


def decoded_payload(payload: Any) -> Any:
    """A task result that the server sent as JSON text, once or twice encoded,
    as the value it spells. Anything else is returned as it is."""
    for _ in range(2):
        if not isinstance(payload, str):
            break
        try:
            payload = load_json(payload, source="tool result payload")
        except json.JSONDecodeError:
            break
    return payload


def _map_items(
    value: Any,
    change: Callable[[Any], Any],
    text: Callable[[str], str],
    depth: int = 0,
) -> Any:
    """``value`` with ``change`` applied to every content item in it; the very
    object that was passed in when nothing changed.

    ``value`` is a tool result, or a task answer that has one in its
    ``result`` or ``task``. Two malformed shapes count as well: a single object
    as ``content``, and a list of items (or of results) as the result. A result
    sent as JSON text stays JSON text. ``text`` changes text that is no JSON."""
    if isinstance(value, str):
        if depth == 0:
            return text(value)
        try:
            inner = load_json(value, source="tool result payload")
        except json.JSONDecodeError:
            return text(value)
        new = _map_items(inner, change, text, depth)
        return value if new is inner else json.dumps(new, ensure_ascii=False)
    if isinstance(value, list):
        items = []
        for item in value:
            new = change(item)
            if new is item and isinstance(item, dict) and depth < _MAX_RESULT_DEPTH:
                new = _map_items(item, change, text, depth + 1)
            items.append(new)
        return items if any(a is not b for a, b in zip(items, value)) else value
    if not isinstance(value, dict):
        return value
    changed: dict[str, Any] = {}
    content = value.get("content")
    if isinstance(content, list):
        items = [change(item) for item in content]
        if any(a is not b for a, b in zip(items, content)):
            changed["content"] = items
    elif isinstance(content, dict) and (new := change(content)) is not content:
        changed["content"] = new
    if depth < _MAX_RESULT_DEPTH:
        for name in ("task", "result"):
            inner = value.get(name)
            if isinstance(inner, (dict, list, str)):
                new = _map_items(inner, change, text, depth + 1)
                if new is not inner:
                    changed[name] = new
    return {**value, **changed} if changed else value


def _is_link(item: dict[str, Any]) -> bool:
    return item.get("type") == "resource_link"


def _has_other_type(item: dict[str, Any]) -> bool:
    """Whether a content item is of a known type other than ``resource``."""
    kind = item.get("type")
    return isinstance(kind, str) and kind != "resource" and kind in _CONTENT_MODELS


def _embeds_resource(item: dict[str, Any]) -> bool:
    """Whether a content item carries a resource. On an item of another known
    type, a ``resource`` member is an extra field, unless it has contents."""
    if "resource" not in item:
        return False
    resource = item["resource"]
    return not _has_other_type(item) or (
        isinstance(resource, dict) and ("text" in resource or "blob" in resource)
    )


class ToolResultResources:
    """The links and embedded resources in one tool result.

    :meth:`withhold` is for the server's answer, before redaction, because the
    policy judges a URI as the server sent it. :meth:`address` is for the
    output, after redaction and the size limit: the encoded part of a gateway
    URI hides its text from every redaction rule, so only what the rules left
    may be encoded.

    ``listed`` and ``may_read`` are as in :func:`build_prompt_result`."""

    def __init__(
        self,
        server_name: str,
        listed: Callable[[], dict[tuple[str, str], str]],
        may_read: Callable[[str, bool], bool],
    ) -> None:
        self._server_name = server_name
        self._listed = listed
        self._may_read = may_read
        #: The URIs of the resources that were not withheld.
        self.uris: list[str] = []
        #: How many embedded resources the policy denies.
        self.withheld = 0

    @functools.cached_property
    def _catalog(self) -> dict[tuple[str, str], str]:
        return self._listed()

    @functools.cached_property
    def _listed_uris(self) -> frozenset[str]:
        return frozenset(uri for _server, uri in self._catalog)

    @functools.cached_property
    def _foreign(self) -> frozenset[str]:
        """The URIs of this result that must not stay as they are."""
        known = {self._known(uri) for uri in self.uris}
        return frozenset(uri for uri in known if self._own(uri) != uri)

    @staticmethod
    def _known(uri: str) -> str:
        """``uri`` as the catalog holds it: with registered secrets redacted."""
        return secret_registry.redact_registered(encodable(uri))

    def _own(self, uri: str) -> str:
        own = _own_uri(self._server_name, uri, self._catalog, self._listed_uris)
        return uri if own is None else own

    def withhold(self, result: Any) -> Any:
        """``result`` with a short text in place of each embedded resource the
        policy denies. One without a URI is judged as one that the server does
        not list."""
        return _map_items(result, self._admitted, lambda text: text)

    def _admitted(self, item: Any) -> Any:
        if not isinstance(item, dict):
            return item
        if _embeds_resource(item):
            resource = item["resource"]
            sent = resource.get("uri") if isinstance(resource, dict) else None
            sent = sent if isinstance(sent, str) else ""
            known = self._known(sent)
            listed = (self._server_name, known) in self._catalog
            if not (self._may_read(sent, listed) and self._may_read(known, listed)):
                self.withheld += 1
                if not _has_other_type(item):
                    return {"type": "text", "text": RESOURCE_WITHHELD}
                item = {**item, "resource": RESOURCE_WITHHELD}
            else:
                self.uris.append(sent)
        if _is_link(item) and isinstance(item.get("uri"), str):
            self.uris.append(item["uri"])
        return item

    def address(self, output: Any, instead: str | None = None) -> Any:
        """``output`` with each resource under the URI that reads it from the
        server (:func:`_own_uri`), or with ``instead`` where that URI differs
        from the one in the output."""

        def own(uri: str) -> str:
            new = self._own(self._known(uri))
            return new if new == uri or instead is None else instead

        def addressed(item: Any) -> Any:
            if not isinstance(item, dict):
                return item
            if _is_link(item):
                item = with_own_uri(item)
            if _embeds_resource(item):
                resource = with_own_uri(item["resource"])
                if resource is not item["resource"]:
                    item = {**item, "resource": resource}
            return item

        def with_own_uri(holder: Any) -> Any:
            uri = holder.get("uri") if isinstance(holder, dict) else None
            if not isinstance(uri, str) or (new := own(uri)) == uri:
                return holder
            return {**holder, "uri": new}

        def in_text(match: re.Match[str]) -> str:
            whole, value = match[0], match[2]
            start = match.start(2) - match.start()
            if match[3] is None:
                # Cut inside the value: its start may be another URI. Or the
                # closing quote was redacted with the end of the value.
                redacted = secret_registry.REDACTION_MARKER in value
                return whole if redacted else whole[:start]
            uri = value
            try:
                for _ in range({1: 1, 2: 2}.get(len(match[1]), 3)):
                    uri = load_json(f'"{uri}"', source="resource URI")
            except ValueError:
                return whole[:start] + (instead or "") + match[3]
            if uri not in self._foreign:
                return whole
            return whole[:start] + own(uri) + match[3]

        return _map_items(
            output, addressed, lambda text: _URI_IN_TEXT.sub(in_text, text)
        )
