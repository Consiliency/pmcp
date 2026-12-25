"""What a local server that does not start is reported with: the phase, the exit
status when it is known, and where its stderr is, never the stderr itself
(Consiliency/pmcp#302)."""

from __future__ import annotations

import asyncio
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import anyio
import mcp.types as mcp_types
import pytest
from mcp.shared.message import SessionMessage

import pmcp.client.manager as manager_module
from pmcp.client.manager import (
    ClientManager,
    DownstreamError,
    ManagedClient,
    ServerStartError,
    _StartSuperseded,
)
from pmcp.client.result_guard import UnsupportedProtocolVersion
from pmcp.client.sse_limits import SseEventLimitExceeded
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
)
from tests._timing import eventually

NAME = "svc"
#: Shaped like a credential, and not one.
SECRET = "sk-" + "notarealkey0123456789abcdef"

#: A stdio server that fails at the point its argument names.
_SERVER = r"""
import json, os, signal, sys, time
mode, secret = sys.argv[1], os.environ.get("SHAPED", "")
if mode == "noisy":
    print("launch failed: check the credential source", file=sys.stderr)
    print("API_KEY=" + secret, file=sys.stderr, flush=True)
    sys.exit(1)
if mode == "quiet":
    sys.exit(3)
if mode == "killed":
    os.kill(os.getpid(), signal.SIGKILL)
if mode == "closed":
    sys.stdin.readline()
    os.close(1)
    time.sleep(600)
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    if message["method"] == "initialize":
        reply = {"result": {
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "s", "version": "1"},
        }}
    elif mode == "listing":
        os._exit(4)
    elif mode == "refuses":
        reply = {"error": {"code": -32000, "message": "sign in first"}}
    elif message["method"] == "tools/list":
        reply = {"result": {"tools": [{"name": "t", "inputSchema": {}}]}}
    else:
        reply = {"error": {"code": -32601, "message": "no such method"}}
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], **reply}), flush=True)
    if mode == "lists-then-exits" and message["method"] == "tools/list":
        os._exit(4)
"""


def _config(mode: str, *, command: str = sys.executable) -> ResolvedServerConfig:
    return ResolvedServerConfig(
        name=NAME,
        source="custom",
        config=LocalMcpServerConfig(
            command=command, args=["-c", _SERVER, mode], env={"SHAPED": SECRET}
        ),
    )


def _gateway(
    monkeypatch: pytest.MonkeyPatch, config: ResolvedServerConfig
) -> tuple[GatewayTools, ClientManager]:
    monkeypatch.setattr(manager_module, "RETRY_DELAYS", [0.0, 0.0, 0.0])
    monkeypatch.setattr(handlers, "load_configs", lambda **_k: [config])
    manager = ClientManager()
    manager.register_lazy_configs([config])
    return GatewayTools(client_manager=manager, policy_manager=PolicyManager()), manager


async def _health(tools: GatewayTools) -> Any:
    (info,) = [s for s in (await tools.health()).servers if s.name == NAME]
    return info


_ENDINGS = [
    ("noisy", "phase: initialize, exit status 1"),
    ("quiet", "phase: initialize, exit status 3"),
    ("listing", "phase: list, exit status 4"),
    # It had answered `tools/list`, and was shown as online.
    ("lists-then-exits", "phase: list, exit status 4"),
    pytest.param(
        "killed",
        "phase: initialize, ended by signal SIGKILL",
        marks=pytest.mark.skipif(os.name != "posix", reason="posix signals"),
    ),
]


@pytest.mark.parametrize("mode, found", _ENDINGS)
async def test_a_server_that_exits_is_reported_with_its_phase_and_status(
    mode: str, found: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools, manager = _gateway(monkeypatch, _config(mode))
    connected = await tools.connect_server({"server_name": NAME})
    health = await _health(tools)
    restarted = await tools.restart_server({"server_name": NAME})
    provisioned = await tools.provision({"server_name": NAME})
    for out, text in (
        (connected, str(connected.errors)),
        (health, health.error),
        (restarted, str(restarted.errors)),
        (provisioned, provisioned.message),
    ):
        assert f"Server {NAME} failed to start ({found})" in text, out
        assert "stderr goes to pmcp's log" in text, out
        # Nothing says a login is missing, or that none is needed.
        assert out.auth_state == "unknown", out
        assert f"pmcp logs --server {NAME}" in (out.next_step or ""), out
        assert SECRET not in out.model_dump_json(), out
        assert "launch failed" not in out.model_dump_json(), out
    entries = {e.name: e for e in (await tools.config_status()).entries}
    assert entries[NAME].auth_state == "unknown"
    assert SECRET not in "".join(
        event.model_dump_json() for event in tools._audit_events
    )
    await manager.disconnect_all()


async def test_the_stderr_the_error_points_at_is_in_the_log(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The teardown used to cancel the reader before it had read it all."""
    # The wait for the reader is bounded; a slow machine needs longer than that
    # for this many lines.
    monkeypatch.setattr(manager_module, "_START_FAILURE_WAIT_S", 60.0)
    manager = ClientManager()
    lines = 2000
    code = (
        "import os, sys\n"
        f"sys.stderr.write('early\\n' * {lines} + 'the last line\\n')\n"
        "sys.stderr.flush()\n"
        "os._exit(1)\n"
    )
    config = ResolvedServerConfig(
        name=NAME,
        source="custom",
        config=LocalMcpServerConfig(command=sys.executable, args=["-c", code]),
    )
    caplog.set_level(logging.DEBUG, logger="pmcp.client.manager")
    assert await manager.connect_server(config, retry=False)
    logged = [r for r in caplog.records if r.getMessage().startswith(f"[{NAME}] std")]
    assert len(logged) == lines + 1
    assert logged[-1].getMessage() == f"[{NAME}] stderr: the last line"
    assert {r.levelno for r in logged} == {logging.DEBUG}


async def test_a_command_that_cannot_run_is_reported_as_the_spawn_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, manager = _gateway(monkeypatch, _config("quiet", command="no-such-cmd"))
    connected = await tools.connect_server({"server_name": NAME})
    text = str(connected.errors)
    assert f"Server {NAME} could not be started (phase: spawn)" in text
    assert "no-such-cmd" in text and "stderr" not in text
    assert connected.auth_state == "unknown"
    assert "command configured for" in (connected.next_step or "")
    # A start that was part of a refresh left the server as "connecting".
    assert await manager.connect_all([_config("quiet", command="no-such-cmd")], False)
    health = await _health(tools)
    assert (health.status, health.auth_state) == ("error", "unknown")
    assert "phase: spawn" in (health.error or "")


async def test_a_server_that_only_closed_its_output_has_no_exit_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "_START_FAILURE_WAIT_S", 0.05)
    manager = ClientManager()
    (error,) = await manager.connect_server(_config("closed"), retry=False)
    assert "phase: initialize, it closed its output; exit status unknown" in error
    assert manager._clients == {}


async def test_a_server_that_never_answers_is_reported_with_its_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = ClientManager()

    async def never(*_args: Any, **_: Any) -> None:
        raise TimeoutError("Request initialize timed out")

    monkeypatch.setattr(manager, "_send_initialize", never)
    (error,) = await manager.connect_server(_config("refuses"), retry=False)
    assert "failed to start (phase: initialize, no answer in time)" in error


async def test_a_timeout_names_an_exit_status_that_is_already_known(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The server ended while a child of it held its output open, so pmcp saw
    no end of the output, only the timeout."""
    manager = ClientManager()

    async def ended(managed: Any) -> None:
        managed.process.stdin.write(b"\n")
        await managed.process.wait()
        raise TimeoutError("Request initialize timed out")

    monkeypatch.setattr(manager, "_send_initialize", ended)
    (error,) = await manager.connect_server(_config("quiet"), retry=False)
    assert "(phase: initialize, no answer in time, exit status 3)" in error


async def test_a_protocol_version_refusal_does_not_point_at_the_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, manager = _gateway(monkeypatch, _config("refuses"))

    async def refused(*_args: Any, **_: Any) -> None:
        raise UnsupportedProtocolVersion()

    monkeypatch.setattr(manager, "_send_initialize", refused)
    out = await tools.connect_server({"server_name": NAME})
    health = await _health(tools)
    for next_step in (out.next_step, health.next_step):
        assert next_step and "protocol version" in next_step
        assert "stderr" not in next_step


async def test_a_servers_own_error_is_still_its_own_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Sign-in data is read back out of these texts."""
    tools, manager = _gateway(monkeypatch, _config("refuses"))
    out = await tools.connect_server({"server_name": NAME})
    assert out.errors == [f"Failed to connect to {NAME}: sign in first"]
    assert out.auth_state == "unknown"
    status = manager.get_server_status(NAME)
    assert status is not None and status.startup_phase == "list"
    challenge = 'WWW-Authenticate: Bearer error="invalid_token"'

    async def challenged(*_args: Any, **_: Any) -> None:
        raise DownstreamError(challenge)

    monkeypatch.setattr(manager, "_send_initialize", challenged)
    out = await tools.connect_server({"server_name": NAME})
    assert out.auth_state == "missing_auth" and out.auth_challenge is not None
    assert "remote authorization" in (out.next_step or "")
    assert (await _health(tools)).auth_state == "missing_auth"


async def test_a_start_refused_for_its_credential_is_not_a_failed_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tools, manager = _gateway(monkeypatch, _config("quiet"))
    await tools.connect_server({"server_name": NAME})
    assert (await _health(tools)).auth_state == "unknown"
    manager._record_unavailable(NAME, "auth_failed")
    health = await _health(tools)
    assert (health.auth_state, health.next_step) == ("none", None)


async def test_an_adopted_server_that_exits_is_reported_the_same_way() -> None:
    manager = ClientManager()
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        # Alive when it is adopted; it ends at pmcp's first request.
        "import os, sys; sys.stdin.readline(); os._exit(5)",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    with pytest.raises(ServerStartError) as failed:
        await manager.adopt_process(NAME, process, _config("quiet"))
    assert "failed to start (phase: initialize, exit status 5)" in str(failed.value)
    assert manager._clients == {}


async def _spawned(mode: str) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        _SERVER,
        mode,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )


@pytest.mark.parametrize("adopted", [False, True])
async def test_a_server_that_exits_after_its_tools_list_is_not_online(
    adopted: bool,
) -> None:
    manager = ClientManager()
    config = _config("lists-then-exits")
    if adopted:
        with pytest.raises(ServerStartError) as failed:
            await manager.adopt_process(
                NAME, await _spawned("lists-then-exits"), config
            )
        error = str(failed.value)
    else:
        (error,) = await manager.connect_server(config, retry=False)
    assert "failed to start (phase: list, exit status 4)" in error
    assert not manager.is_server_online(NAME)
    assert manager.get_all_tools() == []
    assert manager._clients == {}
    # A failed start, not a lost connection: nothing reconnects by itself.
    assert manager._reconnect_tasks == {}


@pytest.mark.parametrize("adopted", [False, True])
async def test_a_server_with_tools_only_that_stays_up_still_connects(
    adopted: bool,
) -> None:
    """The control: it answers `resources/list` and `prompts/list` with an
    error, which is ordinary."""
    manager = ClientManager()
    config = _config("tools-only")
    if adopted:
        await manager.adopt_process(NAME, await _spawned("tools-only"), config)
    else:
        assert await manager.connect_server(config, retry=False) == []
    assert manager.is_server_online(NAME)
    assert [tool.tool_name for tool in manager.get_all_tools()] == ["t"]
    await manager.disconnect_all()


@pytest.mark.parametrize("ends", [True, False])
async def test_a_remote_stream_that_ends_during_the_listing_is_not_online(
    ends: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With ``ends`` the read stream closes once all three listings were
    asked for and only `tools/list` was answered. Without it, the control:
    the other two are answered with errors and the stream stays open."""

    @asynccontextmanager
    async def transport(*_args: Any, **_: Any) -> AsyncIterator[tuple[Any, Any]]:
        to_pmcp, read_stream = anyio.create_memory_object_stream[Any](16)
        asked: set[str] = set()

        async def send(sent: SessionMessage) -> None:
            message = sent.message.model_dump(by_alias=True, exclude_unset=True)
            if "id" not in message:
                return
            method = message["method"]
            asked.add(method)
            reply: dict[str, Any] | None = None
            if method == "initialize":
                reply = {
                    "result": {
                        "protocolVersion": message["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "s", "version": "1"},
                    }
                }
            elif method == "tools/list":
                reply = {"result": {"tools": [{"name": "t", "inputSchema": {}}]}}
            elif not ends:
                reply = {"error": {"code": -32601, "message": "no such method"}}
            if reply is not None:
                frame = {"jsonrpc": "2.0", "id": message["id"], **reply}
                # Without a turn of the loop: the reply is on the stream
                # before anything can close it.
                to_pmcp.send_nowait(
                    SessionMessage(
                        mcp_types.jsonrpc_message_adapter.validate_python(frame)
                    )
                )
            if ends and {"tools/list", "resources/list", "prompts/list"} <= asked:
                await to_pmcp.aclose()

        try:
            yield read_stream, SimpleNamespace(send=send)
        finally:
            await to_pmcp.aclose()
            await read_stream.aclose()

    monkeypatch.setattr(manager_module, "sse_client", transport)
    manager = ClientManager()
    config = ResolvedServerConfig(
        name=NAME,
        source="custom",
        config=RemoteMcpServerConfig(type="sse", url="https://remote.invalid/sse"),
    )
    errors = await manager.connect_server(config, retry=False)
    if ends:
        reason = (
            f"Server {NAME} closed its connection while it was listing its "
            "tools, resources and prompts"
        )
        assert len(errors) == 1 and reason in errors[0], errors
        status = manager.get_server_status(NAME)
        assert status is not None and reason in (status.last_error or "")
        assert manager.get_all_tools() == []
        assert manager._clients == {}
        assert manager._reconnect_tasks == {}
    else:
        assert errors == []
        assert [tool.tool_name for tool in manager.get_all_tools()] == ["t"]
    assert manager.is_server_online(NAME) is not ends
    await manager.disconnect_all()


@pytest.mark.parametrize("cause", ["size limit", "superseded", "neither"])
async def test_a_known_cause_wins_over_the_closed_connection(
    cause: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader has also stopped after an oversized event and in a start
    that another request ended; those reasons are the ones to report."""
    manager = ClientManager()
    managed = ManagedClient(config=_config("tools-only"), reader_ended=True)

    async def listed(_managed: Any) -> dict[str, Any]:
        tool = {"name": "t", "inputSchema": {}}
        return {"tools": [tool], "resources": None, "prompts": None}

    monkeypatch.setattr(manager, "_fetch_server_listings", listed)
    expected: type[Exception] = ConnectionError
    if cause == "size limit":
        managed.sse_overflow_limit = 64
        expected = SseEventLimitExceeded
    elif cause == "superseded":
        start = SimpleNamespace(name=NAME, superseded=True)
        monkeypatch.setattr(manager, "_current_start", lambda: start)
        expected = _StartSuperseded
    with pytest.raises(expected):
        await manager._index_capabilities(managed)
    assert manager.get_all_tools() == []


async def test_a_cancel_while_the_exit_status_is_awaited_leaves_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "_START_FAILURE_WAIT_S", 60.0)
    manager = ClientManager()
    seen: list[Any] = []
    real = manager._start_failure

    async def spy(name: str, managed: Any, phase: Any, *, silent: bool) -> Any:
        seen.append(managed.process)
        return await real(name, managed, phase, silent=silent)

    monkeypatch.setattr(manager, "_start_failure", spy)
    task = asyncio.create_task(manager._connect_stdio(_config("closed")))
    await eventually(lambda: seen)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert manager._clients == {}
    status = manager.get_server_status(NAME)
    assert status is not None and status.last_error == "Connection cancelled"
    assert await asyncio.wait_for(seen[0].wait(), 30) != 0


async def test_a_remote_failure_without_a_challenge_does_not_ask_for_a_login(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.test_provision_and_task_results import _provisioning_tools

    tools = _provisioning_tools(monkeypatch)
    errors = ["Failed to connect to remote382: refused"]

    async def connect_all(*_args: Any, **_: Any) -> list[str]:
        return errors

    monkeypatch.setattr(tools._client_manager, "connect_all", connect_all)
    out = await tools.provision({"server_name": "remote382"})
    assert (out.ok, out.auth_state) == (False, "unknown")
    assert out.next_step and "authorization" not in out.next_step
    errors[0] += ': WWW-Authenticate: Bearer error="invalid_token"'
    out = await tools.provision({"server_name": "remote382"})
    assert out.auth_state == "missing_auth"
    assert "remote authorization" in (out.next_step or "")
