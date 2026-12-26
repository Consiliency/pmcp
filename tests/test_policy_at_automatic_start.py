"""The operator's policy at the starts nobody asks for by name.

`provision`, `connect` and `restart` judge a manifest server's package before
they start it. These tests hold the automatic starts to the same gate: the
servers started at launch and by `gateway.refresh`, the ones `pmcp refresh`
starts to read their tools, and the first launch's description caching.

Every refusal has a control beside it: a server no list denies still starts.
Offline: nothing here spawns; the function that would is recorded instead.
"""

from __future__ import annotations

import dataclasses
import logging
import sys
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from pmcp import cli
from pmcp import server as server_module
from pmcp.config.loader import manifest_server_to_config
from pmcp.manifest import refresher
from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers as handlers_module
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    DescriptionsCache,
    LocalMcpServerConfig,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from tests.test_pkgid_panel_fixes import _manifest_server, _policy
from tests.test_summary import make_tool
from tests.test_tools import MockClientManager

NO_LISTS = "servers: {}\n"
PACKAGE_DENY = 'packages:\n  denylist:\n    - "@playwright/*"\n'
SERVER_DENY = "servers:\n  denylist: [playwright, selected]\n"
ALL = ["playwright", "selected", "control"]


def _bodies(*cases: tuple[str, Any]) -> list[Any]:
    names = {NO_LISTS: "no-lists", PACKAGE_DENY: "package", SERVER_DENY: "server"}
    return [pytest.param(*case, id=names[case[0]]) for case in cases]


def _manifest(
    *, legacy: bool = False, playwright: str = "@playwright/mcp@latest"
) -> Manifest:
    return Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "playwright": _manifest_server(
                "playwright", args=["-y", playwright], auto_start=legacy
            ),
            # The package is named by an npx selector.
            "selected": _manifest_server(
                "selected",
                args=["-y", "-p", "@playwright/mcp", "mcp"],
                auto_start=legacy,
            ),
            "control": _manifest_server(
                "control", args=["-y", "@allowed/server"], auto_start=legacy
            ),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )


def _break_the_gate_for(monkeypatch: pytest.MonkeyPatch, package: str) -> None:
    evaluate = PolicyManager.evaluate_package_name_policy

    def broken(self: PolicyManager, name: str) -> Any:
        if name == package:
            raise RuntimeError("the lists cannot be read")
        return evaluate(self, name)

    monkeypatch.setattr(PolicyManager, "evaluate_package_name_policy", broken)


# --- at launch ---------------------------------------------------------------


def _launching(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    manifest: Manifest,
    *,
    auto_start: set[str],
    configured: list[ResolvedServerConfig] | None = None,
) -> tuple[server_module.GatewayServer, list[str]]:
    """A gateway about to `initialize()`, and the names it will start."""
    policy_path = tmp_path / "gateway-policy.yaml"
    policy_path.write_text(body, encoding="utf-8")
    monkeypatch.setattr(server_module, "load_configs", lambda **_: configured or [])
    monkeypatch.setattr(server_module, "load_manifest", lambda **_: manifest)
    monkeypatch.setattr(
        server_module, "load_enabled_auto_start", lambda **_: auto_start
    )
    monkeypatch.setattr(server_module, "load_disabled_auto_start", lambda **_: set())
    gateway = server_module.GatewayServer(
        project_root=tmp_path, policy_path=policy_path, cache_dir=tmp_path / "cache"
    )
    manager = gateway._client_manager
    started: list[str] = []

    async def connect_all(configs: Any, *_: Any, **__: Any) -> list[str]:
        started.extend(config.name for config in configs)
        return []

    def statuses() -> list[ServerStatus]:
        return [
            ServerStatus(name=name, status=ServerStatusEnum.ONLINE, tool_count=1)
            for name in started
        ]

    monkeypatch.setattr(manager, "connect_all", connect_all)
    monkeypatch.setattr(manager, "start_health_monitor", lambda: None)
    monkeypatch.setattr(manager, "get_all_server_statuses", statuses)
    monkeypatch.setattr(
        manager, "get_all_tools", lambda: [make_tool(n, "one") for n in started]
    )
    return gateway, started


@pytest.fixture
def described(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The servers the description refresh starts, in place of starting them."""
    names: list[str] = []

    async def refresh_server(config: ServerConfig, *_: Any, **__: Any) -> None:
        names.append(config.name)

    monkeypatch.setattr(refresher, "refresh_server", refresh_server)
    return names


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    ("body", "expected"), _bodies((PACKAGE_DENY, ["control"]), (NO_LISTS, ALL))
)
async def test_launch_does_not_auto_start_a_denylisted_manifest_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    described: list[str],
    body: str,
    expected: list[str],
    legacy: bool,
) -> None:
    if legacy:
        monkeypatch.setenv("PMCP_LEGACY_MANIFEST_AUTOSTART", "1")
    gateway, started = _launching(
        tmp_path,
        monkeypatch,
        body,
        _manifest(legacy=legacy),
        auto_start=set() if legacy else set(ALL),
    )

    await gateway.initialize()

    assert started == expected
    assert described == expected
    for name in set(ALL) - set(expected):
        observed = gateway._gateway_tools._startup_observations[name]
        assert observed.startup_policy == "skipped"
        assert observed.startup_skip_reason == "policy_denied"


@pytest.mark.asyncio
async def test_a_launch_refusal_reports_the_usual_remedy(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    described: list[str],
) -> None:
    """In `gateway.health` for every server; in the log only for an entry pmcp
    ships, since an overlay's arguments are never logged at start."""
    manifest = _manifest()
    manifest.servers["playwright"] = dataclasses.replace(
        manifest.servers["playwright"], entry_origin="shipped_manifest"
    )
    hidden = "--registry=https://user:hunter2@registry.test"
    manifest.servers["selected"] = _manifest_server(
        "selected", args=["-y", hidden, "x"], entry_origin="operator_overlay"
    )
    gateway, started = _launching(
        tmp_path, monkeypatch, PACKAGE_DENY, manifest, auto_start=set(ALL)
    )

    with caplog.at_level(logging.INFO):
        await gateway.initialize()
    assert started == ["control"]

    health = await gateway._gateway_tools.health()
    steps = {s.name: (s.auth_state, s.next_step or "") for s in health.servers}
    for name, quoted in (("playwright", "@playwright/mcp"), ("selected", "--registry")):
        auth_state, next_step = steps[name]
        assert auth_state == "policy_denied"
        assert quoted in next_step and "packages.denylist" in next_step

    skipped = [m for m in caplog.messages if m.startswith("Skipping startup entry")]
    assert len(skipped) == 2
    assert all("policy_denied" in message for message in skipped)
    assert any("@playwright/mcp is on a packages.denylist" in m for m in skipped)
    assert "hunter2" not in caplog.text


@pytest.mark.asyncio
async def test_a_failing_package_check_refuses_that_server_only_at_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str]
) -> None:
    _break_the_gate_for(monkeypatch, "@playwright/mcp")
    gateway, started = _launching(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start=set(ALL)
    )

    await gateway.initialize()

    assert started == ["control"]
    observed = gateway._gateway_tools._startup_observations["playwright"]
    assert observed.startup_skip_reason == "policy_denied"


# --- at gateway.refresh --------------------------------------------------------


def _refreshing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    manifest: Manifest,
    *,
    auto_start: set[str],
) -> tuple[GatewayTools, MockClientManager]:
    monkeypatch.setattr(handlers_module, "load_configs", lambda **_: [])
    monkeypatch.setattr(handlers_module, "load_manifest", lambda **_: manifest)
    monkeypatch.setattr(
        handlers_module, "load_enabled_auto_start", lambda **_: auto_start
    )
    monkeypatch.setattr(handlers_module, "load_disabled_auto_start", lambda **_: set())
    manager = MockClientManager()
    gateway = GatewayTools(
        client_manager=cast(Any, manager), policy_manager=_policy(tmp_path, body)
    )
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})
    return gateway, manager


@pytest.mark.asyncio
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.parametrize(
    ("body", "expected"), _bodies((PACKAGE_DENY, ["control"]), (NO_LISTS, ALL))
)
async def test_refresh_does_not_auto_start_a_denylisted_manifest_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
    expected: list[str],
    legacy: bool,
) -> None:
    if legacy:
        monkeypatch.setenv("PMCP_LEGACY_MANIFEST_AUTOSTART", "1")
    gateway, manager = _refreshing(
        tmp_path,
        monkeypatch,
        body,
        _manifest(legacy=legacy),
        auto_start=set() if legacy else set(ALL),
    )

    result = await gateway.refresh({"reason": "test"})

    assert result.ok is True
    assert [config.name for config in manager.connected_configs] == expected
    # `gateway.config_status` answers as the refresh did.
    status = await gateway.config_status()
    policies = {entry.name: entry.startup_policy for entry in status.entries}
    assert {n for n, policy in policies.items() if policy == "eager"} == set(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_start", [set(ALL), set[str]()])
async def test_refresh_stops_a_server_whose_new_package_is_denylisted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, auto_start: set[str]
) -> None:
    """The overlay named an allowed package when the server was started, and
    names a denied one now."""
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, PACKAGE_DENY, _manifest(), auto_start=auto_start
    )
    before = _manifest(playwright="@allowed/browser")
    for name in ("playwright", "control"):
        manager.add_connected_server(manifest_server_to_config(before.servers[name]))

    result = await gateway.refresh({"reason": "test"})

    assert result.ok is True
    assert "playwright" not in manager.connected_config_map
    assert "playwright" not in [config.name for config in manager.connected_configs]
    assert "control" in manager.connected_config_map
    assert "disconnect_server:control" not in manager.events


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_start", [set(ALL), set[str]()])
@pytest.mark.parametrize("body", [PACKAGE_DENY, NO_LISTS])
async def test_refresh_stops_a_denied_server_whose_command_did_not_change(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_start: set[str],
    body: str,
) -> None:
    """Also one that was started on first use, not by `autoStart`."""
    manifest = _manifest()
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, body, manifest, auto_start=auto_start
    )
    for name in ("playwright", "control"):
        manager.add_connected_server(manifest_server_to_config(manifest.servers[name]))

    result = await gateway.refresh({"reason": "test"})

    assert result.ok is True
    assert "control" in manager.connected_config_map
    assert ("playwright" in manager.connected_config_map) is (body == NO_LISTS)
    observed = gateway._startup_observations["playwright"]
    assert (observed.startup_skip_reason == "policy_denied") is (body == PACKAGE_DENY)


@pytest.mark.asyncio
async def test_a_failing_package_check_refuses_that_server_only_at_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break_the_gate_for(monkeypatch, "@playwright/mcp")
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start=set(ALL)
    )

    result = await gateway.refresh({"reason": "test"})

    assert result.ok is True
    assert [config.name for config in manager.connected_configs] == ["control"]


# --- pmcp refresh ----------------------------------------------------------------


async def _pmcp(monkeypatch: pytest.MonkeyPatch, *argv: str | Path) -> int:
    """Run ``pmcp <argv>`` as typed; its exit status."""
    monkeypatch.setattr(sys, "argv", ["pmcp", *map(str, argv)])
    monkeypatch.setattr(cli, "setup_logging", lambda *_a, **_k: None)
    try:
        await cli.async_main(cli.parse_args())
    except SystemExit as stop:
        return stop.code if isinstance(stop.code, int) else 1
    return 0


@pytest.mark.asyncio
@pytest.mark.parametrize("given", ["before", "after", "exported"])
@pytest.mark.parametrize(
    ("body", "expected"),
    _bodies((PACKAGE_DENY, ["control"]), (SERVER_DENY, ["control"]), (NO_LISTS, ALL)),
)
async def test_pmcp_refresh_starts_only_what_the_policy_allows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    described: list[str],
    body: str,
    expected: list[str],
    given: str,
) -> None:
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    policy_path = tmp_path / "operator-policy.yaml"
    policy_path.write_text(body, encoding="utf-8")
    option = ("--policy", policy_path)
    before = option if given == "before" else ()
    after = option if given == "after" else ()
    if given == "exported":
        monkeypatch.setenv("PMCP_POLICY", str(policy_path))

    status = await _pmcp(
        monkeypatch, *before, "refresh", *after, "--cache-dir", tmp_path / "cache"
    )

    assert status == 0
    assert described == expected
    out = capsys.readouterr().out
    assert ("playwright, selected" in out) is (expected != ALL)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [PACKAGE_DENY, SERVER_DENY])
async def test_pmcp_refresh_of_a_refused_server_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    described: list[str],
    body: str,
) -> None:
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    policy_path = tmp_path / "operator-policy.yaml"
    policy_path.write_text(body, encoding="utf-8")
    cache = tmp_path / "cache"
    argv = ("--policy", policy_path, "refresh", "--cache-dir", cache, "--server")

    assert await _pmcp(monkeypatch, *argv, "playwright") != 0
    err = capsys.readouterr().err
    assert "playwright" in err and "policy" in err
    assert described == []
    # An empty cache would end the gateway's own first-launch caching.
    assert not (cache / "descriptions.yaml").exists()

    assert await _pmcp(monkeypatch, *argv, "control") == 0
    assert described == ["control"]


@pytest.mark.asyncio
async def test_refresh_all_without_a_policy_uses_the_operators_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str]
) -> None:
    policy_path = Path.home() / ".claude" / "gateway-policy.yaml"
    policy_path.parent.mkdir(parents=True, exist_ok=True)
    policy_path.write_text(PACKAGE_DENY, encoding="utf-8")

    await refresher.refresh_all(manifest=_manifest(), cache_path=tmp_path / "d.yaml")
    assert described == ["control"]

    # No names is no servers, not every server.
    await refresher.refresh_all(
        manifest=_manifest(), cache_path=tmp_path / "d.yaml", servers=[]
    )
    assert described == ["control"]


# --- first-launch description caching ----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [PACKAGE_DENY, NO_LISTS])
async def test_description_caching_starts_no_package_the_operator_does_not_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str], body: str
) -> None:
    """A `.mcp.json` server is not the manifest server that shares its name."""
    own = ResolvedServerConfig(
        name="playwright",
        source="project",
        config=LocalMcpServerConfig(command="node", args=["/opt/mine.js"]),
    )
    gateway, started = _launching(
        tmp_path,
        monkeypatch,
        body,
        _manifest(),
        auto_start={"playwright", "control"},
        configured=[own],
    )

    await gateway.initialize()

    assert started == ["playwright", "control"]
    assert described == ["control"]


@pytest.mark.asyncio
async def test_description_caching_passes_the_gateways_policy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    refresh_all = AsyncMock(
        return_value=DescriptionsCache(generated_at="", gateway_version="", servers={})
    )
    monkeypatch.setattr(server_module, "refresh_all", refresh_all)
    gateway, _started = _launching(
        tmp_path, monkeypatch, PACKAGE_DENY, _manifest(), auto_start=set(ALL)
    )

    await gateway.initialize()

    call = refresh_all.await_args
    assert call is not None
    assert call.kwargs["servers"] == ["control"]
    assert call.kwargs["policy"] is gateway._policy_manager


@pytest.mark.asyncio
async def test_description_caching_with_only_configured_servers_writes_no_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str]
) -> None:
    own = ResolvedServerConfig(
        name="mine",
        source="project",
        config=LocalMcpServerConfig(command="node", args=["/opt/mine.js"]),
    )
    gateway, started = _launching(
        tmp_path,
        monkeypatch,
        NO_LISTS,
        _manifest(),
        auto_start={"mine"},
        configured=[own],
    )

    await gateway.initialize()

    assert started == ["mine"]
    assert described == []
    assert not list((tmp_path / "cache").rglob("descriptions.yaml"))
