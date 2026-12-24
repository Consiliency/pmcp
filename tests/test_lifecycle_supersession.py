"""Which lifecycle request wins, whatever order the lifecycle lock served
them in (Consiliency/pmcp#359): a later disconnect, restart, refresh or
shutdown supersedes a connect or a refresh requested before it, also when it
was cancelled before it got the lock. And a teardown that finishes late
removes only what belongs to its own connection.

Nothing here measures time: every wait is for a state, and every ``timeout``
is a hang guard."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pmcp.client import manager as manager_mod
from pmcp.client.manager import ClientManager, ManagedClient
from pmcp.types import (
    LocalMcpServerConfig,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from tests._timing import eventually

_HANG_GUARD_S = 30.0


def _config(name: str = "a", command: str = "echo") -> ResolvedServerConfig:
    return ResolvedServerConfig(
        name=name, source="project", config=LocalMcpServerConfig(command=command)
    )


def _register(manager: ClientManager, name: str = "a") -> ManagedClient:
    """An online client of ``name`` with one indexed tool, put in place
    directly."""
    status = ServerStatus(name=name, status=ServerStatusEnum.ONLINE, tool_count=1)
    process = MagicMock()
    process.returncode = None
    managed = ManagedClient(config=_config(name), process=process, status=status)
    manager._clients[name] = managed
    manager._servers[name] = status
    tool = MagicMock()
    tool.server_name = name
    manager._tools[f"{name}::tool"] = tool
    return managed


class _Gate:
    """An await the test holds: ``entered`` once something waits on it."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.open = asyncio.Event()

    async def __call__(self, *_args: Any, **_kwargs: Any) -> None:
        self.entered.set()
        await self.open.wait()


async def _finish(*tasks: asyncio.Task[Any]) -> None:
    """Wait for ``tasks`` without raising their outcomes; a hang fails."""
    _done, pending = await asyncio.wait(tasks, timeout=_HANG_GUARD_S)
    for task in pending:
        task.cancel()
    assert not pending, "a caller never finished"


# --- cleanup by identity ------------------------------------------------------


@pytest.mark.parametrize("how", ["cleanup", "adoption_failed", "adoption_cancelled"])
async def test_a_late_cleanup_leaves_the_replacement_alone(how: str) -> None:
    """The client of ``a`` is replaced while its own teardown still runs. By
    name, that teardown then removed the replacement's client, status and
    tools: a running server that `is_server_online` calls offline. The
    replacement is put in place directly, as today's lock would not allow it."""
    manager = ClientManager()
    gate = _Gate()

    async def fail_later(*_args: Any, **_kwargs: Any) -> None:
        await gate()
        raise RuntimeError("the handshake failed")

    with (
        patch.object(manager, "_send_initialize", new=fail_later),
        patch.object(manager, "_read_stdout", new=_Gate()),
        patch.object(manager_mod, "_kill_process_tree_now", new=MagicMock()),
        patch.object(
            manager_mod,
            "_terminate_process_tree",
            new=gate if how == "cleanup" else _noop,
        ),
    ):
        if how == "cleanup":
            old = _register(manager)
            task = asyncio.create_task(manager._cleanup_client("a", old))
        else:
            process = MagicMock()
            process.returncode = None
            process.stderr = None
            task = asyncio.create_task(manager.adopt_process("a", process, _config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        replacement = _register(manager)
        if how == "adoption_cancelled":
            task.cancel()
        gate.open.set()
        await _finish(task)
    assert manager._clients.get("a") is replacement
    assert manager.is_server_online("a")
    assert "a::tool" in manager._tools


async def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


async def test_a_cleanup_still_removes_everything_of_its_own() -> None:
    """Control: nobody replaced the client, so nothing of it is left."""
    manager = ClientManager()
    managed = _register(manager)
    with patch.object(manager_mod, "_terminate_process_tree", new=_noop):
        await manager._cleanup_client("a", managed)
    assert (manager._clients, manager._servers, manager._tools) == ({}, {}, {})


async def test_a_finished_reconnect_leaves_a_newer_one_alone() -> None:
    """A reconnect loop that ends dropped whatever reconnect was registered
    for the name, and cleared the flag of whatever client the name had."""
    manager = ClientManager()
    crashed = _register(manager)
    crashed.status.status = ServerStatusEnum.ERROR
    crashed.reconnecting = True
    gate = _Gate()
    with patch("pmcp.client.manager.asyncio.sleep", new=gate):
        manager._schedule_reconnect("a", crashed.config)
        first = manager._reconnect_tasks["a"]
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        replacement = _register(manager)
        replacement.reconnecting = True
        newer: asyncio.Task[None] = asyncio.create_task(_noop())
        manager._reconnect_tasks["a"] = newer
        gate.open.set()  # the loop finds the server online, and ends
        await _finish(first)
    assert manager._reconnect_tasks.get("a") is newer
    assert replacement.reconnecting is True
    assert crashed.reconnecting is False


async def test_a_disconnect_that_finishes_late_does_not_bring_a_server_back() -> None:
    """One disconnect waits for the process to end; a second one, queued
    behind it, is cancelled and removes the client; the server is then
    withdrawn. The first disconnect, finishing last, registered it for lazy
    start again."""
    manager = ClientManager()
    _register(manager)
    gate = _Gate()
    with (
        patch.object(manager_mod, "_terminate_process_tree", new=gate),
        patch.object(manager_mod, "_kill_process_tree_now", new=MagicMock()),
    ):
        first = asyncio.create_task(manager.disconnect_server("a", force=True))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        second = asyncio.create_task(manager.disconnect_server("a", force=True))
        await eventually(
            lambda: _lock_waiters(manager) == 1, message="the second never queued"
        )
        second.cancel()
        await _finish(second)
        assert manager.is_lazy_server("a")
        manager.drop_lazy_config("a")
        gate.open.set()
        await _finish(first)
    assert not manager.is_lazy_server("a")
    assert manager.get_server_status("a") is None


def _lock_waiters(manager: ClientManager) -> int:
    """How many callers are queued for the lifecycle lock."""
    waiters = getattr(manager._lifecycle_lock, "_waiters", None) or ()
    return sum(1 for waiter in waiters if not waiter.done())
