"""A start owns its server's name until it ends, and holds no lock while it
runs (Consiliency/pmcp#233 P-02): one slow server delays no other.

Nothing here measures time: every wait is for a state, and every ``timeout``
is a hang guard. "While ``a`` is parked" means that the gate ``a`` waits at is
still closed when the assertion runs."""

from __future__ import annotations

import ast
import asyncio
import contextlib
import inspect
import textwrap
from collections.abc import Awaitable, Callable, Iterator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pmcp.client import manager as manager_mod
from pmcp.client.manager import (
    ClientManager,
    ManagedClient,
    StartOvertakenError,
    _StartSuperseded,
    next_lifecycle_request,
    superseded_message,
)
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    ServerStatusEnum,
)
from tests._timing import eventually
from tests.test_lifecycle_supersession import (
    _HANG_GUARD_S,
    _config,
    _finish,
    _Gate,
    _gateway,
    _guarded,
    _held_resolution,
    _patched,
    _register,
    _World,
)


class _Slow(_World):
    """A world in which the pause between two attempts is a gate too."""

    def __init__(self) -> None:
        super().__init__()
        self.backoff = _Gate()
        self.gates: list[_Gate] = []
        self.kill = MagicMock()

    async def park(
        self,
        where: str,
        call: Callable[[], Awaitable[Any]] | None = None,
        name: str = "a",
    ) -> asyncio.Task[Any]:
        """``call()`` (else `connect_server`) in a task, with the start of
        ``name`` parked in its ``retry`` sleep, its ``spawn``, its
        ``initialize`` or its ``listing``."""
        gate = self.backoff if where == "retry" else _Gate()
        self.gates.append(gate)
        if where == "retry":
            self.failing[name] = 1
        else:
            {
                "spawn": self.spawns,
                "initialize": self.handshakes,
                "listing": self.listings,
            }[where][name] = gate
        if call is None:

            def call() -> Awaitable[Any]:
                return self.manager.connect_server(_config(name))

        task = asyncio.ensure_future(call())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        return task

    def unpark(self, name: str = "a") -> None:
        """Later starts of ``name`` do not park."""
        for gates in (self.spawns, self.handshakes, self.listings):
            gates.pop(name, None)

    def gone(self, name: str = "a") -> bool:
        manager = self.manager
        return (
            name not in manager._clients
            and not manager.is_server_online(name)
            and not any(tool.startswith(f"{name}::") for tool in manager._tools)
        )


@pytest.fixture
def world() -> Iterator[_Slow]:
    made = _Slow()
    real_sleep = asyncio.sleep

    async def sleep(delay: float, result: Any = None) -> Any:
        if delay in manager_mod.RETRY_DELAYS:
            await made.backoff()
            return result
        return await real_sleep(delay, result)

    with (
        _patched(made),
        patch.object(manager_mod, "_kill_process_tree_now", new=made.kill),
        patch("asyncio.sleep", new=sleep),
    ):
        yield made


_PHASES = ["retry", "initialize", "listing"]


async def _start_over(world: _Slow) -> None:
    """Until no start is registered any more."""
    await eventually(
        lambda: world.manager._connect_tasks == {} == world.manager._start_by_task,
        message="a start was left registered",
    )


# --- one slow server delays no other ------------------------------------------


async def _lazy_start_of_b(world: _Slow) -> None:
    world.manager.register_lazy_configs([_config("b")])
    assert await _guarded(world.manager.ensure_connected("b")) is True
    assert world.online("b")


async def _connect_of_b(world: _Slow) -> None:
    assert await _guarded(world.manager.connect_server(_config("b"))) == []
    assert world.online("b")


async def _connect_all_of_b(world: _Slow) -> None:
    assert await _guarded(world.manager.connect_all([_config("b")])) == []
    assert world.online("b")


async def _disconnect_of_b(world: _Slow) -> None:
    assert (await _guarded(world.manager.disconnect_server("b")))[0]
    assert world.gone("b")


async def _restart_of_b(world: _Slow) -> None:
    before = world.online("b")
    result = await _guarded(world.manager.restart_server(_config("b")))
    assert result[2] == []
    assert world.online("b") not in (None, before)


@pytest.mark.parametrize("where", _PHASES)
@pytest.mark.parametrize(
    "request_for_b",
    [
        _lazy_start_of_b,
        _connect_of_b,
        _connect_all_of_b,
        _disconnect_of_b,
        _restart_of_b,
    ],
)
async def test_a_slow_start_does_not_hold_up_another_server(
    world: _Slow, where: str, request_for_b: Callable[[_Slow], Awaitable[None]]
) -> None:
    """The start of ``a`` held the lifecycle lock through its handshake and
    the sleeps between its attempts, and every request for ``b`` waited."""
    if request_for_b in (_disconnect_of_b, _restart_of_b):
        await world.start(_config("b"))
    slow = await world.park(where)
    await request_for_b(world)
    assert not slow.done()
    assert world.spawned.count("a") == 1
    slow.cancel()
    await _finish(slow)


@pytest.mark.parametrize("where", _PHASES)
async def test_a_slow_start_does_not_hold_up_its_own_batch(
    world: _Slow, where: str
) -> None:
    both = [_config("a"), _config("c")]
    slow = await world.park(where, lambda: world.manager.connect_all(both))
    await eventually(lambda: world.online("c"), message="c never came online")
    await _connect_all_of_b(world)
    assert not slow.done()
    slow.cancel()
    await _finish(slow)
    assert world.online("c") and world.online("b")


async def test_no_more_servers_are_spawned_at_once_than_before(world: _Slow) -> None:
    """Control: the lock never limited one batch, and the limit on spawns in
    progress also holds for separate requests."""
    limit = world.manager._spawn_semaphore._value
    names = [f"s{n}" for n in range(limit + 2)]
    gate = _Gate()
    world.spawns.update(dict.fromkeys(names, gate))
    connects = [
        asyncio.ensure_future(world.manager.connect_server(_config(name)))
        for name in names
    ]
    await eventually(lambda: len(world.spawned) >= limit, message="too few spawns")
    await eventually(
        lambda: len(getattr(world.manager._spawn_semaphore, "_waiters", ()) or ()) == 2,
        message="the others never waited for a turn",
    )
    assert len(world.spawned) == limit
    gate.open.set()
    await _finish(*connects)
    assert [connect.result() for connect in connects] == [[]] * len(names)


# --- a request for a server that is starting ----------------------------------


@pytest.mark.parametrize("where", [*_PHASES, "spawn"])
async def test_a_disconnect_ends_a_start(world: _Slow, where: str) -> None:
    """It waited for the lock through every attempt. Now the attempt in
    progress is the last one, and whoever asked for the start is told."""
    connect = await world.park(where)
    result = await _guarded(world.manager.disconnect_server("a", force=True))
    assert result[0] is True
    await _finish(connect)
    assert connect.result() == [superseded_message("a")]
    assert world.spawned == ["a"]
    assert world.gone()
    assert world.kill.called is (where in ("initialize", "listing"))
    await _start_over(world)


@pytest.mark.parametrize("how", ["disconnect", "restart"])
async def test_a_start_with_a_pending_request_is_stopped_only_by_force(
    world: _Slow, how: str
) -> None:
    """Refused without it, as for a running server, and the start goes on."""
    manager = world.manager
    connect = await world.park("initialize")
    world.unpark()
    if how == "disconnect":
        done, _count, error = await _guarded(manager.disconnect_server("a"))
    else:
        done, _count, errors = await _guarded(manager.restart_server(_config()))
        error = errors[0]
    assert done is False
    assert error is not None and "force=true" in error
    assert not connect.done() and manager._live_start("a") is not None
    if how == "disconnect":
        assert (await _guarded(manager.disconnect_server("a", force=True)))[0]
    else:
        assert (await _guarded(manager.restart_server(_config(), force=True)))[0]
    await _finish(connect)
    assert connect.result() == [superseded_message("a")]


@pytest.mark.parametrize("where", ["initialize", "listing"])
async def test_a_cancelled_requester_has_its_process_killed_first(
    world: _Slow, where: str
) -> None:
    """By the time the caller sees the cancel, its child is dead. Another
    server's start goes on."""
    order: list[str] = []
    world.kill.side_effect = lambda *_a, **_k: order.append("killed")

    async def connect() -> None:
        try:
            await world.manager.connect_server(_config())
        except asyncio.CancelledError:
            order.append("told")
            raise

    slow = await world.park(where, connect)
    other = await world.park("listing", name="b")
    slow.cancel()
    await _finish(slow)
    assert slow.cancelled()
    assert order == ["killed", "told"]
    assert world.gone()
    world.listings["b"].open.set()
    await _finish(other)
    assert other.result() == []
    assert world.online("b")


class _Transport:
    """A remote transport whose peer takes every message and never answers."""

    async def __aenter__(self) -> tuple[Any, Any]:
        return (MagicMock(), MagicMock(send=AsyncMock()))

    async def __aexit__(self, *_exc_info: Any) -> None:
        return None


def _writers() -> list[asyncio.Task[Any]]:
    """The tasks that write queued messages to a server."""
    return [
        task
        for task in asyncio.all_tasks()
        if getattr(task.get_coro(), "__name__", "") == "_drain_outbound"
    ]


@pytest.mark.parametrize("remote", [False, True], ids=["stdio", "remote"])
@pytest.mark.parametrize("ended_by", ["cancel", "disconnect", "adoption"])
async def test_a_start_ended_in_its_listing_leaves_no_writer(
    world: _Slow, remote: bool, ended_by: str
) -> None:
    """The start's client is gone by the time its `tools/list` is cancelled.
    That request then queued a `notifications/cancelled` for the client, and so
    began a writer task that nobody ended."""
    manager = world.manager
    config = _config()
    if remote:
        config = ResolvedServerConfig(
            name="a",
            source="project",
            config=RemoteMcpServerConfig(
                type="streamable-http", url="http://example.invalid/mcp"
            ),
        )

    async def connect_remote(*_args: Any) -> None:
        await manager._connect_remote_stream(config, _Transport(), transport_name="t")

    with contextlib.ExitStack() as stack:
        stack.enter_context(patch.object(manager, "_read_sse", new=_Gate()))
        if remote:
            stack.enter_context(
                patch.object(manager, "_connect_server", new=connect_remote)
            )
        real_listings = ClientManager._fetch_server_listings.__get__(manager)
        with patch.object(manager, "_fetch_server_listings", new=real_listings):
            connect = asyncio.ensure_future(manager.connect_server(config))
            await eventually(
                lambda: "a" in manager._clients
                and manager._clients["a"].pending_requests,
                message="the listing was never requested",
            )
            ended = manager._clients["a"]
        if ended_by == "cancel":
            connect.cancel()
        elif ended_by == "disconnect":
            await _guarded(manager.disconnect_server("a", force=True))
        else:
            await _guarded(manager.adopt_process("a", _process(), _config()))
        await _finish(connect)
        await _start_over(world)
        assert not ended.pending_requests  # its requests have unwound
        assert manager._clients.get("a") is not ended
        assert _writers() == []
        assert ended.outbound is None and ended.outbound_writer is None


@pytest.mark.parametrize("first", ["ended", "cancelled"])
async def test_a_requester_cancelled_as_its_start_is_ended_sees_its_cancel(
    world: _Slow, first: str
) -> None:
    connect = await world.park("listing")
    start = world.manager._live_start("a")
    assert start is not None
    if first == "cancelled":
        connect.cancel()
    world.manager._end_start_now(start)
    connect.cancel()
    await _finish(connect)
    assert connect.cancelled()
    assert world.gone()


@pytest.mark.parametrize("fails", [False, True])
async def test_a_second_requester_waits_and_then_asks_again(
    world: _Slow, fails: bool
) -> None:
    """It never takes over the outcome of a start it did not begin."""
    manager = world.manager
    world.failing["a"] = int(fails)
    first = await world.park(
        "spawn", lambda: manager.connect_server(_config(), retry=False)
    )
    second = await world.waiting(lambda: manager.connect_server(_config()))
    world.spawns["a"].open.set()
    await _finish(first, second)
    assert bool(first.result()) is fails
    assert second.result() == []
    assert world.spawned == ["a"] * (1 + fails)
    assert world.online()


@pytest.mark.parametrize("how", ["connect_server", "connect_all", "refresh"])
async def test_a_tool_call_waits_for_a_start_that_is_not_a_lazy_one(
    world: _Slow, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The server is not registered for lazy start then, and may have no
    status yet: "Unknown server" would be wrong."""
    manager = world.manager
    calls: dict[str, Callable[[], Awaitable[Any]]] = {
        "connect_server": lambda: manager.connect_server(_config()),
        "connect_all": lambda: manager.connect_all([_config()]),
        "refresh": lambda: _gateway(world, monkeypatch, _config()).refresh({}),
    }
    starting = await world.park("spawn", calls[how])
    call = await world.waiting(lambda: manager.ensure_connected("a"))
    world.spawns["a"].open.set()
    await _finish(starting, call)
    assert call.result() is True
    assert world.spawned == ["a"]


async def test_an_earlier_disconnect_that_runs_late_does_not_win(
    world: _Slow,
) -> None:
    """It was requested before the connect, but took its turn after the
    connect had begun. It ends that start, as it would have stopped the server;
    the connect is the later request, so it starts the server again."""
    earlier = next_lifecycle_request()
    connect = await world.park("listing")
    world.unpark()
    result = await _guarded(
        world.manager.disconnect_server("a", force=True, request=earlier)
    )
    assert result[0] is True
    await _finish(connect)
    assert connect.result() == []
    assert world.spawned == ["a", "a"]
    assert world.online()


@pytest.mark.parametrize("where", _PHASES)
@pytest.mark.parametrize("what", ["registered", "unavailable"])
async def test_the_status_of_a_start_is_not_written_by_others(
    world: _Slow, where: str, what: str
) -> None:
    """A refresh registers the server for lazy start, or another connect finds
    its credential missing, while it starts. Neither waits for the lock. A new
    entry was never set to online, so the running server looked stopped."""
    manager = world.manager
    connect = await world.park(where)
    status = manager.get_server_status("a")
    if what == "registered":
        manager.register_lazy_configs([_config()])
    else:
        manager._record_unavailable("a", "missing")
    assert manager.get_server_status("a") is status
    assert status is not None and "credential" not in (status.last_error or "")
    world.unpark()
    for gate in world.gates:
        gate.open.set()
    if where == "initialize":
        managed = manager._clients["a"]
        managed.pending_requests[1].future.set_result(None)
    await _finish(connect)
    assert connect.result() == []
    assert world.online()
    assert not manager.is_lazy_server("a")


def _process() -> MagicMock:
    process = MagicMock()
    process.returncode = None
    process.stderr = None
    return process


@pytest.mark.parametrize("where", _PHASES)
async def test_an_adoption_ends_a_start_of_its_server(world: _Slow, where: str) -> None:
    """The installer hands over a running process while a tool call starts the
    same server: one process is left, and it is the client's. Whoever waited
    for the start has a server."""
    manager = world.manager
    manager.register_lazy_configs([_config()])
    call = await world.park(where, lambda: manager.ensure_connected("a"))
    world.unpark()
    adopted = _process()
    await _guarded(manager.adopt_process("a", adopted, _config()))
    await _finish(call)
    managed = world.online()
    assert managed is not None and managed.process is adopted
    assert call.result() is True
    assert world.spawned == ["a"]
    killed = [kill.args[0] for kill in world.kill.call_args_list]
    assert adopted not in killed
    assert bool(killed) is (where != "retry")


@pytest.mark.parametrize("where", _PHASES)
async def test_an_adoption_cancelled_while_it_ends_a_start_kills_its_process(
    world: _Slow, where: str
) -> None:
    """The process is registered nowhere yet, so nobody else would."""
    manager = world.manager
    connect = await world.park(where)
    adopted = _process()
    holding = _Gate()
    with patch.object(manager, "_stop_starts", new=holding):
        adoption = asyncio.ensure_future(manager.adopt_process("a", adopted, _config()))
        await asyncio.wait_for(holding.entered.wait(), _HANG_GUARD_S)
        adoption.cancel()
        await _finish(adoption)
    assert adoption.cancelled()
    assert adopted in [kill.args[0] for kill in world.kill.call_args_list]
    connect.cancel()
    await _finish(connect)


# --- what is left of a server whose start was ended ---------------------------


@pytest.mark.parametrize("where", _PHASES)
@pytest.mark.parametrize(
    ("source", "left"),
    [
        ("user", ServerStatusEnum.LAZY),
        ("manifest", ServerStatusEnum.OFFLINE),
        ("replaced", ServerStatusEnum.OFFLINE),
    ],
)
async def test_a_disconnected_start_leaves_what_a_disconnected_server_does(
    world: _Slow, where: str, source: str, left: ServerStatusEnum
) -> None:
    config = ResolvedServerConfig(
        name="a",
        source="manifest" if source == "manifest" else "user",
        config=LocalMcpServerConfig(command="a", args=[]),
    )
    manager = world.manager
    connect = await world.park(where, lambda: manager.connect_server(config))
    if source == "replaced":
        manager.publish_config(_config("a", "another"))
    await _guarded(manager.disconnect_server("a", force=True))
    await _finish(connect)
    status = manager.get_server_status("a")
    assert status is not None and status.status == left
    assert manager.is_lazy_server("a") is (left == ServerStatusEnum.LAZY)


@pytest.mark.parametrize("where", [*_PHASES, "online"])
async def test_a_lazy_start_whose_server_is_withdrawn_leaves_nothing(
    world: _Slow, where: str
) -> None:
    """``online``: withdrawn after the server came online and before the task
    that shares the start has run again."""
    manager = world.manager
    manager.register_lazy_configs([_config()])
    call = await world.park(
        "listing" if where == "online" else where,
        lambda: manager.ensure_connected("a"),
    )
    if where == "online":
        start = manager._live_start("a")
        assert start is not None
        online: list[bool] = []

        def withdraw(_done: Any) -> None:
            online.append(manager.is_server_online("a"))
            manager.drop_lazy_config("a")

        start.task.add_done_callback(withdraw)
        world.listings["a"].open.set()
    else:
        manager.drop_lazy_config("a")
    await _finish(call)
    await _start_over(world)
    if where == "online":
        assert online == [True]
    assert call.result() is False
    assert world.gone()
    assert not manager.is_lazy_server("a")
    assert manager.get_server_status("a") is None
    assert manager._lazy_starts == {}
    assert world.kill.called is (where != "retry")


async def test_a_server_stopped_as_its_lazy_start_ends_is_not_called_connected(
    world: _Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The server came online, and was stopped before the waiting call ran
    again. The call can be made again, so "Tool not found" was the wrong
    answer; and the server is still registered for that."""
    manager = world.manager
    manager.register_lazy_configs([_config()])
    tools = _gateway(world, monkeypatch)
    call = await world.park(
        "listing",
        lambda: tools.invoke({"tool_id": "a::tool", "arguments": {}}),
    )
    start = manager._live_start("a")
    assert start is not None

    def stop(_done: Any) -> None:
        # What a disconnect does that has the lock as the start ends.
        managed = world.online()
        assert managed is not None
        manager._abandon_client_io("a", managed)
        manager._forget_disconnected("a", managed.config)

    with patch.object(manager, "_forget_starts", new=MagicMock()):
        start.task.add_done_callback(stop)
        world.listings["a"].open.set()
        await _finish(call)
    result = call.result()
    assert not result.ok
    assert "superseded by another" in result.errors[0]
    assert manager.is_lazy_server("a")
    assert await _guarded(manager.ensure_connected("a")) is True


async def test_a_refresh_that_keeps_a_server_ends_the_starts_of_the_others(
    world: _Slow,
) -> None:
    """``x`` is kept, as its credential could not be looked up; ``a`` is in no
    config any more. It has no client during its backoff, only a start, which
    went on and brought the dropped server back."""
    await world.start(_config("x"))
    kept = world.online("x")
    connect = await world.park("retry")
    manager = world.manager
    async with manager._lifecycle_lock:
        errors = await _guarded(
            manager._refresh_locked([], {}, {"x"}, next_lifecycle_request())
        )
    assert errors == []
    world.backoff.open.set()
    await _finish(connect)
    await _start_over(world)
    assert connect.result() == [superseded_message("a")]
    assert world.spawned == ["a"]
    assert not manager.is_lazy_server("a")
    assert manager.get_server_status("a") is None
    assert world.online("x") is kept


async def _refresh_of(world: _Slow, how: str, monkeypatch: Any) -> Any:
    configs = [_config("a"), _config("b")]
    if how == "manager":
        return await world.manager.refresh(configs)
    return await _gateway(world, monkeypatch, *configs).refresh({})


@pytest.mark.parametrize("how", ["manager", "gateway"])
async def test_a_cancelled_refresh_ends_only_what_is_still_starting(
    world: _Slow, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    refresh = await world.park(
        "listing", lambda: _refresh_of(world, how, monkeypatch), name="b"
    )
    await eventually(lambda: world.online("a"), message="a never came online")
    ready = world.online("a")
    refresh.cancel()
    await _finish(refresh)
    await _start_over(world)
    assert refresh.cancelled()
    assert world.online("a") is ready
    assert world.gone("b")
    assert world.kill.call_count == 1


async def test_a_refresh_replaces_one_that_is_still_connecting(
    world: _Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The later one's configs are what runs; the first is told."""
    first = await world.park(
        "listing", lambda: _gateway(world, monkeypatch, _config("a")).refresh({})
    )
    tools = _gateway(world, monkeypatch, _config("b"))
    second = await _guarded(tools.refresh({}))
    await _finish(first)
    await _start_over(world)
    assert second.ok and world.online("b")
    assert world.gone("a")
    assert world.spawned == ["a", "b"]


@pytest.mark.parametrize("change", ["removed", "changed", "kept"])
@pytest.mark.parametrize("began", ["connect", "call"])
async def test_a_gateway_refresh_sees_a_start_that_has_no_client_yet(
    world: _Slow, monkeypatch: pytest.MonkeyPatch, change: str, began: str
) -> None:
    """``a`` is in its pause between two attempts, so it is no connected
    server. The refresh said ok, and ``a`` came up all the same: removed from
    the configuration, or with its old arguments."""
    manager = world.manager
    if began == "call":
        manager.register_lazy_configs([_config("a", "old")])
        first = await world.park("retry", lambda: manager.ensure_connected("a"))
    else:
        first = await world.park(
            "retry", lambda: manager.connect_server(_config("a", "old"))
        )
    configured = {
        "removed": [],
        "changed": [_config("a", "new")],
        "kept": [_config("a", "old")],
    }[change]
    tools = _gateway(world, monkeypatch, _config("b"), *configured)
    refresh = asyncio.ensure_future(tools.refresh({}))
    if change == "kept":
        await eventually(lambda: world.online("b"), message="b never came online")
        assert not first.done() and not refresh.done()
        world.backoff.open.set()
    await _finish(refresh)
    world.backoff.open.set()
    await _finish(first)
    await _start_over(world)
    assert refresh.result().ok, refresh.result().errors
    assert world.online("b")
    managed = world.online("a")
    if change == "removed":
        assert managed is None and world.gone("a")
        assert not manager.is_lazy_server("a")
        assert world.spawned == ["a", "b"]
    else:
        assert managed is not None and managed.config == configured[0]
        # The kept start was not begun again: its second attempt, not a third.
        assert world.spawned.count("a") == 2
    if change == "kept":
        assert first.result() == ([] if began == "connect" else True)


@pytest.mark.parametrize("meanwhile", ["new", "old", "disconnect"])
async def test_a_refresh_leaves_a_start_that_was_replaced_meanwhile(
    world: _Slow, monkeypatch: pytest.MonkeyPatch, meanwhile: str
) -> None:
    """The refresh found ``a``, which starts on first use, starting with its
    old config, and resolves the secret of ``b``. A later restart brings ``a``
    up meanwhile: the refresh would stop it, and not start it again. That is an
    error only when ``a`` does not run what the refresh read. After a later
    disconnect ``a`` is as the refresh wants it: down, and registered."""
    manager = world.manager
    first = await world.park(
        "retry", lambda: manager.connect_server(_config("a", "old"))
    )
    tools = _gateway(
        world, monkeypatch, _config("a", "new"), _config("b"), references=("b",)
    )
    monkeypatch.setattr(
        "pmcp.tools.handlers.load_enabled_auto_start", lambda **_: {"b"}
    )
    gate, held = await _held_resolution(world, "b")
    with held:
        refresh = asyncio.ensure_future(tools.refresh({}))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        if meanwhile == "disconnect":
            assert (await _guarded(manager.disconnect_server("a")))[0]
        else:
            restart = manager.restart_server(_config("a", meanwhile))
            assert (await _guarded(restart))[0]
        later = world.online("a")
        gate.open.set()
        await _finish(refresh, first)
    assert world.online("a") is later
    assert (later is None) is (meanwhile == "disconnect")
    assert manager.is_lazy_server("a") is (meanwhile == "disconnect")
    assert world.online("b")
    out = refresh.result()
    assert out.errors == ([superseded_message("a")] if meanwhile == "old" else None)
    assert out.ok is (meanwhile != "old")


@pytest.mark.parametrize("connected", [False, True], ids=["adopted", "connected"])
async def test_a_connect_of_a_running_server_ends_its_first_use_registration(
    world: _Slow, connected: bool
) -> None:
    """A server from the manifest that was registered for first use, and is
    then connected by name, is offline after a disconnect: the next call does
    not start it again. So it is when the server was running already."""
    manager = world.manager
    config = ResolvedServerConfig(
        name="a",
        source="manifest",
        config=LocalMcpServerConfig(command="a", args=[]),
    )
    manager.register_lazy_configs([config])
    await _guarded(manager.adopt_process("a", _process(), config))
    if connected:
        assert await _guarded(manager.connect_server(config)) == []
    assert (await _guarded(manager.disconnect_server("a", force=True)))[0]
    status = manager.get_server_status("a")
    assert status is not None
    assert manager.is_lazy_server("a") is not connected
    if connected:
        assert status.status == ServerStatusEnum.OFFLINE
    assert world.spawned == []


# --- shutdown -----------------------------------------------------------------


async def test_a_shutdown_ends_every_start(world: _Slow) -> None:
    connects = [
        await world.park("retry"),
        await world.park("initialize", name="b"),
        await world.park("spawn", name="c"),
    ]
    await _guarded(world.manager.disconnect_all())
    world.backoff.open.set()
    await _finish(*connects)
    await _start_over(world)
    assert [connect.result() for connect in connects] == [
        [superseded_message(name)] for name in "abc"
    ]
    assert world.spawned == ["a", "b", "c"]
    assert world.manager._clients == {}


@contextlib.contextmanager
def _stubborn(world: _Slow) -> Iterator[_Gate]:
    """The handshake ignores its cancel until the gate is open."""
    gate = _Gate()

    async def initialize(_managed: ManagedClient) -> None:
        while not gate.open.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await gate()

    with patch.object(world.manager, "_send_initialize", new=initialize):
        try:
            yield gate
        finally:
            # Or a test that fails here leaves a task no cancel can end, and
            # its loop never closes.
            gate.open.set()


async def test_no_start_begins_beside_one_that_a_cancelled_disconnect_ended(
    world: _Slow,
) -> None:
    """The disconnect was cancelled before the start had let go, so it could
    not wait for that. The next connect does."""
    manager = world.manager
    with _stubborn(world) as gate:
        first = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        disconnect = await world.waiting(
            lambda: manager.disconnect_server("a", force=True)
        )
        disconnect.cancel()
        await _finish(disconnect)
        assert disconnect.cancelled()
        assert manager.is_lazy_server("a")
        second = await world.waiting(lambda: manager.connect_server(_config()))
        assert world.spawned == ["a"]
        gate.open.set()
        await _finish(first, second)
    assert first.result() == [superseded_message("a")]
    assert second.result() == []
    assert world.spawned == ["a", "a"]
    assert world.online()


async def test_an_adoption_waits_until_the_start_it_has_ended_is_over(
    world: _Slow,
) -> None:
    """Two connections of one server would otherwise be set up side by side."""
    manager = world.manager
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        adopted = _process()
        adoption = await world.waiting(
            lambda: manager.adopt_process("a", adopted, _config())
        )
        assert manager._clients == {}
        gate.open.set()
        await _finish(adoption, connect)
    managed = world.online()
    assert managed is not None and managed.process is adopted
    assert connect.result() == []
    assert world.spawned == ["a"]


async def test_a_shutdown_cancelled_while_it_waits_for_a_start_leaves_nothing(
    world: _Slow,
) -> None:
    """The start it waits for has not let go yet, and another is ended too."""
    manager = world.manager
    other = await world.park("retry", name="b")
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        shutdown = await world.waiting(manager.disconnect_all)
        assert manager._clients == {}  # ended, though not over
        assert world.kill.called
        shutdown.cancel()
        await _finish(shutdown)
        assert shutdown.cancelled()
        gate.open.set()
        world.backoff.open.set()
        await _finish(connect, other)
    await _start_over(world)
    assert connect.result() and other.result()
    assert manager._clients == {}
    assert world.spawned == ["b", "a"]


@pytest.mark.parametrize("where", _PHASES)
async def test_an_abandoned_manager_lets_no_start_go_on(
    world: _Slow, where: str
) -> None:
    connect = await world.park(where)
    world.manager.abandon_all_now()
    world.backoff.open.set()
    await _finish(connect)
    await _start_over(world)
    (error,) = connect.result()
    assert "Failed to connect to a:" in error and "abandoned" in error
    assert world.spawned == ["a"]
    assert world.manager._clients == {}
    assert world.kill.called is (where != "retry")


async def test_an_sse_overflow_waits_for_a_start_of_its_server(world: _Slow) -> None:
    """The start replaces the connection that the event was too large for. The
    teardown of that one must not touch the new one, nor its start."""
    manager = world.manager
    overflowed = _register(manager)
    overflowed.status.status = ServerStatusEnum.ERROR
    connect = await world.park("listing")
    closing = await world.waiting(
        lambda: manager._close_after_sse_overflow("a", overflowed, "too large")
    )
    world.listings["a"].open.set()
    await _finish(connect, closing)
    assert connect.result() == []
    replacement = world.online()
    assert replacement is not None and replacement is not overflowed


# --- the rules in the source --------------------------------------------------


def _method(name: str) -> ast.AST | None:
    function = getattr(ClientManager, name, None)
    if not inspect.isfunction(function):
        return None
    return ast.parse(textwrap.dedent(inspect.getsource(function))).body[0]


def _calls(node: ast.AST) -> set[str]:
    """The manager's own methods called under ``node``. Not the ones that a
    `create_task` runs: those are other tasks."""
    if isinstance(node, ast.Call) and ast.unparse(node.func).endswith("create_task"):
        return set()
    found = set()
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id == "self"
    ):
        found.add(node.attr)
    for child in ast.iter_child_nodes(node):
        found |= _calls(child)
    return found


def _reachable(names: set[str], but: frozenset[str] = frozenset()) -> set[str]:
    seen: set[str] = set()
    todo = list(names)
    while todo:
        name = todo.pop()
        node = None if name in seen or name in but else _method(name)
        if node is not None:
            seen.add(name)
            todo += _calls(node)
    return seen


def test_no_start_takes_the_lifecycle_lock() -> None:
    """A holder may wait for a start it has ended. One that needed the lock to
    end would never do so."""
    reached = _reachable({"_run_start"})
    assert {"_connect_with_retry", "_register_or_kill"} <= reached
    assert [
        name for name in sorted(reached) if "_lifecycle_lock" in _calls(_method(name))
    ] == []


def test_no_lock_holder_waits_for_a_start_it_has_not_ended() -> None:
    """The one exception is `ClientManager.refresh`, whose connects are a part
    of its turn (`_connect_all_unlocked`). Nothing in pmcp calls it."""
    held: set[str] = set()
    for name, _function in inspect.getmembers(ClientManager, inspect.isfunction):
        for node in ast.walk(_method(name)):
            if isinstance(node, ast.AsyncWith) and any(
                "_lifecycle_lock" in _calls(item) for item in node.items
            ):
                for statement in node.body:
                    held |= _calls(statement)
    held.add("_adopt_process_locked")  # its caller takes the lock by hand
    assert {"_disconnect_server_locked", "_begin_start", "_refresh_locked"} <= held
    reached = _reachable(held, frozenset({"_connect_all_unlocked"}))
    waits = {"_await_started", "_outlast_start", "_connect_singleflight"}
    assert reached & waits == set()
    unlocked = _calls(_method("_connect_all_unlocked"))
    assert unlocked & waits == {"_await_started"}


# --- a start that another request has ended ------------------------------------


async def test_a_start_ended_before_its_first_instruction_blocks_nobody(
    world: _Slow,
) -> None:
    """None of its code runs then, so nothing may depend on a start having
    cleaned up after itself."""
    manager = world.manager
    async with manager._lifecycle_lock:
        start = manager._begin_start(_config(), None)
        manager._end_start_now(start)
    await _finish(start.task)
    assert start.task.cancelled()
    await _start_over(world)
    assert world.spawned == []
    assert await manager.connect_server(_config()) == []
    assert world.spawned == ["a"]
    assert world.online()


async def test_a_disconnect_still_stops_the_client_a_start_would_have_replaced(
    world: _Slow,
) -> None:
    """The start was ended before it came to the crashed client's teardown."""
    manager = world.manager
    crashed = _register(manager)
    crashed.status.status = ServerStatusEnum.ERROR
    closing = world.teardowns["a"] = _Gate()
    closing.open.set()
    async with manager._lifecycle_lock:
        manager._begin_start(_config(), None)
        # Awaited here, not in a task of its own: the start has not run yet.
        assert (await manager._disconnect_server_locked("a", 0))[0]
    assert closing.entered.is_set()
    await _start_over(world)
    assert world.spawned == []
    assert world.gone()
    assert manager.is_lazy_server("a")


@contextlib.contextmanager
def _swallowing(world: _World, where: str) -> Iterator[_Gate]:
    """Something inside the start waits at the gate, and swallows the cancel
    that ends it: before the first attempt, in the spawn, or in the listings."""
    manager = world.manager
    gate = _Gate()

    async def swallow() -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await gate()

    if where == "attempt":
        real_attempt = manager._connect_server

        async def attempt(*args: Any) -> None:
            await swallow()
            await real_attempt(*args)

        changed = patch.object(manager, "_connect_server", new=attempt)
    elif where == "spawn":
        real_spawn = world._spawn

        async def spawn(command: str, *args: Any, **kwargs: Any) -> Any:
            await swallow()
            return await real_spawn(command, *args, **kwargs)

        # Not `spawn_owned`'s own handling of the cancel, which kills the child.
        changed = patch.object(manager_mod, "spawn_owned", new=lambda make: spawn("a"))
    else:

        async def listings(_managed: ManagedClient) -> dict[str, Any]:
            await swallow()
            return {"tools": [{"name": "t"}], "resources": None, "prompts": None}

        changed = patch.object(manager, "_fetch_server_listings", new=listings)
    with changed:
        yield gate


@pytest.mark.parametrize("where", ["attempt", "spawn", "listing"])
async def test_a_swallowed_cancel_does_not_bring_the_server_up(where: str) -> None:
    """A cancel that an inner layer swallows left the start running: it went
    on to register, index and publish the server that a disconnect had ended,
    or took the refusal for a failure to retry."""
    world = _World()
    manager = world.manager
    kill = MagicMock()
    with (
        _patched(world),
        patch.object(manager_mod, "_kill_process_tree_now", new=kill),
        _swallowing(world, where) as gate,
    ):
        async with manager._lifecycle_lock:
            start = manager._begin_start(_config(), None)
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        manager._end_start_now(start)
        await _finish(start.task)
        assert isinstance(start.task.exception(), _StartSuperseded)
        await _start_over(world)
        assert manager._clients == {}
        assert manager._tools == {}
        assert not manager.is_server_online("a")
        # One spawn at most, never a second attempt; and it was killed.
        assert world.spawned == ([] if where == "attempt" else ["a"])
        assert kill.called is (where != "attempt")


async def test_a_start_that_has_finished_is_not_ended(world: _Slow) -> None:
    """Ending it would kill a server that is online."""
    manager = world.manager
    async with manager._lifecycle_lock:
        start = manager._begin_start(_config(), None)
    await _finish(start.task)
    managed = world.online()
    manager._end_start_now(start)
    assert world.online() is managed is not None
    assert not start.superseded


async def test_a_start_ended_in_its_spawn_is_not_left_connecting(
    world: _Slow,
) -> None:
    manager = world.manager
    gate = world.spawns["a"] = _Gate()
    async with manager._lifecycle_lock:
        start = manager._begin_start(_config(), None)
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    manager._end_start_now(start)
    await _finish(start.task)
    status = manager.get_server_status("a")
    assert status is not None and status.status == ServerStatusEnum.ERROR


# --- a request that is cancelled, or overtaken, while a start is ending --------


async def test_a_disconnect_cancelled_before_the_lock_leaves_a_start_startable(
    world: _Slow,
) -> None:
    """The start had no client yet: what is left is what a disconnect of the
    running server would have left."""
    manager = world.manager
    connect = await world.park("retry")
    assert manager._clients == {}
    await world.cancelled_disconnect()
    await _finish(connect)
    assert connect.result() == [superseded_message("a")]
    assert manager.is_lazy_server("a")
    status = manager.get_server_status("a")
    assert status is not None and status.status == ServerStatusEnum.LAZY


async def test_a_cancelled_disconnect_does_not_bring_back_a_withdrawn_server(
    world: _Slow,
) -> None:
    """The start was ended before, by whoever withdrew the server, and is
    still unwinding. The second disconnect has nothing to record for it."""
    manager = world.manager
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        start = manager._live_start("a")
        assert start is not None
        manager._end_start_now(start)
        manager._servers.pop("a")
        await world.cancelled_disconnect()
        assert not start.task.done()
        assert not manager.is_lazy_server("a")
        assert manager.get_server_status("a") is None
        gate.open.set()
        await _finish(connect)
    assert not manager.is_lazy_server("a")


async def test_an_adoption_outranked_while_it_ends_a_start_is_refused(
    world: _Slow,
) -> None:
    """A disconnect asked for after the adoption, and cancelled, while the
    start that the adoption ended still unwinds. There was no client."""
    manager = world.manager
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        adopted = _process()
        adoption = await world.waiting(
            lambda: manager.adopt_process("a", adopted, _config())
        )
        assert manager._clients == {}
        await world.cancelled_disconnect()
        gate.open.set()
        await _finish(adoption, connect)
    assert isinstance(adoption.exception(), _StartSuperseded)
    assert world.gone()
    assert manager._clients == {}


async def test_a_shutdown_cancelled_while_a_start_ends_kills_the_running_servers(
    world: _Slow,
) -> None:
    """They are not listed for the shutdown before the starts are over."""
    manager = world.manager
    await world.start(_config("b"))
    running = world.online("b")
    assert running is not None
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        shutdown = await world.waiting(manager.disconnect_all)
        killed = world.kill.call_args_list
        assert running.process not in [kill.args[0] for kill in killed]
        shutdown.cancel()
        await _finish(shutdown)
        assert running.process in [kill.args[0] for kill in killed]
        gate.open.set()
        await _finish(connect)
    assert shutdown.cancelled()
    assert manager._clients == {}


async def test_a_disconnect_cancelled_as_a_start_ends_kills_the_client_before_it(
    world: _Slow,
) -> None:
    """The crashed client that the start had come to replace, and had not
    reached yet."""
    manager = world.manager
    crashed = _register(manager)
    crashed.status.status = ServerStatusEnum.ERROR
    holding = _Gate()

    async def connect(*_args: Any) -> None:
        while not holding.open.is_set():
            with contextlib.suppress(asyncio.CancelledError):
                await holding()

    with patch.object(manager, "_connect_with_retry", new=connect):
        starting = asyncio.ensure_future(manager.connect_server(_config()))
        try:
            await asyncio.wait_for(holding.entered.wait(), _HANG_GUARD_S)
            disconnect = await world.waiting(
                lambda: manager.disconnect_server("a", force=True)
            )
            assert not world.kill.called
            disconnect.cancel()
            await _finish(disconnect)
            assert [kill.args[0] for kill in world.kill.call_args_list] == [
                crashed.process
            ]
            assert manager._clients == {}
        finally:
            holding.open.set()
        await _finish(starting)
    assert disconnect.cancelled()
    assert manager.is_lazy_server("a")


async def test_a_tool_call_behind_an_ended_start_is_told_so(world: _Slow) -> None:
    """The server is from the manifest and starts eagerly, so it was never
    registered for first use: the call saw only the start it waited for. It is
    to be retried, not told that the server failed."""
    manager = world.manager
    config = ResolvedServerConfig(
        name="a",
        source="manifest",
        config=LocalMcpServerConfig(command="a", args=[]),
    )
    connect = await world.park("retry", lambda: manager.connect_server(config))
    assert not manager.is_lazy_server("a")
    call = await world.waiting(lambda: manager.ensure_connected("a", check=AsyncMock()))
    assert (await _guarded(manager.disconnect_server("a", force=True)))[0]
    await _finish(connect, call)
    assert not manager.is_lazy_server("a")
    failure = call.exception()
    assert isinstance(failure, StartOvertakenError)
    assert str(failure) == superseded_message("a")


async def test_a_disconnect_of_a_withdrawn_lazy_start_registers_nothing(
    world: _Slow,
) -> None:
    """Whoever withdrew the server took its registration. The start still
    runs, and the disconnect that ends it must not put that back."""
    manager = world.manager
    manager.register_lazy_configs([_config()])
    with _stubborn(world) as gate:
        call = asyncio.ensure_future(manager.ensure_connected("a"))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        manager._lazy_configs.pop("a")
        disconnect = await world.waiting(
            lambda: manager.disconnect_server("a", force=True)
        )
        gate.open.set()
        await _finish(disconnect, call)
    assert disconnect.result()[0]
    assert call.result() is False
    assert not manager.is_lazy_server("a")
    assert world.gone()


# --- which starts a refresh ends ----------------------------------------------


async def test_only_a_start_that_goes_on_is_listed_as_starting(world: _Slow) -> None:
    """Not one that was ended and still unwinds, nor one that is over and has
    not been dropped yet."""
    manager = world.manager
    with _stubborn(world) as gate:
        connect = asyncio.ensure_future(manager.connect_server(_config()))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        assert manager.get_starting_configs() == {"a": _config()}
        start = manager._live_start("a")
        assert start is not None
        manager._end_start_now(start)
        assert not start.task.done()
        assert manager.get_starting_configs() == {}
        gate.open.set()
        await _finish(connect)
    start.superseded = False
    manager._start_by_task[start.task] = start
    assert manager.get_starting_configs() == {}


async def test_a_refresh_leaves_a_start_whose_key_cannot_be_looked_up_now(
    world: _Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """As it leaves a running server: a store problem is not a removed key."""
    connect = await world.park("retry")
    unreadable = _config().model_copy(
        update={"credential_unavailable": "store_unreadable"}
    )
    tools = _gateway(world, monkeypatch, unreadable)
    await _guarded(tools.refresh({}))
    assert not connect.done()
    world.backoff.open.set()
    await _finish(connect)
    assert connect.result() == []
    assert world.online("a")


async def test_a_refresh_stops_a_starting_server_with_a_client_once(
    world: _Slow, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It is listed as connected and as starting."""
    manager = world.manager
    connect = await world.park(
        "listing", lambda: manager.connect_server(_config("a", "old"))
    )
    world.unpark()
    assert "a" in manager.get_connected_configs()
    assert "a" in manager.get_starting_configs()
    stops: list[str] = []
    real = manager.disconnect_server

    async def disconnect(name: str, **kwargs: Any) -> Any:
        stops.append(name)
        return await real(name, **kwargs)

    tools = _gateway(world, monkeypatch, _config("a", "new"))
    with patch.object(manager, "disconnect_server", new=disconnect):
        assert (await _guarded(tools.refresh({}))).ok
    await _finish(connect)
    assert stops == ["a"]


async def test_a_connect_whose_server_was_stopped_again_keeps_its_registration(
    world: _Slow,
) -> None:
    """Stopped as its start ended, before the connect ran again: it stays
    registered for first use, as after any disconnect."""
    manager = world.manager
    connect = await world.park("listing")
    start = manager._live_start("a")
    assert start is not None

    def stop(_done: Any) -> None:
        managed = world.online()
        assert managed is not None
        manager._abandon_client_io("a", managed)
        manager._forget_disconnected("a", managed.config)

    start.task.add_done_callback(stop)
    world.listings["a"].open.set()
    await _finish(connect)
    assert world.gone("a")
    assert manager.is_lazy_server("a")
