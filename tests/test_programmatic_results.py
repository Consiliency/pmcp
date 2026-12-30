"""Run the published Python against synthetic MCP replies, without a server."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import json
from pathlib import Path
import re
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from pmcp.policy.policy import PolicyManager
from pmcp.types import InvokeOutput

_GUIDE = (
    Path(__file__).resolve().parents[1] / "src/pmcp/resources/code_execution_guide.md"
)
_TOOL = "firecrawl::firecrawl_scrape"
_TERN = "https://example.test/tern"
_COAST = "https://example.test/coast"
_BIRDS = "# Birds\nA tern nests on sand."
_CREDIT = {"type": "text", "text": "Credit: Coastal Survey, p. 4."}


def _examples(heading: str) -> list[str]:
    section = (
        _GUIDE.read_text(encoding="utf-8").split(heading, 1)[1].split("\n##", 1)[0]
    )
    return re.findall(r"^```python\n(.*?)^```", section, re.M | re.S)


(_HELPER,) = _examples("### Read a synchronous result")
_READ, _BATCH = _examples("### Pattern 4:")


def _host(*replies: dict | BaseException) -> ModuleType:
    host = ModuleType("guide")
    responses = iter(replies)

    def adapter(name: str, request: dict) -> dict:
        reply = next(responses)
        if isinstance(reply, BaseException):
            raise reply  # RPC or transport failure, before MCP decoding
        return host.decode_gateway(reply)

    host.mcp = SimpleNamespace(call_tool=Mock(side_effect=adapter))
    exec(_HELPER, vars(host))
    exec(_READ, vars(host))
    return host


def _page(url: str = _TERN, *, failed: bool = False) -> dict:
    page = {"markdown": _BIRDS, "metadata": {"sourceURL": url}}
    text = json.dumps(page, separators=(",", ":"))
    return {
        "content": [{"type": "text", "text": text}],
        "structuredContent": page,
        "isError": failed,
    }


def _envelope(result: Any, **changes: Any) -> dict:
    # Corrupt individual fields only after constructing a normal gateway output.
    failed = isinstance(result, dict) and result.get("isError") is True
    out = InvokeOutput(
        tool_id=_TOOL,
        ok=not failed,
        errors=["The tool failed"] if failed else None,
        result=result,
        truncated=False,
        raw_size_estimate=len(json.dumps(result, indent=2).encode()),
    )
    return out.model_dump(mode="json") | changes


def _outer(out: Any) -> dict:
    return {
        "content": [{"type": "text", "text": json.dumps(out, indent=2)}],
        "isError": isinstance(out, dict) and out.get("ok") is False,
    }


def _read_call(url: str, max_chars: int = 10000) -> Any:
    return call(
        "gateway.invoke",
        {
            "tool_id": _TOOL,
            "arguments": {"url": url, "formats": ["markdown"]},
            "options": {"redact_secrets": True, "max_output_chars": max_chars},
        },
    )


@pytest.mark.parametrize(
    "variant", ["page", "citation", "two", "annotated", "structured-only"]
)
def test_guide_one_supported_read(
    variant: str, capsys: pytest.CaptureFixture[str]
) -> None:
    original = _page()
    if variant == "citation":
        original["content"] = [_CREDIT]
    elif variant == "two":
        original["content"].append(_CREDIT)
    elif variant == "annotated":
        original["content"][0]["annotations"] = {"audience": ["user"]}
    elif variant == "structured-only":
        original["content"] = []

    second = _page(_COAST, failed=True)
    delivered = [_outer(_envelope(peer)) for peer in (original, second)]
    host = _host(*delivered)
    exec(_BATCH, vars(host))

    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN), _read_call(_COAST)]
    assert host.pages == [original]  # including both renditions, order and audience
    assert original["isError"] is False and second["isError"] is True
    source = original["structuredContent"]
    assert source["metadata"]["sourceURL"] == _TERN
    assert source["markdown"].splitlines() == ["# Birds", "A tern nests on sand."]
    assert host.citations == [(_TERN, "Birds", 2, "A tern nests on sand.")]
    assert host.gaps == {_COAST: "Tool error"}
    assert capsys.readouterr().out == "1 of 2 reads supported the claim\n"


@pytest.mark.parametrize(
    "change",
    [
        {"metadata": {"sourceURL": _COAST}},
        {"metadata": {}},
        {"markdown": "# Birds\n[withheld]"},
        {"markdown": "A tern nests on sand.\n# Birds"},
    ],
)
def test_guide_requires_exact_support(change: dict) -> None:
    original = _page()
    edited = deepcopy(original)
    edited["structuredContent"].update(change)
    # Two matching renditions of an edited page still cannot prove the original.
    edited["content"][0]["text"] = json.dumps(edited["structuredContent"])
    host = _host(_outer(_envelope(edited, summary=_BIRDS)))
    assert host.read_birds(_TERN) == (edited, None)
    host.mcp.call_tool.assert_called_once_with(*_read_call(_TERN).args)


_MISSING = object()


@pytest.mark.parametrize(
    "value",
    [
        _MISSING,
        None,
        False,
        0,
        "",
        '{"a":1}',
        {},
        [],
        [0, False, None, "", {"k": []}],
        {"accepted": "yes"},
        {"accepted": 1},
    ],
)
def test_guide_preserves_field_presence(value: Any) -> None:
    original = {"content": _page()["content"], "isError": False}
    if value is not _MISSING:
        original["structuredContent"] = value
    wire = _outer(_envelope(original))
    host = _host(wire)
    peer, citation = host.read_birds(_TERN)
    # Compare JSON because False and 0 compare equal in Python.
    assert json.dumps(peer) == json.dumps(original)
    assert citation is None
    host.mcp.call_tool.assert_called_once()

    # Exercise the structured shorthand independently of the page filter.
    other = _host(wire)
    if value is _MISSING:
        with pytest.raises(other.Unavailable, match="Missing structured"):
            other.invoke(_TOOL)
    else:
        assert json.dumps(other.invoke(_TOOL)) == json.dumps(value)
    other.mcp.call_tool.assert_called_once_with(
        "gateway.invoke", {"tool_id": _TOOL, "arguments": {}}
    )


@pytest.mark.parametrize(
    "reply",
    [
        _outer(_envelope(_page(), tool_id="other::scrape")),
        _outer(_envelope(_page(), ok=1)),
        _outer(_envelope(_page(), ok=False)),
        _outer(
            _envelope(_page(), ok=False, errors=['{"code":"E304","retryable":true}'])
        ),
        _outer(_envelope(_page(), errors=["private"])),
        _outer(_envelope(_page(), error=True)),
        _outer(_envelope(_page(), truncated=True)),
        _outer(_envelope(_page(), truncated=0)),
        _outer(_envelope(_page(), task={"task_id": "ambiguous"})),
        _outer(_envelope(None, task={})),
        _outer(_envelope(None)),
        _outer(_envelope(json.dumps(_page()))),
        _outer(_envelope("{bad JSON}")),
        _outer(_envelope(_page() | {"isError": "false"})),
        _outer(_envelope(_page() | {"isError": 0})),
        _outer(_envelope(_page() | {"content": "malformed"})),
        _outer(_envelope(_page() | {"content": [None]})),
        _outer(_envelope({"content": _page()["content"]})),
        _outer({k: v for k, v in _envelope(_page()).items() if k != "truncated"}),
        _outer(_envelope(_page())) | {"isError": True},
        _outer(_envelope(_page())) | {"isError": "false"},
        _outer(["private"]) | {"isError": True},
        _outer({"error": True, "message": "private"}) | {"isError": True},
        _outer(_envelope(_page(failed=True), task={"task_id": "ambiguous"})),
        _outer(_envelope(_page())) | {"error": {"code": -31004}},
        _outer(json.dumps(_envelope(_page()))),
        {"content": _outer(_envelope(_page()))["content"] * 2},
        {"content": [{"type": "text", "text": "private"}]},
        {"content": [{"type": "image", "text": json.dumps(_envelope(_page()))}]},
    ],
)
def test_guide_stops_without_replay(reply: dict) -> None:
    host = _host(reply)
    with pytest.raises(host.Unavailable) as stop:
        exec(_BATCH, vars(host))
    assert type(stop.value) is host.Unavailable
    assert "private" not in str(stop.value)
    assert host.citations == []
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN)]


@pytest.mark.parametrize(
    "failure",
    [
        TimeoutError(),
        asyncio.CancelledError(),
        RuntimeError(-31004, "unavailable"),
        RuntimeError(-31004, "malformed_peer"),
    ],
)
def test_guide_propagates_adapter_stops(failure: BaseException) -> None:
    host = _host(failure)
    with pytest.raises(type(failure)) as stop:
        exec(_BATCH, vars(host))
    assert stop.value is failure
    assert host.citations == []
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN)]


def test_guide_lost_reply_does_not_repeat_an_effect() -> None:
    effects = []

    def lose_reply(name: str, request: dict) -> None:
        effects.append(request["arguments"]["url"])
        raise ConnectionError("lost reply")

    host = _host()
    host.mcp.call_tool.side_effect = lose_reply
    with pytest.raises(ConnectionError):
        exec(_BATCH, vars(host))
    assert effects == [_TERN]
    assert host.citations == []
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN)]


@pytest.mark.parametrize(
    "status, key", [("working", "tern-1"), ("completed", "tern-1"), ("working", "  ")]
)
def test_guide_task_creation_is_not_collection(status: str, key: str) -> None:
    task = {"task_id": key, "status": status, "raw": _page()}
    host = _host(_outer(_envelope(None, task=task)))
    with pytest.raises(host.TaskCreated) as stop:
        exec(_BATCH, vars(host))
    assert stop.value.request == _read_call(_TERN).args[1]
    assert stop.value.task == task
    assert host.citations == []
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN)]


def test_guide_capture_requires_confirmation() -> None:
    (capture,) = _examples("### 2. Batch Operations")
    (batch,) = _examples("### Example 1: Screenshot Multiple Websites")
    text_only = {"content": [{"type": "text", "text": "Navigated"}]}
    host = _host(_outer(_envelope(text_only, tool_id="demo_browser::navigate")))
    exec(capture, vars(host))
    with pytest.raises(host.Unavailable):
        exec(batch, vars(host))
    host.mcp.call_tool.assert_called_once()

    replies = []
    for i, url in enumerate(host.urls):
        for name, data in [
            ("navigate", {"url": url}),
            ("screenshot", {"saved": True, "filename": f"screenshot_{i}.png"}),
        ]:
            peer = {"isError": False, "content": [], "structuredContent": data}
            replies.append(_outer(_envelope(peer, tool_id=f"demo_browser::{name}")))
    host = _host(*replies)
    exec(capture, vars(host))
    exec(batch, vars(host))
    assert host.screenshots == ["screenshot_0.png", "screenshot_1.png"]
    assert host.mcp.call_tool.call_count == 4


@pytest.mark.parametrize("stop", ["task", "cut", "timeout"])
def test_guide_retains_first_citation_on_second_stop(
    stop: str, capsys: pytest.CaptureFixture[str]
) -> None:
    task = {"task_id": "coast", "status": "working"}
    second = {
        "task": _outer(_envelope(None, task=task, truncated=True)),
        "cut": _outer(_envelope(_page(_COAST), truncated=True)),
        "timeout": TimeoutError(),
    }[stop]
    host = _host(_outer(_envelope(_page())), second)
    expected = {
        "task": host.TaskCreated,
        "cut": host.Unavailable,
        "timeout": TimeoutError,
    }
    with pytest.raises(expected[stop]) as caught:
        exec(_BATCH, vars(host))
    if stop == "task":
        assert caught.value.task == task
        assert caught.value.request == _read_call(_COAST).args[1]
    assert host.citations == [(_TERN, "Birds", 2, "A tern nests on sand.")]
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN), _read_call(_COAST)]
    assert capsys.readouterr().out == ""


@pytest.mark.parametrize(
    "reply", [None, False, {}, {"created": 1, "id": "p"}, {"created": True, "id": ""}]
)
def test_guide_stops_on_unconfirmed_page_creation(reply: Any) -> None:
    (sync,) = _examples("### Example 2: Sync GitHub Issues to Notion")
    issue = {
        "title": "Example",
        "body": "Body",
        "url": _TERN,
        "labels": ["priority: high"],
    }

    def delivery(tool: str, value: Any) -> dict:
        peer = {"isError": False, "content": [], "structuredContent": value}
        return _outer(_envelope(peer, tool_id=tool))

    host = _host(
        delivery("github::listIssues", {"issues": [issue] * 3}),
        delivery("notion::createPage", {"created": True, "id": "p"}),
        delivery("notion::createPage", reply),
    )
    with pytest.raises(host.Unavailable, match="Page creation unconfirmed"):
        exec(sync, vars(host))
    assert host.created == 1
    assert host.mcp.call_tool.call_count == 3  # no retry or third creation


def test_guide_declines_before_dispatch() -> None:
    host = _host()
    with pytest.raises(host.Unavailable):
        host.invoke(_TOOL, task_required=True)
    with pytest.raises(host.Unavailable):
        host.read_birds("https://example.test/unapproved")
    host.mcp.call_tool.assert_not_called()


def test_guide_decoded_adapter_keeps_opaque_blocks() -> None:
    peer = _page()
    peer["content"] = [
        {"type": "text", "text": "1"},
        {"type": "text", "text": '{"n":0,"n":1}'},
    ]
    peer["_meta"] = {"safe/item": 1}
    host = _host()
    host.mcp.call_tool = Mock(return_value=_envelope(deepcopy(peer)))
    assert host.invoke_peer(_TOOL, options={}) == peer
    host.mcp.call_tool.assert_called_once_with(
        "gateway.invoke", {"tool_id": _TOOL, "arguments": {}, "options": {}}
    )


@pytest.mark.parametrize("case", ["omitted", "pattern", "cut", "cut-failure"])
def test_guide_unknown_status_is_not_success(tmp_path: Path, case: str) -> None:
    original = _page(failed=case in {"pattern", "cut-failure"})
    if case == "omitted":
        del original["isError"]  # legitimate omission under another contract
    cut = case.startswith("cut")
    if cut:
        page = original["structuredContent"]
        page["markdown"] += "x" * 500
        original["content"][0]["text"] = json.dumps(page)
    policy_path = tmp_path / "policy.json"
    patterns = ["isError"] if case == "pattern" else []
    policy_path.write_text(json.dumps({"redaction": {"patterns": patterns}}))
    max_chars = 100 if cut else 10000
    delivered = PolicyManager(policy_path).process_output(
        deepcopy(original), redact=True, max_bytes=4 * max_chars
    )
    result = delivered["result"]
    assert delivered["truncated"] is cut
    assert "isError" not in result
    if cut:
        assert isinstance(result, str)
        assert original["isError"] is (case == "cut-failure")
    else:
        assert result["structuredContent"] == original["structuredContent"]
        if case == "pattern":
            assert original["isError"] is True
            assert result["content"] == original["content"]
            assert any(value is True for value in result.values())
        else:
            assert result == original

    out = _envelope(
        result,
        truncated=cut,
        summary=delivered["summary"],
        raw_size_estimate=delivered["raw_size"],
        ok=original.get("isError") is not True,
    )
    host = _host(_outer(out))
    with pytest.raises(host.Unavailable) as stop:
        host.read_birds(_TERN, max_output_chars=max_chars)
    assert type(stop.value) is host.Unavailable
    assert host.mcp.call_tool.call_args_list == [_read_call(_TERN, max_chars)]
