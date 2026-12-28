"""Resources in the results of downstream tools, and answers without an object.

A resource link or embedded resource in a tool result follows the rules of a
prompt (``tests/test_client_answers.py``): its URI reads from the server that
sent it, and embedded content passes the policy as a read of it would. The tool
already ran, so a denied resource is withheld and the rest is returned.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pmcp import secret_registry as registry
from pmcp.policy.policy import PolicyManager
from pmcp.prompt_content import RESOURCE_WITHHELD
from pmcp.resource_routing import (
    decode_qualified_resource_uri,
    qualify_resource_uri,
)
from pmcp.types import RiskHint, ToolInfo
from tests.test_client_answers import (
    IMAGE,
    LEGACY,
    MODERN,
    SECRET,
    URIS,
    Prompts,
    _client,
)
from tests.test_downstream_frame_echo import _config, _Downstream, _request, _server
from tests.test_mcp_modern_adapter import Gateway as ModernGateway
from tests.test_mcp_modern_adapter import Peer, answer_with, enabled

WITHHELD = {"type": "text", "text": RESOURCE_WITHHELD}
B_WEB = "https://docs.example/b"


@pytest.fixture(autouse=True)
def _clean_registry() -> Iterator[None]:
    registry.reset_registered_secrets()
    yield
    registry.reset_registered_secrets()


class Tools(Prompts):
    """The gateway of ``Prompts``, whose server ``A`` also has a tool ``t``
    and answers every ``tools/call`` and ``tasks/*`` request with
    ``self.result``."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        policy: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(tmp_path, monkeypatch, policy)
        manager = self.gw.manager
        manager._tools["A::t"] = ToolInfo(
            tool_id="A::t",
            server_name="A",
            tool_name="t",
            description="d",
            short_description="d",
            input_schema={"type": "object"},
            tags=[],
            risk_hint=RiskHint.LOW,
            execution={"taskSupport": "optional"},
        )
        manager._servers["A"].server_capabilities = {"tasks": {}}
        read = manager._send_request

        async def send(managed: Any, method: str, params: Any, **kwargs: Any) -> Any:
            if method == "tools/call" or method.startswith("tasks/"):
                assert managed.status.name == "A"
                if method == "tasks/get" and not {"task", "taskId"} & set(self.result):
                    return {"task": TASK}
                return self.result
            return await read(managed, method, params, **kwargs)

        monkeypatch.setattr(manager, "_send_request", send)

    def call(
        self, name: str, result: Any, era: str = LEGACY, **arguments: Any
    ) -> dict[str, Any]:
        """The decoded answer of ``gateway.<name>`` to a client."""
        self.result = result
        with _client(self.gw.server, era) as ask:
            reply = ask(
                "tools/call", {"name": f"gateway.{name}", "arguments": arguments}
            )
        answer = json.loads(reply["result"]["content"][0]["text"])
        assert answer["ok"] is True, answer
        return answer

    def invoke(self, *content: Any, era: str = LEGACY, **arguments: Any) -> Any:
        """The ``content`` a client gets from a plain call of the tool."""
        answer = self.call(
            "invoke", {"content": list(content)}, era, tool_id="A::t", **arguments
        )
        return answer["result"]["content"]

    def read(self, uri: str) -> str:
        with _client(self.gw.server, LEGACY) as ask:
            reply = ask("resources/read", {"uri": uri})
        return reply["result"]["contents"][0]["text"]


@pytest.fixture
def tools(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Tools:
    return Tools(tmp_path, monkeypatch)


def _link(uri: Any, **more: Any) -> dict[str, Any]:
    return {"type": "resource_link", "uri": uri, "name": "n", **more}


def _embedded(uri: Any, **body: Any) -> dict[str, Any]:
    resource = {"uri": uri, **(body or {"text": "SENTINEL"})}
    return {"type": "resource", "resource": resource}


LINKS = {
    # what server A sends: what the client gets
    "file:///listed.txt": "file:///listed.txt",
    "file:///unlisted.txt": qualify_resource_uri("A", "file:///unlisted.txt"),
    "file:///b-only.txt": qualify_resource_uri("A", "file:///b-only.txt"),
    B_WEB: qualify_resource_uri("A", B_WEB),
    "https://docs.example/nobody": "https://docs.example/nobody",
    "pmcp://resource/x/y": qualify_resource_uri("A", "pmcp://resource/x/y"),
}


@pytest.mark.parametrize("redact", [False, True])
@pytest.mark.parametrize("era", [LEGACY, MODERN])
def test_a_link_in_a_tool_result_reads_from_the_server_that_sent_it(
    tools: Tools, era: str, redact: bool
) -> None:
    note = {"type": "text", "text": "hi"}
    sent = [note, *(_link(uri, x=1) for uri in LINKS), *map(_embedded, LINKS)]
    got = tools.invoke(*sent, era=era, options={"redact_secrets": redact})
    assert got == [
        note,
        *(_link(uri, x=1) for uri in LINKS.values()),
        *map(_embedded, LINKS.values()),
    ]
    for uri in LINKS.values():
        if not uri.startswith("https://"):
            assert tools.read(uri) == "from A", uri


TASK = {"taskId": "k", "status": "completed"}
_CONTENT = {"content": [_link("file:///b-only.txt"), _embedded("file:///other/k")]}


@pytest.mark.parametrize(
    "answer",
    [
        _CONTENT,
        {"task": TASK, "result": _CONTENT},
        {"task": TASK, "result": json.dumps(_CONTENT)},
        {"task": TASK, "result": json.dumps(json.dumps(_CONTENT))},
        {"task": {**TASK, "result": _CONTENT}, **_CONTENT},
        {**TASK, **_CONTENT},
        {**TASK, "result": _CONTENT},
        {**TASK, "result": json.dumps(_CONTENT)},
    ],
)
@pytest.mark.parametrize("redact", [False, True])
def test_every_task_tool_follows_the_same_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, answer: Any, redact: bool
) -> None:
    """Wherever the server puts the tool result: a server that puts the
    task's members beside it has it in the task's ``raw`` too."""
    policy = {"resources": {"denylist": ["A::file:///other/*"]}}
    tools = Tools(tmp_path, monkeypatch, policy)
    safe = {"content": [_link(LINKS["file:///b-only.txt"]), WITHHELD]}
    target = {"server_name": "A", "task_id": "k"}
    result = tools.call(
        "tasks_result", answer, **target, options={"redact_secrets": redact}
    )
    assert result["result"]["content"] == safe["content"]
    named = "taskId" in answer or "task" in answer
    seen = [result]
    if named:
        seen.append(tools.call("invoke", answer, tool_id="A::t", task={}))
        seen.append(tools.call("tasks_get", answer, **target))
        listing = {"tasks": [answer.get("task", answer)]}
        seen.append(tools.call("tasks_list", listing, server_name="A"))
        assert seen[1]["result"] is None and seen[1]["task"]["task_id"] == "k"
    text = json.dumps(seen)
    assert "SENTINEL" not in text and "file:///" not in text
    held = seen[-1]["tasks"][0]["raw"] if named else {}
    held = held.get("result", held)
    if "content" in held:
        assert held["content"] == safe["content"]


@pytest.mark.parametrize("era", [LEGACY, MODERN])
@pytest.mark.parametrize(
    "resources",
    [
        {},
        {"denylist": ["A::file:///other/*"]},
        {"denylist": ["B::*"]},
        {"denylist": ["*.env"]},
        {"allowlist": ["A::file:///listed.txt"]},
        {"allowlist": ["A::file:///*"]},
        {"allowlist": ["B::*"]},
    ],
)
def test_an_embedded_resource_passes_the_policy_as_a_read_does(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    resources: dict[str, Any],
    era: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    tools = Tools(tmp_path, monkeypatch, {"resources": resources})
    note = {"type": "text", "text": "kept"}
    for uri in URIS:
        with _client(tools.gw.server, era) as ask:
            read = ask("resources/read", {"uri": qualify_resource_uri("A", uri)})
        for body in ({"text": "SENTINEL"}, {"blob": IMAGE}):
            before, item, after = tools.invoke(
                note, _embedded(uri, **body), note, era=era
            )
            assert before == after == note
            if "result" in read:
                expected = item["resource"]["uri"]
                assert item == _embedded(expected, **body), uri
            else:
                assert item == WITHHELD, uri
        # A link carries no content.
        (link,) = tools.invoke(_link(uri), era=era)
        assert link["type"] == "resource_link"
    assert "SENTINEL" not in "\n".join(
        r.getMessage() for r in caplog.records if r.name.startswith("pmcp")
    )


def test_a_withheld_resource_is_logged_without_its_uri(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp")
    tools = Tools(tmp_path, monkeypatch, {"resources": {"denylist": ["A::*"]}})
    tools.invoke(_embedded("file:///k1"), _embedded("file:///k2"))
    (line,) = [m for m in caplog.messages if "withheld" in m]
    assert line.startswith("[A] withheld 2 embedded") and "file:" not in line


def test_structured_content_and_other_items_are_left_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``structuredContent`` has the tool's own shape, so the gateway cannot
    judge it (documented); malformed items stay what the server sent."""
    tools = Tools(tmp_path, monkeypatch, {"resources": {"denylist": ["B::*"]}})
    items = [
        "text",
        7,
        None,
        {"type": "video"},
        {"type": "resource_link", "name": "no uri"},
        _link(5),
        _link(""),
        {"type": "resource", "resource": "no object"},
        {"type": "resource", "resource": {"text": "no uri"}},
        {"type": "image", "data": IMAGE, "mimeType": "image/png"},
    ]
    result = {
        "content": items,
        "structuredContent": {"resource": {"uri": "file:///x", "text": "y"}},
        "isError": True,
        "_meta": {"k": "v"},
    }
    answer = tools.call("invoke", result, tool_id="A::t")
    assert answer["result"] == result
    for odd in ([_link("file:///x")], "text", {"content": _link("file:///x")}):
        assert tools.call("invoke", odd, tool_id="A::t")["result"] == odd


@pytest.mark.parametrize(
    "item",
    [
        {"type": "resource", "resource": {"text": "SENTINEL"}},
        {"type": "resource", "resource": {"uri": 5, "text": "SENTINEL"}},
        {"type": "resource", "resource": "SENTINEL"},
        {"resource": {"uri": "file:///x", "text": "SENTINEL"}},
        {**_link("file:///listed.txt"), "resource": {"text": "SENTINEL"}},
    ],
)
def test_malformed_embedded_content_does_not_pass_a_policy_on_its_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, item: Any
) -> None:
    tools = Tools(tmp_path, monkeypatch, {"resources": {"denylist": ["A::file:*"]}})
    assert tools.invoke(item) == [WITHHELD]


def test_a_link_with_an_embedded_resource_gets_both_uris(tools: Tools) -> None:
    item = {**_link(B_WEB), "resource": {"uri": "file:///b-only.txt", "text": "t"}}
    (got,) = tools.invoke(item, options={"redact_secrets": True})
    assert got["uri"] == LINKS[B_WEB]
    assert got["resource"]["uri"] == LINKS["file:///b-only.txt"]


@pytest.mark.parametrize("redact", [False, True])
def test_a_cut_result_holds_no_withheld_content_and_no_foreign_uri(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, redact: bool
) -> None:
    policy = {"resources": {"denylist": ["A::file:///other/*"]}}
    tools = Tools(tmp_path, monkeypatch, policy)
    items = [_embedded("file:///other/k"), _link(B_WEB)]
    result = {"content": [*items, {"type": "text", "text": "x" * 9000}]}
    for limit in (100, 200, 1000):
        answer = tools.call(
            "invoke",
            result,
            tool_id="A::t",
            options={"max_output_chars": limit, "redact_secrets": redact},
        )
        text = json.dumps(answer)
        assert answer["truncated"] is True
        assert "SENTINEL" not in text and "file:" not in text
        assert B_WEB not in text


def test_restored_uris_never_pass_the_output_limit(tools: Tools) -> None:
    """The redacted result fits; with its URIs back it would not."""
    result = {"content": [_link(f"file:///{'d' * 60}/{n}") for n in range(20)]}
    seen = set()
    for limit in range(300, 1500, 50):
        answer = tools.call(
            "invoke",
            result,
            tool_id="A::t",
            options={"max_output_chars": limit, "redact_secrets": True},
        )
        policy = tools.gw.server._policy_manager
        assert policy.output_fits(answer["result"], limit * 4)
        seen.add((answer["truncated"], "[REDACTED]" in json.dumps(answer["result"])))
    assert (False, False) in seen and len(seen) > 1


@pytest.mark.parametrize("redact", [False, True])
def test_a_secret_in_a_uri_is_not_encoded_into_the_gateway_uri(
    tools: Tools, redact: bool
) -> None:
    registry.register_secret_value(SECRET)
    token = "ghp_" + "a1B2c3D4e5F6g7H8i9J0" + "k1L2m3N4o5P6q7R8"
    links = tools.invoke(
        _link(f"file:///s/{SECRET}/k"),
        _link(f"file:///s/{token}/k"),
        options={"redact_secrets": redact},
    )
    inner = [decode_qualified_resource_uri(link["uri"]) for link in links]
    assert inner[0] == ("A", "file:///s/[REDACTED]/k")
    assert inner[1] is not None
    assert (token in inner[1][1]) is not redact


def test_the_policy_judges_the_uri_as_the_server_sent_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog holds a listed URI with its secret redacted; a deny pattern
    that matches the secret part still counts."""
    registry.register_secret_value(SECRET)
    uri = f"file:///s/{SECRET}/k"
    deny = {"resources": {"denylist": [f"A::file:///s/{SECRET}*"]}}
    tools = Tools(tmp_path, monkeypatch, deny)
    tools.gw.manager._index_resources("A", [{"uri": uri, "name": "s"}])
    assert tools.invoke(_embedded(uri)) == [WITHHELD]
    (tmp_path / "open").mkdir()
    free = Tools(tmp_path / "open", monkeypatch)
    free.gw.manager._index_resources("A", [{"uri": uri, "name": "s"}])
    assert free.invoke(_embedded(uri)) == [_embedded("file:///s/[REDACTED]/k")]


def test_text_that_is_no_unicode_never_points_at_another_server(
    tools: Tools,
) -> None:
    (link,) = tools.invoke(_link("file:///b\ud800"))
    assert decode_qualified_resource_uri(link["uri"]) == ("A", "file:///b\ufffd")


async def test_a_modern_servers_tool_result_follows_the_rules(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        json.dumps({"resources": {"denylist": ["peer::file:///private/*"]}})
    )
    async with Peer() as peer:
        gw = ModernGateway(tmp_path, monkeypatch)
        gw.server._policy_manager = gw.tools._policy_manager = PolicyManager(policy)
        await enabled(gw, peer)
        peer.override["tools/call"] = answer_with(
            {
                "resultType": "complete",
                "content": [
                    _link("file:///private/k"),
                    _embedded("file:///private/k"),
                ],
            }
        )
        out = await gw.invoke_raw({"tool_id": "peer::echo", "arguments": {"text": "a"}})
    assert out.ok
    assert out.result["content"] == [
        _link(qualify_resource_uri("peer", "file:///private/k")),
        WITHHELD,
    ]


def test_a_result_with_many_links_stays_fast(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = Tools(tmp_path, monkeypatch, {"limits": {"max_output_bytes": 10**7}})
    tools.gw.manager._index_resources(
        "B", [{"uri": f"https://b.example/{n}", "name": "n"} for n in range(500)]
    )
    links = [_link(f"https://docs.example/page/{n}") for n in range(2000)]
    started = time.monotonic()
    assert tools.invoke(*links) == links
    assert time.monotonic() - started < 10


# --- an answer whose result is not an object --------------------------------

NOT_AN_OBJECT = "downstream sent a result that is not a JSON object"


@pytest.mark.parametrize("transport", ["stdio", "legacy-sse", "http-json", "http-sse"])
async def test_an_answer_that_is_no_object_is_an_error_at_once(
    tmp_path: Path, transport: str
) -> None:
    downstream = _Downstream()
    downstream.state["sse"] = transport == "http-sse"
    server, _ = _server(tmp_path, audited=False)
    policy = server._policy_manager
    for rule in ("server", "tool", "resource", "prompt"):
        setattr(policy, f"is_{rule}_allowed", lambda _id: True)

    def answer(method: str | None, value: Any) -> None:
        shape = "result-type" if method else None
        downstream.state.update({"method": method, "shape": shape, "s": value})
        (tmp_path / "state.json").write_text(json.dumps(downstream.state))

    try:
        answer(None, "")
        config = _config(transport, downstream, tmp_path)
        assert await server._client_manager.connect_server(config) == []
        for method in ("tools/call", "resources/read", "prompts/get", "tasks/result"):
            for value in ("SENTINEL", ["SENTINEL"], 5, True, None):
                answer(method, value)
                # Far below any request timeout.
                text = await asyncio.wait_for(_request(server, method), 2.5)
                assert NOT_AN_OBJECT in text, (method, value, text)
                assert "SENTINEL" not in text
        # The connection is still in use.
        answer(None, "")
        assert NOT_AN_OBJECT not in await _request(server, "tools/call")
    finally:
        server._client_manager._tasks.clear()
        await server._client_manager.disconnect_server("frames", force=True)
        await server.shutdown()
        downstream.close()
