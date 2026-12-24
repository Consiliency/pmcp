"""The output policy caps the result of invoke and legacy task collection (#356)."""

from __future__ import annotations

import json
import logging
from typing import Any, get_args, get_type_hints
from unittest.mock import AsyncMock, patch

from mcp.types import CallToolRequestParams
from pydantic import BaseModel
import pytest

from pmcp.client.manager import TaskReply
from pmcp.policy.policy import PolicyManager
from pmcp.secret_registry import register_secret_value
from pmcp.server import GatewayServer
from pmcp.tools.handlers import GATEWAY_TOOL_INPUT_MODELS
from pmcp.types import LimitsPolicy, McpTaskRecord, ToolInfo


def _numbers(model: type[BaseModel]) -> set[str]:
    fields = set()
    hints = get_type_hints(model)  # Resolve TasksResultInput's forward reference.
    for name in model.model_fields:
        for kind in get_args(hints[name]) or (hints[name],):
            if kind in (int, float):
                fields.add(name)
            elif isinstance(kind, type) and issubclass(kind, BaseModel):
                fields.update(_numbers(kind))
    return fields


# Compare the models in policy units. Timeout, search counts and task hints
# have no LimitsPolicy counterpart. The tool count limits indexing per server.
_LIMITS = _numbers(LimitsPolicy)
_NUMERIC = {
    name: _numbers(model)
    for name, model in GATEWAY_TOOL_INPUT_MODELS.items()
    if model is not None
}
_PAIRS = {
    (name, field, limit)
    for name, fields in _NUMERIC.items()
    for field in fields
    if (limit := field.replace("_chars", "_bytes")) in _LIMITS
}
_ROUTES = sorted(name for name, _, _ in _PAIRS)


def test_caller_policy_pairs() -> None:
    assert _ROUTES == ["gateway.invoke", "gateway.tasks_result"]
    assert {limit for _, _, limit in _PAIRS} == {"max_output_bytes"}
    assert _LIMITS - {"max_output_bytes"} == {
        "max_tools_per_server",
        "max_output_tokens",
    }
    unpaired = set().union(*_NUMERIC.values()) - {field for _, field, _ in _PAIRS}
    assert unpaired == {"timeout_ms", "limit", "ttl", "poll_interval"}


@pytest.fixture
def configure(tmp_path, monkeypatch, approve_project_file):
    def write(operator=50000, project=None, *, patterns=()):
        user = tmp_path / "operator.json"
        user.write_text(
            json.dumps(
                {
                    "limits": {"max_output_bytes": operator},
                    "redaction": {"patterns": patterns},
                }
            )
        )
        monkeypatch.setattr("pmcp.policy.policy.USER_POLICY_PATHS", [user])
        overlay = tmp_path / ".mcp-gateway-policy.json"
        limits = {} if project is None else {"max_output_bytes": project}
        overlay.write_text(json.dumps({"limits": limits}))
        approve_project_file(overlay)
        monkeypatch.setattr("pmcp.policy.policy.DEFAULT_POLICY_PATHS", [overlay, user])

    return write


_BUDGETS = pytest.mark.parametrize(
    "operator, project, chars, size, cap",
    [
        pytest.param(50000, None, 100000, 50001, 50000, id="raise"),
        pytest.param(80000, 500, None, 501, 500, id="project"),
        pytest.param(80000, None, None, 50001, 80000, id="omittedProject"),
        pytest.param(50000, None, 100, 401, 400, id="lower"),
        pytest.param(50000, None, 100, 400, 400, id="exact"),
        pytest.param(50000, None, 100, 399, 400, id="below"),
        pytest.param(10, None, 100, 500, 10, id="tiny"),
        pytest.param(401, None, 1000, 404, 401, id="split"),
        pytest.param(50000, None, 10000, 48070, 40000, id="memoScale"),
        pytest.param(10, None, None, 500, 10, id="tinyOmitted"),
        pytest.param(80000, 500, 1000, 501, 500, id="projectOverride"),
        pytest.param(400, 800, 1000, 401, 400, id="higherProject"),
        pytest.param(50000, 0, 100, 500, 0, id="zeroProject"),
        *(
            pytest.param(n, None, 100, 500, max(0, n), id=f"small{n}")
            for n in (-1, 1, 40, 99, 100)
        ),
    ],
)


@_BUDGETS
def test_composed_budget(configure, operator, project, chars, size, cap):
    configure(operator, project)
    policy = PolicyManager()
    assert policy.get_max_output_bytes() == (
        operator if project is None else min(operator, project)
    )
    text = "🌊" * 101 if cap == 401 else "a" * size
    assert len(text.encode()) == size
    allowance = chars * 4 if chars is not None else None
    result, cut, raw = policy.truncate_output(text, allowance)
    assert raw == size
    assert cut is (size > cap)
    assert len(result.encode()) <= cap
    if not cut:
        assert result == text
    elif cap <= 40:
        assert result == ""
    else:
        prefix = "🌊" * 75 if cap == 401 else text[: max(0, cap - 100)]
        assert (
            result
            == prefix + f"\n\n[... OUTPUT TRUNCATED: {size} bytes -> {cap} bytes ...]"
        )


@pytest.mark.parametrize("cap", [-1, 0, 1, 10, 40, 99, 100, 105])
@pytest.mark.parametrize("redact", [False, True])
def test_marker_and_summary_fit(configure, cap, redact):
    configure(cap)
    out = PolicyManager().process_output("helloDISCARDED" + "x" * 486, redact=redact)
    assert out["raw_size"] == 500
    assert out["truncated"] is True
    assert len(out["result"].encode()) <= max(cap, 0)
    assert "DISCARDED" not in out["summary"]
    if cap <= 40:
        assert out["result"] == ""
    else:
        prefix = "hello" if cap == 105 else ""
        assert (
            out["result"]
            == prefix + f"\n\n[... OUTPUT TRUNCATED: 500 bytes -> {cap} bytes ...]"
        )
    assert ("hello" in out["summary"]) is (cap == 105)


def test_clamp_reported_even_when_result_fits(configure, caplog):
    configure(500)
    caplog.set_level(logging.DEBUG, logger="pmcp.policy.policy")
    out = PolicyManager().process_output("short result", max_bytes=4000)
    assert not out["truncated"] and out["result"] == "short result"
    assert "clamped 4000 bytes to 500 bytes" in caplog.text
    assert "short result" not in caplog.text


def _size(value: Any) -> int:
    text = value if isinstance(value, str) else json.dumps(value, indent=2)
    return len(text.encode())


async def _wire(name, payload, options=None, task=None):
    """Exercise both real handlers, the audit boundary and the SDK text envelope."""
    server = GatewayServer()
    client = server._client_manager
    tool = ToolInfo(
        server_name="svc",
        tool_name="read",
        tool_id="svc::read",
        description="Read",
        short_description="Read",
        input_schema={},
        tags=[],
        risk_hint="low",
    )
    if name == "gateway.invoke":
        method = "call_tool_with_task"
        args = {"tool_id": tool.tool_id}
        if task is not None:
            args["task"] = {"enabled": True}
    else:
        method = "get_task_result_with_task"
        args = {"server_name": "svc", "task_id": task.task_id if task else "job"}
        payload = {"result": payload}
    if options is not None:
        args["options"] = options
    audited = []

    def record(**kwargs):
        audited.append(json.dumps(kwargs["result"]))

    dispatch = AsyncMock(return_value=TaskReply(payload, task))
    with (
        patch.object(client, "get_tool", return_value=tool),
        patch.object(client, method, dispatch),
        patch.object(server, "_record_scoped_invocation", record),
    ):
        reply = await server._handle_call_tool(
            None, CallToolRequestParams(name=name, arguments=args)
        )
    dispatch.assert_awaited_once()
    frame = json.loads(reply.model_dump_json(by_alias=True))
    assert not reply.is_error
    (block,) = frame["content"]
    assert block["type"] == "text"
    out = json.loads(block["text"])
    assert out["ok"] is True and not out["errors"]
    assert list(map(json.loads, audited)) == [out]
    return out


@pytest.mark.parametrize("name", _ROUTES)
@_BUDGETS
async def test_invoke_and_collection_budget(
    configure, name, operator, project, chars, size, cap
):
    configure(operator, project)
    payload = {'🌊"': "🌊\\"}
    payload['🌊"'] += "p" * (size - _size(payload))
    assert _size(payload) == size
    options = None if chars is None else {"max_output_chars": chars}
    out = await _wire(name, payload, options)
    assert out["raw_size_estimate"] == size
    assert out["truncated"] is (size > cap)
    assert _size(out["result"]) <= cap
    if size <= cap:
        assert out["result"] == payload
        assert out["summary"] is None
    elif cap <= 40:
        assert out["result"] == ""
    else:
        assert isinstance(out["result"], str)
        assert out["result"].endswith(f"-> {cap} bytes ...]")


@pytest.mark.parametrize("name", _ROUTES)
@pytest.mark.parametrize("chars", [None, 100])
async def test_final_redaction_growth(configure, name, chars, caplog):
    # Replacing the first value forms another registered value. Only the
    # server's recursive pass sees it, expanding an exact fit by two bytes.
    configure(400 if chars is None else 500)
    register_secret_value("testword")
    register_secret_value("x[REDACT")
    payload = {"key": "xtestword"}
    payload["key"] += "p" * (400 - _size({"key": "x[REDACTED]"}))
    options = None if chars is None else {"max_output_chars": chars}
    caplog.set_level(logging.INFO)
    out = await _wire(name, payload, options)
    assert out["raw_size_estimate"] == 400
    assert out["truncated"] is True
    assert out["result"] == ""
    assert not out["summary"] or "First line" not in out["summary"]
    for fragment in ("testword", "x[REDACT"):
        assert fragment not in caplog.text + json.dumps(out)


async def test_final_withholding_preserves_registered_key_redaction(configure):
    configure(11)
    register_secret_value("testword")
    register_secret_value("x[REDACT")
    register_secret_value("truncated")
    out = await _wire("gateway.invoke", "xtestword")
    assert out["result"] == "" and out["[REDACTED]"] is True
    assert "truncated" not in json.dumps(out)


@pytest.mark.parametrize("name", _ROUTES)
async def test_final_redaction_does_not_leave_a_stale_excerpt(configure, name):
    configure(400)
    register_secret_value("testword")
    register_secret_value("x[REDACT")
    # The second match crosses the 100-character summary boundary.
    out = await _wire(name, "a" * 95 + "xtestword" + "b" * 500)
    assert out["truncated"] is True
    assert out["result"].startswith("a" * 95 + "[REDACTED]")
    assert "x[RED" not in json.dumps(out)


@pytest.mark.parametrize("name", _ROUTES)
@pytest.mark.parametrize("chars", [99, 100001])
async def test_invalid_budget_refused_before_dispatch(name, chars):
    server = GatewayServer()
    args = (
        {"tool_id": "svc::read"}
        if name == "gateway.invoke"
        else {"server_name": "svc", "task_id": "job"}
    )
    args["options"] = {"max_output_chars": chars}
    with patch.object(server._gateway_tools, name.split(".")[1]) as handler:
        reply = await server._handle_call_tool(
            None, CallToolRequestParams(name=name, arguments=args)
        )
    assert reply.is_error is True
    handler.assert_not_called()


@pytest.mark.parametrize("name", _ROUTES)
@pytest.mark.parametrize("chars", [None, 100])
@pytest.mark.parametrize("start", [290, 390])
async def test_registered_boundary(configure, name, chars, start, caplog):
    # Cross the retained prefix or the full cap. Removal must precede both.
    configure(400)
    value = 'canary-head"\\π-canary-tail'
    register_secret_value(value)
    payload = "a" * start + value + "b" * 200
    options = None if chars is None else {"max_output_chars": chars}
    caplog.set_level(logging.INFO)
    out = await _wire(name, payload, options)
    assert out["raw_size_estimate"] == start + len("[REDACTED]") + 200
    assert out["truncated"] is True
    assert out["result"].startswith(("a" * start + "[REDACTED]")[:300])
    assert "canary" not in json.dumps(out) + caplog.text

    escaped = await _wire(name, {value: value}, options)
    assert escaped["result"] == {"[REDACTED]": "[REDACTED]"}
    assert escaped["raw_size_estimate"] == _size(escaped["result"])
    assert "canary" not in json.dumps(escaped) + caplog.text


@pytest.mark.parametrize("mode", ["plain", "task", "collection"])
@pytest.mark.parametrize(
    "options",
    [
        None,
        {},
        {"max_output_chars": 100},
        {"redact_secrets": True},
        {"redact_secrets": False},
    ],
)
async def test_pattern_modes_and_growth(configure, mode, options):
    # A short match grows past the cap only when patterns run. Task creation
    # returns null in either case, but still reports the policy decision.
    configure(10, patterns=["XY"])
    task = None
    if mode != "plain":
        task = McpTaskRecord(
            server_name="svc",
            task_id="job",
            status="working" if mode == "task" else "completed",
        )
    name = "gateway.tasks_result" if mode == "collection" else "gateway.invoke"
    payload = "XY" + "p" * 8
    out = await _wire(name, payload, options, task)
    redact = (
        mode != "plain" if options is None else options.get("redact_secrets", False)
    )
    assert out["raw_size_estimate"] == 10
    assert out["truncated"] is redact
    assert out["result"] == (None if mode == "task" else "" if redact else payload)
    if redact:
        assert "First line" not in out["summary"] and "XY" not in out["summary"]


def test_pattern_growth_on_cut_preview_and_resource(configure):
    configure(200, patterns=["XY"])
    policy = PolicyManager()
    for configured_only in (False, True):
        out = policy.process_output(
            "XY " * 100, redact=True, configured_patterns_only=configured_only
        )
        assert out["truncated"] is True and "OUTPUT TRUNCATED" in out["result"]
        assert "XY" not in out["result"] and _size(out["result"]) <= 200
        assert "First line" not in out["summary"]


def test_object_remeasured_after_parsing_and_cut_never_parsed(configure):
    configure(100)
    policy = PolicyManager()
    # Simulate a replacement that fits in compact form but expands when the
    # restored object is rendered in the policy's indented representation.
    edited = {"key": "p" * 88}
    compact = json.dumps(edited, separators=(",", ":"))
    assert _size(compact) <= 100 < _size(edited)
    with patch.object(policy, "redact_secrets", return_value=compact):
        out = policy.process_output({"key": "x"}, redact=True)
        assert out["truncated"] is True and out["result"] == ""
        cut = policy.process_output({"key": "x" * 110}, redact=True)
        assert cut["truncated"] is True and cut["result"] == compact


async def test_collection_metadata_is_separate(configure):
    configure(400)
    payload = {"text": "🌊" * 100}
    task = McpTaskRecord(
        server_name="svc",
        task_id="j" * 500,
        status="completed",
        raw={"result": payload, "other": "p" * 500},
    )
    out = await _wire("gateway.tasks_result", payload, task=task)
    assert out["truncated"] is True
    assert _size(out["result"]) <= 400 < _size(json.dumps(out["result"]))
    assert _size(out["summary"]) > 0
    assert out["task"]["task_id"] == task.task_id
    assert out["task"]["raw"] == task.raw
    assert _size(out) > _size(out["task"]) > _size(payload) > 400
