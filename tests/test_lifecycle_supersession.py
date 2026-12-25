"""Which lifecycle request wins, whatever order the lifecycle lock served
them in (Consiliency/pmcp#359): a later disconnect, restart, refresh or
shutdown supersedes a connect or a refresh requested before it, also when it
was cancelled before it got the lock. And a teardown that finishes late
removes only what belongs to its own connection.

Nothing here measures time: every wait is for a state, and every ``timeout``
is a hang guard."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import json
import textwrap
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import anyio
import pytest

from pmcp.client import manager as manager_mod
from pmcp.client.manager import (
    ClientManager,
    ManagedClient,
    PendingRequest,
    TaskReply,
    next_lifecycle_request,
    superseded_message,
)
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    LocalMcpServerConfig,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from tests._timing import eventually
from tests.test_tools import patch_refresh_config_sources

_HANG_GUARD_S = 30.0


def _config(name: str = "a", *args: str) -> ResolvedServerConfig:
    """``name``'s config. The command is the name, so a spawn says whose it
    is; ``args`` tells one version of the config from another."""
    return ResolvedServerConfig(
        name=name,
        source="project",
        config=LocalMcpServerConfig(command=name, args=list(args)),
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


async def _guarded(call: Awaitable[Any]) -> Any:
    """``call``'s result; a hang fails."""
    return await asyncio.wait_for(call, _HANG_GUARD_S)


async def _noop(*_args: Any, **_kwargs: Any) -> None:
    return None


def _lock_waiters(manager: ClientManager) -> int:
    """How many callers are queued for the lifecycle lock."""
    waiters = getattr(manager._lifecycle_lock, "_waiters", None) or ()
    return sum(1 for waiter in waiters if not waiter.done())


async def _yield_until(predicate: Callable[[], bool]) -> None:
    """`eventually` for a test that has patched `asyncio.sleep`: gives the
    loop a bounded number of turns."""
    for _ in range(1000):
        if predicate():
            return
        turn: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        asyncio.get_running_loop().call_soon(turn.set_result, None)
        await turn
    raise AssertionError("the state was never reached")


async def _until_waiting(manager: ClientManager, count: int) -> None:
    await eventually(
        lambda: _lock_waiters(manager) == count,
        message=f"never {count} caller(s) queued for the lock",
    )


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


@pytest.mark.parametrize("cancelled", [False, True], ids=["finishes", "cancelled"])
async def test_a_disconnect_that_finishes_late_does_not_bring_a_server_back(
    cancelled: bool,
) -> None:
    """One disconnect waits for the process to end; a second one, queued
    behind it, is cancelled and removes the client; the server is then
    withdrawn. The first disconnect, finishing or cancelled last, registered it
    for lazy start again."""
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
        if cancelled:
            first.cancel()
        gate.open.set()
        await _finish(first)
        assert first.cancelled() is cancelled
    assert not manager.is_lazy_server("a")
    assert manager.get_server_status("a") is None


# --- a fake world under the real lifecycle code -------------------------------


def _pending(name: str, future: asyncio.Future[Any]) -> PendingRequest:
    return PendingRequest(
        request_id=1,
        server_name=name,
        tool_id="",
        started_at=0.0,
        last_heartbeat=0.0,
        timeout_ms=30000,
        future=future,
        method="initialize",
    )


class _World:
    """A real manager whose servers are fake: the spawn hands back a mock
    process and the handshake is the test's. Status entries, registration,
    retries and teardowns are the manager's own code.

    ``spawned`` names every server in the order it was spawned. A name in
    ``handshakes`` parks in `initialize`, on a pending request as a real one
    does; one in ``spawns`` parks in the spawn; one in ``listings`` parks after
    `initialize`, with no request pending; one in ``teardowns`` parks in its
    graceful teardown, which holds the lifecycle lock. ``failing`` says how
    many of a name's next spawns fail."""

    def __init__(self) -> None:
        self.manager = ClientManager()
        self.spawned: list[str] = []
        self.failing: dict[str, int] = {}
        self.spawns: dict[str, _Gate] = {}
        self.handshakes: dict[str, _Gate] = {}
        self.listings: dict[str, _Gate] = {}
        self.teardowns: dict[str, _Gate] = {}

    async def _spawn(self, command: str, *_args: Any, **_kwargs: Any) -> Any:
        self.spawned.append(command)
        if command in self.spawns:
            await self.spawns[command]()
        if self.failing.get(command, 0) > 0:
            self.failing[command] -= 1
            raise OSError("no such program")
        process = MagicMock()
        process.stdin.drain = AsyncMock()
        process.returncode = None
        process.stderr = None
        return process

    async def _initialize(self, managed: ManagedClient) -> None:
        name = managed.config.name
        gate = self.handshakes.get(name)
        if gate is None:
            return
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        managed.pending_requests[1] = _pending(name, future)
        gate.entered.set()
        await future

    async def _list(self, managed: ManagedClient) -> dict[str, Any]:
        name = managed.config.name
        if name in self.listings:
            await self.listings[name]()
        tool = {"name": "tool", "inputSchema": {"type": "object"}}
        return {"tools": [tool], "resources": None, "prompts": None}

    async def _terminate(self, _process: Any, name: str, **_kwargs: Any) -> None:
        if name in self.teardowns:
            await self.teardowns[name]()

    def online(self, name: str = "a") -> ManagedClient | None:
        """``name``'s client while it is registered, online and indexed."""
        managed = self.manager._clients.get(name)
        if managed is None or not self.manager.is_server_online(name):
            return None
        assert f"{name}::tool" in self.manager._tools
        return managed

    async def start(self, *configs: ResolvedServerConfig) -> None:
        assert await self.manager.connect_all(list(configs)) == []
        self.spawned.clear()

    async def queued(
        self, call: Callable[[], Awaitable[Any]], waiting: int = 1
    ) -> asyncio.Task[Any]:
        """``call()`` in a task, once it is the ``waiting``th caller queued
        for the lifecycle lock."""
        task = asyncio.ensure_future(call())
        await eventually(
            lambda: _lock_waiters(self.manager) == waiting,
            message="the caller never queued for the lock",
        )
        return task

    async def cancelled_disconnect(self, name: str = "a") -> None:
        """A forced disconnect that is cancelled while it waits for the lock.
        The test holds the lock for that, unless a teardown does."""
        async with self.locked():
            before = _lock_waiters(self.manager)
            task = await self.queued(
                lambda: self.manager.disconnect_server(name, force=True), before + 1
            )
            task.cancel()
            await _finish(task)
        assert task.cancelled()

    @contextlib.asynccontextmanager
    async def locked(self) -> AsyncIterator[None]:
        """The lifecycle lock is held, by the test if by nobody else."""
        lock = self.manager._lifecycle_lock
        ours = not lock.locked()
        if ours:
            await lock.acquire()
        try:
            yield
        finally:
            if ours:
                lock.release()

    async def waiting(self, call: Callable[[], Awaitable[Any]]) -> asyncio.Task[Any]:
        """``call()`` in a task, once it waits for the start in flight: it is
        parked on the same await for ten turns of the loop."""
        task = asyncio.ensure_future(call())
        seen: list[Any] = []

        def parked() -> bool:
            seen.append(getattr(task, "_fut_waiter", None))
            return len(seen) > 10 and seen[-1] is not None and len(set(seen[-10:])) == 1

        await eventually(parked, message="the caller never waited")
        assert _lock_waiters(self.manager) == 0
        return task


@contextlib.contextmanager
def _patched(world: _World) -> Iterator[None]:
    manager = world.manager
    with contextlib.ExitStack() as stack:
        for patched in (
            patch("asyncio.create_subprocess_exec", new=world._spawn),
            patch.object(manager, "_read_stdout", new=_park),
            patch.object(manager, "_send_initialize", new=world._initialize),
            patch.object(manager, "_fetch_server_listings", new=world._list),
            patch.object(manager_mod, "_kill_process_tree_now", new=MagicMock()),
            patch.object(manager_mod, "_terminate_process_tree", new=world._terminate),
        ):
            stack.enter_context(patched)
        yield


async def _park(*_args: Any, **_kwargs: Any) -> None:
    await asyncio.Event().wait()


@pytest.fixture
def world() -> Iterator[_World]:
    made = _World()
    with _patched(made):
        yield made


# --- a disconnect that is cancelled before it has the lock --------------------


async def _behind_a_cancelled_disconnect(
    world: _World, call: Callable[[], Awaitable[Any]], servers: int = 1
) -> asyncio.Task[Any]:
    """``call()``, which connects so many ``servers``, queues for the lock; a
    forced disconnect of ``a`` queues behind it and is cancelled; then the lock
    is free."""
    await world.manager._lifecycle_lock.acquire()
    try:
        task = await world.queued(call, servers)
        await world.cancelled_disconnect()
    finally:
        world.manager._lifecycle_lock.release()
    await _finish(task)
    return task


async def test_a_cancelled_disconnect_supersedes_a_queued_connect_server(
    world: _World,
) -> None:
    """Consiliency/pmcp#359: the connect had no task and no client the
    cancelled disconnect could stop, so it started the server afterwards."""
    task = await _behind_a_cancelled_disconnect(
        world, lambda: world.manager.connect_server(_config())
    )
    assert world.spawned == []
    assert task.result() == [superseded_message("a")]


async def test_a_cancelled_disconnect_supersedes_only_its_own_server(
    world: _World,
) -> None:
    task = await _behind_a_cancelled_disconnect(
        world, lambda: world.manager.connect_all([_config("a"), _config("b")]), 2
    )
    assert world.spawned == ["b"]
    assert world.online("b")
    assert task.result() == [superseded_message("a")]


async def test_a_cancelled_disconnect_supersedes_a_waiting_lazy_start(
    world: _World,
) -> None:
    world.manager.register_lazy_configs([_config()])
    task = await _behind_a_cancelled_disconnect(
        world, lambda: world.manager.ensure_connected("a")
    )
    assert world.spawned == []
    assert task.result() is False
    # A later call is a later request.
    assert await world.manager.ensure_connected("a") is True
    assert world.spawned == ["a"]


def _locked_after_validation(manager: ClientManager) -> Any:
    """A restart that has validated its config finds the lock taken, and waits
    to tear the server down. The test releases the lock."""
    real = manager.prepare_validated

    async def then_lock(configs: Any) -> Any:
        validated = await real(configs)
        await manager._lifecycle_lock.acquire()
        return validated

    return patch.object(manager, "prepare_validated", new=then_lock)


async def test_a_cancelled_disconnect_supersedes_a_queued_restart(
    world: _World,
) -> None:
    """The restart has validated its config and waits to tear the server
    down. The cancelled disconnect has already stopped the server, so there is
    no running one to protect: the restart must not bring it back."""
    manager = world.manager
    await world.start(_config())
    with _locked_after_validation(manager):
        task = await world.queued(lambda: manager.restart_server(_config()))
        await world.cancelled_disconnect()
        manager._lifecycle_lock.release()
        await _finish(task)
    assert world.spawned == []
    assert task.result() == (False, 0, [superseded_message("a")])
    assert manager.is_lazy_server("a")  # as the disconnect left it


async def test_a_cancelled_disconnect_supersedes_a_refresh_in_its_teardown(
    world: _World,
) -> None:
    """`ClientManager.refresh` holds the lock itself, stopping another
    server, when the disconnect is cancelled."""
    await world.start(_config("x"))
    gate = world.teardowns["x"] = _Gate()
    refresh = asyncio.create_task(world.manager.refresh([_config("a"), _config("b")]))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    await world.cancelled_disconnect()
    gate.open.set()
    await _finish(refresh)
    assert world.spawned == ["b"]
    assert refresh.result() == [superseded_message("a")]


def _gateway(
    world: _World,
    monkeypatch: pytest.MonkeyPatch,
    *configured: ResolvedServerConfig,
    references: tuple[str, ...] = (),
) -> GatewayTools:
    """A gateway whose refresh reads ``configured``, all of them started
    eagerly; the names in ``references`` have a secret to resolve."""
    names = {config.name for config in configured}
    patch_refresh_config_sources(monkeypatch, list(configured))
    monkeypatch.setattr(
        "pmcp.tools.handlers.load_enabled_auto_start", lambda **_: names
    )
    monkeypatch.setattr(
        "pmcp.tools.handlers._has_references", lambda config: config.name in references
    )
    tools = GatewayTools(client_manager=world.manager, policy_manager=PolicyManager())
    monkeypatch.setattr(tools, "_load_provisioned_registry", lambda: {})
    return tools


async def test_a_cancelled_disconnect_supersedes_a_gateway_refresh(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh began first, but asks for its connects last: they carry
    the refresh's own number, not a new one."""
    await world.start(_config("x"))
    tools = _gateway(world, monkeypatch, _config("a"), _config("b"))
    gate = world.teardowns["x"] = _Gate()
    refresh = asyncio.create_task(tools.refresh({}))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    await world.cancelled_disconnect()
    gate.open.set()
    await _finish(refresh)
    assert world.spawned == ["b"]
    assert refresh.result().errors == [superseded_message("a")]


async def test_a_cancelled_disconnect_supersedes_a_waiting_reconnect(
    world: _World,
) -> None:
    """Control: the reconnect is the server's own task, so the disconnect
    already cancelled it."""
    manager = world.manager
    await world.start(_config())
    crashed = manager._clients["a"]
    crashed.status.status = ServerStatusEnum.ERROR
    await manager._lifecycle_lock.acquire()
    with patch.object(manager_mod.asyncio, "sleep", new=_noop):
        manager._schedule_reconnect("a", crashed.config)
        reconnect = manager._reconnect_tasks["a"]
        await _yield_until(lambda: _lock_waiters(manager) == 1)
        disconnect = asyncio.create_task(manager.disconnect_server("a", force=True))
        await _yield_until(lambda: _lock_waiters(manager) == 2)
        disconnect.cancel()
        await _finish(disconnect)
        manager._lifecycle_lock.release()
        await _finish(reconnect)
    assert world.spawned == []
    assert manager._clients == {}


async def test_a_cancelled_disconnect_supersedes_a_waiting_adoption(
    world: _World,
) -> None:
    """The adoption is refused and nothing is registered; the caller, which
    still owns the process, kills it as on any failed handoff."""
    process = MagicMock()
    process.returncode = None
    process.stderr = None
    task = await _behind_a_cancelled_disconnect(
        world, lambda: world.manager.adopt_process("a", process, _config())
    )
    assert world.manager._clients == {}
    assert isinstance(task.exception(), manager_mod._StartSuperseded)


async def test_a_cancelled_disconnect_supersedes_an_adoption_in_its_teardown(
    world: _World,
) -> None:
    """The adoption has the lock and is still closing the process it replaces
    when the disconnect is cancelled. The new process is not registered, and is
    left to the caller, which kills it as on any failed handoff: the manager
    killed it by the group of a leader that may have exited, so what that
    leader had started survived."""
    manager = world.manager
    await world.start(_config())
    gate = world.teardowns["a"] = _Gate()
    process = MagicMock()
    process.returncode = None
    process.stderr = None
    adoption = asyncio.create_task(manager.adopt_process("a", process, _config()))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    await world.cancelled_disconnect()
    killed = MagicMock()
    with patch.object(manager_mod, "_kill_process_tree_now", new=killed):
        gate.open.set()
        await _finish(adoption)
    assert manager._clients == {}
    assert isinstance(adoption.exception(), manager_mod._StartSuperseded)
    killed.assert_not_called()
    assert manager.is_lazy_server("a")  # as the disconnect left it
    status = manager.get_server_status("a")
    assert status is not None and status.status == ServerStatusEnum.LAZY


async def test_an_adoption_overtaken_during_a_shutdown_reports_the_shutdown(
    world: _World,
) -> None:
    """The gateway shuts down while the adoption, already superseded, still
    closes the process it replaces."""
    manager = world.manager
    await world.start(_config())
    gate = world.teardowns["a"] = _Gate()
    process = MagicMock()
    process.returncode = None
    process.stderr = None
    adoption = asyncio.create_task(manager.adopt_process("a", process, _config()))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    await world.cancelled_disconnect()
    manager.abandon_all_now()
    gate.open.set()
    await _finish(adoption)
    assert isinstance(adoption.exception(), manager_mod._ManagerAbandoned)
    assert manager._clients == {}


async def test_a_connect_requested_after_a_cancelled_disconnect_starts(
    world: _World,
) -> None:
    """Control: only what was requested before the disconnect is refused."""
    manager = world.manager
    await manager._lifecycle_lock.acquire()
    await world.cancelled_disconnect()
    task = await world.queued(lambda: manager.connect_server(_config()))
    manager._lifecycle_lock.release()
    await _finish(task)
    assert task.result() == []
    assert world.online()


async def test_a_refused_disconnect_supersedes_nothing(world: _World) -> None:
    """Control: a disconnect without ``force`` that the server's pending
    requests refuse has not taken effect."""
    manager = world.manager
    await manager._lifecycle_lock.acquire()
    task = await world.queued(lambda: manager.connect_server(_config()))
    with patch.object(manager, "get_pending_requests", new=lambda _name: [object()]):
        assert (await manager.disconnect_server("a"))[0] is False
    manager._lifecycle_lock.release()
    await _finish(task)
    assert task.result() == []
    assert world.online()


async def test_a_disconnect_that_waits_its_turn_stops_the_earlier_connect(
    world: _World,
) -> None:
    """Control: a disconnect takes effect when it has the lock, not when it
    is called. So the connect queued before it begins first, and is stopped."""
    manager = world.manager
    await manager._lifecycle_lock.acquire()
    connect = await world.queued(lambda: manager.connect_server(_config()))
    disconnect = await world.queued(
        lambda: manager.disconnect_server("a", force=True), 2
    )
    manager._lifecycle_lock.release()
    await _finish(connect, disconnect)
    assert connect.result() == [superseded_message("a")]
    assert disconnect.result() == (True, 0, None)
    assert world.online() is None
    assert manager.is_lazy_server("a")  # as if it had been connected


# --- a replacement that a later request outranks ------------------------------


async def _held_resolution(world: _World, name: str) -> tuple[_Gate, Any]:
    """The next secret resolution for ``name`` ends only when the gate opens;
    later ones are not held."""
    manager = world.manager
    gate = _Gate()
    real = manager.prepare_spawn
    held: list[str] = []

    async def prepare(config: ResolvedServerConfig) -> Any:
        secrets = await real(config)
        if config.name == name and not held:
            held.append(name)
            await gate()
        return secrets

    return gate, patch.object(manager, "prepare_spawn", new=prepare)


@pytest.mark.parametrize("version", ["new", "old"])
async def test_a_refresh_leaves_a_server_that_was_restarted_meanwhile(
    world: _World, monkeypatch: pytest.MonkeyPatch, version: str
) -> None:
    """`gateway.refresh` decided to replace ``a`` and waits for its secret; a
    restart brings the new ``a`` up. The refresh may no longer start ``a``, so
    stopping it would leave it down: it leaves the restarted one alone. That
    is an error only when the server does not run what the refresh read."""
    await world.start(_config("a", "old"))
    tools = _gateway(world, monkeypatch, _config("a", "new"), references=("a",))
    gate, held = await _held_resolution(world, "a")
    with held:
        refresh = asyncio.create_task(tools.refresh({}))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await world.manager.restart_server(_config("a", version)))[0]
        restarted = world.online()
        assert restarted is not None
        gate.open.set()
        await _finish(refresh)
    assert world.online() is restarted
    assert world.spawned == ["a"]
    if version == "new":
        assert refresh.result().ok, refresh.result().errors
    else:
        assert refresh.result().errors == [superseded_message("a")]


async def test_two_refreshes_after_one_edit_are_both_ok(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later refresh overtakes the earlier one and starts what both read.
    The earlier one answers once that is done, and says so."""
    await world.start(_config("a", "old"), _config("b", "old"))
    tools = _gateway(world, monkeypatch, _config("a", "new"), _config("b", "new"))
    gate = world.teardowns["a"] = _Gate()
    earlier = asyncio.create_task(tools.refresh({}))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    later = await world.queued(lambda: tools.refresh({}))
    gate.open.set()
    await _finish(earlier, later)
    assert later.result().ok, later.result().errors
    assert earlier.result().ok, earlier.result().errors
    for name in ("a", "b"):
        managed = world.online(name)
        assert managed is not None and managed.config == _config(name, "new")
    assert sorted(world.spawned) == ["a", "b"]


async def test_a_refresh_overtaken_by_a_failed_one_reports_it(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later refresh ends without the server, and neither says ok."""
    await world.start(_config("a", "old"))
    tools = _gateway(world, monkeypatch, _config("a", "new"))
    gate = world.teardowns["a"] = _Gate()
    earlier = asyncio.create_task(tools.refresh({}))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    later = await world.queued(lambda: tools.refresh({}))
    broken = patch.object(
        world.manager, "_connect_with_retry", side_effect=RuntimeError("broken")
    )
    with broken:
        gate.open.set()
        await _finish(earlier, later)
    assert later.result().ok is False
    assert earlier.result().errors == [superseded_message("a")]


async def test_a_manager_refresh_supersedes_the_connects_requested_before_it(
    world: _World,
) -> None:
    """`ClientManager.refresh` replaces the whole set: a connect of another
    server that was still resolving its secret does not add it afterwards."""
    gate, held = await _held_resolution(world, "a")
    with held:
        connect = asyncio.create_task(world.manager.connect_server(_config("a")))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert await world.manager.refresh([_config("b")]) == []
        gate.open.set()
        await _finish(connect)
    assert world.spawned == ["b"]
    assert connect.result() == [superseded_message("a")]


def _call(world: _World, tools: GatewayTools) -> Callable[[], Awaitable[Any]]:
    """A tool call to ``a``. What the server answers does not matter here."""

    async def answer(*_args: Any, **_kwargs: Any) -> TaskReply:
        return TaskReply({"content": [{"type": "text", "text": "done"}]}, None)

    world.manager.call_tool_with_task = answer  # type: ignore[method-assign]
    return lambda: tools.invoke({"tool_id": "a::tool", "arguments": {}})


async def _answer(world: _World, tools: GatewayTools) -> Any:
    """What a tool call to ``a`` with nothing else going on answers."""
    return await _guarded(_call(world, tools)())


@pytest.mark.parametrize("by", ["restart", "disconnect"])
async def test_a_tool_call_overtaken_before_its_start(
    world: _World, monkeypatch: pytest.MonkeyPatch, by: str
) -> None:
    """The call has resolved the server's key and waits for the lock behind a
    restart's teardown. Its own start is outranked, but the restart starts the
    server: the call uses that one. After a disconnect it gets an error that
    can be retried, not "Tool not found"."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config()])
    gate, held = await _held_resolution(world, "a")
    with held:
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        if by == "restart":
            with _locked_after_validation(manager):
                overtaking = await world.queued(
                    lambda: manager.restart_server(_config())
                )
        else:
            await manager._lifecycle_lock.acquire()
            overtaking = await world.queued(lambda: manager.disconnect_server("a"))
        gate.open.set()
        await _until_waiting(manager, 2)
        manager._lifecycle_lock.release()
        await _finish(call, overtaking)
    assert overtaking.result()[0]
    out = call.result()
    if by == "restart":
        assert out.ok, out.errors
        assert world.spawned == ["a"]
    else:
        assert not out.ok
        error = json.loads(out.errors[0])
        assert (error["code"], error["retryable"]) == ("E201", True)
        assert error["message"] == superseded_message("a")
        assert world.spawned == []


async def test_a_tool_call_whose_queued_start_a_restart_cancels(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The call has the lock just before the restart's teardown, which then
    cancels the start the call has queued. The call ends before the restart has
    the server up, so it is told to retry, not "Tool not found"."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config()])
    gate, held = await _held_resolution(world, "a")
    real = manager.prepare_validated

    async def behind_the_call(configs: Any) -> Any:
        validated = await real(configs)
        await manager._lifecycle_lock.acquire()
        gate.open.set()
        await _until_waiting(manager, 1)
        return validated

    with held, patch.object(manager, "prepare_validated", new=behind_the_call):
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        restart = asyncio.create_task(manager.restart_server(_config()))
        await _until_waiting(manager, 2)
        manager._lifecycle_lock.release()
        await _finish(call, restart)
    assert restart.result()[0]
    out = call.result()
    assert not out.ok
    error = json.loads(out.errors[0])
    assert (error["code"], error["retryable"]) == ("E201", True)
    assert (await _answer(world, tools)).ok
    assert world.spawned == ["a"]


def _error(out: Any) -> tuple[str, bool]:
    assert not out.ok
    error = json.loads(out.errors[0])
    return error["code"], error["retryable"]


async def test_a_tool_call_made_after_the_restart_that_ends_its_start(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another server's teardown holds the lock. A restart is requested, then
    the call: the call's start is queued between the restart's validation and
    its teardown, which cancels it. No later request outranks the call."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config()])
    async with world.locked():
        restart = await world.queued(lambda: manager.restart_server(_config()))
        call = await world.queued(_call(world, tools), 2)
    await _finish(restart, call)
    assert restart.result()[0]
    assert _error(call.result()) == ("E201", True)
    assert (await _answer(world, tools)).ok
    assert world.spawned == ["a"]


async def test_a_tool_call_whose_start_a_forced_refresh_interrupts(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh cancels every pending request, the starting server's
    `initialize` included, and then ends the start."""
    tools = _gateway(world, monkeypatch, _config())
    world.manager.register_lazy_configs([_config()])
    gate = world.handshakes["a"] = _Gate()
    call = asyncio.ensure_future(_call(world, tools)())
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    del world.handshakes["a"]
    assert (await _guarded(tools.refresh({"force": True}))).ok
    await _finish(call)
    assert _error(call.result()) == ("E201", True)
    assert "superseded by another" in call.result().errors[0]
    assert (await _answer(world, tools)).ok


async def test_a_tool_call_whose_queued_start_has_an_older_config(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The start waits for its turn while another request registers a new
    config: it may not start the old one, and a second call starts the new."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config("a", "old")])
    slow = _Gate()

    async def teardown() -> None:
        async with manager._lifecycle_lock:
            await slow()

    async with world.locked():
        call = await world.queued(_call(world, tools))
        other = await world.queued(teardown, 2)
    await asyncio.wait_for(slow.entered.wait(), _HANG_GUARD_S)
    await _until_waiting(manager, 1)  # the call's start, behind the teardown
    manager.register_lazy_configs([_config("a", "new")])
    slow.open.set()
    await _finish(call, other)
    assert _error(call.result()) == ("E201", True)
    assert (await _answer(world, tools)).ok
    managed = world.online()
    assert managed is not None and managed.config == _config("a", "new")


async def test_a_tool_call_whose_server_was_disconnected_for_good(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """While the call resolves the server's key, others connect the server and
    disconnect it. One from the manifest is then not startable on demand any
    more: the call says that another request did that."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    config = _config().model_copy(update={"source": "manifest"})
    manager.register_lazy_configs([config])
    monkeypatch.setattr(tools, "_check_registered", lambda config, **_: (config, None))
    gate, held = await _held_resolution(world, "a")
    with held:
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert await _guarded(manager.connect_server(config)) == []
        assert (await _guarded(manager.disconnect_server("a")))[0]
        assert not manager.is_lazy_server("a")
        gate.open.set()
        await _finish(call)
    assert _error(call.result()) == ("E201", True)
    # A retry would answer "Tool not found".
    assert "gateway.connect_server" in call.result().next_step
    assert world.spawned == ["a"]


async def _outdated(world: _World, how: str) -> None:
    """Leaves ``a`` registered with version "old" while "new" is published."""
    manager = world.manager
    old, new = _config("a", "old"), _config("a", "new")
    await world.start(old)
    broken = patch.object(
        manager, "_connect_with_retry", side_effect=RuntimeError("broken")
    )
    if how == "restart fails":
        with broken:
            assert not (await _guarded(manager.restart_server(new)))[0]
    elif how == "connect fails":
        await _guarded(manager.disconnect_server("a"))
        with broken:
            assert await _guarded(manager.connect_server(new))
    else:
        gate = world.teardowns.setdefault("a", _Gate())
        process = MagicMock()
        process.returncode = None
        process.stderr = None
        task: asyncio.Task[Any] = asyncio.create_task(
            manager.restart_server(new)
            if how == "restart is cancelled"
            else manager.adopt_process("a", process, new)
        )
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        if how == "restart is cancelled":
            task.cancel()
        else:
            await world.cancelled_disconnect()
        gate.open.set()
        await _finish(task)
    assert manager.is_lazy_server("a") and not world.online()
    world.spawned.clear()


@pytest.mark.parametrize(
    "how",
    ["restart fails", "restart is cancelled", "connect fails", "adoption is stopped"],
)
async def test_a_server_registered_with_a_replaced_config_says_so(
    world: _World, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """Nothing overtakes these calls: no number of them starts the server, so
    they must not ask for a retry. The refresh they name cures it."""
    tools = _gateway(world, monkeypatch, _config("a", "new"))
    await _outdated(world, how)
    for _ in range(2):
        out = await _answer(world, tools)
        assert _error(out) == ("E301", False)
        assert "configuration that has been replaced" in out.errors[0]
        assert "gateway.refresh" in out.errors[0]
        assert "gateway.refresh" in out.next_step
    assert world.spawned == []
    assert (await _guarded(tools.refresh({}))).ok
    assert (await _answer(world, tools)).ok
    managed = world.online()
    assert managed is not None and managed.config == _config("a", "new")


async def test_a_call_whose_config_keeps_changing_can_be_retried(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config is replaced each time the call has resolved the key for the
    one before."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config("a", "0")])
    real = manager.prepare_spawn
    versions = iter("12")

    async def prepare(config: ResolvedServerConfig) -> Any:
        secrets = await real(config)
        manager.register_lazy_configs([_config("a", next(versions))])
        return secrets

    with patch.object(manager, "prepare_spawn", new=prepare):
        out = await _answer(world, tools)
    assert _error(out) == ("E201", True)
    assert "another request changed its configuration" in out.errors[0]
    assert "Retry the call" in out.next_step
    assert (await _answer(world, tools)).ok


async def test_a_call_whose_config_a_failing_connect_replaces(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The config is replaced after the call began, so the call is told that.
    The next one began after it, and is told what to do."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config("a", "old")])
    gate, held = await _held_resolution(world, "a")
    with held:
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        with patch.object(
            manager, "_connect_with_retry", side_effect=RuntimeError("broken")
        ):
            assert await _guarded(manager.connect_server(_config("a", "new")))
        gate.open.set()
        await _finish(call)
    assert _error(call.result()) == ("E201", True)
    assert _error(await _answer(world, tools)) == ("E301", False)


async def test_a_call_behind_a_restart_with_a_new_config_uses_it(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The restart has brought the new config when the call is made, and has
    yet to stop and start the server: the registered config is replaced for as
    long as that takes, so the call waits for the restart before it says so."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config("a", "old")])
    await manager._lifecycle_lock.acquire()
    restart = await world.queued(lambda: manager.restart_server(_config("a", "new")))
    call = await world.queued(_call(world, tools), 2)
    manager._lifecycle_lock.release()
    await _finish(restart, call)
    assert restart.result()[0]
    assert call.result().ok, call.result().errors
    assert world.spawned == ["a"]


async def test_a_tool_call_whose_server_a_refresh_removes(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The removal left the call with a bare ValueError "Unknown server"."""
    tools = _gateway(world, monkeypatch)
    world.manager.register_lazy_configs([_config()])
    gate, held = await _held_resolution(world, "a")
    with held:
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await _guarded(tools.refresh({"force": True}))).ok
        assert world.manager.get_server_status("a") is None
        gate.open.set()
        await _finish(call)
    assert _error(call.result()) == ("E201", True)
    assert "Retry the call" not in call.result().next_step
    assert _error(await _answer(world, tools)) == ("E301", False)


async def test_a_server_stopped_before_the_call_is_not_overtaken(
    world: _World,
) -> None:
    """Control: it was not startable when the call was made, so no request
    ended anything of this call's."""
    manager = world.manager
    config = _config().model_copy(update={"source": "manifest"})
    await world.start(config)
    assert (await _guarded(manager.disconnect_server("a")))[0]
    assert await _guarded(manager.ensure_connected("a", check=_noop)) is False


async def test_a_call_overtaken_by_a_stop_for_a_deleted_key_says_so(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The key's answer comes first: retrying does not bring the key back."""
    manager = world.manager
    tools = _gateway(world, monkeypatch)
    manager.register_lazy_configs([_config()])
    deleted = False

    def judge(config: Any, *, running: bool = False) -> Any:
        if not deleted:
            return config, None
        return config, tools._lifecycle_output(
            ok=False,
            server="a",
            action="connect",
            prior_status="lazy",
            message="no key",
            errors=["no key"],
            auth_state="missing_auth",
        )

    monkeypatch.setattr(tools, "_check_registered", judge)
    gate, held = await _held_resolution(world, "a")
    with held:
        call = asyncio.ensure_future(_call(world, tools)())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        deleted = True
        await _guarded(manager.disconnect_server("a", force=True))
        gate.open.set()
        await _finish(call)
    assert call.result().auth_state == "missing_auth"
    assert world.spawned == []


async def test_a_tool_that_is_missing_or_a_start_that_fails_is_not_retryable(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Control: no other request ended these."""
    tools = _gateway(world, monkeypatch)
    world.manager.register_lazy_configs([_config("a"), _config("b")])
    missing = await _guarded(tools.invoke({"tool_id": "a::missing", "arguments": {}}))
    assert world.online("a")
    assert _error(missing) == ("E301", False)
    with patch.object(
        world.manager, "_connect_with_retry", side_effect=RuntimeError("broken")
    ):
        failed = await _guarded(tools.invoke({"tool_id": "b::tool", "arguments": {}}))
    assert _error(failed) == ("E301", False)


async def test_a_cancelled_tool_call_sees_its_own_cancellation(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when a disconnect ends its start in the same step."""
    tools = _gateway(world, monkeypatch)
    world.manager.register_lazy_configs([_config()])
    gate = world.listings["a"] = _Gate()
    call = asyncio.ensure_future(_call(world, tools)())
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    async with world.locked():
        disconnect = await world.queued(
            lambda: world.manager.disconnect_server("a", force=True)
        )
        disconnect.cancel()
        call.cancel()
        await _finish(disconnect, call)
    assert call.cancelled()


async def test_a_later_call_does_not_join_a_start_that_a_disconnect_ends(
    world: _World,
) -> None:
    """The start is cancelled and has not ended yet when a call requested
    after the disconnect has the lock. Joining it would answer that call with
    the disconnect it came after."""
    manager = world.manager
    manager.register_lazy_configs([_config()])
    waiting = _Gate()  # the disconnect: for its server's tasks to be cancelled
    tasks = [[object()]]
    register = manager._register_start

    def then_cancel(registry: Any, name: str, task: Any) -> Any:
        if registry is manager._lazy_starts and not disconnect.done():
            disconnect.cancel()
        return register(registry, name, task)

    with (
        patch.object(manager, "_cancel_tracked_for_teardown", new=waiting),
        patch.object(
            manager, "get_active_tasks", new=lambda _name: tasks.pop() if tasks else []
        ),
        patch.object(manager, "_register_start", new=then_cancel),
    ):
        await manager._lifecycle_lock.acquire()
        earlier = await world.queued(lambda: manager.ensure_connected("a"))
        disconnect = asyncio.create_task(manager.disconnect_server("a", force=True))
        await asyncio.wait_for(waiting.entered.wait(), _HANG_GUARD_S)
        later = await world.queued(lambda: manager.ensure_connected("a"), 2)
        manager._lifecycle_lock.release()
        await _finish(earlier, disconnect, later)
    assert disconnect.cancelled()
    assert earlier.result() is False
    assert later.result() is True
    assert world.spawned == ["a"]


async def test_a_refresh_always_stops_a_server_it_only_removes(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``a`` is in no config any more. A restart that comes in while the
    refresh waits does not save it."""
    await world.start(_config("a"))
    tools = _gateway(world, monkeypatch, _config("b"), references=("b",))
    gate, held = await _held_resolution(world, "b")
    with held:
        refresh = asyncio.create_task(tools.refresh({}))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await world.manager.restart_server(_config("a")))[0]
        assert world.online()
        gate.open.set()
        await _finish(refresh)
    assert world.manager._clients.keys() == {"b"}
    assert not world.manager.is_lazy_server("a")
    assert refresh.result().ok, refresh.result().errors


async def test_a_manager_refresh_leaves_a_server_that_was_restarted_meanwhile(
    world: _World,
) -> None:
    """The same rules for `ClientManager.refresh`, for both servers."""
    await world.start(_config("a"), _config("gone"))
    gate, held = await _held_resolution(world, "a")
    with held:
        refresh = asyncio.create_task(
            world.manager.refresh([_config("a"), _config("b")])
        )
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await world.manager.restart_server(_config("a")))[0]
        restarted = world.online()
        assert restarted is not None
        gate.open.set()
        await _finish(refresh)
    assert world.online() is restarted
    assert world.manager._clients.keys() == {"a", "b"}
    assert refresh.result() == [superseded_message("a")]


@pytest.mark.parametrize("cancelled", [False, True], ids=["finishes", "cancelled"])
async def test_a_restart_leaves_a_server_that_was_restarted_meanwhile(
    world: _World, cancelled: bool
) -> None:
    """The earlier restart was not outranked when it began to disconnect: it
    waits for its server's tasks to be cancelled, before the lock. The later
    restart runs completely in that wait. Whether the earlier one then gets
    the lock or is cancelled, the server is the later one's."""
    manager = world.manager
    await world.start(_config())
    gate = _Gate()
    tasks = [[object()], []]  # only the earlier restart finds an active task
    with (
        patch.object(manager, "_cancel_tracked_for_teardown", new=gate),
        patch.object(manager, "get_active_tasks", new=lambda _name: tasks.pop(0)),
    ):
        earlier = asyncio.create_task(manager.restart_server(_config(), force=True))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await manager.restart_server(_config(), force=True))[0]
        restarted = world.online()
        assert restarted is not None
        if cancelled:
            earlier.cancel()
        gate.open.set()
        await _finish(earlier)
    assert world.online() is restarted
    assert world.spawned == ["a"]
    if cancelled:
        assert earlier.cancelled()
    else:
        assert earlier.result() == (False, 0, [superseded_message("a")])


async def test_an_outranked_restart_does_not_cancel_the_later_ones_requests(
    world: _World,
) -> None:
    """A forced restart clears the server's pending requests before it waits
    for the lock. Outranked by then, it would clear those of the server that
    the later restart brought up."""
    manager = world.manager
    await world.start(_config())
    gate, held = await _held_resolution(world, "a")
    with held:
        earlier = asyncio.create_task(manager.restart_server(_config(), force=True))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert (await manager.restart_server(_config()))[0]
        restarted = world.online()
        assert restarted is not None
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        restarted.pending_requests[7] = _pending("a", future)
        gate.open.set()
        await _finish(earlier)
    assert not future.done()
    assert earlier.result() == (False, 0, [superseded_message("a")])
    assert world.online() is restarted


async def test_an_outranked_restart_does_not_cancel_a_later_start(
    world: _World,
) -> None:
    """The later request need not be online yet: here it is a tool call whose
    lazy start is queued behind the outranked restart. A teardown cancels the
    starts it finds, and nobody would have started the server after that."""
    manager = world.manager
    await world.start(_config())
    gate = _Gate()
    with (
        patch.object(manager, "_cancel_tracked_for_teardown", new=gate),
        patch.object(manager, "get_active_tasks", new=lambda _name: [object()]),
    ):
        restart = asyncio.create_task(manager.restart_server(_config(), force=True))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    assert (await manager.disconnect_server("a"))[0]
    await manager._lifecycle_lock.acquire()
    # The call registers its start with the lock held; the start then queues
    # behind the restart.
    call = await world.queued(lambda: manager.ensure_connected("a"))
    gate.open.set()
    await _until_waiting(manager, 2)
    manager._lifecycle_lock.release()
    await _finish(call, restart)
    assert call.result() is True
    assert restart.result() == (False, 0, [superseded_message("a")])
    assert world.online()


async def test_of_two_queued_restarts_the_later_one_starts_the_server(
    world: _World,
) -> None:
    """Both tear down in turn. The earlier one's connect comes after the later
    one's teardown, and is refused rather than starting a server twice."""
    manager = world.manager
    await world.start(_config("a", "old"))
    validated = await manager.prepare_validated([_config("a", "new")])

    async def prepared(_configs: Any) -> Any:
        return validated

    with patch.object(manager, "prepare_validated", new=prepared):
        await manager._lifecycle_lock.acquire()
        earlier = await world.queued(lambda: manager.restart_server(_config()))
        later = await world.queued(lambda: manager.restart_server(_config()), 2)
        manager._lifecycle_lock.release()
        await _finish(earlier, later)
    assert later.result() == (True, 0, [])
    assert earlier.result() == (False, 0, [superseded_message("a")])
    assert world.spawned == ["a"]
    assert world.online()


# --- an outranked request publishes nothing -----------------------------------


@pytest.mark.parametrize("running", [False, True], ids=["down", "running"])
async def test_an_outranked_connect_does_not_publish_its_config(
    world: _World, running: bool
) -> None:
    """Its config is older than the one the later request brought. Published,
    it would make the running server look replaced, and its next reconnect
    would be refused with ``config_changed``."""
    manager = world.manager
    earlier = next_lifecycle_request()
    newer = _config("a", "newer")
    assert (await manager.restart_server(newer))[0]
    if not running:
        await manager.disconnect_server("a")
    errors = await manager.connect_all([_config("a", "older")], request=earlier)
    assert manager.published_configs()["a"] == newer
    assert world.spawned == ["a"]
    # A server that the later request keeps running is no error.
    assert errors == ([] if running else [superseded_message("a")])


async def test_an_outranked_refresh_does_not_publish_its_config(
    world: _World, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The refresh cancels active tasks before it prepares its servers; the
    restart runs in that wait."""
    manager = world.manager
    await world.start(_config("a", "old"))
    tools = _gateway(world, monkeypatch, _config("a", "refresh"), references=("a",))
    gate = _Gate()

    async def cancel_active_tasks() -> tuple[int, list[str]]:
        await gate()
        return 1, []

    real = manager.get_active_tasks
    held = [[object()]]
    monkeypatch.setattr(manager, "cancel_active_tasks", cancel_active_tasks)
    monkeypatch.setattr(
        manager,
        "get_active_tasks",
        lambda name=None: held.pop() if held else real(name),
    )
    refresh = asyncio.create_task(tools.refresh({"force": True}))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    newer = _config("a", "restart")
    assert (await manager.restart_server(newer))[0]
    restarted = world.online()
    gate.open.set()
    await _finish(refresh)
    assert world.online() is restarted
    assert manager.published_configs()["a"] == newer
    assert refresh.result().errors == [superseded_message("a")]


# --- shutdown and refresh ------------------------------------------------------


async def test_no_connect_starts_after_disconnect_all(world: _World) -> None:
    """Neither one requested before it nor one requested while it waited for
    the lock: `disconnect_all` takes its number when it has the lock, not when
    it is called."""
    manager = world.manager
    await world.start(_config("x"))
    gate, held = await _held_resolution(world, "early")
    with held:
        early = asyncio.create_task(manager.connect_server(_config("early")))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        await manager._lifecycle_lock.acquire()
        shutdown = await world.queued(manager.disconnect_all)
        late = await world.queued(lambda: manager.connect_server(_config("late")), 2)
        manager._lifecycle_lock.release()
        await _finish(shutdown, late)
        gate.open.set()
        await _finish(early)
    assert world.spawned == []
    assert manager._clients == {}
    assert early.result() == [superseded_message("early")]
    assert late.result() == [superseded_message("late")]
    # Control: the manager can be used again.
    assert await manager.connect_server(_config("late")) == []


async def test_no_connect_starts_after_a_cancelled_disconnect_all(
    world: _World,
) -> None:
    """Control: cancelled before the lock, it abandons the manager for good."""
    manager = world.manager
    await manager._lifecycle_lock.acquire()
    connect = await world.queued(lambda: manager.connect_server(_config()))
    shutdown = await world.queued(manager.disconnect_all, 2)
    shutdown.cancel()
    await _finish(shutdown)
    manager._lifecycle_lock.release()
    await _finish(connect)
    assert world.spawned == []
    assert len(connect.result()) == 1


async def test_a_refresh_cancelled_before_the_lock_supersedes_nothing(
    world: _World,
) -> None:
    """Control: it had not stopped anything, so an earlier connect stands."""
    manager = world.manager
    await manager._lifecycle_lock.acquire()
    connect = await world.queued(lambda: manager.connect_server(_config()))
    refresh = await world.queued(lambda: manager.refresh([]), 2)
    refresh.cancel()
    await _finish(refresh)
    manager._lifecycle_lock.release()
    await _finish(connect)
    assert connect.result() == []
    assert world.online()


# --- what the caller of a start that was ended sees ---------------------------


def _connect(world: _World, how: str) -> Callable[[], Awaitable[list[str]]]:
    if how == "connect_server":
        return lambda: world.manager.connect_server(_config())
    return lambda: world.manager.connect_all([_config()])


@pytest.mark.parametrize("phase", ["spawn", "listing"])
@pytest.mark.parametrize("how", ["connect_server", "connect_all"])
async def test_a_disconnect_that_ends_a_start_is_reported_to_its_caller(
    world: _World, how: str, phase: str
) -> None:
    """The caller was not cancelled: `connect_server` raised a
    ``CancelledError`` at it all the same, and `connect_all` returned no error
    for a server it had not started."""
    gate = _Gate()
    (world.spawns if phase == "spawn" else world.listings)["a"] = gate
    connect = asyncio.ensure_future(_connect(world, how)())
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    await world.cancelled_disconnect()
    gate.open.set()  # the spawn is shielded; let it end
    await _finish(connect)
    assert not connect.cancelled()
    assert connect.result() == [superseded_message("a")]
    assert world.manager._clients == {}
    status = world.manager.get_server_status("a")
    assert status is not None and status.status != ServerStatusEnum.CONNECTING


@pytest.mark.parametrize("how", ["connect_server", "connect_all"])
async def test_a_start_whose_request_is_cancelled_is_not_called_superseded(
    world: _World, how: str
) -> None:
    """A forced refresh clears every pending request, a starting server's
    `initialize` included. Nothing outranks the start then, and the error
    says what happened. (`connect_server` raised a ``CancelledError``, and
    `connect_all` returned no error.)"""
    gate = world.handshakes["a"] = _Gate()
    connect = asyncio.ensure_future(_connect(world, how)())
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    assert world.manager.cancel_all_pending_requests() == 1
    await _finish(connect)
    assert not connect.cancelled()
    (error,) = connect.result()
    assert error.startswith("Failed to connect to a: a startup request was cancelled")
    assert "superseded" not in error
    assert world.manager._clients == {}


@pytest.mark.parametrize("how", ["connect_server", "connect_all"])
async def test_a_forced_disconnect_during_the_handshake_ends_the_start(
    world: _World, how: str
) -> None:
    """It clears the server's pending requests, `initialize` included, and
    then ends the start itself, so that is what its caller is told."""
    gate = world.handshakes["a"] = _Gate()
    connect = asyncio.ensure_future(_connect(world, how)())
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    assert (await world.manager.disconnect_server("a", force=True))[:2] == (True, 1)
    await _finish(connect)
    assert connect.result() == [superseded_message("a")]
    assert world.manager._clients == {}


async def test_a_cancelled_caller_sees_its_own_cancellation(world: _World) -> None:
    """Also when a disconnect ends its start in the same step."""
    gate = world.listings["a"] = _Gate()
    connect = asyncio.create_task(world.manager.connect_server(_config()))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    async with world.locked():
        disconnect = await world.queued(
            lambda: world.manager.disconnect_server("a", force=True)
        )
        disconnect.cancel()
        connect.cancel()
        await _finish(disconnect, connect)
    assert connect.cancelled()
    assert world.manager._clients == {}
    assert not world.manager._lifecycle_lock.locked()


def _cancellable(
    call: Callable[[], Awaitable[Any]],
) -> tuple[asyncio.Task[None], anyio.CancelScope]:
    """``call()`` in a task, inside an anyio scope, as the SDK runs a request.
    A cancelled scope cancels its task again on every turn of the loop until
    the task has left the scope, so also in the middle of a cleanup."""
    scope = anyio.CancelScope()

    async def scoped() -> None:
        with scope:
            await call()

    return asyncio.create_task(scoped()), scope


async def _nested(gate: _Gate, depth: int = 5) -> None:
    """Waits on ``gate`` a few tasks deep: a cancel takes a turn of the loop
    for each to come back out."""
    if depth == 0:
        await gate()
    else:
        await asyncio.create_task(_nested(gate, depth - 1))


@pytest.mark.parametrize("newer", ["connect_server", "connect_all", "lazy_start"])
@pytest.mark.parametrize("phase", ["handshake", "listing"])
@pytest.mark.parametrize("how", ["connect_server", "connect_all"])
async def test_a_connect_behind_one_that_a_scope_cancels_starts_the_server(
    world: _World, how: str, phase: str, newer: str
) -> None:
    """The newer caller waits until the cancelled start has unwound, and then
    begins its own. When it joined the dying start, the server stayed down."""
    manager = world.manager
    gate = _Gate()
    held = [gate]  # the first start only

    async def hold(*_args: Any) -> tuple[int, int, int]:
        if held:
            await _nested(held.pop())
        return (0, 0, 0)

    method = "_send_initialize" if phase == "handshake" else "_index_capabilities"
    if newer == "lazy_start":
        manager.register_lazy_configs([_config()])
    with patch.object(manager, method, new=hold):
        first, scope = _cancellable(_connect(world, how))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        second = await world.waiting(
            (lambda: manager.ensure_connected("a"))
            if newer == "lazy_start"
            else _connect(world, newer)
        )
        scope.cancel()
        await _finish(first, second)
    assert scope.cancelled_caught
    assert second.result() == (True if newer == "lazy_start" else [])
    assert manager.is_server_online("a")
    assert world.spawned == ["a", "a"]
    assert not manager._lifecycle_lock.locked()


@pytest.mark.parametrize("how", ["connect_server", "connect_all"])
async def test_a_start_that_ignores_its_cancel_keeps_its_server_until_it_ends(
    world: _World, how: str
) -> None:
    """Nobody may start the server a second time beside it. Its caller leaves
    all the same, and no other server waits for it."""
    manager = world.manager
    gate = _Gate()
    cancels = 0
    real = manager._send_initialize

    async def stubborn(managed: ManagedClient) -> None:
        nonlocal cancels
        if managed.config.name != "a":
            return await real(managed)
        while not gate.open.is_set():
            try:
                await gate()
            except asyncio.CancelledError:
                cancels += 1

    with patch.object(manager, "_send_initialize", new=stubborn):
        try:
            first, scope = _cancellable(_connect(world, how))
            await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
            second = await world.waiting(_connect(world, "connect_server"))
            scope.cancel()
            await _finish(first)
            await _yield_until(lambda: cancels > 0)
            assert not manager._lifecycle_lock.locked()
            assert await _guarded(manager.connect_server(_config("b"))) == []
            assert not second.done()
            assert world.spawned == ["a", "b"]
        finally:
            gate.open.set()  # or it would outlive a failed test
        await _finish(first, second)
    assert second.result() == []
    assert world.online()
    # The first start was ended: it does not bring the server up after all.
    assert world.spawned == ["a", "b", "a"]


async def test_a_caller_cancelled_after_its_start_finished_leaves_it_running(
    world: _World,
) -> None:
    """The start is over and the server online when the cancel arrives, one
    step before the caller runs again: there is nothing left to cancel."""
    manager = world.manager
    connect: asyncio.Task[Any]
    real = manager._connect_with_retry

    async def then_cancel(*args: Any) -> None:
        await real(*args)
        task = asyncio.current_task()
        assert task is not None
        task.add_done_callback(lambda _done: connect.cancel())

    with patch.object(manager, "_connect_with_retry", new=then_cancel):
        connect = asyncio.create_task(manager.connect_server(_config()))
        await _finish(connect)
    assert world.online()


# --- the rule itself -----------------------------------------------------------


def test_every_lifecycle_request_takes_its_number_before_it_waits() -> None:
    """A number taken after an await would rank the request by when it got
    that far, not by when it was made."""
    public = (
        "connect_all",
        "connect_server",
        "ensure_connected",
        "disconnect_server",
        "restart_server",
        "refresh",
        "adopt_process",
        "_reconnect_loop",
    )
    for name in public:
        source = textwrap.dedent(inspect.getsource(getattr(ClientManager, name)))
        function = ast.parse(source).body[0]
        numbers = [
            node.lineno
            for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "next_lifecycle_request"
        ]
        waits = [
            node.lineno
            for node in ast.walk(function)
            if isinstance(node, ast.Await | ast.AsyncWith | ast.AsyncFor)
        ]
        assert len(numbers) == 1, name
        assert numbers[0] < min(waits), name
