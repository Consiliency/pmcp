"""Tests for lazy-start server semantics (Phase 2)."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.client.manager import TaskReply
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig, ServerStatusEnum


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
            assert "lazy-server" in manager._connect_tasks
            assert not staying.done()
            # No second start while one is live: a new caller joins it.
            joining = asyncio.create_task(manager.ensure_connected("lazy-server"))
            await _until(lambda: _waiting(joining), "the new caller never waited")
            assert start.starts == 1
            start.release.set()
            assert await asyncio.wait_for(staying, 30.0) is True
            assert await asyncio.wait_for(joining, 30.0) is True
        assert (start.starts, start.cancelled, start.finished) == (1, 0, 1)
        assert manager._connect_tasks == {}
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
                tasks.append(manager._connect_tasks["lazy-server"])
                # Not out of reach: teardown still finds it.
                assert tasks[1] in manager._background_tasks_for(
                    server_name="lazy-server"
                )
                start.release.set()
                await _until(lambda: tasks[1].done(), "the start never finished")
                await _until(
                    lambda: manager._connect_tasks == {},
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
                lambda: manager._connect_tasks == {},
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
            manager._connect_tasks["lazy-server"].cancel()
            assert await asyncio.wait_for(waiter, 30.0) is False
        assert (start.starts, start.cancelled) == (1, 1)
        assert manager._connect_tasks == {}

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
