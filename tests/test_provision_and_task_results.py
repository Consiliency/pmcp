# ruff: noqa: F811 - the imported fixture
"""What provisioning, a task listing and a forced disconnect report is what
happened: a provisioned server that connected although its registry could not be
saved (the follow-up of Consiliency/pmcp#382), Consiliency/pmcp#354 (1) and
Consiliency/pmcp#349."""

from __future__ import annotations

import asyncio
import logging
import os
import signal
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from pmcp.client.manager import ClientManager, DownstreamError, ManagedClient
from pmcp.client.sse_limits import SseEventLimitExceeded
from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    LifecycleServerOutput,
    LocalMcpServerConfig,
    McpTaskRecord,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from tests._timing import eventually
from tests.test_credential_roots import no_home  # noqa: F401 - a fixture
from tests.test_task_numeric_bounds import _task_server
from tests.test_tools import MockClientManager

# --- provisioning without a home directory -------------------------------------


def _remote(name: str) -> ServerConfig:
    return ServerConfig(
        name=name,
        description=name,
        keywords=[name],
        install={},
        command="",
        args=[],
        requires_api_key=False,
        transport="streamable-http",
        url="https://example.invalid/mcp",
    )


def _provisioning_tools(monkeypatch: pytest.MonkeyPatch) -> GatewayTools:
    server = _remote("remote382")
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={server.name: server},
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )
    monkeypatch.setattr(handlers, "load_manifest", lambda **_k: manifest)
    monkeypatch.setattr(handlers, "load_configs", lambda **_k: [])
    return GatewayTools(
        client_manager=MockClientManager(),  # type: ignore[arg-type]
        policy_manager=PolicyManager(),
    )


async def test_a_connected_remote_server_is_reported_as_provisioned_without_a_home(
    no_home: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    tools = _provisioning_tools(monkeypatch)
    with caplog.at_level(logging.WARNING):
        out = await tools.provision({"server_name": "remote382"})
    assert (out.ok, out.status) == (True, "complete"), out.message
    assert tools._client_manager.is_server_online("remote382")
    assert caplog.text.count("Could not save provisioned registry") == 1


async def test_an_adopted_server_is_kept_and_reported_without_a_home(
    no_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The status call used to kill the server it had just taken over and answer
    ``failed``, and then ``complete`` to the next one."""
    tools = _provisioning_tools(monkeypatch)
    process = SimpleNamespace(returncode=None)
    job = SimpleNamespace(
        server_name="remote382",
        status="server_ready",
        progress=90,
        output_lines=[],
        started_at=0.0,
        process=process,
        error=None,
    )
    jobs = SimpleNamespace(get_job=lambda _id: job)
    monkeypatch.setattr(handlers, "get_job_manager", lambda: jobs)
    ended: list[Any] = []
    monkeypatch.setattr(handlers, "kill_tree", ended.append)
    monkeypatch.setattr(handlers, "release", ended.append)
    adopted: list[Any] = []

    async def adopt(_name: str, taken: Any, _config: Any, **_: Any) -> None:
        adopted.append(taken)

    monkeypatch.setattr(tools._client_manager, "adopt_process", adopt, raising=False)
    first = await tools.provision_status({"job_id": "job-1"})
    second = await tools.provision_status({"job_id": "job-1"})
    assert ended == []
    assert adopted == [process]
    assert (first.status, first.error, second.status) == ("complete", None, "complete")
    assert job.status == "complete"


async def test_auth_connect_names_home_when_there_is_none(no_home: Path) -> None:
    tools = GatewayTools(
        client_manager=MockClientManager(),  # type: ignore[arg-type]
        policy_manager=PolicyManager(),
    )
    credential = "not-a-real-credential"
    out = await tools.auth_connect(
        {
            "server_name": "svc",
            "auth_mode": "api_key",
            "env_var": "SVC_API_KEY",
            "credential": credential,
            "scope": "user",
        }
    )
    assert not out.ok
    assert out.message.startswith("refusing to write pmcp.env: ")
    assert "set HOME" in out.message
    assert credential not in out.model_dump_json()


# --- an unscoped task list (Consiliency/pmcp#354) -------------------------------


def _online(manager: ClientManager, name: str, *, tasks: bool = True) -> ManagedClient:
    client = _task_server(manager, {})  # registers itself as "tasks"
    del manager._clients["tasks"], manager._tools["tasks::run"]
    client.config.name = client.status.name = name
    client.status.server_capabilities = {"tasks": {}} if tasks else {"tools": {}}
    manager._clients[name] = client
    manager._servers[name] = client.status
    return client


def _tasks_gateway() -> tuple[GatewayTools, ClientManager, list[str]]:
    """Servers in name order: offline, a lazy one, one without task support, and
    two that list one task each. The last item is who was asked."""
    manager = ClientManager()
    manager._clients = {}
    manager._servers["a-offline"] = ServerStatus(
        name="a-offline", status=ServerStatusEnum.OFFLINE, tool_count=0
    )
    manager.register_lazy_configs(
        [
            ResolvedServerConfig(
                name="b-lazy",
                source="custom",
                config=LocalMcpServerConfig(command="never-started"),
            )
        ]
    )
    _online(manager, "c-no-tasks", tasks=False)
    _online(manager, "d-tasks")
    _online(manager, "e-tasks")
    asked: list[str] = []

    async def send(managed: ManagedClient, method: str, _params: Any, **_: Any) -> Any:
        assert method == "tasks/list"
        asked.append(managed.status.name)
        return {"tasks": [{"taskId": f"t-{managed.status.name}", "status": "working"}]}

    manager._send_request = send  # type: ignore[method-assign, assignment]
    tools = GatewayTools(client_manager=manager, policy_manager=PolicyManager())
    return tools, manager, asked


async def test_an_unscoped_task_list_skips_the_servers_that_have_none() -> None:
    tools, manager, asked = _tasks_gateway()
    out = await tools.tasks_list({})
    assert out.ok, out.errors
    assert [task.task_id for task in out.tasks] == ["t-d-tasks", "t-e-tasks"]
    assert asked == ["d-tasks", "e-tasks"]
    assert manager.is_lazy_server("b-lazy")  # and nothing was started


@pytest.mark.parametrize("name", ["a-offline", "b-lazy", "c-no-tasks"])
async def test_a_task_list_that_names_such_a_server_still_fails(name: str) -> None:
    tools, _manager, asked = _tasks_gateway()
    out = await tools.tasks_list({"server_name": name})
    assert not out.ok and out.errors
    assert name in out.errors[0]
    assert asked == []


@pytest.mark.parametrize("gone", ["itself", "next"])
async def test_a_server_that_goes_away_meanwhile_does_not_fail_the_list(
    gone: str,
) -> None:
    tools, manager, asked = _tasks_gateway()
    answer = manager._send_request

    async def send(managed: ManagedClient, method: str, params: Any, **_: Any) -> Any:
        if managed.status.name == "d-tasks":
            if gone == "itself":
                manager._clients.pop("d-tasks")
                raise RuntimeError("Server d-tasks disconnected")
            manager._clients.pop("e-tasks")
        return await answer(managed, method, params)

    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert out.ok, out.errors
    kept = "e-tasks" if gone == "itself" else "d-tasks"
    assert [task.task_id for task in out.tasks] == [f"t-{kept}"]
    assert asked == [kept]


#: A stdio server with task support. What it does when asked for its tasks is
#: its argument: list one, answer with an error, exit without an answer, or
#: never answer. "stubborn" lists one, and ends neither at the end of its input
#: nor at SIGTERM.
_TASK_SERVER = """
import json, os, signal, sys, time
mode = sys.argv[1]
if mode == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
for line in sys.stdin:
    message = json.loads(line)
    method, params = message.get("method"), message.get("params") or {}
    if "id" not in message:
        continue
    if method == "initialize":
        result = {
            "protocolVersion": params["protocolVersion"],
            "capabilities": {"tasks": {"list": {}, "cancel": {}}},
            "serverInfo": {"name": "tasks", "version": "1"},
        }
    elif method == "tasks/list" and mode == "exit":
        os._exit(1)
    elif method == "tasks/list" and mode == "hang":
        continue
    elif method == "tasks/list":
        result = {"tasks": [{"taskId": "t-" + mode, "status": "working"}]}
    elif method == "tasks/cancel":
        result = {"taskId": params["taskId"], "status": "cancelled"}
    else:
        result = {"tools": []}
    answer = {"jsonrpc": "2.0", "id": message["id"], "result": result}
    if method == "tasks/list" and mode == "error":
        del answer["result"]
        answer["error"] = {"code": -32603, "message": "the listing broke"}
    print(json.dumps(answer), flush=True)
while mode == "stubborn":
    time.sleep(1)
"""


@asynccontextmanager
async def _two_servers(mode: str) -> AsyncIterator[tuple[GatewayTools, ClientManager]]:
    """Server "a", which behaves as ``mode`` says, and "b", which lists a task."""
    manager = ClientManager()
    try:
        for name, behaviour in (("a", mode), ("b", "list")):
            config = ResolvedServerConfig(
                name=name,
                source="custom",
                config=LocalMcpServerConfig(
                    command=sys.executable, args=["-c", _TASK_SERVER, behaviour]
                ),
            )
            assert await manager.connect_server(config, retry=False) == []
        yield (
            GatewayTools(client_manager=manager, policy_manager=PolicyManager()),
            manager,
        )
    finally:
        await manager.disconnect_all()


def _assert_only_b(out: Any) -> None:
    assert out.ok, out.errors
    assert [task.task_id for task in out.tasks] == ["t-list"]


async def _asked(manager: ClientManager) -> None:
    """Wait until "a" has the listing request and "b" was not asked yet."""
    await eventually(lambda: manager._clients["a"].pending_requests)


@pytest.mark.skipif(os.name != "posix", reason="posix signals")
@pytest.mark.parametrize("noticed", [True, False])
async def test_a_killed_server_does_not_fail_the_list(noticed: bool) -> None:
    async with _two_servers("list") as (tools, manager):
        crashed = manager._clients["a"]
        assert crashed.process is not None
        os.kill(crashed.process.pid, signal.SIGKILL)
        if noticed:
            await eventually(lambda: crashed.status.status == ServerStatusEnum.ERROR)
        else:
            await crashed.process.wait()
        assert manager._clients["a"] is crashed  # kept until the reconnect
        _assert_only_b(await tools.tasks_list({}))
        named = await tools.tasks_list({"server_name": "a"})
        assert not named.ok and named.errors


async def test_a_server_that_exits_while_it_answers_does_not_fail_the_list() -> None:
    async with _two_servers("exit") as (tools, _manager):
        _assert_only_b(await tools.tasks_list({}))


async def test_a_server_that_exits_while_it_answers_fails_a_call_that_names_it() -> (
    None
):
    async with _two_servers("exit") as (tools, _manager):
        out = await tools.tasks_list({"server_name": "a"})
        assert not out.ok and out.errors == ["Server a disconnected"]


@pytest.mark.parametrize("busy", [False, True])
async def test_a_forced_disconnect_during_its_listing_does_not_fail_the_list(
    busy: bool,
) -> None:
    """With an active task, "a" is still connected when its request is
    cancelled: its tasks are cancelled first."""
    async with _two_servers("hang") as (tools, manager):
        if busy:
            record = McpTaskRecord(server_name="a", task_id="t", status="working")
            record._connection_id = manager._clients["a"].connection_id
            manager._tasks.put(record)
        listing = asyncio.create_task(tools.tasks_list({}))
        await _asked(manager)
        assert (await manager.disconnect_server("a", force=True))[0]
        _assert_only_b(await listing)


async def test_a_forced_disconnect_during_its_listing_fails_a_call_that_names_it() -> (
    None
):
    async with _two_servers("hang") as (tools, manager):
        listing = asyncio.create_task(tools.tasks_list({"server_name": "a"}))
        await _asked(manager)
        await manager.disconnect_server("a", force=True)
        out = await listing
        assert not out.ok and out.errors == ["The request to a was cancelled"]


@pytest.mark.skipif(os.name != "posix", reason="posix signals")
async def test_a_server_that_is_shutting_down_is_not_waited_for() -> None:
    async with _two_servers("stubborn") as (tools, manager):
        leaving = manager._clients["a"]
        stopping = asyncio.create_task(manager.disconnect_server("a", force=True))
        await eventually(lambda: leaving.status.status == ServerStatusEnum.OFFLINE)
        _assert_only_b(await tools.tasks_list({}))
        assert not leaving.pending_requests
        # The shutdown is still waiting for the server, so the list was not.
        assert not stopping.done()
        await stopping


@pytest.mark.parametrize("arguments", [{}, {"server_name": "a"}])
async def test_a_cancelled_task_list_stays_cancelled(arguments: dict[str, str]) -> None:
    async with _two_servers("hang") as (tools, manager):
        listing = asyncio.create_task(tools.tasks_list(arguments))
        await _asked(manager)
        listing.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listing
        # The request it had sent is given up too.
        await eventually(lambda: not manager._clients["a"].pending_requests)
        assert manager.is_server_online("a")


async def test_an_error_answer_from_a_connected_server_fails_the_list() -> None:
    async with _two_servers("error") as (tools, _manager):
        out = await tools.tasks_list({})
        assert not out.ok and "the listing broke" in str(out.errors)


async def test_an_error_answer_fails_the_list_when_the_server_exits_after_it() -> None:
    """Its connection was gone by the time the answer was looked at, and the
    list then left the server out as if it had not answered."""
    tools, manager, _asked = _tasks_gateway()

    async def send(managed: ManagedClient, *_args: Any, **_: Any) -> Any:
        del manager._clients[managed.status.name]
        raise DownstreamError("the listing broke", code=-32603)

    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert not manager.can_list_tasks("d-tasks")
    assert not out.ok and out.errors == ["the listing broke"]


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionError("Server d-tasks disconnected"),
        anyio.ClosedResourceError(),
        anyio.BrokenResourceError(),
    ],
    ids=lambda failure: type(failure).__name__,
)
async def test_a_connection_that_breaks_before_the_status_says_so_is_skipped(
    failure: Exception,
) -> None:
    tools, manager, asked = _tasks_gateway()
    answer = manager._send_request

    async def send(managed: ManagedClient, method: str, params: Any, **_: Any) -> Any:
        if managed.status.name == "d-tasks":
            raise failure
        return await answer(managed, method, params)

    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert manager.can_list_tasks("d-tasks")  # still looks connected
    assert out.ok, out.errors
    assert [task.task_id for task in out.tasks] == ["t-e-tasks"]
    assert asked == ["e-tasks"]
    named = await tools.tasks_list({"server_name": "d-tasks"})
    assert not named.ok and named.errors


async def test_an_error_from_a_connected_server_still_fails_the_list() -> None:
    tools, manager, _asked = _tasks_gateway()

    async def send(*_args: Any, **_: Any) -> Any:
        raise RuntimeError("the listing broke")

    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert not out.ok and out.errors == ["the listing broke"]


async def test_a_listing_over_the_event_size_limit_still_fails_the_list(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The oversized answer is what takes the server offline, so it must not
    pass for a server that went away: only the error names the setting."""
    tools, manager, _asked = _tasks_gateway()
    closed: list[str] = []

    async def close(name: str, _managed: ManagedClient, _reason: str) -> None:
        closed.append(name)

    async def send(managed: ManagedClient, _method: str, _params: Any, **_: Any) -> Any:
        manager._fail_sse_overflow(managed.status.name, managed, 4096)
        raise SseEventLimitExceeded(4096)

    monkeypatch.setattr(manager, "_close_after_sse_overflow", close)
    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert not manager.can_list_tasks("d-tasks")
    assert not out.ok and out.errors == [str(SseEventLimitExceeded(4096))]
    assert "PMCP_MAX_SSE_EVENT_SIZE_BYTES" in out.errors[0]
    await eventually(lambda: closed == ["d-tasks"])


# --- cancelled and skipped tasks (Consiliency/pmcp#349) -------------------------

#: What the server answers each task's cancel with.
_ANSWERS: dict[str, dict[str, Any]] = {
    "a-confirmed": {"taskId": "a-confirmed", "status": "cancelled"},
    "b-finished": {"taskId": "b-finished", "status": "completed"},
    "c-still-working": {"taskId": "c-still-working", "status": "working"},
    "d-other": {"taskId": "x", "status": "cancelled"},
}


def _busy_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[GatewayTools, ClientManager, list[str]]:
    """One server with a task per answer above and one of a connection that was
    replaced, which cannot be cancelled. The last item: the cancels sent."""
    manager = ClientManager()
    client = _online(manager, "svc")
    for task_id in [*_ANSWERS, "e-replaced"]:
        record = McpTaskRecord(server_name="svc", task_id=task_id, status="working")
        # No connection has this id.
        record._connection_id = -1 if task_id == "e-replaced" else client.connection_id
        manager._tasks.put(record)
    sent: list[str] = []

    async def send(_client: Any, method: str, params: Any, **_: Any) -> Any:
        assert method == "tasks/cancel"
        sent.append(params["taskId"])
        return _ANSWERS[params["taskId"]]

    async def connect(*_args: Any, **_: Any) -> list[str]:
        return []

    manager._send_request = send  # type: ignore[method-assign, assignment]
    monkeypatch.setattr(manager, "connect_server", connect)
    tools = GatewayTools(client_manager=manager, policy_manager=PolicyManager())
    return tools, manager, sent


@pytest.mark.parametrize("call", ["disconnect", "restart", "restart-without-key"])
async def test_only_confirmed_cancels_count_as_cancelled(
    call: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools, manager, sent = _busy_gateway(monkeypatch)
    config = manager._clients["svc"].config
    refusal = LifecycleServerOutput(
        ok=False,
        server="svc",
        action="restart",
        prior_status="online",
        new_status="online",
        message="Server 'svc' requires authentication.",
        auth_state="missing_auth",
    )
    resolved = (None, refusal) if call == "restart-without-key" else (config, None)
    monkeypatch.setattr(tools, "_resolve_lifecycle_config", lambda *_a, **_k: resolved)
    handler = tools.disconnect_server if call == "disconnect" else tools.restart_server
    out = await handler({"server_name": "svc", "force": True})
    assert out.ok is (call != "restart-without-key"), out
    assert sent == list(_ANSWERS)
    # Finished by itself: neither. Unconfirmed, or no cancel could be sent:
    # skipped.
    assert (out.cancelled_task_count, out.skipped_task_count) == (1, 3)
    assert out.active_task_count == 0
    assert "svc" not in manager._clients


@pytest.mark.parametrize("restarted", [True, False])
async def test_an_update_reports_what_its_restart_did_with_the_tasks(
    restarted: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the key was deleted meanwhile, and the server is stopped
    instead of restarted."""
    tools, manager, sent = _busy_gateway(monkeypatch)
    config = ResolvedServerConfig(
        name="svc",
        source="custom",
        config=LocalMcpServerConfig(command="npx", args=["-y", "@acme/svc"]),
    )
    refusal = LifecycleServerOutput(
        ok=False,
        server="svc",
        action="restart",
        prior_status="online",
        new_status="online",
        message="Server 'svc' requires authentication.",
        auth_state="missing_auth",
    )
    # What the update resolves: first, before the probe, before the refresh, after it.
    last = (config, None, "configured") if restarted else (None, refusal, "configured")
    found = iter([(config, None, "configured")] * 3 + [last])
    monkeypatch.setattr(
        tools, "_resolve_lifecycle_target", lambda *_a, **_k: next(found)
    )

    async def answers(value: Any) -> Any:
        return value

    monkeypatch.setattr(
        tools, "_run_update_probe_command", lambda *_a, **_k: answers((True, "ok"))
    )
    monkeypatch.setattr(tools, "refresh", lambda *_a: answers(SimpleNamespace(ok=True)))
    monkeypatch.setattr(
        handlers, "get_package_version", lambda *_a, **_k: answers(("1.2.3", "npm"))
    )
    out = await tools.update_server({"server_name": "svc", "force": True})
    assert next(found, None) is None
    assert (out.ok, out.restarted) == (restarted, restarted), out
    assert sent == list(_ANSWERS)
    assert (out.cancelled_task_count, out.skipped_task_count) == (1, 3)
    assert "svc" not in manager._clients


async def test_a_refused_disconnect_cancels_and_skips_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, manager, sent = _busy_gateway(monkeypatch)
    config = manager._clients["svc"].config
    monkeypatch.setattr(
        tools, "_resolve_lifecycle_config", lambda *_a, **_k: (config, None)
    )
    out = await tools.disconnect_server({"server_name": "svc"})
    assert not out.ok and sent == []
    assert (out.cancelled_task_count, out.skipped_task_count) == (0, 0)
    assert out.active_task_count == 5


@pytest.mark.parametrize(
    "answer",
    [
        {"isError": True, "content": [{"type": "text", "text": "no"}]},
        {"isError": True, "task": {"taskId": "a-confirmed", "status": "cancelled"}},
        {"task": {"taskId": 7, "status": "working"}},
        {},
    ],
    ids=["error-result", "error-result-with-task", "unusable-task", "empty"],
)
async def test_an_answer_without_a_usable_task_confirms_no_cancel(
    answer: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Neither `gateway.tasks_cancel` nor a forced teardown's count says that
    the task was cancelled. The task stays tracked, so a second cancel is sent
    and not answered "already terminal"."""
    tools, manager, _sent = _busy_gateway(monkeypatch)
    config = manager._clients["svc"].config
    monkeypatch.setattr(
        tools, "_resolve_lifecycle_config", lambda *_a, **_k: (config, None)
    )

    sent: list[str] = []

    async def send(_client: Any, _method: str, params: Any, **_: Any) -> Any:
        sent.append(params["taskId"])
        return answer

    manager._send_request = send  # type: ignore[method-assign, assignment]
    for asked in (1, 2):
        one = await tools.tasks_cancel({"server_name": "svc", "task_id": "a-confirmed"})
        assert sent == ["a-confirmed"] * asked
        assert not one.ok and one.status == "unconfirmed", one
        assert one.errors == [one.message] and "may still be running" in one.message
        assert one.task is not None and one.task.status == "working"
        assert tools._audit_events[-1].outcome == "failure"
    out = await tools.disconnect_server({"server_name": "svc", "force": True})
    assert out.ok, out
    assert (out.cancelled_task_count, out.skipped_task_count) == (0, 5)


@pytest.mark.parametrize(
    "task_id, ok, status, known, message",
    [
        ("a-confirmed", True, "cancelled", "cancelled", "Task cancelled"),
        ("b-finished", True, "completed", "completed", "already finished: completed"),
        ("c-still-working", False, "unconfirmed", "working", "has not finished"),
        ("d-other", False, "unconfirmed", "working", "may still be running"),
    ],
)
async def test_a_cancel_reports_what_the_server_confirmed(
    task_id: str,
    ok: bool,
    status: str,
    known: str,
    message: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One rule with the counts of a forced teardown, above."""
    tools, manager, sent = _busy_gateway(monkeypatch)
    out = await tools.tasks_cancel({"server_name": "svc", "task_id": task_id})
    assert sent == [task_id]
    assert (out.ok, out.status) == (ok, status), out
    assert message in out.message
    assert out.task is not None
    assert (out.task.task_id, out.task.status) == (task_id, known)
    assert out.errors == (None if ok else [out.message])
    record = manager.get_task_record("svc", task_id)
    assert record is not None and record.status == known
    # A finished task is not asked about again, and keeps its own status.
    again = await tools.tasks_cancel({"server_name": "svc", "task_id": task_id})
    assert (again.ok, again.status) == (ok, status)
    assert sent == [task_id] * (1 if ok else 2)
