# ruff: noqa: F811 - the imported fixture
"""What provisioning, a task listing and a forced disconnect report is what
happened: a provisioned server that connected although its registry could not be
saved (the follow-up of Consiliency/pmcp#382), Consiliency/pmcp#354 (1) and
Consiliency/pmcp#349."""

from __future__ import annotations

import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcp.client.manager import ClientManager, ManagedClient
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


async def test_an_error_from_a_connected_server_still_fails_the_list() -> None:
    tools, manager, _asked = _tasks_gateway()

    async def send(*_args: Any, **_: Any) -> Any:
        raise RuntimeError("the listing broke")

    manager._send_request = send  # type: ignore[method-assign, assignment]
    out = await tools.tasks_list({})
    assert not out.ok and out.errors == ["the listing broke"]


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
