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
"""

from __future__ import annotations

import json
from collections.abc import Callable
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
    server_name: str, uri: Any, listed: dict[tuple[str, str], str]
) -> str | None:
    """The URI under which a client can read this resource through the gateway.

    The form ``resources/list`` gives it, else qualified with the server that
    sent it: a bare URI that another server lists would read that server's
    resource. A web address that no server lists stays as it is; a client may
    open it itself. ``None`` for a value that is no usable URI."""
    if not isinstance(uri, str) or not uri:
        return None
    if uri.lower().startswith(("https://", "http://")) and not any(
        entry_uri == uri for _server, entry_uri in listed
    ):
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
            content.title = redact(content.title) if content.title else None
            content.description = (
                redact(content.description) if content.description else None
            )


def _build_message(
    message: Any,
    server_name: str,
    listed: dict[tuple[str, str], str],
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
        fields["uri"] = uri = _own_uri(server_name, content.get("uri"), listed)
        if uri is None:
            return "has a resource link without a usable URI"
        fields = _with_usable_mime_type(fields)
    elif kind == "resource":
        resource = content.get("resource")
        if not isinstance(resource, dict) or ("text" in resource) == (
            "blob" in resource
        ):
            return "has an embedded resource without exactly one of text and blob"
        uri = _own_uri(server_name, resource.get("uri"), listed)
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
    built: list[PromptMessage] = []
    for number, message in enumerate(messages, start=1):
        converted = _build_message(message, server_name, listed, may_read)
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
