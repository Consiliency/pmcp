"""Tests for lazy-start server semantics (Phase 2)."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.client.manager import TaskReply
from pmcp.types import (
    LocalMcpServerConfig,
    McpTaskInfo,
    ResolvedServerConfig,
    ServerStatusEnum,
)


class TestServerStatusEnumLazy:
    """Test ServerStatusEnum.LAZY value exists."""

    def test_lazy_status_exists(self) -> None:
        """ServerStatusEnum should have LAZY value."""
        assert hasattr(ServerStatusEnum, "LAZY")
        assert ServerStatusEnum.LAZY.value == "lazy"

    def test_lazy_is_distinct_from_offline(self) -> None:
        """LAZY should be distinct from OFFLINE."""
        assert ServerStatusEnum.LAZY != ServerStatusEnum.OFFLINE

    def test_lazy_is_distinct_from_error(self) -> None:
        """LAZY should be distinct from ERROR."""
        assert ServerStatusEnum.LAZY != ServerStatusEnum.ERROR


class TestClientManagerLazyConfigs:
    """Test ClientManager lazy config registration."""

    def test_register_lazy_configs_stores_configs(self) -> None:
        """register_lazy_configs() should store configs in _lazy_configs."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="test-server",
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["hello"]),
        )

        manager.register_lazy_configs([config])

        assert "test-server" in manager._lazy_configs
        assert manager._lazy_configs["test-server"] == config

    def test_register_lazy_configs_creates_lazy_status(self) -> None:
        """register_lazy_configs() should create LAZY status entry."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="test-server",
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["hello"]),
        )

        manager.register_lazy_configs([config])

        assert "test-server" in manager._servers
        assert manager._servers["test-server"].status == ServerStatusEnum.LAZY

    def test_register_lazy_configs_skips_already_connected(self) -> None:
        """register_lazy_configs() should skip servers that are already connected."""
        from pmcp.client.manager import ClientManager
        from pmcp.types import ServerStatus

        manager = ClientManager()
        # Simulate already connected server
        manager._clients["test-server"] = MagicMock()
        manager._servers["test-server"] = ServerStatus(
            name="test-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=5,
        )

        config = ResolvedServerConfig(
            name="test-server",
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["hello"]),
        )

        manager.register_lazy_configs([config])

        # Should NOT be in lazy configs since already connected
        assert "test-server" not in manager._lazy_configs
        # Status should remain ONLINE
        assert manager._servers["test-server"].status == ServerStatusEnum.ONLINE

    def test_is_lazy_server_returns_true_for_lazy(self) -> None:
        """is_lazy_server() should return True for registered lazy servers."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="test-server",
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["hello"]),
        )

        manager.register_lazy_configs([config])

        assert manager.is_lazy_server("test-server") is True
        assert manager.is_lazy_server("other-server") is False

    def test_get_lazy_server_names(self) -> None:
        """get_lazy_server_names() should return list of lazy server names."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        configs = [
            ResolvedServerConfig(
                name="server-a",
                source="project",
                config=LocalMcpServerConfig(command="echo"),
            ),
            ResolvedServerConfig(
                name="server-b",
                source="user",
                config=LocalMcpServerConfig(command="echo"),
            ),
        ]

        manager.register_lazy_configs(configs)

        names = manager.get_lazy_server_names()
        assert set(names) == {"server-a", "server-b"}


class TestEnsureConnected:
    """Test ClientManager.ensure_connected() method."""

    @pytest.mark.asyncio
    async def test_returns_true_if_already_online(self) -> None:
        """ensure_connected() should return True if server is already online."""
        from pmcp.client.manager import ClientManager
        from pmcp.types import ServerStatus

        manager = ClientManager()
        # Simulate already connected server
        manager._servers["test-server"] = ServerStatus(
            name="test-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=5,
        )

        result = await manager.ensure_connected("test-server")

        assert result is True

    @pytest.mark.asyncio
    async def test_triggers_connection_for_lazy_server(self) -> None:
        """ensure_connected() should trigger connection for lazy servers."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="lazy-server",
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["hello"]),
        )
        manager.register_lazy_configs([config])

        async def mock_connect_impl(cfg):
            # Simulate successful connection by setting status to ONLINE
            manager._servers["lazy-server"].status = ServerStatusEnum.ONLINE

        with patch.object(
            manager, "_connect_with_retry", new_callable=AsyncMock
        ) as mock_connect:
            mock_connect.side_effect = mock_connect_impl

            result = await manager.ensure_connected("lazy-server")

        assert result is True
        mock_connect.assert_called_once_with(config)
        # Should be removed from lazy configs after success
        assert "lazy-server" not in manager._lazy_configs

    @pytest.mark.asyncio
    async def test_returns_false_on_connection_failure(self) -> None:
        """ensure_connected() should return False if connection fails."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="lazy-server",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([config])

        with patch.object(
            manager, "_connect_with_retry", new_callable=AsyncMock
        ) as mock_connect:
            mock_connect.side_effect = Exception("Connection failed")

            result = await manager.ensure_connected("lazy-server")

        assert result is False
        # Status should be ERROR
        assert manager._servers["lazy-server"].status == ServerStatusEnum.ERROR

    @pytest.mark.asyncio
    async def test_raises_for_unknown_server(self) -> None:
        """ensure_connected() should raise ValueError for unknown servers."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()

        with pytest.raises(ValueError, match="Unknown server"):
            await manager.ensure_connected("nonexistent-server")

    @pytest.mark.asyncio
    async def test_returns_false_for_offline_non_lazy_server(self) -> None:
        """ensure_connected() should return False for offline (non-lazy) servers."""
        from pmcp.client.manager import ClientManager
        from pmcp.types import ServerStatus

        manager = ClientManager()
        # Server exists but is offline (was connected before)
        manager._servers["offline-server"] = ServerStatus(
            name="offline-server",
            status=ServerStatusEnum.OFFLINE,
            tool_count=0,
        )

        result = await manager.ensure_connected("offline-server")

        assert result is False

    @pytest.mark.asyncio
    async def test_concurrent_lazy_start_is_single_flight(self) -> None:
        """Concurrent ensure_connected calls should trigger one lazy connect."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="lazy-server",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([config])
        started = asyncio.Event()
        release = asyncio.Event()

        async def mock_connect_impl(cfg: ResolvedServerConfig) -> None:
            started.set()
            await release.wait()
            manager._servers[cfg.name].status = ServerStatusEnum.ONLINE

        with patch.object(
            manager, "_connect_with_retry", new_callable=AsyncMock
        ) as mock_connect:
            mock_connect.side_effect = mock_connect_impl
            calls = [
                asyncio.create_task(manager.ensure_connected("lazy-server"))
                for _ in range(5)
            ]
            await started.wait()
            release.set()
            results = await asyncio.gather(*calls)

        assert results == [True, True, True, True, True]
        mock_connect.assert_awaited_once_with(config)
        assert "lazy-server" not in manager._lazy_configs

    @pytest.mark.asyncio
    async def test_concurrent_lazy_start_failure_is_single_flight(self) -> None:
        """Concurrent lazy failures should share one failed connection attempt."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="lazy-server",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([config])
        started = asyncio.Event()
        release = asyncio.Event()

        async def mock_connect_impl(cfg: ResolvedServerConfig) -> None:
            started.set()
            await release.wait()
            raise RuntimeError("Connection failed")

        with patch.object(
            manager, "_connect_with_retry", new_callable=AsyncMock
        ) as mock_connect:
            mock_connect.side_effect = mock_connect_impl
            calls = [
                asyncio.create_task(manager.ensure_connected("lazy-server"))
                for _ in range(3)
            ]
            await started.wait()
            release.set()
            results = await asyncio.gather(*calls)

        assert results == [False, False, False]
        mock_connect.assert_awaited_once_with(config)
        assert manager._servers["lazy-server"].status == ServerStatusEnum.ERROR

    @pytest.mark.asyncio
    async def test_successful_lazy_start_removes_config_once(self) -> None:
        """After a successful lazy start, later ensure_connected returns online."""
        from pmcp.client.manager import ClientManager

        manager = ClientManager()
        config = ResolvedServerConfig(
            name="lazy-server",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([config])

        async def mock_connect_impl(cfg: ResolvedServerConfig) -> None:
            manager._servers[cfg.name].status = ServerStatusEnum.ONLINE

        with patch.object(
            manager, "_connect_with_retry", new_callable=AsyncMock
        ) as mock_connect:
            mock_connect.side_effect = mock_connect_impl

            assert await manager.ensure_connected("lazy-server") is True
            assert await manager.ensure_connected("lazy-server") is True

        mock_connect.assert_awaited_once_with(config)
        assert "lazy-server" not in manager._lazy_configs


def _lazy_manager(name: str = "lazy-server"):  # type: ignore[no-untyped-def]
    """A real manager with one lazy server, and that server's config."""
    from pmcp.client.manager import ClientManager

    manager = ClientManager()
    config = ResolvedServerConfig(
        name=name,
        source="project",
        config=LocalMcpServerConfig(command="echo"),
    )
    manager.register_lazy_configs([config])
    return manager, config


class _PendingStart:
    """A start that waits for the test: how often it began, and whether it
    was cancelled. Stands in for `_connect_with_retry`."""

    def __init__(self, manager, *, fail: bool = False) -> None:  # type: ignore[no-untyped-def]
        self.manager = manager
        self.fail = fail
        self.began = asyncio.Event()
        self.release = asyncio.Event()
        self.starts = 0
        self.cancelled = 0
        self.finished = 0

    async def __call__(self, cfg: ResolvedServerConfig, *secrets: object) -> None:
        self.starts += 1
        self.began.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        self.finished += 1
        if self.fail:
            raise RuntimeError("Connection failed")
        self.manager._servers[cfg.name].status = ServerStatusEnum.ONLINE


async def _until(predicate, message: str) -> None:  # type: ignore[no-untyped-def]
    from tests._timing import eventually

    await eventually(predicate, timeout=30.0, message=message)


def _parked(task: "asyncio.Task[object]"):  # type: ignore[no-untyped-def]
    """A predicate: ``task`` has waited on the same await for ten turns."""
    seen: list[object] = []

    def parked() -> bool:
        seen.append(getattr(task, "_fut_waiter", None))
        last = seen[-10:]
        return len(last) == 10 and last[0] is not None and len(set(last)) == 1

    return parked


def _waiting(task: "asyncio.Task[object]") -> bool:
    """Whether ``task`` is parked on an await (so cancelling it now cancels
    that await, not a task that has not run yet)."""
    return getattr(task, "_fut_waiter", None) is not None


class TestSharedLazyStartIsNotOwnedByAWaiter:
    """One lazy start is shared by every caller waiting for that server, so
    no caller may own it (Consiliency/pmcp#491, PR 515 round 2 F1): a waiter
    that is cancelled -- at its HTTP request's cap, by its client -- leaves
    the start running for the others.

    When EVERY waiter has gone the start still finishes: it is bounded by its
    own startup timeout and retry policy, it stays a tracked background task
    of its server (so a disconnect or shutdown cancels it), and it records
    its own outcome."""

    @pytest.mark.asyncio
    async def test_a_cancelled_waiter_does_not_cancel_the_shared_start(self) -> None:
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            leaving = asyncio.create_task(manager.ensure_connected("lazy-server"))
            staying = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await start.began.wait()
            await _until(
                lambda: _waiting(leaving) and _waiting(staying),
                "the waiters never waited",
            )
            leaving.cancel()
            with pytest.raises(asyncio.CancelledError):
                await leaving
            # The start is still the one in flight, and nobody cancelled it.
            assert (start.starts, start.cancelled) == (1, 0)
            assert "lazy-server" in manager._lazy_starts
            assert not staying.done()
            # No second start while one is live: a new caller joins it.
            joining = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await _until(lambda: _waiting(joining), "the new caller never waited")
            assert start.starts == 1
            start.release.set()
            assert await asyncio.wait_for(staying, 30.0) is True
            assert await asyncio.wait_for(joining, 30.0) is True
        assert (start.starts, start.cancelled, start.finished) == (1, 0, 1)
        assert manager._connect_tasks == {} and manager._lazy_starts == {}
        assert "lazy-server" not in manager._lazy_configs

    @pytest.mark.asyncio
    @pytest.mark.parametrize("fail", [False, True], ids=["succeeds", "fails"])
    async def test_a_start_whose_every_waiter_left_still_finishes(
        self, fail: bool
    ) -> None:
        """The decision for "every waiter is gone": the start may finish. It
        is not cancelled, records its own outcome (nobody is left to), drops
        its own registry entry, and until then is still a background task of
        its server that a disconnect or shutdown cancels."""
        import gc

        manager, config = _lazy_manager()
        start = _PendingStart(manager, fail=fail)
        unretrieved: list[dict[str, object]] = []
        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: unretrieved.append(context))
        try:
            with patch.object(manager, "_connect_with_retry", new=start):
                # Held in a list so the test can let go of both tasks below.
                tasks = [asyncio.create_task(manager.ensure_connected("lazy-server"))]
                await start.began.wait()
                await _until(lambda: _waiting(tasks[0]), "the waiter never waited")
                tasks[0].cancel()
                with pytest.raises(asyncio.CancelledError):
                    await tasks[0]
                assert (start.starts, start.cancelled) == (1, 0)
                tasks.append(manager._lazy_starts["lazy-server"])
                # Not out of reach: teardown still finds it.
                assert tasks[1] in manager._background_tasks_for(
                    server_name="lazy-server"
                )
                start.release.set()
                await _until(lambda: tasks[1].done(), "the start never finished")
                await _until(
                    lambda: manager._connect_tasks == {} and manager._lazy_starts == {},
                    "the finished start was left registered",
                )
                if fail:
                    status = manager._servers["lazy-server"]
                    assert status.status == ServerStatusEnum.ERROR
                    assert "Connection failed" in (status.last_error or "")
                    # Nothing is stranded: the next caller starts again.
                    start.fail = False
                    assert await manager.ensure_connected("lazy-server") is True
                    assert start.starts == 2
                else:
                    assert manager.is_server_online("lazy-server")
                    assert "lazy-server" not in manager._lazy_configs
                    assert await manager.ensure_connected("lazy-server") is True
                    assert start.starts == 1
            tasks.clear()
            gc.collect()
            await asyncio.sleep(0)
        finally:
            loop.set_exception_handler(previous)
        # The failed start's exception was retrieved, not left for the loop
        # to report when the task is collected.
        assert unretrieved == []

    @pytest.mark.asyncio
    async def test_level_cancellation_does_not_strand_a_finished_start(self) -> None:
        """A waiter inside a cancelled anyio scope is cancelled again at every
        await, so cleanup that has to await (a lock) never runs there. The
        registry entry must not depend on it: once the start is over a new
        caller starts a new one instead of meeting the dead task forever."""
        import anyio

        manager, config = _lazy_manager()
        start = _PendingStart(manager, fail=True)
        with patch.object(manager, "_connect_with_retry", new=start):
            with anyio.move_on_after(0.05) as scope:
                await manager.ensure_connected("lazy-server")
            assert scope.cancelled_caught
            assert (start.starts, start.cancelled) == (1, 0)
            start.release.set()
            await _until(
                lambda: manager._connect_tasks == {} and manager._lazy_starts == {},
                "the finished start was left registered",
            )
            start.fail = False
            assert await manager.ensure_connected("lazy-server") is True
        assert start.starts == 2

    @pytest.mark.asyncio
    async def test_a_start_cancelled_by_teardown_is_a_failed_start_for_its_waiter(
        self,
    ) -> None:
        """When the start itself is cancelled (its server is disconnected, the
        manager shuts down) a waiter that was not cancelled gets "not
        connected". It must not get a `CancelledError` of its own: inside a
        request handler that ends the whole session's task group."""
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await start.began.wait()
            await _until(lambda: _waiting(waiter), "the waiter never waited")
            manager._lazy_starts["lazy-server"].cancel()
            assert await asyncio.wait_for(waiter, 30.0) is False
        assert (start.starts, start.cancelled) == (1, 1)
        await _until(
            lambda: manager._connect_tasks == {} and manager._lazy_starts == {},
            "the cancelled start was left registered",
        )

    @pytest.mark.asyncio
    async def test_a_cancelled_joiner_of_a_singleflight_connect_leaves_it_running(
        self,
    ) -> None:
        """`_connect_singleflight`: the caller that created the start owns it
        (its cancellation is the start's, as a disconnect relies on); a
        caller that joined one does not."""
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            owner = asyncio.create_task(manager._connect_singleflight(config))
            await start.began.wait()
            joiner = asyncio.create_task(manager._connect_singleflight(config))
            await _until(lambda: _waiting(joiner), "the joiner never waited")
            joiner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await joiner
            assert (start.starts, start.cancelled) == (1, 0)
            assert not owner.done()
            start.release.set()
            await asyncio.wait_for(owner, 30.0)
        assert (start.starts, start.cancelled, start.finished) == (1, 0, 1)
        assert manager._connect_tasks == {}

    @pytest.mark.asyncio
    async def test_the_owner_of_a_singleflight_connect_still_cancels_it(self) -> None:
        """Unchanged: cancelling the caller that created the start cancels the
        start, and the entry is gone once the start has unwound."""
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            owner = asyncio.create_task(manager._connect_singleflight(config))
            await start.began.wait()
            await _until(lambda: _waiting(owner), "the owner never waited")
            owner.cancel()
            with pytest.raises(asyncio.CancelledError):
                await owner
            await _until(
                lambda: manager._connect_tasks == {},
                "the cancelled start was left registered",
            )
        assert (start.starts, start.cancelled) == (1, 1)


#: Hang guard for the lifecycle-lock tests below; never an assertion. A
#: deadlock shows as this guard expiring.
_LOCK_HANG_GUARD_S = 10.0


def _lock_waiters(manager) -> int:  # type: ignore[no-untyped-def]
    """How many callers are queued for the lifecycle lock."""
    return len(getattr(manager._lifecycle_lock, "_waiters", None) or ())


class _CountedStart:
    """Stands in for `_connect_with_retry`: connects after one loop pass,
    counts how many starts ran at once, and fails its first ``failing``
    calls. Tolerates a status entry that a teardown removed."""

    def __init__(self, manager, *, failing: int = 0) -> None:  # type: ignore[no-untyped-def]
        self.manager = manager
        self.failing = failing
        self.gate: asyncio.Event | None = None
        self.began = asyncio.Event()
        self.starts = 0
        self.live = 0
        self.most_live = 0
        self.configs: list[ResolvedServerConfig] = []
        #: Called as each start begins, inside the caller that connects.
        self.on_start: Callable[[], object] | None = None

    async def __call__(self, cfg: ResolvedServerConfig, *secrets: object) -> None:
        from pmcp.types import ServerStatus

        self.starts += 1
        if self.on_start is not None:
            self.on_start()
        self.configs.append(cfg)
        self.live += 1
        self.most_live = max(self.most_live, self.live)
        self.began.set()
        try:
            if self.gate is not None:
                await self.gate.wait()
            else:
                await asyncio.sleep(0)
            if self.starts <= self.failing:
                raise RuntimeError("Connection failed")
            status = self.manager._servers.setdefault(
                cfg.name,
                ServerStatus(name=cfg.name, status=ServerStatusEnum.LAZY, tool_count=0),
            )
            status.status = ServerStatusEnum.ONLINE
        finally:
            self.live -= 1


async def _settle(*tasks: "asyncio.Task[object]") -> None:
    """Wait for ``tasks`` within the hang guard; cancel what is left, so a
    deadlock fails its test instead of holding the lock for the next one."""
    done, pending = await asyncio.wait(tasks, timeout=_LOCK_HANG_GUARD_S)
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.wait(pending, timeout=_LOCK_HANG_GUARD_S)
    assert not pending, f"{len(pending)} caller(s) never finished: a deadlock"


def _queued_start(manager, name: str = "lazy-server"):  # type: ignore[no-untyped-def]
    """``name``'s lazy start, if it is parked in the lifecycle lock's queue:
    registered, not yet run, and not the task that holds the lock."""
    task = manager._lazy_starts.get(name)
    return task if _queued_for_the_lock(manager, task) else None


def _queued_for_the_lock(manager, task) -> bool:  # type: ignore[no-untyped-def]
    waiter = getattr(task, "_fut_waiter", None)
    waiters = getattr(manager._lifecycle_lock, "_waiters", None) or ()
    return waiter is not None and any(waiter is queued for queued in waiters)


def _observing(manager, method: str, seen: list):  # type: ignore[no-untyped-def,type-arg]
    """Patch ``manager.<method>`` -- one that runs with the lifecycle lock
    held -- to record first, from inside the lock holder, the lazy start that
    is queued behind it (or ``None``)."""
    real = getattr(manager, method)

    async def observed(*args: object, **kwargs: object) -> object:
        seen.append(_queued_start(manager))
        return await real(*args, **kwargs)

    return patch.object(manager, method, new=observed)


async def _queue_behind(manager, holder, *, holder_first: bool = False):  # type: ignore[no-untyped-def]
    """Run an `ensure_connected` for the lazy server and ``holder()`` so that
    the lazy start is queued for the lifecycle lock BEHIND the holder: the
    holder then runs with the lock held while that start waits. Returns the
    two finished tasks, ``(lazy, holder)``.

    `ensure_connected` takes the lock once to register its start, and the
    start queues again, at the back. So a holder that takes the lock once is
    queued second; one that takes it twice (`refresh`: once to validate, once
    to tear down and connect) is queued first. The order is the lock's own
    queue, never a sleep; each test asserts it from inside its holder."""

    def lazy_start() -> object:
        return manager.ensure_connected("lazy-server")

    calls = [holder, lazy_start] if holder_first else [lazy_start, holder]
    tasks: list[asyncio.Task[object]] = []
    await manager._lifecycle_lock.acquire()
    try:
        for call in calls:
            tasks.append(asyncio.create_task(call()))
            await _until(
                lambda: _lock_waiters(manager) == len(tasks),
                "a caller never queued for the lock",
            )
    finally:
        manager._lifecycle_lock.release()
    await _settle(*tasks)
    if holder_first:
        tasks.reverse()
    return tasks[0], tasks[1]


def _held_online_server(manager):  # type: ignore[no-untyped-def]
    """A second server, ``kept``: online, and its references cannot be
    resolved, so a `refresh` holds it and keeps it running (its ``keep`` set
    is then not empty). Returns its config and the patch that fails its
    resolution."""
    from pmcp.credential_state import STORE_UNREADABLE, CredentialUnavailableError
    from pmcp.types import ServerStatus

    kept = ResolvedServerConfig(
        name="kept",
        source="project",
        config=LocalMcpServerConfig(command="echo"),
    )
    manager._servers["kept"] = ServerStatus(
        name="kept", status=ServerStatusEnum.ONLINE, tool_count=0
    )
    real = manager.prepare_spawn

    async def prepare(config: ResolvedServerConfig) -> object:
        if config.name == "kept":
            raise CredentialUnavailableError(STORE_UNREADABLE)
        return await real(config)

    return kept, patch.object(manager, "prepare_spawn", new=prepare)


class TestALockHolderNeverWaitsOnALazyStart:
    """A lazy start takes the lifecycle lock itself, so a caller that holds
    that lock must never wait for one (Consiliency/pmcp#491, PR 515 round 3
    G1): `connect_server`, `connect_all`, `refresh` and the reconnect loop
    all connect with the lock held. Each is queued for the lock so that it
    runs with the lazy start of an `ensure_connected` queued behind it.

    The order is fixed by the lock's own queue, never by a sleep, and each
    case asserts it from inside its lock holder (round 4 H2)."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("path", "joined"),
        [
            ("connect_server", True),
            ("connect_all", True),
            ("reconnect", True),
            # A refresh tears down before it connects, and that cancels the
            # queued start: to its waiter a start cancelled by a teardown
            # did not connect. The refresh then connects the server itself.
            ("refresh", False),
            ("refresh_keeping", False),
        ],
        ids=[
            "connect_server",
            "connect_all",
            "reconnect",
            "refresh",
            "refresh_keeping",
        ],
    )
    async def test_a_lazy_start_queued_behind_a_lock_holder_does_not_deadlock(
        self, path: str, joined: bool
    ) -> None:
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        real_sleep = asyncio.sleep
        # What each lock holder saw, with the lock held: the lazy start
        # queued behind it (or None).
        seen: list[asyncio.Task[None] | None] = []
        start.on_start = lambda: seen.append(_queued_start(manager))

        async def no_backoff(delay: float, *args: object) -> None:
            # The reconnect loop's 5-second back-off, and nothing else.
            await real_sleep(0 if delay >= 5.0 else delay)

        refreshed = [config]
        patches: list[contextlib.AbstractContextManager[object]] = [
            patch.object(manager, "_connect_with_retry", new=start),
            patch("asyncio.sleep", new=no_backoff),
        ]
        if path.startswith("refresh"):
            # Observed where the refresh takes the lock to tear down and
            # connect: by the time it connects it has cancelled the start.
            start.on_start = None
            patches.append(_observing(manager, "_refresh_locked", seen))
        if path == "refresh_keeping":
            # The teardown that keeps a held server (`keep` is not empty).
            kept, unresolvable = _held_online_server(manager)
            refreshed = [kept, config]
            patches.append(unresolvable)

        def other() -> object:
            if path == "connect_server":
                return manager.connect_server(config)
            if path == "connect_all":
                return manager.connect_all([config])
            if path.startswith("refresh"):
                return manager.refresh(refreshed)
            return manager._reconnect_loop(config.name, config)

        with contextlib.ExitStack() as stack:
            for patched in patches:
                stack.enter_context(patched)
            lazy, holder = await _queue_behind(
                manager, other, holder_first=path.startswith("refresh")
            )
        # The holder ran, with the lock held, while the lazy start was still
        # queued for it: the order in which waiting for that start deadlocks.
        (queued,) = seen
        assert queued is not None, f"the lazy start was not queued behind {path}"
        assert lazy.result() is joined
        assert queued.cancelled() is not joined
        if path == "refresh_keeping":
            (held_error,) = holder.result()
            assert "kept" in held_error and "store_unreadable" in held_error
            assert manager.is_server_online("kept")
        else:
            assert holder.result() in ([], None)
        assert manager.is_server_online("lazy-server")
        # Online, so no longer registered for lazy start -- on every path,
        # a refresh that keeps a held server included (round 5 I3).
        assert "lazy-server" not in manager._lazy_configs
        # One connect for the server, and so never two at once.
        assert (start.starts, start.most_live) == (1, 1)
        assert manager._connect_tasks == {} and manager._lazy_starts == {}
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    async def test_a_refresh_that_tears_down_a_queued_lazy_start_finishes(
        self,
    ) -> None:
        """The other order for `refresh`: its teardown runs with the lazy
        start queued behind it. The teardown cancels that start (unchanged:
        to its waiter a start cancelled by a teardown did not connect), and
        the refresh then connects the server itself."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            await manager._lifecycle_lock.acquire()
            try:
                refreshing = asyncio.create_task(manager.refresh([config]))
                await _until(
                    lambda: _lock_waiters(manager) == 1,
                    "refresh never queued for the lock",
                )
                lazy = asyncio.create_task(manager.ensure_connected("lazy-server"))
                await _until(
                    lambda: _lock_waiters(manager) == 2,
                    "ensure_connected never queued for the lock",
                )
            finally:
                manager._lifecycle_lock.release()
            await _settle(lazy, refreshing)
        assert refreshing.result() == []
        assert lazy.result() is False
        assert manager.is_server_online("lazy-server")
        assert (start.starts, start.most_live) == (1, 1)
        assert manager._connect_tasks == {} and manager._lazy_starts == {}

    @pytest.mark.asyncio
    async def test_a_failed_start_is_not_joined_by_the_next_lock_holder(self) -> None:
        """G3. A lazy start that failed has released the lock before its
        done-callback runs, so the caller it wakes found the dead task still
        registered, joined it, and reported its failure without trying. The
        start now drops its own entry before it ends, and a finished entry is
        never joined. The start holds no lock while it runs, so the test
        takes it, and gives it up in the last step of the failing start."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager, failing=1)
        start.gate = asyncio.Event()
        real_start = manager._connect_with_lifecycle_lock

        async def start_then_release(*args: object) -> None:
            try:
                await real_start(*args)  # type: ignore[arg-type]
            except RuntimeError:
                manager._lifecycle_lock.release()
                raise

        with (
            patch.object(manager, "_connect_with_retry", new=start),
            patch.object(
                manager, "_connect_with_lifecycle_lock", new=start_then_release
            ),
        ):
            first = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(start.began.wait(), _LOCK_HANG_GUARD_S)
            await manager._lifecycle_lock.acquire()
            second = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await _until(
                lambda: _lock_waiters(manager) == 1,
                "the second caller never queued for the lock",
            )
            start.gate.set()
            await _settle(first, second)
        assert first.result() is False
        assert second.result() is True
        assert (start.starts, start.most_live) == (2, 1)
        assert manager.is_server_online("lazy-server")
        assert manager._connect_tasks == {} and manager._lazy_starts == {}

    @pytest.mark.asyncio
    async def test_a_finished_singleflight_entry_is_not_joined(self) -> None:
        """G3, for `_connect_singleflight`: an entry whose task is over is
        not a start in flight. A caller that meets one starts its own
        instead of taking the dead task's outcome."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)

        async def failed() -> None:
            raise RuntimeError("an earlier start failed")

        dead = asyncio.create_task(failed())
        await asyncio.wait({dead})
        dead.exception()
        manager._connect_tasks[config.name] = dead
        with patch.object(manager, "_connect_with_retry", new=start):
            await asyncio.wait_for(
                manager._connect_singleflight(config), _LOCK_HANG_GUARD_S
            )
        assert start.starts == 1
        assert manager.is_server_online("lazy-server")
        assert manager._connect_tasks == {}

    @pytest.mark.asyncio
    async def test_a_failed_start_does_not_overwrite_a_later_connect(self) -> None:
        """G3. The lazy start records its own failure, under the lock. Its
        waiter used to record it a second time after the wait, by when
        another caller may have connected the server: ONLINE became ERROR
        with the server running."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager, failing=1)
        start.gate = asyncio.Event()
        with patch.object(manager, "_connect_with_retry", new=start):
            lazy = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(start.began.wait(), _LOCK_HANG_GUARD_S)
            connecting = asyncio.create_task(manager.connect_server(config))
            # It waits for the lazy start itself, which holds no lock.
            await _until(_parked(connecting), "connect_server never waited")
            assert _lock_waiters(manager) == 0
            start.gate.set()
            await _settle(lazy, connecting)
            # Let anything the waiter still had queued for the lock run.
            await _until(
                lambda: _lock_waiters(manager) == 0
                and not manager._lifecycle_lock.locked(),
                "the lock never came free",
            )
        assert lazy.result() is False
        assert connecting.result() == []
        assert (start.starts, start.most_live) == (2, 1)
        status = manager._servers["lazy-server"]
        assert status.status == ServerStatusEnum.ONLINE, status.last_error

    @pytest.mark.asyncio
    async def test_a_lazy_start_superseded_while_it_waited_spawns_nothing(self) -> None:
        """A lazy start can now wait for the lock behind a caller that
        publishes a different config for its name. Like every other spawn
        path it checks again once it holds the lock, and a superseded config
        is never spawned (the rule of #499 r1 G1): the waiter gets "not
        connected" with the typed, retryable ``config_changed``."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        replacement = ResolvedServerConfig(
            name=config.name,
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["replaced"]),
        )
        holding = asyncio.Event()

        async def hold_the_lock() -> None:
            async with manager._lifecycle_lock:
                await holding.wait()

        with patch.object(manager, "_connect_with_retry", new=start):
            await manager._lifecycle_lock.acquire()
            try:
                lazy = asyncio.create_task(manager.ensure_connected("lazy-server"))
                await _until(
                    lambda: _lock_waiters(manager) == 1,
                    "ensure_connected never queued for the lock",
                )
                holder = asyncio.create_task(hold_the_lock())
                await _until(
                    lambda: _lock_waiters(manager) == 2,
                    "the holder never queued for the lock",
                )
            finally:
                manager._lifecycle_lock.release()
            # The lazy start is registered and queued behind the holder.
            await _until(
                lambda: "lazy-server" in manager._lazy_starts
                and _lock_waiters(manager) == 1,
                "the lazy start never queued for the lock",
            )
            manager.publish_config(replacement)
            holding.set()
            await _settle(lazy, holder)
        assert lazy.result() is False
        assert start.configs == []
        status = manager._servers["lazy-server"]
        assert status.status == ServerStatusEnum.ERROR
        assert "config_changed" in (status.last_error or "")
        assert manager._connect_tasks == {} and manager._lazy_starts == {}


class TestAQueuedStartDoesNotOutliveItsServer:
    """A lazy start waits for the lifecycle lock like any other caller, so
    the caller ahead of it can take its server away: disconnect it, prune its
    lazy registration, or refresh without it (Consiliency/pmcp#491, PR 515
    round 4 H1). The start must then spawn nothing. Each of those callers
    cancels the start it finds queued; the start also checks for itself,
    once it holds the lock, that its server is still registered for lazy
    start.

    In every case: zero connects, the caller that was waiting for the start
    gets "not connected" (never a `CancelledError` of its own), and both
    start registries are empty."""

    @pytest.mark.asyncio
    async def test_a_disconnect_cancels_the_lazy_start_queued_behind_it(self) -> None:
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        seen: list[asyncio.Task[None] | None] = []
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            _observing(manager, "_disconnect_server_locked", seen),
        ):
            lazy, disconnecting = await _queue_behind(
                manager, lambda: manager.disconnect_server("lazy-server")
            )
            (queued,) = seen
            assert queued is not None, "the lazy start was not queued behind"
            assert disconnecting.result() == (True, 0, None)
            assert lazy.result() is False
            assert queued.cancelled()
            assert start.starts == 0
            assert manager._connect_tasks == {} and manager._lazy_starts == {}
            assert not manager._lifecycle_lock.locked()
            # Still registered for lazy start: a later, deliberate request
            # starts the server.
            assert manager.is_lazy_server("lazy-server")
            assert manager._servers["lazy-server"].status == ServerStatusEnum.LAZY
            assert (
                await asyncio.wait_for(
                    manager.ensure_connected("lazy-server"), _LOCK_HANG_GUARD_S
                )
                is True
            )
        assert start.starts == 1

    @pytest.mark.asyncio
    async def test_a_disconnect_cancels_the_reconnect_queued_behind_it(self) -> None:
        """The same for a reconnect whose server has no client (an earlier
        attempt cleaned the crashed one up and failed): it too waits for the
        lock, and respawned the server after the disconnect."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        real_sleep = asyncio.sleep

        async def no_backoff(delay: float, *args: object) -> None:
            # The reconnect loop's 5-second back-off, and nothing else.
            await real_sleep(0 if delay >= 5.0 else delay)

        seen: list[bool] = []
        real_locked = manager._disconnect_server_locked

        async def observed(*args: object) -> object:
            seen.append(
                _queued_for_the_lock(manager, manager._reconnect_tasks.get(config.name))
            )
            return await real_locked(*args)

        with (
            patch.object(manager, "_connect_with_retry", new=start),
            patch.object(manager, "_disconnect_server_locked", new=observed),
            patch("asyncio.sleep", new=no_backoff),
        ):
            await manager._lifecycle_lock.acquire()
            try:
                disconnecting = asyncio.create_task(
                    manager.disconnect_server("lazy-server")
                )
                await _until(
                    lambda: _lock_waiters(manager) == 1,
                    "the disconnect never queued for the lock",
                )
                manager._schedule_reconnect(config.name, config)
                reconnect = manager._reconnect_tasks[config.name]
                await _until(
                    lambda: _lock_waiters(manager) == 2,
                    "the reconnect never queued for the lock",
                )
            finally:
                manager._lifecycle_lock.release()
            await _settle(disconnecting, reconnect)
        assert seen == [True], "the reconnect was not queued behind"
        assert disconnecting.result() == (True, 0, None)
        assert reconnect.cancelled()
        assert start.starts == 0
        assert manager._reconnect_tasks == {} and manager._connect_tasks == {}
        assert not manager.is_server_online("lazy-server")
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    async def test_a_prune_cancels_the_lazy_start_queued_for_the_lock(self) -> None:
        """`prune_lazy_configs` is synchronous and its callers do not hold
        the lock, so the start it meets is queued behind whoever does."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        seen: list[asyncio.Task[None] | None] = []

        async def prune_while_holding_the_lock() -> None:
            async with manager._lifecycle_lock:
                seen.append(_queued_start(manager))
                manager.prune_lazy_configs(set())

        with patch.object(manager, "_connect_with_retry", new=start):
            lazy, pruning = await _queue_behind(manager, prune_while_holding_the_lock)
            (queued,) = seen
            assert queued is not None, "the lazy start was not queued behind"
            assert pruning.result() is None
            assert lazy.result() is False
            await _until(queued.done, "the pruned start never ended")
        assert queued.cancelled()
        assert start.starts == 0
        assert manager._connect_tasks == {} and manager._lazy_starts == {}
        assert "lazy-server" not in manager._lazy_configs
        assert "lazy-server" not in manager._servers
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    async def test_a_prune_cancels_a_lazy_start_that_is_connecting(self) -> None:
        """The other state a prune can meet: the start holds the lock and is
        connecting. It is cancelled too, like a connect in flight when its
        server is disconnected."""
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(start.began.wait(), _LOCK_HANG_GUARD_S)
            manager.prune_lazy_configs(set())
            assert manager._lazy_starts == {}
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
        assert (start.starts, start.cancelled, start.finished) == (1, 1, 0)
        assert "lazy-server" not in manager._lazy_configs
        assert "lazy-server" not in manager._servers

    @pytest.mark.asyncio
    async def test_a_prune_leaves_the_start_of_a_kept_server_alone(self) -> None:
        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        with patch.object(manager, "_connect_with_retry", new=start):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(start.began.wait(), _LOCK_HANG_GUARD_S)
            manager.prune_lazy_configs({"lazy-server"})
            assert "lazy-server" in manager._lazy_starts
            start.release.set()
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is True
        assert (start.starts, start.cancelled, start.finished) == (1, 0, 1)

    @pytest.mark.asyncio
    async def test_a_refresh_that_keeps_a_server_cancels_the_other_queued_lazy_start(
        self,
    ) -> None:
        """A `refresh` that keeps a held server running tears the others down
        one by one instead of all at once. The lazy server is not in the
        refreshed set and has no client, so nothing tore its queued start
        down, and it spawned a server the refresh had just dropped."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        kept, unresolvable = _held_online_server(manager)
        seen: list[asyncio.Task[None] | None] = []
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            unresolvable,
            _observing(manager, "_refresh_locked", seen),
        ):
            lazy, refreshing = await _queue_behind(
                manager, lambda: manager.refresh([kept]), holder_first=True
            )
        (queued,) = seen
        assert queued is not None, "the lazy start was not queued behind"
        (held_error,) = refreshing.result()
        assert "kept" in held_error and "store_unreadable" in held_error
        assert lazy.result() is False
        assert queued.cancelled()
        assert start.starts == 0
        assert manager._connect_tasks == {} and manager._lazy_starts == {}
        assert manager.is_server_online("kept")
        assert not manager.is_server_online("lazy-server")
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    async def test_a_refresh_that_keeps_a_server_cancels_the_other_queued_reconnect(
        self,
    ) -> None:
        """The same for a reconnect with no client. `refresh` takes the lock
        twice, so a caller of the test's own is queued between its two turns
        and schedules the reconnect from there: the reconnect is then queued
        behind the refresh's teardown."""
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        kept, unresolvable = _held_online_server(manager)
        real_sleep = asyncio.sleep

        async def no_backoff(delay: float, *args: object) -> None:
            await real_sleep(0 if delay >= 5.0 else delay)

        reconnects: list[asyncio.Task[None]] = []

        async def schedule_between_the_two_turns() -> None:
            async with manager._lifecycle_lock:
                manager._schedule_reconnect(config.name, config)
                reconnects.append(manager._reconnect_tasks[config.name])
                # The refresh's second turn, then the reconnect.
                await _until(
                    lambda: _lock_waiters(manager) == 2,
                    "the reconnect never queued for the lock",
                )

        seen: list[bool] = []
        real_locked = manager._refresh_locked

        async def observed(*args: object) -> object:
            seen.append(
                _queued_for_the_lock(manager, manager._reconnect_tasks.get(config.name))
            )
            return await real_locked(*args)

        with (
            patch.object(manager, "_connect_with_retry", new=start),
            unresolvable,
            patch.object(manager, "_refresh_locked", new=observed),
            patch("asyncio.sleep", new=no_backoff),
        ):
            await manager._lifecycle_lock.acquire()
            try:
                refreshing = asyncio.create_task(manager.refresh([kept]))
                await _until(
                    lambda: _lock_waiters(manager) == 1,
                    "refresh never queued for the lock",
                )
                scheduling = asyncio.create_task(schedule_between_the_two_turns())
                await _until(
                    lambda: _lock_waiters(manager) == 2,
                    "the scheduler never queued for the lock",
                )
            finally:
                manager._lifecycle_lock.release()
            await _settle(refreshing, scheduling)
            await _settle(*reconnects)
        assert seen == [True], "the reconnect was not queued behind"
        assert len(refreshing.result()) == 1
        assert reconnects[0].cancelled()
        assert start.starts == 0
        assert manager._reconnect_tasks == {} and manager._connect_tasks == {}
        assert manager.is_server_online("kept")
        assert not manager.is_server_online("lazy-server")
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    async def test_a_lazy_start_whose_registration_was_withdrawn_spawns_nothing(
        self,
    ) -> None:
        """The start's own check, for a lazy registration withdrawn by a
        caller that did not cancel it: once it holds the lock and finds its
        server neither online nor registered for lazy start, it spawns
        nothing and fails with the typed ``config_changed``. A plain return
        would tell its waiter the server is connected."""
        from pmcp.credential_state import CONFIG_CHANGED, CredentialUnavailableError

        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        seen: list[asyncio.Task[None] | None] = []

        async def withdraw_while_holding_the_lock() -> None:
            async with manager._lifecycle_lock:
                seen.append(_queued_start(manager))
                manager._lazy_configs.pop("lazy-server")

        with patch.object(manager, "_connect_with_retry", new=start):
            lazy, withdrawing = await _queue_behind(
                manager, withdraw_while_holding_the_lock
            )
        (queued,) = seen
        assert queued is not None, "the lazy start was not queued behind"
        assert withdrawing.result() is None
        assert lazy.result() is False
        failure = queued.exception()
        assert isinstance(failure, CredentialUnavailableError)
        assert failure.reason == CONFIG_CHANGED
        assert start.starts == 0
        assert manager._connect_tasks == {} and manager._lazy_starts == {}
        assert not manager.is_server_online("lazy-server")
        assert not manager._lifecycle_lock.locked()


class _FakeStdio:
    """The production connect path -- `_connect_with_retry`,
    `_connect_server`, `_connect_stdio` -- with nothing real below it: the
    spawn hands back a fake process, and the handshake is the test's. So the
    status entry, the client registration and the teardown are the
    manager's own, never a stub's.

    ``spawn_gate`` parks the spawn (it then fails once released, having made
    nothing); ``handshake_gate`` parks `initialize`. ``killed`` is every
    fake process the manager killed synchronously."""

    def __init__(self, manager) -> None:  # type: ignore[no-untyped-def]
        self.manager = manager
        self.process = MagicMock()
        self.process.returncode = None
        self.process.stderr = None
        self.spawn_gate: asyncio.Event | None = None
        self.spawning = asyncio.Event()
        self.handshake_gate: asyncio.Event | None = None
        self.handshaking = asyncio.Event()
        self.spawns = 0
        self.killed: list[object] = []
        self._stack = contextlib.ExitStack()

    async def _spawn(self, *args: object, **kwargs: object) -> object:
        self.spawns += 1
        self.spawning.set()
        if self.spawn_gate is not None:
            await self.spawn_gate.wait()
            raise OSError("the spawn made nothing")
        return self.process

    async def _read_stdout(self, name: str, managed: object) -> None:
        await asyncio.Event().wait()

    async def _send_initialize(self, managed: object) -> None:
        self.handshaking.set()
        if self.handshake_gate is not None:
            await self.handshake_gate.wait()

    async def _index_capabilities(self, managed) -> tuple[int, int, int]:  # type: ignore[no-untyped-def]
        # One indexed tool, so "its indexes are gone" is not vacuous.
        tool = MagicMock()
        tool.server_name = managed.config.name
        self.manager._tools[f"{managed.config.name}::tool"] = tool
        return (1, 0, 0)

    def _kill(self, process: object, **kwargs: object) -> None:
        self.killed.append(process)

    def __enter__(self) -> "_FakeStdio":
        manager = self.manager
        for patched in (
            patch("asyncio.create_subprocess_exec", new=self._spawn),
            patch.object(manager, "_read_stdout", new=self._read_stdout),
            patch.object(manager, "_send_initialize", new=self._send_initialize),
            patch.object(manager, "_index_capabilities", new=self._index_capabilities),
            patch("pmcp.client.manager._kill_process_tree_now", new=self._kill),
            patch("pmcp.client.manager._terminate_process_tree", new=AsyncMock()),
        ):
            self._stack.enter_context(patched)
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._stack.close()

    async def drain(self) -> None:
        """Let a parked spawn end (it is shielded from its caller's
        cancellation), and end what the manager still runs."""
        from pmcp import child_output

        if self.spawn_gate is not None:
            self.spawn_gate.set()
        await _until(
            lambda: not child_output._PENDING_SPAWNS, "a fake spawn never ended"
        )
        pending = [t for t in self.manager._background_tasks if not t.done()]
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.wait(pending, timeout=_LOCK_HANG_GUARD_S)


def _nothing_left(manager, name: str = "lazy-server") -> dict[str, object]:  # type: ignore[no-untyped-def]
    """What a withdrawn server may still have: nothing."""
    return {
        "client": manager._clients.get(name),
        "status": manager._servers.get(name),
        "lazy": manager._lazy_configs.get(name),
        "tools": [t for t in manager._tools.values() if t.server_name == name],
        "tasks": manager.get_tracked_tasks(name),
        "starts": (dict(manager._connect_tasks), dict(manager._lazy_starts)),
        "locked": manager._lifecycle_lock.locked(),
    }


_NOTHING = {
    "client": None,
    "status": None,
    "lazy": None,
    "tools": [],
    "tasks": [],
    "starts": ({}, {}),
    "locked": False,
}


class TestAWithdrawnStartLeavesNothingBehind:
    """A lazy start that holds the lifecycle lock and is connecting when its
    server's lazy registration is withdrawn (Consiliency/pmcp#491, PR 515
    round 5 I1). `prune_lazy_configs` is synchronous and takes no lock, so
    it can run at any point of that connect:

    * before the child is registered (the spawn), or during the handshake:
      the connect is cancelled, and used to leave the pruned name with a
      CONNECTING or ERROR status entry for good;
    * after the connect finished -- the client registered, the server
      ONLINE -- but before the start itself ran again: the removed server
      used to stay ONLINE, with a live process.

    Every case runs the manager's own connect path (`_FakeStdio`)."""

    @pytest.mark.asyncio
    async def test_a_prune_during_the_spawn_leaves_no_status(self) -> None:
        manager, config = _lazy_manager()
        stdio = _FakeStdio(manager)
        stdio.spawn_gate = asyncio.Event()
        with stdio:
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(stdio.spawning.wait(), _LOCK_HANG_GUARD_S)
            # The production path wrote this, and registered no client yet.
            assert manager._servers["lazy-server"].status == (
                ServerStatusEnum.CONNECTING
            )
            assert "lazy-server" not in manager._clients
            manager.prune_lazy_configs(set())
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
            await stdio.drain()
        assert _nothing_left(manager) == _NOTHING
        assert stdio.spawns == 1

    @pytest.mark.asyncio
    async def test_a_prune_during_the_handshake_leaves_no_status(self) -> None:
        manager, config = _lazy_manager()
        stdio = _FakeStdio(manager)
        stdio.handshake_gate = asyncio.Event()
        with stdio:
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(stdio.handshaking.wait(), _LOCK_HANG_GUARD_S)
            assert manager._servers["lazy-server"].status == (
                ServerStatusEnum.CONNECTING
            )
            assert manager._clients["lazy-server"].process is stdio.process
            manager.prune_lazy_configs(set())
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
            await stdio.drain()
        assert _nothing_left(manager) == _NOTHING
        assert stdio.killed == [stdio.process]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "also_cancelled", [False, True], ids=["pruned", "cancelled"]
    )
    async def test_a_prune_as_the_connect_finishes_tears_the_server_down(
        self, also_cancelled: bool
    ) -> None:
        """The ready-queue race: the connect has finished (the client is
        registered, the server ONLINE) and the start that awaits it is
        scheduled but has not run. The prune runs first, from a callback
        queued ahead of that wake-up.

        ``cancelled``: the start is cancelled in that same callback as well
        (a teardown racing the prune), so it resumes with the cancellation
        rather than with the connect's result.

        The server was ONLINE in that window, so a request may have had it
        track a task: the record is that connection's, and goes with it."""
        manager, config = _lazy_manager()
        stdio = _FakeStdio(manager)
        real_connect = manager._connect_with_retry
        at_prune: list[tuple[bool, bool, bool, bool]] = []
        starts: list[asyncio.Task[None]] = []

        def prune_before_the_start_resumes() -> None:
            start = manager._lazy_starts["lazy-server"]
            starts.append(start)
            record = manager._record_task(
                "lazy-server",
                McpTaskInfo(task_id="t", status="working"),
                requestor_context=None,
                connection=manager._clients["lazy-server"],
            )
            at_prune.append(
                (
                    manager.is_server_online("lazy-server"),
                    manager._clients["lazy-server"].process is stdio.process,
                    start.done(),
                    manager.get_task_record("lazy-server", "t") is record,
                )
            )
            manager.prune_lazy_configs(set())
            if also_cancelled:
                start.cancel()

        async def connect_then_prune(
            cfg: ResolvedServerConfig, *secrets: object
        ) -> None:
            await real_connect(cfg, *secrets)
            # Queued now, while this connect task is still running: it is
            # ahead of the wake-up the task's end schedules for the start.
            asyncio.get_running_loop().call_soon(prune_before_the_start_resumes)

        with (
            stdio,
            patch.object(manager, "_connect_with_retry", new=connect_then_prune),
        ):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the start never unwound",
            )
            await stdio.drain()
        # The window: connected, and the start had not run again.
        assert at_prune == [(True, True, False, True)]
        assert starts[0].cancelled() is also_cancelled
        assert _nothing_left(manager) == _NOTHING
        assert stdio.killed == [stdio.process]
        assert not manager.is_server_online("lazy-server")

    @pytest.mark.asyncio
    async def test_a_start_cancelled_without_a_withdrawal_keeps_its_registration(
        self,
    ) -> None:
        """Only a WITHDRAWN server is cleared. A start that is cancelled
        while its server is still registered for lazy start (a teardown, a
        shutdown) keeps the registration and its recorded outcome, and the
        next request starts the server."""
        manager, config = _lazy_manager()
        stdio = _FakeStdio(manager)
        stdio.handshake_gate = asyncio.Event()
        with stdio:
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(stdio.handshaking.wait(), _LOCK_HANG_GUARD_S)
            manager._lazy_starts["lazy-server"].cancel()
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
            assert manager._lazy_configs["lazy-server"] is config
            status = manager._servers["lazy-server"]
            assert status.status == ServerStatusEnum.ERROR
            assert status.last_error == "Connection cancelled"
            assert "lazy-server" not in manager._clients
            stdio.handshake_gate.set()
            assert (
                await asyncio.wait_for(
                    manager.ensure_connected("lazy-server"), _LOCK_HANG_GUARD_S
                )
                is True
            )
            assert manager.is_server_online("lazy-server")
            await stdio.drain()
        assert stdio.spawns == 2

    @pytest.mark.asyncio
    async def test_a_registration_made_after_the_prune_is_not_removed(self) -> None:
        """The server is pruned and then registered for lazy start again
        (with another config) before the cancelled start has run again: as
        its connect drops its own client. That registration and its LAZY
        status are the new one's, and the cancelled start removes neither."""
        manager, config = _lazy_manager()
        replacement = ResolvedServerConfig(
            name=config.name,
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["replaced"]),
        )
        stdio = _FakeStdio(manager)
        stdio.handshake_gate = asyncio.Event()
        real_drop = manager._drop_client
        registered: list[object] = []

        def drop_then_register(name: str, managed: object) -> None:
            real_drop(name, managed)
            # Inside the cancelled connect, so before the start resumes.
            manager.register_lazy_configs([replacement])
            registered.append(manager._servers[name])

        with stdio, patch.object(manager, "_drop_client", new=drop_then_register):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(stdio.handshaking.wait(), _LOCK_HANG_GUARD_S)
            manager.prune_lazy_configs(set())
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
            await stdio.drain()
        (status,) = registered
        assert manager._lazy_configs["lazy-server"] is replacement
        assert manager._servers["lazy-server"] is status
        assert status.status == ServerStatusEnum.LAZY

    @pytest.mark.asyncio
    async def test_a_client_the_start_did_not_register_is_not_torn_down(self) -> None:
        """Identity, not name: a withdrawn start removes the client it
        registered for its own config. One registered under the name for
        another config is somebody else's connection, and so are the task
        records under the name."""
        from pmcp.client.manager import ManagedClient
        from pmcp.types import ServerStatus

        manager, config = _lazy_manager()
        start = _PendingStart(manager)
        other = ResolvedServerConfig(
            name=config.name,
            source="project",
            config=LocalMcpServerConfig(command="echo", args=["another"]),
        )
        status = ServerStatus(
            name=config.name, status=ServerStatusEnum.ONLINE, tool_count=0
        )
        foreign = ManagedClient(config=other, process=MagicMock(), status=status)
        killed: list[object] = []
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            patch(
                "pmcp.client.manager._kill_process_tree_now",
                new=lambda process, **_k: killed.append(process),
            ),
        ):
            waiter = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await asyncio.wait_for(start.began.wait(), _LOCK_HANG_GUARD_S)
            manager._lazy_configs.pop("lazy-server")
            manager._clients["lazy-server"] = foreign
            manager._servers["lazy-server"] = status
            record = manager._record_task(
                "lazy-server",
                McpTaskInfo(task_id="t", status="working"),
                requestor_context=None,
                connection=foreign,
            )
            manager._lazy_starts["lazy-server"].cancel()
            assert await asyncio.wait_for(waiter, _LOCK_HANG_GUARD_S) is False
            await _until(
                lambda: manager._connect_tasks == {}
                and not manager._lifecycle_lock.locked(),
                "the cancelled start never unwound",
            )
        assert manager._clients["lazy-server"] is foreign
        assert manager._servers["lazy-server"] is status
        assert status.status == ServerStatusEnum.ONLINE
        assert killed == []
        assert manager.get_tracked_tasks("lazy-server") == [record]


class TestWithdrawingOneServerLeavesTheOthersStarts:
    """Dropping one server's lazy registration must not touch another
    server's start (Consiliency/pmcp#491, PR 515 round 5 I2). Round 4 made
    `prune_lazy_configs` cancel the start of every name outside its keep
    set, and `_stop_without_credential` passed "every lazy name but this
    one": a server that `gateway.connect_server` had just brought ONLINE is
    no longer a lazy name, so the start still queued for it was cancelled
    and its waiter told the running server had not started."""

    @staticmethod
    async def _queue(manager, *calls):  # type: ignore[no-untyped-def]
        """Queue ``calls`` for the lifecycle lock in order; the tasks."""
        tasks: list[asyncio.Task[object]] = []
        await manager._lifecycle_lock.acquire()
        try:
            for call in calls:
                tasks.append(asyncio.create_task(call()))
                await _until(
                    lambda: _lock_waiters(manager) == len(tasks),
                    "a caller never queued for the lock",
                )
        finally:
            manager._lifecycle_lock.release()
        await _settle(*tasks)
        return tasks

    @pytest.mark.asyncio
    async def test_a_prune_leaves_the_queued_start_of_a_connected_server(self) -> None:
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        seen: list[tuple[asyncio.Task[None] | None, bool, bool]] = []

        async def prune_every_lazy_name_but_another() -> None:
            async with manager._lifecycle_lock:
                # The other caller's start runs without the lock.
                await _until(
                    lambda: manager._connect_tasks == {},
                    "the other caller's start never ended",
                )
                seen.append(
                    (
                        _queued_start(manager),
                        manager.is_server_online("lazy-server"),
                        manager.is_lazy_server("lazy-server"),
                    )
                )
                manager.prune_lazy_configs(
                    set(manager.get_lazy_server_names()) - {"another"}
                )

        with patch.object(manager, "_connect_with_retry", new=start):
            lazy, connecting, pruning = await self._queue(
                manager,
                lambda: manager.ensure_connected("lazy-server"),
                lambda: manager.connect_server(config),
                prune_every_lazy_name_but_another,
            )
        ((queued, online, still_lazy),) = seen
        # The state the prune met: the server connected by another caller
        # (so not a lazy name any more), its lazy start still queued.
        assert queued is not None, "the lazy start was not queued behind"
        assert (online, still_lazy) == (True, False)
        assert connecting.result() == [] and pruning.result() is None
        assert not queued.cancelled()
        assert lazy.result() is True
        assert manager.is_server_online("lazy-server")
        assert start.starts == 1
        assert manager._connect_tasks == {} and manager._lazy_starts == {}

    @pytest.mark.asyncio
    async def test_stopping_a_server_without_its_credential_leaves_another_start(
        self,
    ) -> None:
        """The interleaving through the handler: `connect_server` brings
        ``lazy-server`` ONLINE with its lazy start still queued, and
        `_stop_without_credential` then stops ``keyless`` -- whose
        disconnect is ahead of that start in the lock's queue, so the start
        has not run when the registration is dropped."""
        from pmcp.policy.policy import PolicyManager
        from pmcp.tools.handlers import GatewayTools
        from pmcp.types import ServerStatus

        manager, config = _lazy_manager()
        keyless = ResolvedServerConfig(
            name="keyless",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([keyless])
        # Running, as far as its status says (no client is needed to stop it).
        manager._servers["keyless"] = ServerStatus(
            name="keyless", status=ServerStatusEnum.ONLINE, tool_count=0
        )
        tools = GatewayTools(client_manager=manager, policy_manager=PolicyManager())
        failure = tools._lifecycle_output(
            ok=False,
            server="keyless",
            action="connect",
            prior_status="online",
            message="Server 'keyless' requires a credential.",
            auth_state="missing_auth",
        )
        start = _CountedStart(manager)
        seen: list[asyncio.Task[None] | None] = []
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            _observing(manager, "_disconnect_server_locked", seen),
        ):
            lazy, connecting, stopping = await self._queue(
                manager,
                lambda: manager.ensure_connected("lazy-server"),
                lambda: manager.connect_server(config),
                lambda: tools._stop_without_credential("keyless", failure, force=False),
            )
        (queued,) = seen
        assert queued is not None, "the lazy start was not queued behind the stop"
        stopped = stopping.result()
        assert "running instance was stopped" in stopped.message
        assert not manager.is_lazy_server("keyless")
        assert "keyless" not in manager._servers
        assert connecting.result() == []
        assert not queued.cancelled()
        assert lazy.result() is True
        assert manager.is_server_online("lazy-server")
        assert start.starts == 1
        assert manager._connect_tasks == {} and manager._lazy_starts == {}

    def test_drop_lazy_config_withdraws_one_name(self) -> None:
        manager, config = _lazy_manager()
        other = ResolvedServerConfig(
            name="another",
            source="project",
            config=LocalMcpServerConfig(command="echo"),
        )
        manager.register_lazy_configs([other])
        manager.drop_lazy_config("lazy-server")
        assert manager.get_lazy_server_names() == ["another"]
        assert "lazy-server" not in manager._servers
        assert manager._servers["another"].status == ServerStatusEnum.LAZY
        manager.drop_lazy_config("lazy-server")  # not registered: a no-op
        manager.drop_lazy_config("never-heard-of")
        assert manager.get_lazy_server_names() == ["another"]


class TestARefreshThatKeepsAServerDropsTheOthers:
    """`refresh` with a held server that is running keeps that server and
    tears the others down one by one (Consiliency/pmcp#491, PR 515 round 5
    I3). That path left behind what the all-at-once teardown clears: the
    lazy registration (and LAZY status) of every other server, including
    the one each teardown re-registers. So a server the refresh dropped was
    respawned by the next request for it, and a server it reconnected ended
    ONLINE and still registered for lazy start."""

    @staticmethod
    def _connected(manager, config):  # type: ignore[no-untyped-def]
        """Give ``config``'s server a client, as if it were running."""
        from pmcp.client.manager import ManagedClient
        from pmcp.types import ServerStatus

        process = MagicMock()
        process.returncode = None
        status = ServerStatus(
            name=config.name, status=ServerStatusEnum.ONLINE, tool_count=0
        )
        manager._lazy_configs.pop(config.name, None)
        manager._servers[config.name] = status
        manager._clients[config.name] = ManagedClient(
            config=config, process=process, status=status
        )

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True], ids=["lazy", "running"])
    async def test_a_server_the_refresh_dropped_is_not_respawned(
        self, running: bool
    ) -> None:
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        kept, unresolvable = _held_online_server(manager)
        if running:
            self._connected(manager, config)
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            patch("pmcp.client.manager._terminate_process_tree", new=AsyncMock()),
            unresolvable,
        ):
            (held_error,) = await asyncio.wait_for(
                manager.refresh([kept]), _LOCK_HANG_GUARD_S
            )
            assert "kept" in held_error and "store_unreadable" in held_error
            assert manager.is_server_online("kept")
            assert "lazy-server" not in manager._clients
            assert manager.get_lazy_server_names() == []
            assert "lazy-server" not in manager._servers
            # The next request for it is for a server nobody knows: nothing
            # is spawned.
            with pytest.raises(ValueError, match="Unknown server"):
                await manager.ensure_connected("lazy-server")
        assert start.starts == 0
        assert not manager._lifecycle_lock.locked()

    @pytest.mark.asyncio
    @pytest.mark.parametrize("running", [False, True], ids=["lazy", "running"])
    async def test_a_server_the_refresh_reconnected_is_not_left_lazy(
        self, running: bool
    ) -> None:
        manager, config = _lazy_manager()
        start = _CountedStart(manager)
        kept, unresolvable = _held_online_server(manager)
        # A kept server may itself have been registered for lazy start.
        manager._lazy_configs["kept"] = kept
        if running:
            self._connected(manager, config)
        with (
            patch.object(manager, "_connect_with_retry", new=start),
            patch("pmcp.client.manager._terminate_process_tree", new=AsyncMock()),
            unresolvable,
        ):
            (held_error,) = await asyncio.wait_for(
                manager.refresh([kept, config]), _LOCK_HANG_GUARD_S
            )
        assert "kept" in held_error
        assert manager.is_server_online("kept")
        assert manager.is_server_online("lazy-server")
        assert start.starts == 1
        assert manager.get_lazy_server_names() == []
        assert not manager._lifecycle_lock.locked()


class TestGatewayServerInitializeLazy:
    """Test GatewayServer.initialize() separates auto-start from lazy configs."""

    @pytest.mark.asyncio
    async def test_registers_mcp_json_configs_as_lazy(self) -> None:
        """initialize() should register .mcp.json configs as lazy."""
        from pmcp.server import GatewayServer

        with (
            patch("pmcp.server.load_configs") as mock_load,
            patch("pmcp.server.load_manifest") as mock_manifest,
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value=set()),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            # .mcp.json config (should be lazy)
            mock_load.return_value = [
                ResolvedServerConfig(
                    name="config-server",
                    source="project",
                    config=LocalMcpServerConfig(command="echo"),
                )
            ]
            # No manifest auto-start servers
            mock_manifest.return_value.servers = {}

            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager, "register_lazy_configs"
                ) as mock_register,
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ),
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                # .mcp.json config should be registered as lazy
                mock_register.assert_called_once()
                lazy_configs = mock_register.call_args[0][0]
                assert len(lazy_configs) == 1
                assert lazy_configs[0].name == "config-server"

    @pytest.mark.asyncio
    async def test_initialize_connects_configured_auto_start(self) -> None:
        """initialize() should eagerly connect configured servers listed in autoStart."""
        from pmcp.server import GatewayServer

        with (
            patch("pmcp.server.load_configs") as mock_load,
            patch("pmcp.server.load_manifest") as mock_manifest,
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch(
                "pmcp.server.load_enabled_auto_start",
                return_value={"configured-auto"},
            ),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            mock_load.return_value = [
                ResolvedServerConfig(
                    name="configured-auto",
                    source="project",
                    config=LocalMcpServerConfig(command="echo"),
                )
            ]
            mock_manifest.return_value.servers = {}

            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager, "register_lazy_configs"
                ) as mock_register,
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ) as mock_connect,
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                lazy_configs = mock_register.call_args[0][0]
                assert lazy_configs == []
                mock_connect.assert_called_once()
                eager_configs = mock_connect.call_args[0][0]
                assert [config.name for config in eager_configs] == ["configured-auto"]

    @pytest.mark.asyncio
    async def test_manifest_auto_start_servers_are_lazy_by_default(self) -> None:
        """initialize() should register manifest auto_start servers lazily by default."""
        from pmcp.server import GatewayServer

        manifest = Manifest(
            version="1.0",
            cli_alternatives={},
            servers={
                "auto-server": ServerConfig(
                    name="auto-server",
                    description="Auto server",
                    keywords=["auto"],
                    install={},
                    command="echo",
                    args=[],
                    auto_start=True,
                )
            },
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )

        with (
            patch("pmcp.server.load_configs") as mock_load,
            patch("pmcp.server.load_manifest", return_value=manifest),
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value=set()),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            mock_load.return_value = []  # No .mcp.json configs

            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager, "register_lazy_configs"
                ) as mock_register,
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ) as mock_connect,
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                lazy_configs = mock_register.call_args[0][0]
                assert [config.name for config in lazy_configs] == ["auto-server"]
                mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_legacy_manifest_auto_start_env_connects_manifest_server(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PMCP_LEGACY_MANIFEST_AUTOSTART=1 keeps old manifest eager behavior."""
        from pmcp.server import GatewayServer

        manifest = Manifest(
            version="1.0",
            cli_alternatives={},
            servers={
                "auto-server": ServerConfig(
                    name="auto-server",
                    description="Auto server",
                    keywords=["auto"],
                    install={},
                    command="echo",
                    args=[],
                    auto_start=True,
                )
            },
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )
        monkeypatch.setenv("PMCP_LEGACY_MANIFEST_AUTOSTART", "1")

        with (
            patch("pmcp.server.load_configs", return_value=[]),
            patch("pmcp.server.load_manifest", return_value=manifest),
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value=set()),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager, "register_lazy_configs"
                ) as mock_register,
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ) as mock_connect,
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                assert mock_register.call_args[0][0] == []
                eager_configs = mock_connect.call_args[0][0]
                assert [config.name for config in eager_configs] == ["auto-server"]

    @pytest.mark.asyncio
    async def test_missing_auth_eager_manifest_server_is_skipped(self) -> None:
        """Missing-auth eager manifest servers should not abort startup."""
        from pmcp.server import GatewayServer

        manifest = Manifest(
            version="1.0",
            cli_alternatives={},
            servers={
                "needs-key": ServerConfig(
                    name="needs-key",
                    description="Needs key",
                    keywords=["auth"],
                    install={},
                    command="echo",
                    args=[],
                    requires_api_key=True,
                    env_var="PMCP_TEST_MISSING_KEY",
                )
            },
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )

        with (
            patch("pmcp.server.load_configs", return_value=[]),
            patch("pmcp.server.load_manifest", return_value=manifest),
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value={"needs-key"}),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
            patch.dict("os.environ", {"PMCP_TEST_MISSING_KEY": ""}, clear=False),
        ):
            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager, "register_lazy_configs"
                ) as mock_register,
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ) as mock_connect,
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                assert mock_register.call_args[0][0] == []
                mock_connect.assert_not_called()

    @pytest.mark.asyncio
    async def test_initialize_records_startup_observations(self) -> None:
        """initialize() should preserve resolver outcomes for gateway.health."""
        from pmcp.server import GatewayServer
        from pmcp.types import ServerStatus

        manifest = Manifest(
            version="1.0",
            cli_alternatives={},
            servers={},
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )

        with (
            patch(
                "pmcp.server.load_configs",
                return_value=[
                    ResolvedServerConfig(
                        name="lazy-server",
                        source="project",
                        config=LocalMcpServerConfig(command="echo"),
                    ),
                    ResolvedServerConfig(
                        name="eager-server",
                        source="project",
                        config=LocalMcpServerConfig(command="echo"),
                    ),
                ],
            ),
            patch("pmcp.server.load_manifest", return_value=manifest),
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value={"eager-server"}),
            patch(
                "pmcp.server.load_disabled_auto_start",
                return_value=set(),
            ),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            server = GatewayServer()

            with (
                patch.object(
                    server._client_manager,
                    "connect_all",
                    new_callable=AsyncMock,
                    return_value=[],
                ),
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

        server._client_manager._servers["eager-server"] = ServerStatus(
            name="eager-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=0,
        )
        health = await server._gateway_tools.health()
        by_name = {entry.name: entry for entry in health.servers}
        assert by_name["lazy-server"].startup_policy == "lazy"
        assert by_name["eager-server"].startup_policy == "eager"

    @pytest.mark.asyncio
    async def test_lazy_configs_registered_before_auto_start_connect(self) -> None:
        """Lazy configs should be registered before auto-start servers connect."""
        from pmcp.server import GatewayServer

        call_order = []

        with (
            patch("pmcp.server.load_configs") as mock_load,
            patch("pmcp.server.load_manifest") as mock_manifest,
            patch("pmcp.server.filter_self_references", side_effect=lambda x: x),
            patch("pmcp.server.load_enabled_auto_start", return_value={"auto-server"}),
            patch("pmcp.server.load_disabled_auto_start", return_value=set()),
            patch("pmcp.server.load_descriptions_cache", return_value=None),
            patch("pmcp.server.get_cache_path", return_value=None),
        ):
            # Both lazy and auto-start configs
            mock_load.return_value = [
                ResolvedServerConfig(
                    name="lazy-server",
                    source="project",
                    config=LocalMcpServerConfig(command="echo"),
                )
            ]

            mock_manifest.return_value.servers = {
                "auto-server": ServerConfig(
                    name="auto-server",
                    description="Auto server",
                    keywords=["auto"],
                    install={},
                    command="echo",
                    args=[],
                )
            }

            server = GatewayServer()

            def track_register(configs):
                call_order.append("register_lazy")

            async def track_connect(configs):
                call_order.append("connect_all")
                return []

            with (
                patch.object(
                    server._client_manager,
                    "register_lazy_configs",
                    side_effect=track_register,
                ),
                patch.object(
                    server._client_manager, "connect_all", side_effect=track_connect
                ),
                patch.object(server._client_manager, "start_health_monitor"),
                patch.object(
                    server._client_manager, "get_all_server_statuses", return_value=[]
                ),
                patch.object(server._client_manager, "get_all_tools", return_value=[]),
                patch(
                    "pmcp.server.generate_capability_summary",
                    new_callable=AsyncMock,
                    return_value="",
                ),
            ):
                await server.initialize()

                # register_lazy should be called before connect_all
                assert call_order == ["register_lazy", "connect_all"]


class TestGatewayToolsLazyStart:
    """Test GatewayTools handlers trigger lazy-start."""

    @pytest.mark.asyncio
    async def test_invoke_triggers_lazy_start_for_unknown_tool(self) -> None:
        """invoke() should trigger lazy-start for tools from lazy servers."""
        from pmcp.tools.handlers import GatewayTools
        from pmcp.types import ToolInfo, RiskHint

        mock_client_manager = MagicMock()
        mock_policy_manager = MagicMock()
        mock_policy_manager.is_tool_allowed.return_value = True
        mock_policy_manager.process_output.return_value = {
            "result": {"data": "ok"},
            "truncated": False,
            "summary": None,
            "raw_size": 100,
        }

        # Tool not found initially, then found after lazy-start
        tool_info = ToolInfo(
            tool_id="lazy-server::some_tool",
            server_name="lazy-server",
            tool_name="some_tool",
            description="A tool",
            short_description="A tool",
            input_schema={"type": "object", "properties": {}},
            tags=["lazy-server"],
            risk_hint=RiskHint.LOW,
        )
        mock_client_manager.get_tool.side_effect = [None, tool_info]
        mock_client_manager.is_lazy_server.return_value = True
        mock_client_manager.ensure_connected = AsyncMock(return_value=True)
        mock_client_manager.is_server_online.return_value = True
        mock_client_manager.call_tool_with_task = AsyncMock(
            return_value=TaskReply({"result": "ok"}, None)
        )

        tools = GatewayTools(
            client_manager=mock_client_manager,
            policy_manager=mock_policy_manager,
        )

        result = await tools.invoke(
            {"tool_id": "lazy-server::some_tool", "arguments": {}}
        )

        # Should have triggered lazy-start
        mock_client_manager.ensure_connected.assert_called()
        assert result.ok is True

    @pytest.mark.asyncio
    async def test_invoke_returns_error_if_lazy_start_fails(self) -> None:
        """invoke() should return error if lazy-start fails."""
        from pmcp.tools.handlers import GatewayTools

        mock_client_manager = MagicMock()
        mock_policy_manager = MagicMock()

        # Tool not found, lazy-start fails
        mock_client_manager.get_tool.return_value = None
        mock_client_manager.is_lazy_server.return_value = True
        mock_client_manager.ensure_connected = AsyncMock(return_value=False)
        mock_client_manager.is_server_online.return_value = False

        tools = GatewayTools(
            client_manager=mock_client_manager,
            policy_manager=mock_policy_manager,
        )

        result = await tools.invoke(
            {"tool_id": "lazy-server::some_tool", "arguments": {}}
        )

        assert result.ok is False
        assert result.errors is not None

    @pytest.mark.asyncio
    async def test_describe_triggers_lazy_start(self) -> None:
        """describe() should trigger lazy-start for tools from lazy servers."""
        from pmcp.tools.handlers import GatewayTools
        from pmcp.types import ToolInfo, RiskHint

        mock_client_manager = MagicMock()
        mock_policy_manager = MagicMock()
        mock_policy_manager.is_tool_allowed.return_value = True

        # Tool not found initially, found after connection
        mock_tool = ToolInfo(
            tool_id="lazy-server::some_tool",
            server_name="lazy-server",
            tool_name="some_tool",
            description="A tool",
            short_description="A tool",
            input_schema={"type": "object", "properties": {}},
            tags=["lazy-server"],
            risk_hint=RiskHint.LOW,
        )

        mock_client_manager.get_tool.side_effect = [None, mock_tool]
        mock_client_manager.is_lazy_server.return_value = True
        mock_client_manager.ensure_connected = AsyncMock(return_value=True)
        mock_client_manager.is_server_online.return_value = True

        tools = GatewayTools(
            client_manager=mock_client_manager,
            policy_manager=mock_policy_manager,
        )

        result = await tools.describe({"tool_id": "lazy-server::some_tool"})

        # Should have triggered lazy-start
        mock_client_manager.ensure_connected.assert_called()
        assert result.tool_name == "some_tool"

    @pytest.mark.asyncio
    async def test_invoke_skips_lazy_start_for_connected_server(self) -> None:
        """invoke() should not trigger lazy-start if server is already connected."""
        from pmcp.tools.handlers import GatewayTools
        from pmcp.types import ToolInfo, RiskHint

        mock_client_manager = MagicMock()
        mock_policy_manager = MagicMock()
        mock_policy_manager.is_tool_allowed.return_value = True
        mock_policy_manager.process_output.return_value = {
            "result": {"data": "ok"},
            "truncated": False,
            "summary": None,
            "raw_size": 100,
        }

        # Tool found immediately (server already connected)
        tool_info = ToolInfo(
            tool_id="connected-server::some_tool",
            server_name="connected-server",
            tool_name="some_tool",
            description="A tool",
            short_description="A tool",
            input_schema={"type": "object", "properties": {}},
            tags=["connected-server"],
            risk_hint=RiskHint.LOW,
        )
        mock_client_manager.get_tool.return_value = tool_info
        mock_client_manager.is_lazy_server.return_value = False
        mock_client_manager.is_server_online.return_value = True
        mock_client_manager.call_tool_with_task = AsyncMock(
            return_value=TaskReply({"result": "ok"}, None)
        )

        tools = GatewayTools(
            client_manager=mock_client_manager,
            policy_manager=mock_policy_manager,
        )

        result = await tools.invoke(
            {"tool_id": "connected-server::some_tool", "arguments": {}}
        )

        # Should NOT have triggered lazy-start since server is not lazy
        mock_client_manager.ensure_connected.assert_not_called()
        assert result.ok is True


class TestHealthOutputWithLazyServers:
    """Test that health output includes lazy servers with correct status."""

    @pytest.mark.asyncio
    async def test_health_shows_lazy_servers(self) -> None:
        """health() should include lazy servers with LAZY status."""
        from pmcp.tools.handlers import GatewayTools
        from pmcp.types import ServerStatus

        mock_client_manager = MagicMock()
        mock_policy_manager = MagicMock()

        # One online, one lazy
        statuses = [
            ServerStatus(
                name="online-server", status=ServerStatusEnum.ONLINE, tool_count=5
            ),
            ServerStatus(
                name="lazy-server", status=ServerStatusEnum.LAZY, tool_count=0
            ),
        ]
        mock_client_manager.get_all_server_statuses.return_value = statuses
        mock_client_manager.get_registry_meta.return_value = ("rev-123", 1234567890.0)

        tools = GatewayTools(
            client_manager=mock_client_manager,
            policy_manager=mock_policy_manager,
        )

        with patch.object(tools, "_load_provisioned_registry", return_value={}):
            result = await tools.health()

        assert len(result.servers) == 2
        server_dict = {s.name: s for s in result.servers}
        assert server_dict["online-server"].status == "online"
        assert server_dict["lazy-server"].status == "lazy"
