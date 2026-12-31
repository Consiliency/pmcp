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
import random
import re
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
        failed = isinstance(result, dict) and result.get("isError") is True
        assert answer["ok"] is not failed, answer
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
    held = json.loads(held) if isinstance(held, str) else held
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
    for odd in ([1], "text", {"content": "text"}, {"content": {"text": "t"}}):
        assert tools.call("invoke", odd, tool_id="A::t")["result"] == odd


def test_a_result_of_another_shape_follows_the_rules_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One object where a list belongs, or a list where a result belongs."""
    policy = {"resources": {"denylist": ["A::file:///other/*"]}}
    tools = Tools(tmp_path, monkeypatch, policy)
    link, denied = _link("file:///b-only.txt"), _embedded("file:///other/k")
    safe = _link(LINKS["file:///b-only.txt"])
    for sent, expected in (
        ({"content": denied}, {"content": WITHHELD}),
        ({"content": link}, {"content": safe}),
        ([link, denied], [safe, WITHHELD]),
        ([{"content": [link, denied]}], [{"content": [safe, WITHHELD]}]),
    ):
        for answer in (sent, json.dumps(sent)):
            got = tools.call(
                "tasks_result",
                {"task": TASK, "result": answer},
                server_name="A",
                task_id="k",
            )
            assert got["result"] == expected


def test_a_result_sent_as_json_text_stays_json_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = {"resources": {"denylist": ["A::file:///other/*"]}}
    tools = Tools(tmp_path, monkeypatch, policy)
    safe = {"content": [_link(LINKS["file:///b-only.txt"]), WITHHELD]}
    once, twice = json.dumps(_CONTENT), json.dumps(json.dumps(_CONTENT))
    plain = tools.call("invoke", {"result": once}, tool_id="A::t")["result"]["result"]
    assert isinstance(plain, str) and json.loads(plain) == safe
    task = tools.call(
        "tasks_get", {**TASK, "result": twice}, server_name="A", task_id="k"
    )["task"]
    assert json.loads(json.loads(task["raw"]["result"])) == safe


@pytest.mark.parametrize("extra", ["db", None, 5, {"id": 5}, {"uri": "file:///x"}])
def test_an_extra_resource_field_does_not_withhold_an_ordinary_item(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: Any
) -> None:
    tools = Tools(tmp_path, monkeypatch, {"resources": {"denylist": ["A::*"]}})
    item = {"type": "text", "text": "hi", "resource": extra}
    assert tools.invoke(item) == [item]
    # Contents of a resource in that field are judged; the text is still text.
    held = {**item, "resource": {"uri": "file:///x", "text": "SENTINEL"}}
    assert tools.invoke(held) == [{**item, "resource": RESOURCE_WITHHELD}]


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
    expected: Any = WITHHELD
    if item.get("type") == "resource_link":
        expected = {**item, "resource": RESOURCE_WITHHELD}
    assert tools.invoke(item) == [expected]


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


def test_uris_that_do_not_fit_are_left_out(tools: Tools) -> None:
    """The result with the server's own URIs fits; with the gateway's it would
    not. No URI that could read another server's resource stays."""
    result = {"content": [_link(f"file:///d/{n}") for n in range(20)]}
    policy = tools.gw.server._policy_manager
    seen = set()
    for limit in range(300, 900, 5):
        for redact in (False, True):
            answer = tools.call(
                "invoke",
                result,
                tool_id="A::t",
                options={"max_output_chars": limit, "redact_secrets": redact},
            )
            text = json.dumps(answer["result"])
            assert policy.output_fits(answer["result"], limit * 4), limit
            assert "file:" not in text, limit
            seen.add((answer["truncated"], "pmcp://" in text, "[REDACTED]" in text))
    assert {(False, True, False), (False, False, True), (True, False, True)} <= seen


def _shown(output: Any) -> str:
    """Everything a reader of ``output`` can learn: its text, with the text of
    each gateway URI in it."""
    text = output if isinstance(output, str) else json.dumps(output)

    def decoded(match: re.Match[str]) -> str:
        pair = decode_qualified_resource_uri(match[0])
        return pair[1] if pair is not None else match[0]

    return re.sub(r"pmcp://resource/[\w-]+/[\w-]+", decoded, text)


def _uris_with_secrets(count: int) -> Iterator[tuple[str, str]]:
    """URIs with a value in every part, from a fixed seed."""
    rng = random.Random(651)
    names = ["password", "api_key", "token", "secret", "client_secret", "x"]
    names += ["Authorization: Bearer", "access_token", "AWS_SECRET_ACCESS_KEY", "k"]
    joins = ["=", ":", '="', "='", ": ", "%3D", "/", '\\"=\\"', '=\\"', "=%22", '":"']
    bases = ["https://h.example/k", "file:///k", B_WEB, "custom:k", "db://h", ""]
    marks = ["?", "?x=", "#", "/", "&", ";", "", "@", '"', "\\"]
    for _ in range(count):
        secret = "".join(rng.choices("abcdefghjkmnpqrstuvwxyz23456789", k=20))
        secret = rng.choice(["", "", "ghp_", "sk-", "AKIA"]) + secret
        join = rng.choice(joins)
        end = rng.choice(["", '"' if '"' in join else "", "'", "&y=1", "/z", '"}'])
        if rng.random() < 0.15:
            yield f"https://user:{secret}@h.example/k", secret
        else:
            parts = [rng.choice(bases), rng.choice(marks), rng.choice(names), join]
            yield "".join(parts) + secret + end, secret


def test_the_gateway_uri_shows_nothing_that_redaction_withholds(tools: Tools) -> None:
    """Compared with the redaction of the server's own result, whole and cut."""
    gateway = tools.gw.server._gateway_tools
    policy = tools.gw.server._policy_manager
    hidden = 0
    for uri, secret in _uris_with_secrets(400):
        for item in (_link(uri), _embedded(uri, text="t")):
            result = {"content": [item, {"type": "text", "text": "x" * 300}]}
            for limit in (None, 330):
                before = policy.process_output(result, redact=True, max_bytes=limit)
                after = gateway._process_tool_result(
                    "A", result, redact=True, max_bytes=limit
                )
                if secret not in _shown(before["result"]):
                    hidden += 1
                    assert secret not in _shown(after["result"]), (uri, limit)
    assert hidden > 400


@pytest.mark.parametrize("wrap", [lambda r: r, json.dumps], ids=["object", "text"])
def test_a_quoted_value_in_a_web_link_stays_redacted(tools: Tools, wrap: Any) -> None:
    value = "hunter2hunter2abc"
    result = {"content": [_link(f'https://h.example/k?x=password="{value}"')]}
    answer = {**TASK, "result": wrap(result)}
    got = tools.call("tasks_result", answer, server_name="A", task_id="k")
    assert value not in _shown(got["result"])


@pytest.mark.parametrize(
    "pattern",
    ['"uri": "file:///vault/[^"]*"', '(?<="uri": ")file:///vault/[^"]+'],
)
def test_a_pattern_that_needs_the_text_around_a_uri_counts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pattern: str
) -> None:
    tools = Tools(tmp_path, monkeypatch, {"redaction": {"patterns": [pattern]}})
    link = _link("file:///vault/k")
    for result in ({"content": [link]}, {"content": [link, _link(B_WEB)]}):
        answer = tools.call(
            "invoke", result, tool_id="A::t", options={"redact_secrets": True}
        )
        assert "vault" not in _shown(answer["result"])
        assert B_WEB not in json.dumps(answer["result"])


def test_a_uri_that_redaction_shortened_reads_from_its_own_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """In text, redaction can leave a URI that another server lists."""
    tools = Tools(tmp_path, monkeypatch, {"redaction": {"patterns": ["OPPAT-[0-9]"]}})
    left, web = "https://docs.example/[REDACTED]", "https://docs.example/nobody"
    tools.gw.manager._index_resources("B", [{"uri": left, "name": "b"}])
    links = [_link("https://docs.example/OPPAT-1"), _link(web)]
    for rest, limit in (
        ({"type": "text", "text": "x" * 9000}, 1000),
        (_link('https://h.example/k?x=password="hunter2hunter2abc"'), 9000),
    ):
        text = tools.call(
            "invoke",
            {"content": [*links, rest]},
            tool_id="A::t",
            options={"redact_secrets": True, "max_output_chars": limit},
        )["result"]
        assert isinstance(text, str)
        assert left not in text and web in text
        assert left in _shown(text) or '"uri": "[REDACTED]"' in text


def test_json_text_near_the_limit_keeps_no_foreign_uri(tools: Tools) -> None:
    inner = {"content": [_link("file:///b-only.txt")], "n": list(range(40))}
    result = {"result": json.dumps(inner, separators=(",", ":"))}
    policy = tools.gw.server._policy_manager
    size = policy.process_output(result, redact=False)["raw_size"]
    for limit in range(size, size + 60):
        for redact in (False, True):
            got = tools.gw.server._gateway_tools._process_tool_result(
                "A", result, redact=redact, max_bytes=limit
            )["result"]
            assert "b-only" not in json.dumps(got), limit
            assert policy.output_fits(got, limit), limit


def test_a_result_that_redaction_leaves_as_text_has_no_foreign_uri(
    tools: Tools,
) -> None:
    """Redaction can break the JSON of a result; it is then text."""
    broken = _link('https://h.example/k?x=password="hunter2hunter2abc"')
    inner = {"content": [_link("file:///b-only.txt")]}
    result = {
        "content": [broken, _link(B_WEB), _embedded('file:///q"b')],
        "result": json.dumps(inner),
        "task": {"result": json.dumps(json.dumps(inner))},
    }
    answer = tools.call(
        "invoke", result, tool_id="A::t", options={"redact_secrets": True}
    )
    text = answer["result"]
    assert isinstance(text, str) and answer["truncated"] is False
    assert B_WEB not in text and "file:" not in text
    assert text.count(LINKS["file:///b-only.txt"]) == 2 and LINKS[B_WEB] in text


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


def test_the_policy_judges_the_uri_as_the_catalog_holds_it_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A deny pattern written from what ``resources/list`` shows."""
    registry.register_secret_value(SECRET)
    uri = f"file:///s/{SECRET}/k"
    deny = {"resources": {"denylist": ["A::file:///s/[[]REDACTED]/k"]}}
    tools = Tools(tmp_path, monkeypatch, deny)
    tools.gw.manager._index_resources("A", [{"uri": uri, "name": "s"}])
    assert tools.invoke(_embedded(uri)) == [WITHHELD]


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
