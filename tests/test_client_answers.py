"""What the gateway answers to MCP clients: prompt content of every type,
its own version, the tool count after a server changes its tools, and
`task: {"enabled": false}`.

The prompt and version tests go through the HTTP endpoint in both protocol
eras, so they see what a client receives. The stand-in for a legacy
downstream server is ``ClientManager._send_request``; the modern downstream
peer is a real loopback server.
"""

from __future__ import annotations

import base64
import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

import pmcp
from pmcp import secret_registry as registry
from pmcp.client.result_guard import FILES_META_KEY
from pmcp.policy.policy import PolicyManager
from pmcp.resource_routing import (
    MAX_RESOURCE_BLOB_ENCODED_BYTES,
    listed_resource_uris,
    qualify_resource_uri,
)
from pmcp.server import GatewayServer
from pmcp.tools.handlers import GatewayTools
from pmcp.transport.http import create_http_app
from tests.test_mcp_modern_adapter import Gateway as ModernGateway
from tests.test_mcp_modern_adapter import Peer, _prompt_wire, answer_with, enabled
from tests.test_mcp_resource_fidelity import Gateway

SECRET = "registered-synthetic-value-0001"
IMAGE = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(range(256))).decode()
AUDIO = base64.b64encode(b"RIFF" + bytes(200)).decode()
#: A registered value that is itself base64 text.
BASE64_SECRET = "UkVHSVNURVJFRFZBTFVFMDAx"

LEGACY, MODERN = "2025-11-25", "2026-07-28"
PREFIX = "The server's prompt cannot be passed on: "


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    registry.reset_registered_secrets()
    yield
    registry.reset_registered_secrets()


@contextmanager
def _client(server: GatewayServer, era: str) -> Iterator[Any]:
    """``ask(method, params)`` over HTTP: the JSON-RPC reply a client of
    ``era`` receives. ``ask.opened`` is its handshake (or discovery) reply."""
    if server._server is None:
        server._create_server()
    assert server._server is not None
    headers = {
        "Accept": "application/json, text/event-stream",
        "Content-Type": "application/json",
    }

    with TestClient(
        create_http_app(server._server), base_url="http://127.0.0.1"
    ) as http:

        def post(frame: dict[str, Any], extra: dict[str, str]) -> Any:
            response = http.post(
                "/mcp", content=json.dumps(frame), headers={**headers, **extra}
            )
            for line in response.text.splitlines():
                if line.startswith("data: ") and line[6:].strip():
                    reply = json.loads(line[6:])
                    if reply.get("id") == frame.get("id"):
                        return response, reply
            return response, json.loads(response.text) if response.text else None

        def ask(method: str, params: dict[str, Any]) -> Any:
            frame = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
            if era == LEGACY:
                return post(frame, {"MCP-Protocol-Version": era, **session})[1]
            meta = {
                "io.modelcontextprotocol/protocolVersion": era,
                "io.modelcontextprotocol/clientCapabilities": {},
                "io.modelcontextprotocol/clientInfo": {"name": "c", "version": "1"},
            }
            frame["params"] = {**params, "_meta": meta}
            extra = {"MCP-Protocol-Version": era, "Mcp-Method": method}
            if "name" in params or "uri" in params:
                extra["Mcp-Name"] = params.get("name") or params["uri"]
            return post(frame, extra)[1]

        session: dict[str, str] = {}
        if era == LEGACY:
            hello = {
                "protocolVersion": era,
                "capabilities": {},
                "clientInfo": {"name": "c", "version": "1"},
            }
            response, opened = post(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": hello}, {}
            )
            session["mcp-session-id"] = response.headers["mcp-session-id"]
            post(
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"MCP-Protocol-Version": era, **session},
            )
        else:
            opened = ask("server/discover", {})
        ask.opened = opened  # type: ignore[attr-defined]
        yield ask


class Prompts:
    """A gateway with one legacy server ``A`` whose prompt ``p`` answers
    ``self.result``. Either server answers a read with its own name."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        policy: dict[str, Any] | None = None,
    ) -> None:
        self.gw = Gateway(
            tmp_path,
            monkeypatch,
            {
                "A": [{"uri": "file:///listed.txt", "name": "listed"}],
                "B": [
                    {"uri": "file:///b-only.txt", "name": "b"},
                    {"uri": "https://docs.example/b", "name": "b-web"},
                ],
            },
            policy=policy,
        )
        self.gw.manager._index_prompts("A", [{"name": "p"}])
        self.result: Any = None

        async def send(managed: Any, method: str, params: Any, **_: Any) -> Any:
            if method == "resources/read":
                served = {"uri": params["uri"], "text": f"from {managed.status.name}"}
                return {"contents": [served]}
            assert (managed.status.name, method) == ("A", "prompts/get")
            return self.result

        monkeypatch.setattr(self.gw.manager, "_send_request", send)

    def get(self, *contents: Any, era: str = LEGACY) -> dict[str, Any]:
        """The reply to `prompts/get` with one user message per content."""
        return self.get_raw(
            {"messages": [{"role": "user", "content": c} for c in contents]}, era
        )

    def get_raw(self, result: Any, era: str = LEGACY) -> dict[str, Any]:
        self.result = result
        with _client(self.gw.server, era) as ask:
            return ask("prompts/get", {"name": "A::p"})

    def contents(self, *contents: Any, era: str = LEGACY) -> list[Any]:
        reply = self.get(*contents, era=era)
        assert "result" in reply, reply
        return [message["content"] for message in reply["result"]["messages"]]


@pytest.fixture
def prompts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Prompts:
    return Prompts(tmp_path, monkeypatch)


# --- 1. prompts/get passes every content type through ----------------------

NOTE = {"audience": ["user"], "priority": 0.5}
CONTENT: dict[str, dict[str, Any]] = {
    "text": {"type": "text", "text": "hi", "annotations": NOTE},
    "image": {"type": "image", "data": IMAGE, "mimeType": "image/png"},
    "audio": {"type": "audio", "data": AUDIO, "mimeType": "audio/wav"},
    "resource_link": {
        "type": "resource_link",
        "uri": "file:///listed.txt",
        "name": "listed",
        "title": "Listed",
        "mimeType": "text/plain",
        "size": 12,
        "annotations": NOTE,
        "_meta": {"x.example/k": "v"},
    },
    "resource-text": {
        "type": "resource",
        "resource": {
            "uri": "file:///listed.txt",
            "mimeType": "text/plain",
            "text": "embedded",
            "_meta": {"x.example/k": "v"},
        },
    },
    "resource-blob": {
        "type": "resource",
        "resource": {
            "uri": "file:///listed.txt",
            "mimeType": "image/png",
            "blob": IMAGE,
        },
    },
}


@pytest.mark.parametrize("era", [LEGACY, MODERN])
@pytest.mark.parametrize("kind", CONTENT)
def test_a_prompt_passes_each_content_type_on(
    prompts: Prompts, kind: str, era: str
) -> None:
    assert prompts.contents(CONTENT[kind], era=era) == [CONTENT[kind]]


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_a_mixed_prompt_keeps_order_roles_and_description(
    prompts: Prompts, era: str
) -> None:
    messages = [
        {"role": "assistant" if index % 2 else "user", "content": content}
        for index, content in enumerate(CONTENT.values())
    ]
    reply = prompts.get_raw({"description": "d", "messages": messages}, era)
    assert reply["result"]["messages"] == messages
    assert reply["result"]["description"] == "d"


@pytest.mark.parametrize("kind", CONTENT)
async def test_a_modern_servers_prompt_passes_each_content_type_on(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer:
        gw = ModernGateway(tmp_path, monkeypatch)
        peer.list_pages["resources/list"] = [
            ([{"uri": "file:///listed.txt", "name": "listed"}], None)
        ]
        await enabled(gw, peer, ("resources/read", "prompts/get"))
        peer.override["prompts/get"] = answer_with(
            {
                "resultType": "complete",
                "messages": [{"role": "user", "content": CONTENT[kind]}],
            }
        )
        result = await _prompt_wire(gw, "peer::greet")
    (message,) = result.model_dump(by_alias=True, mode="json", exclude_none=True)[
        "messages"
    ]
    assert message == {"role": "user", "content": CONTENT[kind]}


async def test_a_modern_servers_unreadable_prompt_content_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer:
        gw = ModernGateway(tmp_path, monkeypatch)
        await enabled(gw, peer, ("prompts/get",))
        for content, reason in (
            ({"type": "video"}, "message 1 has an unknown content type"),
            (
                {"type": "image", "data": "not base64!", "mimeType": "image/png"},
                "it holds binary data that is not valid base64",
            ),
        ):
            peer.override["prompts/get"] = answer_with(
                {
                    "resultType": "complete",
                    "messages": [{"role": "user", "content": content}],
                }
            )
            assert await _prompt_wire(gw, "peer::greet") == (
                -32603,
                PREFIX + reason,
                None,
            )


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_a_secret_in_any_text_of_a_prompt_is_redacted(
    prompts: Prompts, era: str
) -> None:
    registry.register_secret_value(SECRET)
    contents = [
        {"type": "text", "text": f"a {SECRET} b"},
        {
            "type": "resource",
            "resource": {"uri": "file:///listed.txt", "text": f"a {SECRET} b"},
        },
        {
            "type": "resource_link",
            "uri": "file:///listed.txt",
            "name": SECRET,
            "title": f"a {SECRET} b",
            "description": f"a {SECRET} b",
            "_meta": {"x.example/k": SECRET, "x.example/ok": "v"},
        },
        CONTENT["image"],
    ]
    text, embedded, link, image = prompts.contents(*contents, era=era)
    assert text["text"] == embedded["resource"]["text"] == "a [REDACTED] b"
    assert link["name"] == "[REDACTED]"
    assert link["title"] == link["description"] == "a [REDACTED] b"
    # Metadata is passed on as it is or left out, as for resources.
    assert link["_meta"] == {"x.example/ok": "v"}
    assert image == CONTENT["image"]


def _binary(kind: str, data: Any) -> dict[str, Any]:
    if kind == "resource":
        return {
            "type": "resource",
            "resource": {"uri": "file:///listed.txt", "blob": data},
        }
    return {"type": kind, "data": data, "mimeType": "x/y"}


@pytest.mark.parametrize("era", [LEGACY, MODERN])
@pytest.mark.parametrize("kind", ["image", "audio", "resource"])
def test_binary_data_is_passed_on_unchanged_or_refused(
    prompts: Prompts, kind: str, era: str
) -> None:
    def refused(data: str) -> str:
        error = prompts.get(CONTENT["text"], _binary(kind, data), era=era)["error"]
        assert error["code"] == -32603
        assert error["message"].startswith(PREFIX)
        return error["message"].removeprefix(PREFIX)

    # Far above the policy's output limit for text (50,000 bytes).
    big = base64.b64encode(bytes(200_000)).decode()
    assert prompts.contents(_binary(kind, big), era=era) == [_binary(kind, big)]
    assert refused("not base64!") == "it holds binary data that is not valid base64"
    assert refused("A" * (MAX_RESOURCE_BLOB_ENCODED_BYTES + 4)).startswith(
        "its binary data is over the limit"
    )
    registry.register_secret_value(SECRET)
    registry.register_secret_value(BASE64_SECRET)
    inside = base64.b64encode(b"x" + SECRET.encode()).decode()
    for data in (inside, BASE64_SECRET):
        assert refused(data) == "its binary data holds a secret value"


INVALID: dict[str, tuple[Any, str]] = {
    "unknown-type": ({"type": "video-SENTINEL"}, "has an unknown content type"),
    "type-not-text": ({"type": ["SENTINEL"]}, "has an unknown content type"),
    "no-content": (None, "has no content object"),
    "content-list": ([CONTENT["text"]], "has no content object"),
    "text-missing": (
        {"type": "text"},
        "has text content that is not valid ($.text: is required)",
    ),
    "text-number": (
        {"type": "text", "text": {"SENTINEL": 1}},
        "has text content that is not valid ($.text: must be a string)",
    ),
    "image-incomplete": (
        {"type": "image", "annotations": "SENTINEL"},
        "has image content that is not valid "
        "($.data: is required; $.mimeType: is required)",
    ),
    "audio-data-number": (
        {"type": "audio", "data": 5, "mimeType": "audio/wav"},
        "has audio content that is not valid ($.data: must be a string)",
    ),
    "link-without-uri": (
        {"type": "resource_link", "name": "SENTINEL"},
        "has a resource link without a usable URI",
    ),
    "resource-empty": (
        {"type": "resource", "resource": {"uri": "file:///SENTINEL"}},
        "has an embedded resource without exactly one of text and blob",
    ),
    "resource-both": (
        {
            "type": "resource",
            "resource": {"uri": "file:///SENTINEL", "text": "x", "blob": ""},
        },
        "has an embedded resource without exactly one of text and blob",
    ),
    "resource-text-number": (
        {"type": "resource", "resource": {"uri": "file:///SENTINEL", "text": 5}},
        "has an embedded resource whose text or blob is not a string",
    ),
    "resource-blob-number": (
        {"type": "resource", "resource": {"uri": "file:///SENTINEL", "blob": 5}},
        "has an embedded resource whose text or blob is not a string",
    ),
    "resource-without-uri": (
        {"type": "resource", "resource": {"text": "SENTINEL"}},
        "has an embedded resource without a usable URI",
    ),
}


@pytest.mark.parametrize("era", [LEGACY, MODERN])
@pytest.mark.parametrize("case", INVALID)
def test_invalid_prompt_content_is_a_clear_error(
    prompts: Prompts, case: str, era: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="pmcp")
    content, reason = INVALID[case]
    reply = prompts.get(CONTENT["text"], content, era=era)
    message = f"{PREFIX}message 2 {reason}"
    assert reply["error"] == {"code": -32603, "message": message}
    assert any(message in record.getMessage() for record in caplog.records)
    assert "SENTINEL" not in caplog.text


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_an_invalid_prompt_envelope_is_a_clear_error(
    prompts: Prompts, era: str
) -> None:
    ok = {"role": "user", "content": CONTENT["text"]}
    for result, reason in (
        ({}, "it has no list of messages"),
        ({"messages": {"a": 1}}, "it has no list of messages"),
        ({"messages": [ok, "x"]}, "message 2 is not an object"),
        ({"messages": [{**ok, "role": "system"}]}, "message 1 has an unknown role"),
        ({"messages": [ok], "description": 5}, "its description is not text"),
        (
            {"messages": [ok], "description": "a\ud800b"},
            "it holds text that is not valid Unicode",
        ),
        (
            {
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": "\ud800"}}
                ]
            },
            "it holds text that is not valid Unicode",
        ),
    ):
        assert prompts.get_raw(result, era)["error"] == {
            "code": -32603,
            "message": PREFIX + reason,
        }
    # An empty prompt is a valid answer.
    assert prompts.get_raw({"messages": []}, era)["result"]["messages"] == []


def test_what_already_worked_for_text_still_works(prompts: Prompts) -> None:
    """No `type`, no `role`, or an unusable optional field."""
    reply = prompts.get_raw(
        {
            "messages": [
                {"content": {"text": "no type"}},
                {
                    "role": "user",
                    "content": {
                        "type": "text",
                        "text": "bad note",
                        "annotations": {"priority": 7},
                    },
                },
            ]
        }
    )
    assert reply["result"]["messages"] == [
        {"role": "user", "content": {"type": "text", "text": "no type"}},
        {"role": "user", "content": {"type": "text", "text": "bad note"}},
    ]


def test_a_resource_in_a_prompt_names_the_server_that_sent_it(
    prompts: Prompts,
) -> None:
    """`resources/read` of the URI in the answer must reach server A: never
    server B, which lists the same URI, and not "Unknown resource". Only a web
    address no server lists stays as it is."""
    web = "https://docs.example/page"
    uris = [
        "file:///listed.txt",
        "file:///unlisted.txt",
        "file:///b-only.txt",
        "https://docs.example/b",
        web,
    ]
    links = [{"type": "resource_link", "uri": uri, "name": "n"} for uri in uris]
    embedded = [
        {"type": "resource", "resource": {"uri": uri, "text": "t"}} for uri in uris
    ]
    answer = prompts.contents(*links, *embedded)
    expected = [
        "file:///listed.txt",
        qualify_resource_uri("A", "file:///unlisted.txt"),
        qualify_resource_uri("A", "file:///b-only.txt"),
        qualify_resource_uri("A", "https://docs.example/b"),
        web,
    ]
    assert [content["uri"] for content in answer[:5]] == expected
    assert [content["resource"]["uri"] for content in answer[5:]] == expected
    with _client(prompts.gw.server, LEGACY) as ask:
        for uri in expected[:-1]:
            read = ask("resources/read", {"uri": uri})
            assert read["result"]["contents"][0]["text"] == "from A", uri
    listed = listed_resource_uris(prompts.gw.manager.get_all_resources())
    assert listed[("A", "file:///listed.txt")] == expected[0]


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_only_the_protocols_field_names_count(prompts: Prompts, era: str) -> None:
    """The SDK's models also read their Python names. A `meta` that became
    `_meta` would skip every check of `_meta`."""
    registry.register_secret_value(SECRET)
    meta = {FILES_META_KEY: {"uri": "SENTINEL"}, "x.example/k": SECRET, "ok": 1}
    embedded = CONTENT["resource-text"]
    resource = {k: v for k, v in embedded["resource"].items() if k != "_meta"}
    contents = [
        {**CONTENT["image"], "meta": meta},
        {**embedded, "meta": meta, "resource": {**resource, "meta": meta}},
        {"type": "resource_link", "uri": "file:///listed.txt", "name": "n"}
        | {"meta": meta},
    ]
    assert prompts.contents(*contents, era=era) == [
        CONTENT["image"],
        {**embedded, "resource": resource},
        {"type": "resource_link", "uri": "file:///listed.txt", "name": "n"},
    ]
    # The protocol's spelling is checked as before.
    kept = prompts.contents({**CONTENT["image"], "_meta": meta}, era=era)
    assert kept == [{**CONTENT["image"], "_meta": {"ok": 1}}]


DENIED = f"{PREFIX}message 2 has an embedded resource that the policy denies"
URIS = [
    "file:///listed.txt",  # listed by A
    "file:///./listed.txt",
    "file:///unlisted.txt",
    "file:///b-only.txt",  # listed by B
    "https://docs.example/page",
    "pmcp://resource/Qg/eA",
]


@pytest.mark.parametrize("era", [LEGACY, MODERN])
@pytest.mark.parametrize(
    ("resources", "readable"),
    [
        ({}, URIS),
        ({"denylist": ["A::file:///listed.txt"]}, []),
        ({"denylist": ["A::file:///other/*"]}, URIS[:1]),
        ({"denylist": ["B::*"]}, URIS),
        ({"denylist": ["*.env"]}, URIS[:1]),
        ({"allowlist": ["A::file:///listed.txt"]}, URIS[:1]),
        ({"allowlist": ["A::file:///*"]}, URIS[:4]),
    ],
    ids=["none", "listed", "other-path", "other-server", "any", "allow", "allow-path"],
)
def test_an_embedded_resource_follows_the_rule_of_resources_read(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    resources: dict[str, Any],
    readable: list[str],
    era: str,
) -> None:
    """The prompt is refused exactly when reading that resource of server A
    is, whichever of text and blob it holds. A link carries no content."""
    prompts = Prompts(tmp_path, monkeypatch, {"resources": resources})
    for uri in URIS:
        with _client(prompts.gw.server, era) as ask:
            read = ask("resources/read", {"uri": qualify_resource_uri("A", uri)})
        assert ("result" in read) == (uri in readable), (uri, read)
        for body in ({"text": "SENTINEL"}, {"blob": IMAGE}):
            embedded = {"type": "resource", "resource": {"uri": uri, **body}}
            reply = prompts.get(CONTENT["text"], embedded, era=era)
            if uri in readable:
                assert "result" in reply, (uri, reply)
            else:
                assert reply["error"] == {"code": -32603, "message": DENIED}, uri
        link = {"type": "resource_link", "uri": uri, "name": "n"}
        assert "result" in prompts.get(link, era=era), uri
    assert "SENTINEL" not in caplog.text


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_the_policys_redaction_patterns_apply_to_prompt_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, era: str
) -> None:
    policy = {
        "redaction": {"patterns": ["OPPAT-[0-9]+"]},
        "limits": {"max_output_bytes": 1000},
    }
    prompts = Prompts(tmp_path, monkeypatch, policy)
    long = "x" * 5000
    contents = [
        {"type": "text", "text": f"a OPPAT-1 {long}"},
        {
            "type": "resource",
            "resource": {"uri": "file:///listed.txt", "text": f"a OPPAT-2 {long}"},
        },
        {
            "type": "resource_link",
            "uri": "file:///listed.txt",
            "name": "OPPAT-3",
            "title": "a OPPAT-4",
            "description": "a OPPAT-5",
        },
        CONTENT["image"],
    ]
    reply = prompts.get_raw(
        {
            "description": "a OPPAT-6",
            "messages": [{"role": "user", "content": c} for c in contents],
        },
        era,
    )["result"]
    assert "OPPAT" not in json.dumps(reply)
    text, embedded, link, image = [m["content"] for m in reply["messages"]]
    # Redacted, and not cut at the output limit.
    assert text["text"] == embedded["resource"]["text"] == f"a [REDACTED] {long}"
    assert link["name"] == "[REDACTED]"
    assert link["title"] == link["description"] == "a [REDACTED]"
    assert reply["description"] == "a [REDACTED]"
    assert image == CONTENT["image"]


async def test_a_modern_servers_prompt_follows_the_policy_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        json.dumps(
            {
                "resources": {"denylist": ["peer::file:///private/*"]},
                "redaction": {"patterns": ["OPPAT-[0-9]+"]},
            }
        )
    )
    async with Peer() as peer:
        gw = ModernGateway(tmp_path, monkeypatch)
        gw.server._policy_manager = gw.tools._policy_manager = PolicyManager(policy)
        peer.list_pages["resources/list"] = [
            ([{"uri": "file:///listed.txt", "name": "listed"}], None)
        ]
        await enabled(gw, peer, ("resources/read", "prompts/get"))

        async def get(uri: str) -> Any:
            embedded = {
                "type": "resource",
                "resource": {"uri": uri, "text": "a OPPAT-1"},
            }
            peer.override["prompts/get"] = answer_with(
                {
                    "resultType": "complete",
                    "messages": [{"role": "user", "content": embedded}],
                }
            )
            return await _prompt_wire(gw, "peer::greet")

        result = await get("file:///listed.txt")
        assert result.messages[0].content.resource.text == "a [REDACTED]"
        for uri in ("file:///private/k", "file:///./private/k"):
            assert await get(uri) == (-32603, DENIED.replace("2", "1"), None)


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_a_wrong_mime_type_of_a_resource_is_left_out(
    prompts: Prompts, era: str
) -> None:
    link = {"type": "resource_link", "uri": "file:///listed.txt", "name": "n"}
    resource = {"uri": "file:///listed.txt", "text": "t"}
    # An empty text is a text: it is passed on.
    empty = {**link, "title": "", "description": ""}
    assert prompts.contents(empty, era=era) == [empty]
    assert prompts.contents(
        {**link, "mimeType": 7},
        {"type": "resource", "resource": {**resource, "mimeType": ["x"]}},
        era=era,
    ) == [link, {"type": "resource", "resource": resource}]


@pytest.mark.parametrize("word", ["messages", "resource", "contents"])
def test_a_secret_that_is_a_field_name_never_crashes_the_answer(
    prompts: Prompts, word: str
) -> None:
    registry.register_secret_value(word)
    reply = prompts.get(CONTENT["image"], CONTENT["resource-blob"])
    if "error" in reply:
        assert reply["error"]["code"] == -32603
        assert reply["error"]["message"].startswith(PREFIX)


def test_refused_binary_data_is_logged(
    prompts: Prompts, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp")
    reply = prompts.get(_binary("image", "not base64!"))
    message = reply["error"]["message"]
    assert [m for m in caplog.messages if message in m] == [f"[A] {message}"]


# --- 2. the tool count follows tools/list_changed ---------------------------


async def test_health_reports_the_tool_count_after_list_changed(
    prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    manager = prompts.gw.manager
    catalog: dict[str, Any] = {"tools": [], "resources": [], "prompts": []}

    async def send(managed: Any, method: str, params: Any, **_: Any) -> Any:
        kind = method.partition("/")[0]
        if catalog[kind] is None:
            raise RuntimeError("listing failed")
        return {kind: catalog[kind]}

    monkeypatch.setattr(manager, "_send_request", send)

    async def counts_after(**changes: Any) -> tuple[int, int, int]:
        catalog.update(changes)
        assert manager._handle_downstream_notification(
            "A", manager._clients["A"], "notifications/tools/list_changed"
        )
        await manager._reconcile_tasks["A"]
        health = await prompts.gw.server._gateway_tools.health()
        (server,) = [entry for entry in health.servers if entry.name == "A"]
        status = manager._servers["A"]
        assert server.tool_count == status.tool_count
        assert server.tool_count == sum(
            tool.server_name == "A" for tool in manager.get_all_tools()
        )
        return status.tool_count, status.resource_count, status.prompt_count

    def tools(*names: str) -> list[dict[str, Any]]:
        return [{"name": name, "inputSchema": {}} for name in names]

    assert await counts_after(
        tools=tools("a", "b", "c"),
        resources=[{"uri": "file:///1"}, {"uri": "file:///2"}],
        prompts=[{"name": "p"}],
    ) == (3, 2, 1)
    assert await counts_after(tools=tools("a")) == (1, 2, 1)
    # A listing that failed, or that nobody could read, changes nothing.
    assert await counts_after(tools=None) == (1, 2, 1)
    assert await counts_after(tools=[{"no": "name"}]) == (1, 2, 1)
    assert await counts_after(tools=[]) == (0, 2, 1)


# --- 3. task: {"enabled": false} means no task ------------------------------
# The legacy cases are in tests/test_task_units.py (`_GATE_EXPECTED`).


async def test_a_disabled_task_is_no_task_for_a_modern_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer:
        gw = ModernGateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        call = {"tool_id": "peer::echo", "arguments": {"text": "hi"}}
        assert (await gw.invoke_raw({**call, "task": {"enabled": False}})).ok
        assert len(peer.calls("tools/call")) == 1
        assert "task" not in peer.calls("tools/call")[0].body["params"]
        # A task that is asked for is still refused before dispatch.
        assert not (await gw.invoke_raw({**call, "task": {}})).ok
        assert len(peer.calls("tools/call")) == 1


async def test_a_disabled_task_works_on_a_server_without_tasks(
    prompts: Prompts, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither the tool nor the server knows tasks: an ordinary call."""
    manager = prompts.gw.manager
    manager._index_tools("A", [{"name": "t", "inputSchema": {}}])
    sent: list[dict[str, Any]] = []

    async def send(managed: Any, method: str, params: Any, **_: Any) -> Any:
        sent.append(params)
        return {"content": [{"type": "text", "text": "ok"}]}

    monkeypatch.setattr(manager, "_send_request", send)
    tools: GatewayTools = prompts.gw.server._gateway_tools
    output = await tools.invoke({"tool_id": "A::t", "task": {"enabled": False}})
    assert output.ok and output.task is None, output.errors
    assert sent == [{"name": "t", "arguments": {}}]
    refused = await tools.invoke({"tool_id": "A::t", "task": {"enabled": True}})
    assert not refused.ok and len(sent) == 1


# --- 4. the gateway reports pmcp's version ----------------------------------


@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_the_gateway_reports_its_name_and_version(tmp_path: Path, era: str) -> None:
    server = GatewayServer(project_root=tmp_path)
    with _client(server, era) as ask:
        text = json.dumps(ask.opened["result"])
    assert f'{{"name": "mcp-gateway", "version": "{pmcp.__version__}"}}' in text
