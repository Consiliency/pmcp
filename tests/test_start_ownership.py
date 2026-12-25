"""A start owns its server's name until it ends, and holds no lock while it
runs (Consiliency/pmcp#233 P-02): one slow server delays no other.

Nothing here measures time: every wait is for a state, and every ``timeout``
is a hang guard. "While ``a`` is parked" means that the gate ``a`` waits at is
still closed when the assertion runs."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Iterator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from pmcp.client import manager as manager_mod
from pmcp.client.manager import ManagedClient, _StartSuperseded
from pmcp.types import ServerStatusEnum
from tests._timing import eventually
from tests.test_lifecycle_supersession import (
    _HANG_GUARD_S,
    _config,
    _finish,
    _Gate,
    _patched,
    _World,
)


@pytest.fixture
def world() -> Iterator[_World]:
    made = _World()
    with _patched(made):
        yield made


async def _start_over(world: _World) -> None:
    """Until no start is registered any more."""
    await eventually(
        lambda: world.manager._connect_tasks == {} == world.manager._start_by_task,
        message="a start was left registered",
    )


# --- a start that another request has ended ------------------------------------


async def test_a_start_ended_before_its_first_instruction_blocks_nobody(
    world: _World,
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


async def test_a_start_that_has_finished_is_not_ended(world: _World) -> None:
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
    world: _World,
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
