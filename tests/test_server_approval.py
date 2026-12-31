"""Marked catalog servers are off until the user allows each one.

The mark is ``risk`` in the shipped manifest; the answer is a record written by
``pmcp trust approve-server``. Every way a server can start asks the same rule,
so each test here refuses first, records the answer, and starts the same server
in the same gateway. Offline: what would spawn a server is recorded instead.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch

import pytest

from pmcp import cli, package_approvals, server_approvals, trust_store
from pmcp.config import loader as loader_module
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
)
from pmcp.client.manager import ClientManager
from pmcp.credential_state import CredentialUnavailableError
from pmcp.env_store import read_store, record_env_origin
from pmcp.errors import GatewayException
from pmcp.manifest import loader as manifest_loader
from pmcp.manifest import refresher
from pmcp.manifest.installer import InstallJob
from pmcp.manifest.loader import Manifest, ServerConfig, load_manifest
from pmcp.manifest.package_identity import PackageIdentity
from pmcp.provision_gate import (
    ServerOff,
    evaluate_provision,
    manifest_refusal,
    marked_catalog_servers,
    server_off,
)
from pmcp.tools import handlers as handlers_module
from pmcp.types import (
    DescriptionsCache,
    ServerRisk,
    ServerStatus,
    ServerStatusEnum,
)
from tests.test_lifecycle_supersession import _HANG_GUARD_S, _patched, _World
from tests.test_pkgid_panel_fixes import _gateway, _manifest_server, _policy
from tests.test_policy_at_automatic_start import (
    _launching,
    _real_refreshing,
    _refreshing,
)
from tests.test_summary import make_tool

NO_LISTS = "servers: {}\n"
WHY = "It can send messages in your name."
COMMAND = "pmcp trust approve-server marked"
Allow = Callable[..., None]


def _manifest(**extra: Any) -> Manifest:
    risk = ServerRisk(can=["send"], why=WHY)
    return Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "marked": _manifest_server(
                "marked", args=["-y", "@acme/marked"], risk=risk, **extra
            ),
            "control": _manifest_server("control", args=["-y", "@acme/control"]),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )


def _says_what_to_do(text: str | None) -> None:
    assert text is not None
    assert WHY in text and f"`{COMMAND}`" in text
    assert "Do not run this command yourself" in text


@pytest.fixture
def world() -> Iterator[_World]:
    made = _World()
    with _patched(made):
        yield made


# --- every way a server can start -------------------------------------------------


@pytest.mark.parametrize("door", ["provision", "connect", "restart"])
async def test_a_start_by_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow, door: str
) -> None:
    gateway, manager, jobs = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), _manifest().servers
    )
    start = {
        "provision": gateway.provision,
        "connect": gateway.connect_server,
        "restart": gateway.restart_server,
    }[door]

    refused: Any = await start({"server_name": "marked"})
    assert refused.ok is False
    _says_what_to_do(refused.message)
    assert refused.refusal_reason == "server_not_allowed"
    assert refused.approve_command == COMMAND
    # Not a policy verdict: the user can change it.
    assert refused.auth_state != "policy_denied"
    assert (jobs.calls, manager.connected) == ([], [])

    allow_servers("marked")
    allowed: Any = await start({"server_name": "marked"})
    assert allowed.ok is True and allowed.approve_command is None
    assert len(jobs.calls) + len(manager.connected) == 1


async def test_an_update_probe(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    gateway, _, _ = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), _manifest().servers
    )
    probes: list[list[str]] = []

    async def probe(command: list[str], env: Any = None) -> tuple[bool, str]:
        probes.append(command)
        return False, "probe output"

    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)

    refused = await gateway.update_server({"server_name": "marked"})
    _says_what_to_do(refused.message)
    assert refused.approve_command == COMMAND and probes == []

    allow_servers("marked")
    await gateway.update_server({"server_name": "marked"})
    assert probes


async def test_the_first_call_a_reconnect_and_an_adoption(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
) -> None:
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=NO_LISTS
    )
    manager = world.manager
    config = manifest_server_to_config(manifest.servers["marked"])
    manager.register_lazy_configs([config])

    answer = await gateway.invoke({"tool_id": "marked::tool", "arguments": {}})
    assert answer.ok is False and answer.approve_command == COMMAND
    assert answer.refusal_reason == "server_not_allowed"
    error = json.loads((answer.errors or [""])[0])
    _says_what_to_do(error["message"])
    # Only the user can change it, so the same call is not to be repeated.
    assert error["retryable"] is False
    with pytest.raises(GatewayException) as undescribed:
        await gateway.describe({"tool_id": "marked::tool"})
    assert undescribed.value.retryable is False
    _says_what_to_do(undescribed.value.message)
    refusal = gateway.start_refusal(config)
    assert refusal is not None and refusal.approve_command == COMMAND

    async def no_wait(*_: Any) -> None: ...

    async def reconnect() -> None:
        manager._servers["marked"] = ServerStatus(
            name="marked", status=ServerStatusEnum.OFFLINE, tool_count=0
        )
        with monkeypatch.context() as patched:
            patched.setattr("pmcp.client.manager.asyncio.sleep", no_wait)
            await asyncio.wait_for(
                manager._reconnect_loop("marked", config), _HANG_GUARD_S
            )

    await reconnect()
    _says_what_to_do(manager._servers["marked"].last_error)
    # A tool call does not start it again after that, so both texts say what does.
    (seen,) = [s for s in (await gateway.health()).servers if s.name == "marked"]
    assert seen.status == "error"
    assert "gateway.connect_server or gateway.refresh" in (seen.error or "")
    assert "gateway.connect_server(server_name='marked')" in (seen.next_step or "")
    assert world.spawned == []
    process = await world._spawn("handed over")
    with pytest.raises(Exception, match="is off"):
        await manager.adopt_process("marked", process, config)

    world.spawned.clear()
    allow_servers("marked")
    await reconnect()
    assert world.spawned == ["npx"]
    await manager.disconnect_server("marked", force=True)
    manager.register_lazy_configs([config])
    assert await gateway._start_registered("marked") is True
    assert world.spawned == ["npx", "npx"]
    await manager.disconnect_server("marked", force=True)
    await manager.adopt_process("marked", process, config)
    assert manager.is_server_online("marked")


async def test_the_mark_that_was_registered_counts_after_the_entry_changed(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=NO_LISTS
    )
    world.manager.register_lazy_configs(
        [manifest_server_to_config(manifest.servers["marked"])]
    )
    manifest.servers["marked"] = dataclasses.replace(
        manifest.servers["marked"], args=["-y", "@acme/other"], risk=None
    )
    with pytest.raises(handlers_module._LazyStartRefused) as refused:
        await gateway._start_registered("marked")
    assert refused.value.output.approve_command == COMMAND
    assert world.spawned == []


async def test_a_provision_of_what_is_registered_carries_the_command(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The catalog's entry is another one now, so what is registered starts."""
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=NO_LISTS
    )
    world.manager.register_lazy_configs(
        [manifest_server_to_config(manifest.servers["marked"])]
    )
    manifest.servers["marked"] = dataclasses.replace(
        manifest.servers["marked"], args=["-y", "@acme/newer"]
    )
    answer = await gateway.provision({"server_name": "marked"})
    assert answer.ok is False and world.spawned == []
    assert answer.refusal_reason == "server_not_allowed"
    assert answer.approve_command == COMMAND


async def test_auto_start_at_launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    allow_servers: Allow,
) -> None:
    described: list[str] = []

    async def refresh_server(config: ServerConfig, *_: Any, **__: Any) -> None:
        described.append(config.name)

    monkeypatch.setattr(refresher, "refresh_server", refresh_server)

    monkeypatch.setattr(handlers_module, "load_manifest", lambda **_: _manifest())

    def launching() -> Any:
        return _launching(
            tmp_path,
            monkeypatch,
            NO_LISTS,
            _manifest(),
            auto_start={"marked", "control"},
        )

    gateway, started = launching()
    with caplog.at_level(logging.WARNING):
        await gateway.initialize()
    assert started == described == ["control"]
    # One line for all of them, for the person who runs pmcp.
    (said,) = [m for m in caplog.messages if "off until" in m]
    assert f"run: {COMMAND} (" in said and "yourself" not in said
    assert not [m for m in caplog.messages if m.startswith("Skipping startup entry")]
    # It stays known, so a call after the approval starts it.
    assert "marked" in gateway._client_manager._lazy_configs
    tools = gateway._gateway_tools
    observed = tools._startup_observations["marked"]
    assert observed.startup_skip_reason == "not_allowed"
    health = {s.name: s for s in (await tools.health()).servers}
    assert health["marked"].startup_skip_reason == "not_allowed"
    _says_what_to_do(health["marked"].next_step)

    allow_servers("marked")
    health = {s.name: s for s in (await tools.health()).servers}
    assert health["marked"].startup_skip_reason is None
    assert health["marked"].startup_policy == "lazy"

    gateway, started = launching()
    await gateway.initialize()
    assert started == ["marked", "control"]


async def test_gateway_refresh_starts_it_once_allowed_and_stops_it_once_revoked(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
) -> None:
    gateway = _real_refreshing(
        world,
        tmp_path,
        monkeypatch,
        _manifest(),
        auto_start={"marked", "control"},
        body=NO_LISTS,
    )
    manager = world.manager

    def online() -> set[str]:
        return {n for n in ("marked", "control") if manager.is_server_online(n)}

    assert (await gateway.refresh({"reason": "off"})).ok is True
    assert online() == {"control"}
    assert "marked" in manager._lazy_configs
    allow_servers("marked")
    assert (await gateway.refresh({"reason": "on"})).ok is True
    assert online() == {"marked", "control"}

    assert server_approvals.revoke_servers(["marked"]) == []
    # The one that runs keeps running until the refresh.
    assert online() == {"marked", "control"}
    assert (await gateway.refresh({"reason": "off again"})).ok is True
    assert online() == {"control"}
    assert "marked" in manager._lazy_configs
    with pytest.raises(handlers_module._LazyStartRefused):
        await gateway._start_registered("marked")


def test_pmcp_refresh(tmp_path: Path, allow_servers: Allow) -> None:
    manifest, policy = _manifest(), _policy(tmp_path, NO_LISTS)
    refused = refresher.refused_targets(manifest, manifest.servers, policy)
    assert list(refused) == ["marked"]
    _says_what_to_do(refused["marked"])
    allow_servers("marked")
    assert refresher.refused_targets(manifest, manifest.servers, policy) == {}


async def test_disconnect_is_never_refused(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
) -> None:
    allow_servers("marked")
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=NO_LISTS
    )
    await world.start(manifest_server_to_config(manifest.servers["marked"]))
    server_approvals.revoke_servers(["marked"])
    answer = await gateway.disconnect_server({"server_name": "marked"})
    assert answer.ok is True
    assert not world.manager.is_server_online("marked")


# --- the order of the checks ------------------------------------------------------


@pytest.mark.parametrize(
    "body",
    ["servers:\n  denylist: [marked]\n", 'packages:\n  denylist: ["@acme/marked"]\n'],
)
async def test_a_denylist_wins_over_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow, body: str
) -> None:
    allow_servers("marked")
    gateway, manager, jobs = _gateway(
        monkeypatch, _policy(tmp_path, body), _manifest().servers
    )
    for start in (gateway.provision, gateway.connect_server):
        answer: Any = await start({"server_name": "marked"})
        assert answer.ok is False and answer.auth_state == "policy_denied"
        assert answer.approve_command is None
    assert (jobs.calls, manager.connected) == ([], [])


@pytest.mark.parametrize("door", ["provision", "connect"])
async def test_the_approval_comes_before_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow, door: str
) -> None:
    monkeypatch.delenv("MARKED_TEST_KEY", raising=False)
    servers = _manifest(requires_api_key=True, env_var="MARKED_TEST_KEY").servers
    gateway, _, _ = _gateway(monkeypatch, _policy(tmp_path, NO_LISTS), servers)
    start = gateway.provision if door == "provision" else gateway.connect_server
    first: Any = await start({"server_name": "marked"})
    assert first.approve_command == COMMAND
    assert "MARKED_TEST_KEY" not in str(first.message)
    allow_servers("marked")
    second: Any = await start({"server_name": "marked"})
    assert second.ok is False and second.approve_command is None
    assert "MARKED_TEST_KEY" in second.model_dump_json()


async def test_a_key_can_be_stored_while_the_server_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    monkeypatch.setenv("MARKED_TEST_KEY", "placeholder")
    monkeypatch.delenv("MARKED_TEST_KEY")
    servers = _manifest(requires_api_key=True, env_var="MARKED_TEST_KEY").servers
    gateway, _, _ = _gateway(monkeypatch, _policy(tmp_path, NO_LISTS), servers)
    asked = {"server_name": "marked", "credential": "a-value", "scope": "user"}
    stored = await gateway.auth_connect(asked)
    assert stored.ok is True and stored.approve_command == COMMAND
    assert "Stored" in stored.message
    _says_what_to_do(stored.message)
    assert stored.next_step and COMMAND in stored.next_step
    allow_servers("marked")
    stored = await gateway.auth_connect(asked)
    assert stored.approve_command is None and stored.next_step
    assert stored.next_step.startswith("gateway.provision")


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("winner", ["overlay", "environment", None])
async def test_a_stored_key_the_server_does_not_use_and_a_server_that_is_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
    winner: str | None,
    running: bool,
) -> None:
    """Both are said, and nobody is sent to a restart that would be refused."""
    monkeypatch.setenv("MARKED_TEST_KEY", "exported")
    if winner == "environment":
        record_env_origin("MARKED_TEST_KEY", "external")
    else:
        monkeypatch.delenv("MARKED_TEST_KEY")
    servers = _manifest(requires_api_key=True, env_var="MARKED_TEST_KEY").servers
    gateway, manager, _ = _gateway(monkeypatch, _policy(tmp_path, NO_LISTS), servers)
    monkeypatch.setattr(gateway, "_has_own_key", lambda _name: winner == "overlay")
    monkeypatch.setattr(manager, "is_server_online", lambda _name: running)
    asked = {"server_name": "marked", "credential": "a-value", "scope": "user"}
    for allowed in (False, True):
        if allowed:
            allow_servers("marked")
        told = await gateway.auth_connect(asked)
        assert told.ok is True and told.next_step
        assert ("overlay sets a key" in told.message) is (winner == "overlay")
        assert ("own environment" in told.message) is (winner == "environment")
        restart = allowed and running and winner is None
        assert ("gateway.restart_server" in told.message) is restart
        assert ("restart_server" in told.next_step) is restart
        assert (told.approve_command == COMMAND) is not allowed
        assert (COMMAND in told.next_step) is not allowed
        assert ".." not in told.message and "  " not in told.message
        if not allowed:
            _says_what_to_do(told.message)


@pytest.mark.parametrize(
    "body",
    ["servers:\n  denylist: [marked]\n", 'packages:\n  denylist: ["@acme/marked"]\n'],
)
async def test_a_stored_key_of_a_denied_server_is_no_reason_to_allow_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    monkeypatch.setenv("MARKED_TEST_KEY", "placeholder")
    monkeypatch.delenv("MARKED_TEST_KEY")
    servers = _manifest(requires_api_key=True, env_var="MARKED_TEST_KEY").servers
    gateway, _, _ = _gateway(monkeypatch, _policy(tmp_path, body), servers)
    told = await gateway.auth_connect(
        {"server_name": "marked", "credential": "a-value", "scope": "user"}
    )
    assert "approve-server" not in told.model_dump_json()


# --- what is wrong with the approvals means "off" ---------------------------------


def _record(**changed: Any) -> dict[str, Any]:
    good = {
        "name": "marked",
        "recorded_at": "2026-12-28T00:00:00+00:00",
        "pmcp_version": "4.0.1",
    }
    return {**good, **changed}


def _store(*records: Any, version: Any = 1) -> str:
    return json.dumps({"version": version, "records": list(records)})


def _put(text: str, mode: int = 0o600) -> Path:
    path = server_approvals.server_approvals_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    path.chmod(mode)
    return path


def _off() -> ServerOff | None:
    return server_off(_manifest().servers["marked"])


def test_a_good_file_turns_the_server_on() -> None:
    _put(_store(_record()))
    assert _off() is None


@pytest.mark.parametrize(
    "text",
    [
        "",
        "not json",
        "[]",
        '{"version": 1}',
        '{"version": 1, "records": {"marked": true}}',
        _store(_record(), version=2),
        _store(_record(), version=None),
        _store(_record(), version=True),
        _store(_record(), version=1.0),
        _store(_record(), "marked"),
        _store(_record(), _record(name="")),
        _store(_record(), _record(name=["other"])),
        _store(_record(), _record(name="other", recorded_at="yesterday")),
        _store(_record(), _record(name="other", pmcp_version=None)),
    ],
)
def test_a_malformed_file_turns_nothing_on(text: str) -> None:
    path = _put(text)
    off = _off()
    assert off is not None and "cannot use its list" in off
    _says_what_to_do(off)
    # And no write replaces what could not be read.
    with pytest.raises(trust_store.TrustStoreError):
        server_approvals.approve_servers(["marked"])
    assert path.read_text(encoding="utf-8") == text


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX owners and modes")
@pytest.mark.parametrize("mode", [0o620, 0o602, 0o666])
def test_a_file_others_can_write_turns_nothing_on(mode: int) -> None:
    _put(_store(_record()), mode)
    assert _off() is not None
    with pytest.raises(trust_store.TrustStoreError, match="other users can write"):
        server_approvals.server_approvals()


@pytest.mark.skipif(not hasattr(os, "geteuid"), reason="POSIX owners and modes")
def test_a_file_of_another_user_turns_nothing_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _put(_store(_record()))
    owner = path.stat().st_uid
    monkeypatch.setattr(os, "geteuid", lambda: owner + 1)
    if owner == 0:  # pragma: no cover -- root's file counts for everybody
        assert _off() is None
        return
    assert _off() is not None
    with pytest.raises(trust_store.TrustStoreError, match="another user"):
        server_approvals.server_approvals()


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="needs a FIFO")
def test_something_that_is_no_file_turns_nothing_on_and_does_not_hang() -> None:
    path = server_approvals.server_approvals_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    os.mkfifo(path, 0o600)
    assert _off() is not None
    with pytest.raises(trust_store.TrustStoreError, match="not a regular file"):
        server_approvals.server_approvals()
    path.unlink()
    path.mkdir()
    assert _off() is not None


def test_a_file_in_a_checkout_turns_nothing_on(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "pmcp").mkdir()
    config = Path(os.environ["HOME"]) / ".config"
    config.mkdir(exist_ok=True)
    (config / "pmcp").symlink_to(repo / "pmcp")
    _put(_store(_record()))
    marked = _manifest().servers["marked"]
    assert server_off(marked, project_root=tmp_path / "other") is None
    assert server_off(marked, project_root=repo) is not None
    # Also through the gate and the gateway, which know the project they serve.
    policy = _policy(tmp_path, NO_LISTS)
    assert manifest_refusal(marked, policy) is None
    policy._project_root = repo
    assert manifest_refusal(marked, policy) is not None


def test_without_posix_owners_the_file_is_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """As on Windows, which has no `os.geteuid`."""
    monkeypatch.delattr(os, "geteuid", raising=False)
    _put(_store(_record()), 0o666)
    assert _off() is None


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_the_file_is_private(allow_servers: Allow) -> None:
    allow_servers("marked", "other")
    path = server_approvals.server_approvals_path()
    assert path.stat().st_mode & 0o777 == 0o600
    assert set(server_approvals.server_approvals()) == {"marked", "other"}


# --- the mark travels with the entry, and is not part of its identity -------------


def test_the_mark_is_not_in_the_fingerprint() -> None:
    marked = _manifest().servers["marked"]
    config = manifest_server_to_config(marked)
    plain = manifest_server_to_config(dataclasses.replace(marked, risk=None))
    assert config.risk is not None and plain.risk is None
    assert ClientManager._fingerprint(config) == ClientManager._fingerprint(plain)
    assert config.model_dump() == plain.model_dump()


# --- what counts as the user's own answer -----------------------------------------


def _overlay(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


WHOLE = """servers:
  playwright:
    description: mine
    keywords: [browser]
    command: my-browser
    args: []
"""


def test_a_whole_entry_in_the_users_overlay_is_on(tmp_path: Path) -> None:
    policy = _policy(tmp_path, NO_LISTS)
    assert manifest_refusal(load_manifest().servers["playwright"], policy)
    _overlay(Path(os.environ["HOME"]) / ".pmcp" / "manifest.yaml", WHOLE)
    entry = load_manifest().servers["playwright"]
    assert entry.command == "my-browser"
    assert manifest_refusal(entry, policy) is None


def test_a_whole_entry_of_a_project_is_on_only_once_the_file_is_approved(
    tmp_path: Path, approve_project_file: Callable[[Path], None]
) -> None:
    policy = _policy(tmp_path, NO_LISTS)
    overlay = _overlay(tmp_path / ".pmcp" / "manifest.yaml", WHOLE)

    def refusal() -> str | None:
        entry = load_manifest(project_root=tmp_path).servers["playwright"]
        return manifest_refusal(entry, policy)

    assert refusal() is not None
    approve_project_file(overlay)
    assert refusal() is None


@pytest.mark.parametrize(
    "text",
    [
        "server_env:\n  playwright: {DEBUG: '1'}\n",
        "server_version:\n  playwright: 0.0.41\n",
    ],
)
def test_a_patch_in_an_overlay_turns_nothing_on(tmp_path: Path, text: str) -> None:
    _overlay(Path(os.environ["HOME"]) / ".pmcp" / "manifest.yaml", text)
    entry = load_manifest().servers["playwright"]
    assert manifest_refusal(entry, _policy(tmp_path, NO_LISTS)) is not None


@pytest.mark.parametrize("where", ["own", "custom", "project"])
def test_an_entry_in_a_config_file(
    tmp_path: Path,
    approve_project_file: Callable[[Path], None],
    where: str,
) -> None:
    """On in the user's own file and in `-c`; a project's once approved. An empty
    entry only refers to the catalog, so it turns nothing on."""
    path = {
        "own": Path(os.environ["HOME"]) / ".mcp.json",
        "custom": tmp_path / "custom.json",
        "project": tmp_path / ".mcp.json",
    }[where]
    custom = path if where == "custom" else None
    policy = _policy(tmp_path, NO_LISTS)
    manifest = load_manifest()

    def starts(entry: dict[str, Any]) -> bool:
        path.write_text(json.dumps({"mcpServers": {"playwright": entry}}))
        if where == "project":
            assert not load_configs(project_root=tmp_path)
            approve_project_file(path)
        resolution = resolve_startup_configs(
            configured_configs=load_configs(
                project_root=tmp_path, custom_config_path=custom
            ),
            manifest_servers=manifest.servers,
            enabled_auto_start={"playwright"},
            package_refusal=lambda server: manifest_refusal(server, policy),
        )
        return "playwright" in {config.name for config in resolution.eager_configs}

    assert starts({"command": "my-browser", "args": []}) is True
    assert starts({"env": {"DEBUG": "1"}}) is True
    assert starts({}) is False


# --- nothing an agent can write turns a server on ---------------------------------


@pytest.mark.parametrize(
    "body",
    [
        "servers:\n  allowlist: ['*']\n",
        "packages:\n  allowlist: ['*']\n",
        "servers:\n  allowlist: [marked]\npackages:\n  allowlist: ['@acme/marked']\n",
    ],
)
def test_no_allowlist_is_an_approval(tmp_path: Path, body: str) -> None:
    refusal = manifest_refusal(_manifest().servers["marked"], _policy(tmp_path, body))
    assert isinstance(refusal, ServerOff)


async def test_auto_start_and_a_provisioned_record_turn_nothing_on(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, manager = _refreshing(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start={"marked"}
    )
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {"marked": None})
    assert (await gateway.refresh({"reason": "x"})).ok is True
    assert "marked" not in {config.name for config in manager.connected_configs}


def _playwright(name: str) -> tuple[ServerConfig, PackageIdentity]:
    entry = _manifest_server(name, args=["-y", "@playwright/mcp@0.0.41"])
    identity = PackageIdentity(
        registry="npm",
        name="@playwright/mcp",
        resolved_version="0.0.41",
        integrity=None,
    )
    return entry, identity


ANY_PACKAGE = 'packages:\n  allowlist: ["*"]\n'
APPROVE_PLAYWRIGHT = "`pmcp trust approve-server playwright`"
APPROVE_VERSION = "`pmcp trust approve-package @playwright/mcp@0.0.41`"


@pytest.mark.parametrize("name", ["playwright", "playwright-2", "browser"])
def test_a_registered_server_with_the_package_of_a_marked_one(
    tmp_path: Path, allow_servers: Allow, name: str
) -> None:
    """A policy pattern lets an agent register packages, not these."""
    policy = _policy(tmp_path, ANY_PACKAGE)
    entry, identity = _playwright(name)
    assert [s.name for s in marked_catalog_servers(entry)] == ["playwright"]

    def decide() -> Any:
        return evaluate_provision(entry, identity, source="discovered", policy=policy)

    refused = decide()
    assert refused.reason == "not_approved" and isinstance(refused.remedy, ServerOff)
    assert refused.remedy.approve_command == APPROVE_PLAYWRIGHT.strip("`")
    allow_servers("playwright")
    assert decide().reason == "policy_allowed"
    server_approvals.revoke_servers(["playwright"])
    package_approvals.approve_package(identity)
    assert decide().reason == "package_approved"


@pytest.mark.parametrize(
    ("body", "first"), [(ANY_PACKAGE, "server"), (NO_LISTS, "package")]
)
async def test_its_refusal_says_why_and_what_the_server_can_do(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
    body: str,
    first: str,
) -> None:
    gateway, manager, jobs = _gateway(monkeypatch, _policy(tmp_path, body))
    entry, identity = _playwright("browser")
    gateway._discovered_server_configs["browser"] = entry
    gateway._discovered_server_identities["browser"] = identity
    risk = load_manifest().servers["playwright"].risk
    assert risk is not None
    command = {"server": APPROVE_PLAYWRIGHT, "package": APPROVE_VERSION}[first]
    for start in (gateway.provision, gateway.connect_server):
        refused: Any = await start({"server_name": "browser"})
        assert refused.ok is False
        assert "@playwright/mcp" in refused.message and risk.why in refused.message
        assert APPROVE_PLAYWRIGHT in refused.message
        assert APPROVE_VERSION in refused.message
        assert "Do not run" in refused.message
        assert ("package pattern" in refused.message) is (body == ANY_PACKAGE)
        assert refused.refusal_reason == "server_not_allowed"
        # The command that lets this start, and not only the catalog's server.
        assert refused.approve_command == command.strip("`")
        assert f"then try again: {command}" in refused.message
    assert (jobs.calls, manager.connected) == ([], [])
    await asyncio.to_thread(_run, *command.strip("`").split()[1:])
    assert (await gateway.connect_server({"server_name": "browser"})).ok is True


@pytest.mark.parametrize("packages", [ANY_PACKAGE, ""])
def test_nobody_is_sent_to_allow_a_server_that_the_policy_refuses(
    tmp_path: Path, packages: str
) -> None:
    policy = _policy(tmp_path, f"servers:\n  denylist: [playwright]\n{packages}")
    entry, identity = _playwright("browser")
    decision = evaluate_provision(entry, identity, source="discovered", policy=policy)
    assert isinstance(decision.remedy, ServerOff)
    assert "approve-server" not in decision.remedy
    assert decision.remedy.approve_command == APPROVE_VERSION.strip("`")


def test_one_of_two_catalog_servers_with_the_package_is_enough(
    tmp_path: Path, allow_servers: Allow
) -> None:
    """`sentry` and `sentry-remote` name the same package."""
    entry = _manifest_server("errors", args=["-y", "@sentry/mcp-server@1.0.0"])
    identity = PackageIdentity("npm", "@sentry/mcp-server", "1.0.0", None)
    policy = _policy(tmp_path, ANY_PACKAGE)

    def reason() -> str:
        return evaluate_provision(
            entry, identity, source="discovered", policy=policy
        ).reason

    assert len(marked_catalog_servers(entry)) == 2
    assert reason() == "not_approved"
    allow_servers("sentry")
    assert reason() == "policy_allowed"


def test_every_marked_server_is_found_by_its_own_entry() -> None:
    for name, server in manifest_loader.shipped_servers().items():
        is_marked = bool(server.risk and server.risk.can)
        assert (name in {s.name for s in marked_catalog_servers(server)}) == is_marked
        # Under another name too, by its address or package, if it has one.
        renamed = dataclasses.replace(server, name="another-name")
        found = {s.name for s in marked_catalog_servers(renamed)}
        assert (name in found) == is_marked, name


def test_a_python_package_is_found_however_it_is_written() -> None:
    entry = _manifest_server("mine", command="uvx", args=["MCP_Server.Git"])
    assert [s.name for s in marked_catalog_servers(entry)] == ["git"]


# --- what an agent is told --------------------------------------------------------


async def test_catalog_search_and_request_capability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    gateway, _, _ = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), _manifest().servers
    )

    async def candidate() -> Any:
        found = await gateway.catalog_search(
            {"query": "marked", "include_offline": True}
        )
        (one,) = [c for c in found.manifest_candidates or [] if c.name == "marked"]
        return one

    off = await candidate()
    assert off.needs_user_approval is True and off.approve_command == COMMAND
    assert off.provisionable is False and off.provision_tool is None
    asked = await gateway.request_capability({"query": "marked"})
    _says_what_to_do(asked.message)
    assert asked.candidates and asked.candidates[0].needs_user_approval is True
    assert "Ask the user" in (asked.recommendation or "")

    allow_servers("marked")
    on = await candidate()
    assert on.needs_user_approval is False and on.approve_command is None
    assert on.provisionable is True
    asked = await gateway.request_capability({"query": "marked"})
    assert "approve-server" not in asked.model_dump_json()


async def _category(gateway: Any) -> Any:
    found = await gateway.request_capability({"query": "browser automation"})
    assert found.status == "pick_from_category" and found.recommendation
    return found


async def test_a_category_that_is_all_off_is_a_question_for_the_user(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    gateway, _, _ = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), load_manifest().servers
    )
    found = await _category(gateway)
    names = [c.name for c in found.candidates]
    assert len(names) > 2 and all(c.needs_user_approval for c in found.candidates)
    assert found.recommendation.startswith("Ask the user")
    assert "gateway.provision" not in found.message
    assert all(name in found.message for name in names)

    # One is on: it comes first, and only it is to be provisioned.
    allow_servers(names[-1])
    found = await _category(gateway)
    assert [c.name for c in found.candidates][0] == names[-1]
    assert not found.candidates[0].needs_user_approval
    assert "gateway.provision" in found.message
    assert "that is on" in found.recommendation
    assert "gateway.provision" in found.recommendation
    assert "Off until the user turns them on" in found.message

    allow_servers(*names)
    found = await _category(gateway)
    assert "approve" not in found.message and "that is on" not in found.recommendation


async def test_catalog_search_beside_cached_tools_and_an_entry_of_the_users_own(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    """Cached tools hide the candidate of a server that can start, no other one."""
    gateway, _ = _refreshing(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start=set()
    )
    monkeypatch.setattr(
        gateway,
        "_get_cached_tools_for_offline_servers",
        lambda: [make_tool("marked", "marked_do")],
    )

    async def candidates() -> list[str]:
        found = await gateway.catalog_search(
            {"query": "marked", "include_offline": True}
        )
        assert [card.server for card in found.results] == ["marked"]
        return [c.name for c in found.manifest_candidates or []]

    assert await candidates() == ["marked"]
    own = manifest_server_to_config(_manifest_server("marked", args=["-y", "@me/x"]))
    own = own.model_copy(update={"source": "user"})
    with monkeypatch.context() as patched:
        patched.setattr(handlers_module, "load_configs", lambda **_: [own])
        assert await candidates() == []
        told = await gateway.request_capability({"query": "marked"})
        assert "approve-server" not in told.model_dump_json()
    allow_servers("marked")
    assert await candidates() == []


async def test_status_answers_name_only_servers_somebody_wanted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    auto_start: set[str] = set()
    gateway, _ = _refreshing(
        tmp_path, monkeypatch, NO_LISTS, load_manifest(), auto_start=auto_start
    )

    async def answers() -> str:
        health, status = await gateway.health(), await gateway.config_status()
        return health.model_dump_json() + status.model_dump_json()

    assert "approve-server" not in await answers()
    auto_start.add("playwright")
    assert (await gateway.refresh({"reason": "x"})).ok is True
    text = await answers()
    assert "approve-server playwright" in text
    assert "approve-server github" not in text and "approve-server git`" not in text
    await gateway.provision({"server_name": "git"})
    assert "approve-server git`" in (await gateway.config_status()).model_dump_json()
    allow_servers("playwright", "git")
    assert "approve-server" not in await answers()


def test_the_startup_policy_answer_says_that_the_server_is_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow
) -> None:
    gateway, _, _ = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), _manifest().servers
    )
    config = tmp_path / "config.json"
    config.write_text('{"mcpServers": {}}', encoding="utf-8")
    monkeypatch.setattr(gateway, "_custom_config_path", config)

    async def codes() -> list[str]:
        preview = await gateway.set_startup_policy(
            {"operation": "add", "names": ["marked"], "source": "custom"}
        )
        return [diagnostic.code for diagnostic in preview.diagnostics]

    assert "server_not_allowed" in asyncio.run(codes())
    allow_servers("marked")
    assert "server_not_allowed" not in asyncio.run(codes())


# --- what a refresh and a withdrawn overlay leave behind --------------------------


@pytest.mark.parametrize("package", ["@acme/own", "@acme/marked"])
async def test_an_overlay_that_no_longer_counts_starts_nothing(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: str
) -> None:
    """The user's whole entry was registered, then the catalog's took its place."""
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=NO_LISTS
    )
    own = dataclasses.replace(
        manifest.servers["marked"], args=["-y", package], risk=None
    )
    world.manager.register_lazy_configs([manifest_server_to_config(own)])
    with pytest.raises(handlers_module._LazyStartRefused) as refused:
        await gateway._start_registered("marked")
    output = refused.value.output
    assert world.spawned == []
    if package == "@acme/marked":  # just what the catalog runs
        assert output.approve_command == COMMAND
        return
    # An approval would be for the catalog's server, and start the old entry.
    assert output.approve_command is None and "approve" not in output.message
    assert "gateway.refresh" in output.message
    assert (await gateway.refresh({"reason": "x"})).ok is True
    with pytest.raises(handlers_module._LazyStartRefused) as refused:
        await gateway._start_registered("marked")
    assert refused.value.output.approve_command == COMMAND


async def test_nor_with_the_catalogs_package_on_the_denylist(
    world: _World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    manifest = _manifest()
    body = 'packages:\n  denylist: ["@acme/marked"]\n'
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=body
    )
    own = dataclasses.replace(
        manifest.servers["marked"], args=["-y", "@acme/own"], risk=None
    )
    world.manager.register_lazy_configs([manifest_server_to_config(own)])
    with pytest.raises(handlers_module._LazyStartRefused) as refused:
        await gateway._start_registered("marked")
    assert world.spawned == []
    assert "gateway.refresh" in refused.value.output.message


def _unreadable_key(monkeypatch: pytest.MonkeyPatch, name: str = "marked") -> None:
    """The key of ``name`` cannot be looked up, so pmcp makes no config for it."""
    convert = loader_module._manifest_server_to_config

    def converting(server: ServerConfig, *args: Any, **kwargs: Any) -> Any:
        if server.name == name:
            raise CredentialUnavailableError("store_unreadable")
        return convert(server, *args, **kwargs)

    monkeypatch.setattr(loader_module, "_manifest_server_to_config", converting)


async def test_a_refresh_keeps_no_old_registration_of_a_server_that_is_off(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Allow,
) -> None:
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, _manifest(), auto_start={"marked"}, body=NO_LISTS
    )
    manager = world.manager
    old = dataclasses.replace(_manifest_server("marked", args=["-y", "@acme/old"]))
    manager.register_lazy_configs([manifest_server_to_config(old)])
    _unreadable_key(monkeypatch)

    assert (await gateway.refresh({"reason": "the entry is gone"})).ok is True
    assert "marked" not in manager._lazy_configs
    answer = await gateway.invoke({"tool_id": "marked::tool", "arguments": {}})
    assert answer.ok is False and world.spawned == []

    async def seen() -> list[tuple[Any, ...]]:
        servers = (await gateway.health()).servers
        entries = (await gateway.config_status()).entries
        return [
            (one.startup_policy, one.startup_skip_reason, one.credential_reason)
            for one in (*servers, *entries)
            if one.name == "marked"
        ]

    assert [state[:2] for state in await seen()] == [("skipped", "not_allowed")] * 2
    # Once it is allowed, what still keeps it from starting is said.
    allow_servers("marked")
    problem = ("skipped", "credential_unavailable", "store_unreadable")
    assert await seen() == [problem] * 2


@pytest.mark.allow_servers("marked")
@pytest.mark.parametrize("auto_start", [{"marked"}, set[str]()])
async def test_a_refresh_stops_a_revoked_server_whose_key_cannot_be_read(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    auto_start: set[str],
) -> None:
    manifest = _manifest()
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=auto_start, body=NO_LISTS
    )
    await world.start(manifest_server_to_config(manifest.servers["marked"]))
    _unreadable_key(monkeypatch)
    # Allowed, it keeps running: the key is a problem of the store.
    assert (await gateway.refresh({"reason": "x"})).ok is True
    assert world.manager.is_server_online("marked")
    server_approvals.revoke_servers(["marked"])
    assert (await gateway.refresh({"reason": "x"})).ok is True
    assert not world.manager.is_server_online("marked")


def _jobs(monkeypatch: pytest.MonkeyPatch, jobs: list[InstallJob]) -> list[str]:
    """``jobs`` as the installs of this process; the ids of those cancelled."""
    cancelled: list[str] = []

    class Jobs:
        def get_all_jobs(self) -> list[InstallJob]:
            return jobs

        async def cancel_job(self, job_id: str) -> bool:
            cancelled.append(job_id)
            return True

    monkeypatch.setattr(handlers_module, "get_job_manager", Jobs)
    return cancelled


@pytest.mark.parametrize("body", [NO_LISTS, "servers:\n  denylist: [marked]\n"])
async def test_a_refresh_stops_the_unfinished_install_of_a_revoked_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Allow, body: str
) -> None:
    allow_servers("marked")
    gateway, _ = _refreshing(tmp_path, monkeypatch, body, _manifest(), auto_start=set())
    jobs = [
        InstallJob("1", "marked", "installing", process=cast(Any, object())),
        InstallJob("2", "control", "installing", process=cast(Any, object())),
        InstallJob("3", "marked", "complete"),
    ]
    cancelled = _jobs(monkeypatch, jobs)
    assert (await gateway.refresh({"reason": "on"})).ok is True
    assert cancelled == []
    server_approvals.revoke_servers(["marked"])
    assert (await gateway.refresh({"reason": "off"})).ok is True
    assert cancelled == ["1"]


@pytest.mark.allow_servers("marked")
async def test_a_refresh_goes_on_when_the_catalog_cannot_be_read_during_an_install(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    own = manifest_server_to_config(_manifest_server("own", args=["-y", "@acme/own"]))
    own = own.model_copy(update={"source": "user"})
    await world.start(own)
    body = "servers:\n  denylist: [own]\n"
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, _manifest(), auto_start=set(), body=body
    )

    def unreadable(**_: Any) -> Manifest:
        raise PermissionError(13, "Permission denied")

    monkeypatch.setattr(handlers_module, "load_configs", lambda **_: [own])
    monkeypatch.setattr(handlers_module, "load_manifest", unreadable)
    process = cast(Any, object())
    cancelled = _jobs(
        monkeypatch,
        [
            InstallJob("1", "marked", "installing", process=process),
            # The user's own entry is on, whatever the catalog says.
            InstallJob("2", "own", "installing", process=process),
        ],
    )
    assert world.manager.is_server_online("own")
    with caplog.at_level(logging.WARNING):
        assert (await gateway.refresh({"reason": "x"})).ok is True
    assert not world.manager.is_server_online("own")
    assert cancelled == ["1"]
    said = [r.getMessage() for r in caplog.records if "install of" in r.getMessage()]
    assert len(said) == 1 and "'marked'" in said[0] and "PermissionError" in said[0]


# --- `pmcp update` and `pmcp refresh` ---------------------------------------------


async def test_an_update_of_an_off_server_leaves_no_trace_in_the_status_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`pmcp update --all` asks for every server pmcp knows."""
    gateway, _ = _refreshing(
        tmp_path, monkeypatch, NO_LISTS, load_manifest(), auto_start=set()
    )
    answer = await gateway.update_server({"server_name": "playwright"})
    assert answer.ok is False
    assert answer.refusal_reason == "server_not_allowed"
    assert answer.approve_command == "pmcp trust approve-server playwright"
    for told in (await gateway.health(), await gateway.config_status()):
        assert "approve-server" not in told.model_dump_json()


@pytest.mark.parametrize("body", [NO_LISTS, 'packages:\n  denylist: ["@acme/*"]\n'])
async def test_an_update_asks_the_denylist_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, body: str
) -> None:
    gateway, _, _ = _gateway(monkeypatch, _policy(tmp_path, body), _manifest().servers)
    answer = await gateway.update_server({"server_name": "marked"})
    assert (answer.approve_command == COMMAND) is (body == NO_LISTS)
    assert ("denied by policy" in answer.message) is (body != NO_LISTS)


def _answering(
    monkeypatch: pytest.MonkeyPatch, answers: Callable[[str, dict[str, Any]], Any]
) -> None:
    """`ClientManager` as the CLI uses it, with a gateway that says ``answers``."""

    async def connect_all(*_: Any, **__: Any) -> list[str]:
        return []

    async def call_tool(_self: Any, tool: str, arguments: Any, **_: Any) -> Any:
        return answers(tool.rsplit("::", 1)[-1], arguments)

    monkeypatch.setattr(ClientManager, "connect_all", connect_all)
    monkeypatch.setattr(ClientManager, "call_tool", call_tool)
    monkeypatch.setattr(cli, "_gateway_tool_id", lambda _manager, name: name)
    monkeypatch.setattr(cli, "_extract_tool_payload", lambda raw: raw)


def _off_answer(name: str) -> dict[str, Any]:
    command = f"pmcp trust approve-server {name}"
    return {
        "ok": False,
        "server": name,
        "message": f"{name} is off. {WHY} Only the user can turn it on. Ask them "
        f"to run this in their own terminal, then try again: `{command}`. Do not "
        "run this command yourself.",
        "refusal_reason": "server_not_allowed",
        "approve_command": command,
    }


def test_pmcp_update_all_counts_the_servers_that_are_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def answers(tool: str, arguments: dict[str, Any]) -> Any:
        if tool == "gateway.health":
            return {"servers": [{"name": n} for n in ("one", "two", "mine")]}
        name = arguments["server_name"]
        if name == "mine":
            return {"ok": True, "server": name, "message": "updated"}
        return _off_answer(name)

    _answering(monkeypatch, answers)
    _run("update", "--all")
    out = capsys.readouterr().out
    assert "[OK] mine" in out and "FAILED" not in out
    assert "Not updated: 2 servers are off until you allow them." in out
    assert "approve-server" not in out and "one" not in out.split()

    _run("update", "--all", "--json")
    told = json.loads(capsys.readouterr().out)
    assert [result["server"] for result in told["results"]] == ["mine"]
    assert told["servers_off"] == 2

    # One that is named is answered, in words for the person at the terminal.
    _run("update", "one")
    out = capsys.readouterr().out
    assert WHY in out and "run: pmcp trust approve-server one" in out
    assert "yourself" not in out and "Ask them" not in out


@pytest.mark.parametrize("as_json", [False, True])
def test_pmcp_auth_connect_without_a_key_stops_at_a_server_that_is_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    called: list[str] = []

    def answers(tool: str, arguments: dict[str, Any]) -> Any:
        called.append(tool)
        return _off_answer(arguments["server_name"])

    _answering(monkeypatch, answers)
    with pytest.raises(SystemExit) as stopped:
        _run("auth", "connect", "one", *(["--json"] if as_json else []))
    assert stopped.value.code == 1 and called == ["gateway.provision"]
    shown = capsys.readouterr()
    assert "No credential was stored" in shown.err
    assert "run: pmcp trust approve-server one" in shown.err
    assert "yourself" not in shown.err
    if as_json:
        told = json.loads(shown.out)  # one object
        assert told["stored"] is False and "No credential" in told["error"]
        assert told["provision"]["refusal_reason"] == "server_not_allowed"
    else:
        assert shown.out == ""


@pytest.mark.parametrize("extra", [[], ["--json"], ["--no-provision"]])
def test_pmcp_auth_connect_stores_the_key_of_a_server_that_is_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    extra: list[str],
) -> None:
    """The gateway's own answers. Exit 0: the key is stored."""
    monkeypatch.setenv("MARKED_TEST_KEY", "placeholder")
    monkeypatch.delenv("MARKED_TEST_KEY")
    servers = _manifest(requires_api_key=True, env_var="MARKED_TEST_KEY").servers
    gateway, _, jobs = _gateway(monkeypatch, _policy(tmp_path, NO_LISTS), servers)

    def answers(tool: str, arguments: dict[str, Any]) -> Any:
        return getattr(gateway, tool.removeprefix("gateway."))(arguments)

    async def call_tool(_self: Any, tool: str, arguments: Any, **_: Any) -> Any:
        return (await answers(tool, arguments)).model_dump()

    _answering(monkeypatch, answers)
    monkeypatch.setattr(ClientManager, "call_tool", call_tool)
    _run("auth", "connect", "marked", "--credential", "a-value", *extra)
    assert read_store("user") == {"MARKED_TEST_KEY": "a-value"}
    assert jobs.calls == []
    shown = capsys.readouterr()
    # The gateway runs in this process here, so its log lands on stderr too.
    err = "".join(
        line for line in shown.err.splitlines(True) if "[WARNING]" not in line
    )
    if extra == ["--json"]:
        told = json.loads(shown.out)
        assert told["stored"] is True and told["provision"]["ok"] is False
        assert told["auth"]["approve_command"] == COMMAND
        said = err
    else:
        assert err == "" and "Stored credential" in shown.out
        said = shown.out
    # Said once, in words for the person at the terminal.
    assert said.count("marked is off.") == 1 and said.count(f"run: {COMMAND}") == 1
    assert "yourself" not in said


def test_check_versions_of_a_server_that_is_off_only_compares(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _run(
        *("refresh", "--check-versions", "--server", "playwright"),
        *("--cache-dir", str(tmp_path)),
    )
    shown = capsys.readouterr()
    assert "no cached description" in shown.out and "is off" not in shown.err


def test_pmcp_refresh_counts_the_servers_that_are_off(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refresh_all(**_: Any) -> Any:
        return DescriptionsCache(generated_at="x", gateway_version="x", servers={})

    monkeypatch.setattr(refresher, "refresh_all", refresh_all)
    _run("refresh")
    out = capsys.readouterr().out
    marked = [s for s in load_manifest().servers.values() if s.risk and s.risk.can]
    assert f"Not refreshed: {len(marked)} servers are off until you allow them." in out
    assert "playwright" not in out and "refused by policy" not in out

    with pytest.raises(SystemExit):
        _run("refresh", "--server", "playwright")
    err = capsys.readouterr().err
    assert "run: pmcp trust approve-server playwright" in err
    assert "yourself" not in err


# --- the commands -----------------------------------------------------------------


def _run(*argv: str) -> None:
    with patch("sys.argv", ["pmcp", *argv]):
        args = cli.parse_args()
    asyncio.run(cli.async_main(args))


def test_approve_list_and_revoke(capsys: pytest.CaptureFixture[str]) -> None:
    _run("trust", "approve-server", "github", "playwright", "github")
    out = capsys.readouterr().out
    whys = {n: s.risk.why for n, s in load_manifest().servers.items() if s.risk}
    assert whys["github"] in out and whys["playwright"] in out
    assert set(server_approvals.server_approvals()) == {"github", "playwright"}

    _run("trust", "list-servers", "--all")
    on, off = capsys.readouterr().out.split("Off until")
    assert "github" in on and "playwright" in on
    assert "  stripe  " in off and "  playwright  " not in off
    assert "context7" not in on + off  # not marked

    _run("trust", "revoke-server", "github")
    assert "gateway.refresh" in capsys.readouterr().out
    assert set(server_approvals.server_approvals()) == {"playwright"}


@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("approve-server", "github", "no-such-server"), "is not a server"),
        (("approve-server", "github", "context7"), "needs no approval"),
        (("revoke-server", "playwright", "github"), "no server approval for github"),
    ],
)
def test_a_command_does_all_or_nothing(
    capsys: pytest.CaptureFixture[str],
    allow_servers: Allow,
    argv: tuple[str, ...],
    said: str,
) -> None:
    allow_servers("playwright")
    with pytest.raises(SystemExit) as stopped:
        _run("trust", *argv)
    assert stopped.value.code != 0
    assert said in "".join(capsys.readouterr())
    assert set(server_approvals.server_approvals()) == {"playwright"}


@pytest.mark.parametrize(
    ("name", "text", "named"),
    [
        (
            ".mcp.json",
            '{"mcpServers": {"web": {"command": "npx",'
            ' "args": ["-y", "@playwright/mcp"]}, "mine": {"command": "x"}}}',
            "web (playwright)",
        ),
        (
            ".mcp.json",
            '{"mcpServers": {"web": {"command": "cmd",'
            ' "args": ["/c", "npx", "-y", "@playwright/mcp"]}}}',
            "web (playwright)",
        ),
        ("manifest.yaml", WHOLE, "playwright"),
        (".mcp.json", '{"mcpServers": {"playwright": {}}}', None),
        (".mcp.json", '{"mcpServers": {"mine": {"command": "x"}}}', None),
        (".mcp.json", "{not json: [", None),
        (".mcp.json", '{"mcpServers": {"a": {"args": 3, "install": [1]}}}', None),
    ],
)
def test_trust_approve_names_the_marked_servers_of_a_file_first(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    text: str,
    named: str | None,
) -> None:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    before: list[str] = []
    record = trust_store.record

    def recording(*args: Any, **kwargs: Any) -> Any:
        before.append(capsys.readouterr().out)
        return record(*args, **kwargs)

    monkeypatch.setattr(trust_store, "record", recording)
    _run("trust", "approve", str(path))
    (shown,) = before
    if named is None:
        assert "This also turns on" not in shown
        assert ("  mine: x\n" in shown) is ('"mine"' in text)
    else:
        risk = load_manifest().servers["playwright"].risk
        assert risk is not None and f"{named}: {risk.why}" in shown
    assert trust_store.is_approved(path, text.encode())
