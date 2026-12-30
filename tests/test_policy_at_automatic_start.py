"""The operator's policy at the starts nobody asks for by name.

`provision`, `connect` and `restart` judge a manifest server's package before
they start it. These tests hold the automatic starts to the same gate: the
servers started at launch and by `gateway.refresh`, the ones `pmcp refresh`
starts to read their tools, and the first launch's description caching.

Every refusal has a control beside it: a server no list denies still starts.
Offline: nothing here spawns; the function that would is recorded instead.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest

from pmcp import cli, trust_store
from pmcp import server as server_module
from pmcp.client.manager import StartRefusal
from pmcp.config.loader import manifest_server_to_config
from pmcp.manifest import refresher
from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.policy.policy import PolicyManager
from pmcp.provision_gate import _argument_without_values, evaluate_provision
from pmcp.tools import handlers as handlers_module
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    DescriptionsCache,
    GeneratedServerDescriptions,
    LocalMcpServerConfig,
    McpTaskInfo,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from tests._timing import eventually
from tests.test_lifecycle_supersession import (
    _HANG_GUARD_S,
    _finish,
    _Gate,
    _held_resolution,
    _patched,
    _World,
)
from tests.test_pkgid_panel_fixes import _gateway as _provisioning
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
    monkeypatch.setattr(gateway, "offline", set(), raising=False)

    async def connect_all(configs: Any, *_: Any, **__: Any) -> list[str]:
        started.extend(config.name for config in configs)
        return []

    def statuses() -> list[ServerStatus]:
        return [
            ServerStatus(
                name=name,
                status=ServerStatusEnum.ERROR
                if name in cast(Any, gateway).offline
                else ServerStatusEnum.ONLINE,
                tool_count=1,
            )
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
    assert "hunter2" not in health.model_dump_json()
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
    stopped = [e for e in manager.events if e.startswith("disconnect_server:")]
    assert stopped == ["disconnect_server:playwright:True"]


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
    # `gateway.config_status` and `gateway.health` say so too, now it is down.
    status = await gateway.config_status()
    entries = {entry.name: entry for entry in status.entries}
    health = {server.name: server for server in (await gateway.health()).servers}
    for seen in (entries["playwright"], health["playwright"]):
        assert (seen.startup_policy == "skipped") is (body == PACKAGE_DENY)
        assert (seen.startup_skip_reason == "policy_denied") is (body == PACKAGE_DENY)
    assert entries["control"].startup_policy != "skipped"


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [PACKAGE_DENY, NO_LISTS])
async def test_refresh_stops_a_denied_server_that_is_still_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    manifest = _manifest()
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, body, manifest, auto_start=set()
    )
    starting = {
        name: manifest_server_to_config(manifest.servers[name])
        for name in ("playwright", "control")
    }
    monkeypatch.setattr(
        manager, "get_starting_configs", lambda: starting, raising=False
    )

    assert (await gateway.refresh({"reason": "test"})).ok is True

    stopped = [e for e in manager.events if e.startswith("disconnect_server:")]
    denied = body == PACKAGE_DENY
    assert stopped == (["disconnect_server:playwright:True"] if denied else [])


@pytest.mark.asyncio
async def test_refresh_judges_a_server_that_starts_while_it_works(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest()
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, PACKAGE_DENY, manifest, auto_start=set()
    )

    async def starts_two(*_: Any) -> list[str]:
        for name in ("playwright", "control"):
            manager.add_connected_server(
                manifest_server_to_config(manifest.servers[name])
            )
        return []

    monkeypatch.setattr(gateway, "_deliver_modern_config", starts_two)

    assert (await gateway.refresh({"reason": "test"})).ok is True

    assert list(manager.connected_config_map) == ["control"]
    observed = gateway._startup_observations["playwright"]
    assert observed.startup_skip_reason == "policy_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("auto_start", [set(ALL), set[str]()])
@pytest.mark.parametrize("pending", [False, True])
async def test_health_and_config_status_agree_on_a_newly_denied_running_server(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_start: set[str],
    pending: bool,
) -> None:
    """Both say what the last start or refresh decided, which a refresh that is
    itself refused does not change."""
    manifest = _manifest(playwright="@allowed/browser")
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, PACKAGE_DENY, manifest, auto_start=auto_start
    )
    if not auto_start:
        monkeypatch.setattr(
            gateway, "_load_provisioned_registry", lambda: {"playwright": None}
        )
    assert (await gateway.refresh({"reason": "first"})).ok is True
    manager.add_connected_server(
        manifest_server_to_config(manifest.servers["playwright"])
    )
    manifest.servers["playwright"] = _manifest().servers["playwright"]

    async def seen() -> list[tuple[Any, ...]]:
        entries = (await gateway.config_status()).entries
        servers = (await gateway.health()).servers
        return [
            (s.startup_policy, s.startup_skip_reason, s.auth_state)
            for s in (*entries, *servers)
            if s.name == "playwright"
        ]

    if pending:
        monkeypatch.setattr(manager, "get_pending_requests", lambda *_: [object()])
        assert (await gateway.refresh({"reason": "x"})).ok is False
    running, same = await seen()
    assert running == same
    assert running == ("eager" if auto_start else "lazy", None, "none")

    monkeypatch.setattr(manager, "get_pending_requests", lambda *_: [])
    assert (await gateway.refresh({"reason": "second"})).ok is True
    assert await seen() == [("skipped", "policy_denied", "policy_denied")] * 2


@pytest.mark.asyncio
async def test_health_keeps_a_more_specific_next_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, PACKAGE_DENY, _manifest(), auto_start=set(ALL)
    )
    await gateway.refresh({"reason": "test"})
    manager.set_server_statuses(
        [ServerStatus(name="playwright", status=ServerStatusEnum.ERROR, tool_count=0)]
    )
    monkeypatch.setattr(gateway, "_credential_rejected", lambda _name: True)
    monkeypatch.setattr(gateway, "_rejection_outranks", lambda *_: True)
    monkeypatch.setattr(gateway, "_credential_rejected_next_step", lambda _n: "Do it.")

    servers = {server.name: server for server in (await gateway.health()).servers}
    assert servers["playwright"].next_step == "Do it."


# --- a config that changes while a start is prepared -----------------------------


@pytest.fixture
def world() -> Iterator[_World]:
    made = _World()
    with _patched(made):
        yield made


def _real_refreshing(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    manifest: Manifest,
    *,
    auto_start: set[str],
    body: str = PACKAGE_DENY,
) -> GatewayTools:
    """`_refreshing` over the real client manager; only the spawn is fake."""
    _refreshing(tmp_path, monkeypatch, body, manifest, auto_start=auto_start)
    gateway = GatewayTools(
        client_manager=world.manager, policy_manager=_policy(tmp_path, body)
    )
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})
    world.manager.set_start_check(gateway.start_refusal)
    return gateway


@pytest.mark.parametrize("prepared", [True, False])
@pytest.mark.parametrize("package", ["@playwright/mcp@latest", "@allowed/other"])
async def test_a_config_swapped_in_while_a_refresh_works_is_judged(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    package: str,
    prepared: bool,
) -> None:
    """A second refresh registers the edited entry, not judged as it is lazy,
    while the first one still resolves the secrets of the entry it judged."""
    monkeypatch.setattr(handlers_module, "_has_references", lambda _config: prepared)
    manifest = _manifest(playwright="@allowed/browser")
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start={"playwright"}
    )
    gate, held = await _held_resolution(world, "playwright")
    with held:
        refresh = asyncio.create_task(gateway.refresh({"reason": "first"}))
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        edited = _manifest(playwright=package).servers["playwright"]
        manifest.servers["playwright"] = edited
        world.manager.register_lazy_configs([manifest_server_to_config(edited)])
        gate.open.set()
        result = await asyncio.wait_for(refresh, _HANG_GUARD_S)

    if package == "@allowed/other":
        assert world.spawned == ["npx"], result.errors
        return
    assert world.spawned == []
    assert "@playwright/mcp" in " ".join(result.errors or [])


@pytest.mark.parametrize("package", ["@playwright/mcp@latest", "@allowed/other"])
async def test_a_first_use_during_a_refresh_starts_no_denied_replacement(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: str
) -> None:
    """A tool call waits while the refresh stops another server. The refresh
    then registers the edited entry, which nobody has judged."""
    manifest = _manifest(playwright="@allowed/browser")
    gateway = _real_refreshing(world, tmp_path, monkeypatch, manifest, auto_start=set())
    await world.start(manifest_server_to_config(manifest.servers["control"]))
    world.manager.register_lazy_configs(
        [manifest_server_to_config(manifest.servers["playwright"])]
    )
    manifest.servers["playwright"] = _manifest(playwright=package).servers["playwright"]
    del manifest.servers["control"]
    gate = world.teardowns["control"] = _Gate()

    refresh = asyncio.create_task(gateway.refresh({"reason": "x"}))
    await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
    first_use = await world.queued(lambda: gateway._start_registered("playwright"))
    gate.open.set()
    await _finish(refresh, first_use)

    assert refresh.result().ok is True
    if package == "@allowed/other":
        assert first_use.result() is True and world.spawned == ["npx"]
        return
    assert world.spawned == []
    refused = first_use.exception()
    assert isinstance(refused, handlers_module._LazyStartRefused)
    assert refused.output.auth_state == "policy_denied"
    assert "@playwright/mcp" in (refused.output.message or "")


@pytest.mark.parametrize("change", ["package", "command", "none"])
@pytest.mark.parametrize("door", ["first use", "connect", "restart"])
async def test_an_entry_denied_while_a_start_is_prepared_is_refused_by_policy(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    door: str,
    change: str,
) -> None:
    """The start still resolves its secrets, so a refresh does not see it."""
    manager = world.manager
    manifest = _manifest(playwright="@allowed/browser")
    gateway = _real_refreshing(world, tmp_path, monkeypatch, manifest, auto_start=set())
    config = manifest_server_to_config(manifest.servers["playwright"])
    if door == "restart":
        await world.start(config)
    else:
        manager.register_lazy_configs([config])

    async def start() -> Any:
        if door == "connect":
            return await gateway.connect_server({"server_name": "playwright"})
        if door == "restart":
            return await gateway.restart_server({"server_name": "playwright"})
        try:
            return await gateway._start_registered("playwright")
        except handlers_module._LazyStartRefused as refused:
            return refused.output

    gate, held = await _held_resolution(world, "playwright")
    with held:
        started = asyncio.create_task(start())
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        entry = manifest.servers["playwright"]
        if change == "package":
            entry = dataclasses.replace(entry, package="@playwright/mcp")
        elif change == "command":
            entry = _manifest().servers["playwright"]
        manifest.servers["playwright"] = entry
        if door == "restart":
            manager.publish_config(manifest_server_to_config(entry))
        else:
            assert (await gateway.refresh({"reason": "x"})).ok is True
        gate.open.set()
        answer = await asyncio.wait_for(started, _HANG_GUARD_S)

    if change == "none":
        assert world.spawned == ["npx"]
        return
    assert world.spawned == []
    assert answer.ok is False and answer.auth_state == "policy_denied"
    assert answer.action == ("restart" if door == "restart" else "connect")
    assert "Refused to start" in answer.message
    assert "@playwright/mcp" in answer.message
    assert "config_changed" not in str(answer)
    if door == "restart":
        # Refused before the teardown, the running instance stays up.
        assert manager.is_server_online("playwright") is (change == "command")


@pytest.mark.parametrize("ended", [False, True])
async def test_a_refused_restart_counts_the_tasks_active_when_it_answers(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, ended: bool
) -> None:
    """Refused before its teardown, it leaves the running instance's tasks:
    one that ended while the restart waited is not counted."""
    manager = world.manager
    manifest = _manifest(playwright="@allowed/browser")
    gateway = _real_refreshing(world, tmp_path, monkeypatch, manifest, auto_start=set())
    await world.start(manifest_server_to_config(manifest.servers["playwright"]))
    running = manager._clients["playwright"]

    def record(task_id: str, status: str) -> None:
        info = McpTaskInfo(task_id=task_id, status=status)
        manager._record_task(
            "playwright", info, requestor_context=None, connection=running
        )

    record("one", "working")
    record("two", "working")
    gate, held = await _held_resolution(world, "playwright")
    with held:
        restart = asyncio.create_task(
            gateway.restart_server({"server_name": "playwright"})
        )
        await asyncio.wait_for(gate.entered.wait(), _HANG_GUARD_S)
        manifest.servers["playwright"] = _manifest().servers["playwright"]
        manager.publish_config(
            manifest_server_to_config(manifest.servers["playwright"])
        )
        if ended:
            record("two", "completed")
        gate.open.set()
        answer = await asyncio.wait_for(restart, _HANG_GUARD_S)

    assert answer.auth_state == "policy_denied" and world.spawned == []
    assert answer.active_task_count == (1 if ended else 2)
    assert answer.cancelled_task_count == answer.skipped_task_count == 0
    # A connect answer counts no tasks, whether refused or not.
    refused = StartRefusal("Refused: a policy.")
    connect = gateway._start_refused_output("playwright", "connect", refused)
    assert connect.active_task_count == 0


@pytest.mark.parametrize("denied", [True, False])
async def test_every_other_start_asks_the_policy_too(
    world: _World, monkeypatch: pytest.MonkeyPatch, denied: bool
) -> None:
    """A reconnect, `ClientManager.refresh` and the handover of a process."""
    manager = world.manager
    config = manifest_server_to_config(_manifest().servers["control"])
    refusal = StartRefusal("Refused: a policy.")
    manager.set_start_check(lambda _config: refusal if denied else None)

    async def no_wait(*_: Any) -> None: ...

    manager._servers["control"] = ServerStatus(
        name="control", status=ServerStatusEnum.OFFLINE, tool_count=0
    )
    with monkeypatch.context() as patched:
        patched.setattr("pmcp.client.manager.asyncio.sleep", no_wait)
        await asyncio.wait_for(
            manager._reconnect_loop("control", config), _HANG_GUARD_S
        )
    assert world.spawned == ([] if denied else ["npx"])
    if denied:
        assert manager._servers["control"].last_error == (
            f"{refusal} pmcp has stopped reconnecting: once that is settled, call "
            "gateway.connect_server or gateway.refresh."
        )

    world.spawned.clear()
    assert await manager.refresh([config]) == ([refusal] if denied else [])
    assert world.spawned == ([] if denied else ["npx"])

    process = await world._spawn("handed over")
    if denied:
        with pytest.raises(Exception, match="a policy"):
            await manager.adopt_process("control", process, config)
    else:
        await manager.adopt_process("control", process, config)
    assert manager.is_server_online("control") is not denied


async def test_a_start_check_that_raises_refuses(world: _World) -> None:
    def broken(_config: ResolvedServerConfig) -> str | None:
        raise RuntimeError("unreadable")

    world.manager.set_start_check(broken)
    server = _manifest().servers["control"]
    assert world.manager._start_refusal(manifest_server_to_config(server))


def test_the_gateway_installs_the_start_check(tmp_path: Path) -> None:
    policy_path = tmp_path / "gateway-policy.yaml"
    policy_path.write_text(PACKAGE_DENY + SERVER_DENY, encoding="utf-8")
    gateway = server_module.GatewayServer(
        project_root=tmp_path, policy_path=policy_path, cache_dir=tmp_path / "cache"
    )
    refusal = gateway._client_manager._start_refusal
    servers = _manifest().servers
    by_name = manifest_server_to_config(servers["selected"])
    by_package = manifest_server_to_config(
        dataclasses.replace(servers["playwright"], name="other")
    )
    assert "blocked by policy" in (refusal(by_name) or "")
    assert "@playwright/mcp" in (refusal(by_package) or "")
    assert refusal(manifest_server_to_config(servers["control"])) is None


@pytest.mark.parametrize("change", ["denied", "removed", "none"])
async def test_a_refresh_ends_the_reconnect_of_a_server_it_refuses_or_removes(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """A crashed server between two attempts has no client and no start."""
    manager = world.manager
    manifest = _manifest(playwright="@allowed/browser")
    gateway = _real_refreshing(world, tmp_path, monkeypatch, manifest, auto_start=set())
    config = manifest_server_to_config(manifest.servers["playwright"])
    manager.publish_config(config)

    async def waiting(*_: Any, **__: Any) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "_reconnect_loop", waiting)
    manager._schedule_reconnect("playwright", config)
    task = manager._reconnect_tasks["playwright"]
    if change == "denied":
        # The command stays the same.
        manifest.servers["playwright"] = dataclasses.replace(
            manifest.servers["playwright"], package="@playwright/mcp"
        )
    elif change == "removed":
        del manifest.servers["playwright"]

    result = await asyncio.wait_for(gateway.refresh({"reason": "x"}), _HANG_GUARD_S)

    assert result.ok is True, result.errors
    if change == "none":
        assert not task.done()
        task.cancel()
        return
    await eventually(task.done, message="the reconnect was not ended")
    assert not manager.is_lazy_server("playwright")
    observed = gateway._startup_observations.get("playwright")
    denied = observed is not None and observed.startup_skip_reason == "policy_denied"
    assert denied is (change == "denied")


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
@pytest.mark.parametrize("cached", [False, True])
async def test_pmcp_refresh_with_every_server_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    described: list[str],
    cached: bool,
) -> None:
    """Writes no empty cache, which would end the gateway's own first-launch
    caching; an existing one is kept, and not reported as refreshed."""
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    policy_path = tmp_path / "operator-policy.yaml"
    policy_path.write_text("servers:\n  denylist: ['*']\n", encoding="utf-8")
    cache_path = tmp_path / "cache" / "descriptions.yaml"
    if cached:
        entry = GeneratedServerDescriptions(
            package="@playwright/mcp",
            package_type="npm",
            version="1.0.0",
            generated_at="2026-01-01T00:00:00Z",
            capability_summary="",
            tools=[],
        )
        refresher.save_descriptions_cache(
            DescriptionsCache(
                generated_at="", gateway_version="", servers={"playwright": entry}
            ),
            cache_path,
        )

    argv = ("--policy", policy_path, "refresh", "--cache-dir", cache_path.parent)
    assert await _pmcp(monkeypatch, *argv) == 0

    assert described == []
    out = capsys.readouterr().out
    assert "Refreshed 0 servers" in out and "1.0.0" not in out
    assert cache_path.exists() is cached
    assert ("Cache saved" in out) is cached
    if cached:
        kept = refresher.load_descriptions_cache(cache_path)
        assert kept is not None and list(kept.servers) == ["playwright"]


@pytest.mark.asyncio
async def test_pmcp_refresh_obeys_the_policy_of_the_project_it_is_given(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str]
) -> None:
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    project = tmp_path / "project"
    project.mkdir()
    policy_path = project / ".mcp-gateway-policy.yaml"
    policy_path.write_text(PACKAGE_DENY, encoding="utf-8")
    trust_store.record(
        policy_path, policy_path.read_bytes(), "project_policy", "approved"
    )

    argv = ("refresh", "--cache-dir", tmp_path / "cache")
    assert await _pmcp(monkeypatch, "--project", project, *argv) == 0
    assert described == ["control"]


@pytest.mark.asyncio
@pytest.mark.parametrize("extra", [(), ("--check-versions",)])
async def test_pmcp_refresh_stops_on_a_named_policy_it_cannot_load(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    described: list[str],
    extra: tuple[str, ...],
) -> None:
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    argv = ("refresh", "--policy", tmp_path / "absent.yaml", *extra)
    with pytest.raises(ValueError, match="explicit policy"):
        await _pmcp(monkeypatch, *argv, "--cache-dir", tmp_path / "cache")
    assert described == []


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
async def test_pmcp_refresh_of_an_unknown_server_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    described: list[str],
) -> None:
    monkeypatch.setattr(refresher, "load_manifest", lambda **_: _manifest())
    cache = tmp_path / "cache"

    argv = ("refresh", "--cache-dir", cache, "--server", "nope")
    assert await _pmcp(monkeypatch, *argv) == 1
    assert "nope is not in the manifest" in capsys.readouterr().err

    path = cache / "descriptions.yaml"
    await refresher.refresh_all(manifest=_manifest(), cache_path=path, servers=["nope"])
    assert described == []
    assert not path.exists()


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
async def test_description_caching_skips_a_server_that_did_not_come_up(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, described: list[str]
) -> None:
    gateway, started = _launching(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start=set(ALL)
    )
    cast(Any, gateway).offline = {"selected"}

    await gateway.initialize()

    assert started == ALL
    assert described == ["playwright", "control"]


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


# --- what a refusal shows ------------------------------------------------------------


@pytest.mark.parametrize(
    ("argument", "shown"),
    [
        *[
            (f"--registry{separator}hunter2", "--registry<redacted>")
            for separator in ("=", " ", ":", ",", ";", "|", "/", "@", "+", "\t", "é")
        ],
        ("--registry=https://user:hunter2@r.test", "--registry<redacted>"),
        ("--//registry.npmjs.org/:_authToken=hunter2", "<redacted>"),
        ("--//registry.npmjs.org/:_authToken:hunter2", "<redacted>"),
        ("--https://user:hunter2@r.test/", "--https<redacted>"),
        ("-phunter2", "-p<redacted>"),
        ("-p:hunter2", "-p<redacted>"),
        ("-=hunter2", "<redacted>"),
        ("-pgithub:user:hunter2@acme/tool", "-p<redacted>"),
        ("git+https://hunter2@github.com/acme/tool", "git+https://<redacted>"),
        ("https://r.test/tool.tgz?token=hunter2", "https://<redacted>"),
        ("github:user:hunter2@acme/tool", "github:<redacted>"),
        ("user:hunter2@r.test:acme/tool", "<redacted>"),
        ("tool@https://user:hunter2@r.test/", "tool@<redacted>"),
        ("acme/tool#hunter2", "acme/tool<redacted>"),
        ("file:///tmp/hunter2", "file://<redacted>"),
        ("hunter2//r.test", "<redacted>"),
        # Nothing to withhold.
        ("--registry", "--registry"),
        ("-c", "-c"),
        ("--_authToken", "--_authToken"),
        ("github:acme/tool", "github:acme/tool"),
        ("./local-package", "./local-package"),
        ("file:./local-package", "file:./local-package"),
    ],
)
def test_an_argument_is_shown_without_what_may_be_a_credential(
    argument: str, shown: str
) -> None:
    assert _argument_without_values(argument) == shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "argument",
    [
        "--registry=https://user:hunter2@r.test",
        "--//registry.npmjs.org/:_authToken=hunter2",
        "--//registry.npmjs.org/:_authToken:hunter2",
        "--password:hunter2",
        "--password,hunter2",
        "-phunter2",
        "git+https://x:hunter2@github.com/acme/tool",
    ],
)
async def test_no_refusal_shows_a_credential_in_an_overlays_argument(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    capsys: pytest.CaptureFixture[str],
    described: list[str],
    argument: str,
) -> None:
    server = _manifest_server("selected", args=["-y", argument, "x"])
    manifest = _manifest()
    manifest.servers["selected"] = server
    policy = _policy(tmp_path, PACKAGE_DENY)

    with caplog.at_level(logging.DEBUG):
        gateway, _manager, _jobs = _provisioning(
            monkeypatch, policy, manifest_servers=manifest.servers
        )
        answers = [
            await gateway.provision({"server_name": "selected"}),
            await gateway.connect_server({"server_name": "selected"}),
            await gateway.restart_server({"server_name": "selected"}),
        ]
        started, _ = _refreshing(
            tmp_path, monkeypatch, PACKAGE_DENY, manifest, auto_start={"selected"}
        )
        assert (await started.refresh({"reason": "x"})).ok is True
        health = {s.name: s for s in (await started.health()).servers}["selected"]
        monkeypatch.setattr(refresher, "load_manifest", lambda **_: manifest)
        argv = ("--policy", tmp_path / "gateway-policy.yaml", "refresh")
        assert await _pmcp(monkeypatch, *argv, "--server", "selected") == 1

    decision = evaluate_provision(server, None, source="manifest", policy=policy)
    err = capsys.readouterr().err
    shown = [health.next_step, err, caplog.text, decision.remedy]
    for text in (*(a.message for a in answers), *shown):
        assert text is not None
        assert "cannot place the argument" in text
        assert "<redacted>" in text
        assert "hunter2" not in text
    assert described == []
