"""A call that failed says so: in ``ok``, in the audit and in MCP's ``isError``."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, get_type_hints
from unittest.mock import AsyncMock

import pytest
from mcp.types import CallToolRequestParams, CallToolResult

from pmcp.client.manager import DownstreamError
from pmcp.server import GatewayServer
from pmcp.tools.handlers import GatewayTools, get_gateway_tool_definitions
from tests.test_server import _make_ctx
from tests.test_task_units import SERVER, TOOL_ID, _manager

FAILED = {
    "content": [
        {"type": "text", "text": "payment refused"},
        {"type": "text", "text": "try another card"},
    ],
    "structuredContent": {"code": 402, "retry": False},
    "isError": True,
}
WORKED = {**FAILED, "isError": False}
DONE = {"taskId": "t-1", "status": "completed"}
LOOKUP = {"server_name": SERVER, "task_id": "t-1"}


class _Gateway:
    """A gateway with one connected server, whose replies are scripted."""

    def __init__(self, tmp_path: Any, policy: dict[str, Any] | None = None) -> None:
        path = tmp_path / "policy.json"
        path.write_text(json.dumps(policy or {}))
        self.server = GatewayServer(
            project_root=tmp_path, policy_path=path, cache_dir=tmp_path
        )
        manager, spec = self.server._client_manager, _manager()
        manager._clients, manager._servers = spec._clients, spec._servers
        manager._tools = spec._tools
        self.send = AsyncMock()
        manager._send_request = self.send  # type: ignore[method-assign]
        self.server._create_server()
        self.scoped: list[str] = []
        self.server._record_scoped_invocation = (  # type: ignore[method-assign]
            lambda **record: self.scoped.append(record["terminal_status"])
        )

    async def call(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        assert self.server._server is not None
        entry = self.server._server.get_request_handler("tools/call")
        assert entry is not None
        params = CallToolRequestParams(name=name, arguments=arguments)
        reply = await entry.handler(_make_ctx(), params)
        assert isinstance(reply, CallToolResult)
        return reply

    def audited(self) -> Any:
        return self.server._gateway_tools._audit_events[-1]


def _payload(reply: CallToolResult) -> dict[str, Any]:
    """The answer as every host gets it: one block of JSON text."""
    (block,) = reply.content
    assert block.type == "text"
    answer = json.loads(block.text)
    assert isinstance(answer, dict)
    return answer


async def _invoke(gateway: _Gateway, peer: Any, **more: Any) -> CallToolResult:
    gateway.send.return_value = peer
    return await gateway.call(
        "gateway.invoke", {"tool_id": TOOL_ID, "arguments": {}, **more}
    )


async def test_a_tool_that_failed_is_reported_as_failed(tmp_path, caplog) -> None:
    gateway = _Gateway(tmp_path)
    with caplog.at_level("INFO", logger="pmcp.tools.handlers"):
        reply = await _invoke(gateway, FAILED)
    out = _payload(reply)
    assert reply.is_error is True and out["ok"] is False
    assert out["result"] == FAILED  # all of it, structured content included
    (error,) = map(json.loads, out["errors"])
    assert error["code"] == "E302" and error["retryable"] is False
    assert "payment" not in out["errors"][0]
    assert out["feedback_hint"] is None  # nothing is wrong with pmcp
    event = gateway.audited()
    assert (event.method, event.outcome) == ("gateway.invoke", "failure")
    assert event.error and "payment" not in event.error
    assert gateway.scoped == ["failure"]
    assert "ok=False" in caplog.text and "ok=True" not in caplog.text


@pytest.mark.parametrize(
    "peer",
    [WORKED, {"content": []}, {"content": [], "structuredContent": {"isError": True}}],
    ids=["says-so", "says-nothing", "only-in-its-data"],
)
async def test_a_tool_that_worked_is_not(tmp_path, peer) -> None:
    gateway = _Gateway(tmp_path)
    reply = await _invoke(gateway, peer)
    out = _payload(reply)
    assert reply.is_error is False and out["ok"] is True
    assert out["result"] == peer and out["errors"] is None
    assert gateway.audited().outcome == "success" and gateway.scoped == ["success"]


def _login_wanted() -> DownstreamError:
    """What the client raises when a hosted server answers a call with 401."""
    error = DownstreamError("Unauthorized", code=-32603)
    error.status_code = 401
    return error


@pytest.mark.parametrize(
    ("tool_id", "peer", "code", "hint"),
    [
        ("slack::post", None, "E201", False),
        (f"{SERVER}::denied", None, "E402", False),
        (f"{SERVER}::nothing", None, "E301", False),
        (TOOL_ID, _login_wanted(), "E302", False),
        (TOOL_ID, RuntimeError("broken"), "E302", True),
        (TOOL_ID, TimeoutError(), "E303", True),
    ],
    ids=["off", "denied", "unknown", "login", "broken", "timeout"],
)
async def test_a_call_without_an_answer_from_the_tool(
    tmp_path, tool_id, peer, code, hint
) -> None:
    """All are MCP errors with an entry in ``errors``. Only a technical failure
    offers a report, and a null ``result`` says that no tool answered."""
    gateway = _Gateway(tmp_path, {"tools": {"denylist": ["*::denied"]}})
    if tool_id.startswith("slack"):  # a catalog server is known after a refresh
        await gateway.server._gateway_tools.refresh({})
    gateway.send.side_effect = peer
    reply = await gateway.call("gateway.invoke", {"tool_id": tool_id, "arguments": {}})
    out = _payload(reply)
    assert reply.is_error is True and out["ok"] is False
    assert out["result"] is None
    (error,) = map(json.loads, out["errors"])
    assert error["code"] == code
    assert (out["feedback_hint"] is not None) is hint
    assert gateway.audited().outcome in {"failure", "refused"}


@pytest.mark.parametrize("why", ["cut", "pattern"])
async def test_a_failure_shows_also_when_the_flag_does_not(tmp_path, why) -> None:
    """The output policy may cut the result or take the flag out of it."""
    policy = {"redaction": {"patterns": ["isError"]}} if why == "pattern" else None
    long = {**FAILED, "content": [{"type": "text", "text": "x" * 2000}]}
    options = {"max_output_chars": 100} if why == "cut" else {"redact_secrets": True}
    reply = await _invoke(_Gateway(tmp_path, policy), long, options=options)
    out = _payload(reply)
    assert out["truncated"] is (why == "cut")
    assert '"isError"' not in json.dumps(out["result"])
    assert reply.is_error is True and out["ok"] is False


async def test_a_failed_task_call_keeps_the_answer(tmp_path) -> None:
    gateway = _Gateway(tmp_path)
    reply = await _invoke(gateway, {**FAILED, "task": DONE}, task={})
    out = _payload(reply)
    assert reply.is_error is True and out["ok"] is False
    assert out["task"]["task_id"] == "t-1"
    assert out["result"]["content"] == FAILED["content"]


@pytest.mark.parametrize(
    ("wire", "kept"),
    [
        ({"task": DONE, "result": FAILED}, FAILED),
        ({"task": DONE, "result": json.dumps(FAILED)}, FAILED),
        ({**FAILED, "task": DONE}, {**FAILED, "task": DONE}),
        # The member `result` is the tool's own here, not a wrapper.
        (
            {**FAILED, "task": DONE, "result": 7},
            {**FAILED, "task": DONE, "result": 7},
        ),
    ],
    ids=["wrapped", "text", "bare", "own-member"],
)
async def test_a_task_whose_tool_failed_is_reported_as_failed(
    tmp_path, wire, kept
) -> None:
    gateway = _Gateway(tmp_path)
    gateway.send.return_value = wire
    reply = await gateway.call("gateway.tasks_result", LOOKUP)
    out = _payload(reply)
    assert reply.is_error is True and out["ok"] is False and out["errors"]
    assert out["result"] == kept and out["task"]["status"] == "completed"
    event = gateway.audited()
    assert (event.method, event.outcome) == ("gateway.tasks_result", "failure")
    assert event.error and gateway.scoped == ["failure"]


async def test_a_task_whose_tool_worked_is_not(tmp_path) -> None:
    gateway = _Gateway(tmp_path)
    gateway.send.return_value = {"task": DONE, "result": WORKED}
    reply = await gateway.call("gateway.tasks_result", LOOKUP)
    out = _payload(reply)
    assert reply.is_error is False and out["ok"] is True and out["errors"] is None
    assert out["result"] == WORKED and gateway.audited().outcome == "success"


@pytest.mark.parametrize(
    ("options", "task", "plain"),
    [
        (None, True, False),
        ({}, True, False),
        ({"max_output_chars": 5000}, True, False),
        ({"redact_secrets": None}, True, False),
        ({"redact_secrets": False}, False, False),
        ({"redact_secrets": True}, True, True),
    ],
)
async def test_other_options_do_not_decide_the_redaction(
    tmp_path, options, task, plain
) -> None:
    """Whether the policy's patterns are applied to a task's result, collected or
    (for a failed call) sent back at once, and to a plain one."""
    gateway = _Gateway(tmp_path, {"redaction": {"patterns": ["try another card"]}})
    more = {} if options is None else {"options": options}
    gateway.send.return_value = {"task": DONE, "result": WORKED}
    collected = await gateway.call("gateway.tasks_result", {**LOOKUP, **more})
    direct = await _invoke(gateway, {**FAILED, "task": DONE}, task={}, **more)
    ordinary = await _invoke(gateway, WORKED, **more)
    for reply, redacted in ((collected, task), (direct, task), (ordinary, plain)):
        text = json.dumps(_payload(reply)["result"])
        assert "payment refused" in text
        assert ("try another card" not in text) is redacted


#: Every gateway tool whose answer has ``ok``, with arguments it accepts.
WITH_OK: dict[str, dict[str, Any]] = {
    "auth_connect": {"server_name": "s"},
    "connect_server": {"server_name": "s"},
    "disconnect_server": {"server_name": "s"},
    "invoke": {"tool_id": "s::t"},
    "provision": {"server_name": "s"},
    "refresh": {},
    "register_discovered_server": {"server_name": "s", "package": "p"},
    "restart_server": {"server_name": "s"},
    "set_startup_policy": {"operation": "add", "names": ["s"]},
    "submit_feedback": {"title": "A long title", "description": "d"},
    "tasks_cancel": LOOKUP,
    "tasks_get": LOOKUP,
    "tasks_list": {},
    "tasks_result": LOOKUP,
    "update_server": {"server_name": "s"},
}


def test_the_list_of_tools_with_ok_is_complete() -> None:
    names = [tool.name.partition(".")[2] for tool in get_gateway_tool_definitions()]
    answers = {
        name: get_type_hints(getattr(GatewayTools, name))["return"] for name in names
    }
    assert set(WITH_OK) == {
        name for name, answer in answers.items() if "ok" in answer.model_fields
    }


@pytest.mark.parametrize("ok", [False, True])
@pytest.mark.parametrize("tool", sorted(WITH_OK))
async def test_ok_false_is_an_mcp_error_for_every_tool(
    tmp_path, monkeypatch, tool, ok
) -> None:
    gateway = _Gateway(tmp_path)
    said = {"ok": ok, "message": "said", "next_step": "do this"}
    answer = SimpleNamespace(model_dump=lambda: dict(said))
    monkeypatch.setattr(
        gateway.server._gateway_tools, tool, AsyncMock(return_value=answer)
    )
    reply = await gateway.call(f"gateway.{tool}", WITH_OK[tool])
    assert _payload(reply) == said  # the host still gets all of it
    assert reply.is_error is (not ok)
    assert gateway.scoped == ["success" if ok else "failure"]


async def test_a_state_somebody_asked_for_is_no_error(tmp_path) -> None:
    """These answers have no ``ok``: the status is what was asked for."""
    gateway = _Gateway(tmp_path)
    for name, arguments in (
        ("gateway.provision_status", {"job_id": "none"}),
        ("gateway.cancel", {"request_id": "s::1"}),
    ):
        reply = await gateway.call(name, arguments)
        assert _payload(reply)["status"] == "not_found"
        assert reply.is_error is False


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("gateway.health", {}),  # denied by the policy
        ("gateway.nothing", {}),
        ("gateway.describe", {"tool_id": "s::none"}),
    ],
    ids=["denied", "unknown", "raises"],
)
async def test_an_answer_that_is_only_an_error_is_an_mcp_error(
    tmp_path, name, arguments
) -> None:
    gateway = _Gateway(tmp_path, {"gateway_tools": {"denylist": ["gateway.health"]}})
    reply = await gateway.call(name, arguments)
    out = _payload(reply)
    assert out["error"] is True and out["message"]
    assert reply.is_error is True
