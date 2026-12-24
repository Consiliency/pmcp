# ruff: noqa: F811 - the imported fixtures
"""A tool call never starts a server with a missing or stale required credential.

Consiliency/pmcp#507, #496, #497 and #509 (N1). The lazy start behind
``gateway.invoke`` and ``gateway.describe`` goes through the gate
``gateway.connect_server`` uses, with the definition and credentials of now.

Uses the fake ``npx`` and transport of ``tests/test_auth_check_487.py``: it
records the credential of every process it starts. Nothing is contacted and no
credential is real.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcp.client.manager import ClientManager
from pmcp.config.loader import load_config_sources, load_configs
from pmcp.errors import GatewayException
from pmcp.manifest import installer
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    DescriptionsCache,
    GeneratedServerDescriptions,
    LocalMcpServerConfig,
    PrebuiltToolInfo,
    ProvisionOutput,
    ResolvedServerConfig,
    ServerStatusEnum,
)
from tests._timing import eventually
from tests.test_auth_check_487 import (  # noqa: F401 - fixtures
    KEY,
    KEY2,
    Npx,
    _brightdata,
    _settled,
    _transport,
    npx,
)
from tests.test_secret_refs_487 import (  # noqa: F401 - fixtures
    LEGACY,
    NAMESPACED,
    Host,
    _start,
    host,
)

pytestmark = pytest.mark.skipif(os.name != "posix", reason="posix spawns")

TOOL = "brightdata::search"
_BRIGHT = {"command": "npx", "args": ["-y", "@brightdata/mcp"]}


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _config_file(host: Host, servers: dict[str, Any]) -> Path:
    path = host.home / "pmcp.json"
    path.write_text(json.dumps({"mcpServers": servers}))
    return path


def _tools(
    manager: Any,
    host: Host,
    servers: dict[str, Any] | None = None,
    policy: PolicyManager | None = None,
) -> GatewayTools:
    tools = GatewayTools(
        client_manager=manager,
        policy_manager=policy or PolicyManager(),
        project_root=host.root,
        custom_config_path=_config_file(host, servers or {}),
    )
    tools._load_provisioned_registry = lambda: {}  # type: ignore[method-assign]
    return tools


def _configured(host: Host, tools: GatewayTools, name: str) -> ResolvedServerConfig:
    (config,) = [
        c
        for c in load_configs(
            project_root=host.root, custom_config_path=tools._custom_config_path
        )
        if c.name == name
    ]
    return config


async def _invoke(tools: GatewayTools, tool_id: str = TOOL) -> Any:
    return await tools.invoke({"tool_id": tool_id, "arguments": {}})


def _assert_refused_missing(out: Any) -> None:
    assert not out.ok
    assert out.auth_state == "missing_auth"
    assert {NAMESPACED, LEGACY} <= set(out.missing_env_vars)
    assert out.next_step.startswith("gateway.auth_connect(server_name='brightdata')")
    assert NAMESPACED in " ".join(out.errors or [])


@pytest.fixture(params=["manifest", "configured"])
def servers(request: pytest.FixtureRequest) -> dict[str, Any]:
    return {} if request.param == "manifest" else {"brightdata": _BRIGHT}


# --------------------------------------------------------------------------- #
# #507: the key is gone
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("refreshed", [True, False])
def test_invoke_never_starts_a_lazy_server_whose_key_was_deleted(
    host: Host,
    npx: Npx,
    servers: dict[str, Any],
    refreshed: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, servers)
        assert (await tools.refresh({"reason": "test"})).ok
        assert manager.is_lazy_server("brightdata")
        host.write_store("UNRELATED=x\n")
        if refreshed:
            assert (await tools.refresh({"reason": "test"})).ok
            assert manager.is_lazy_server("brightdata")
        before = len(tools._audit_events)

        out = await _invoke(tools)

        _assert_refused_missing(out)
        assert npx.spawns() == []
        assert not manager.is_server_online("brightdata")
        # One event, for the call that was made: no connect was asked for.
        (event,) = list(tools._audit_events)[before:]
        assert (event.method, event.outcome) == ("gateway.invoke", "refused")
        assert event.server_name == "brightdata"
        assert event.auth_state == "missing_auth"
        assert event.auth_event == "missing_credential"
        assert KEY not in out.model_dump_json() + event.model_dump_json()

        # The next step works: a new key starts it, with that key.
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY2]
        await manager.disconnect_all()

    _run(scenario())
    assert KEY not in caplog.text and KEY2 not in caplog.text


def _descriptions() -> DescriptionsCache:
    return DescriptionsCache(
        generated_at="2026-12-24T00:00:00Z",
        gateway_version="test",
        servers={
            "brightdata": GeneratedServerDescriptions(
                package="@brightdata/mcp",
                version="1",
                generated_at="2026-12-24T00:00:00Z",
                capability_summary="search",
                tools=[
                    PrebuiltToolInfo(
                        name="search",
                        description="Search the web",
                        short_description="Search",
                        tags=[],
                        risk_hint="low",
                    )
                ],
            )
        },
    )


@pytest.mark.parametrize("cached", [True, False])
@pytest.mark.parametrize("refreshed", [True, False])
def test_describe_never_starts_a_lazy_server_whose_key_was_deleted(
    host: Host,
    npx: Npx,
    servers: dict[str, Any],
    refreshed: bool,
    cached: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, servers)
        if cached:
            tools._descriptions_cache = _descriptions()
        assert (await tools.refresh({"reason": "test"})).ok
        host.write_store("UNRELATED=x\n")
        if refreshed:
            assert (await tools.refresh({"reason": "test"})).ok
        assert manager.is_lazy_server("brightdata")

        if cached:
            card = await tools.describe({"tool_id": TOOL})
            assert card.description == "Search the web"
            answer = " ".join(card.safety_notes or [])
        else:
            with pytest.raises(GatewayException) as caught:
                await tools.describe({"tool_id": TOOL})
            error = caught.value.to_error()
            assert error.details is not None
            assert error.details["auth_state"] == "missing_auth"
            assert NAMESPACED in error.details["missing_env_vars"]
            answer = f"{error.model_dump_json()} {error.details['auth_state']}"
        assert "missing_auth" in answer
        assert NAMESPACED in answer
        assert "gateway.auth_connect(server_name='brightdata')" in answer
        assert KEY not in answer
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())
    assert KEY not in caplog.text


def test_an_unreadable_store_is_typed_at_a_lazy_start(host: Host, npx: Npx) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.store.unlink()
        host.store.mkdir()
        out = await _invoke(tools)
        assert not out.ok and out.auth_state == "credential_unavailable"
        assert "store_unreadable" in " ".join(out.errors or [])
        assert "pmcp.env" in (out.next_step or "")
        assert tools._audit_events[-1].auth_event == "credential_unavailable"
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


def test_a_server_the_policy_denies_is_not_started_by_a_tool_call(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        policy = PolicyManager()
        tools = _tools(manager, host, policy=policy)
        manager.register_lazy_configs([_brightdata(host)])
        monkeypatch.setattr(policy, "is_server_allowed", lambda _name: False)
        out = await _invoke(tools)
        assert not out.ok and out.auth_state == "policy_denied"
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


def test_a_rejection_ends_when_a_lazy_start_finds_the_key_gone(
    host: Host, npx: Npx
) -> None:
    """As at connect, restart and provision: nothing is left to be rejected."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        await _settled(manager)
        await manager.disconnect_server("brightdata")
        manager.register_lazy_configs([_brightdata(host)])
        assert manager.credential_rejected("brightdata")
        host.write_store("UNRELATED=x\n")
        _assert_refused_missing(await _invoke(tools))
        assert not manager.credential_rejected("brightdata")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# #496: a stale key
# --------------------------------------------------------------------------- #


def test_a_lazy_start_uses_the_rotated_key(
    host: Host, npx: Npx, servers: dict[str, Any]
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, servers)
        assert (await tools.refresh({"reason": "test"})).ok
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY2]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("starter", ["invoke", "provision"])
def test_a_disconnected_server_does_not_come_back_with_its_old_key(
    host: Host, npx: Npx, starter: str
) -> None:
    """#496 item 4: the disconnect registers the config it was started with."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, {"brightdata": _BRIGHT})
        config = _configured(host, tools, "brightdata")
        assert await manager.connect_server(config, retry=False) == []
        assert (await tools.disconnect_server({"server_name": "brightdata"})).ok
        assert manager.is_lazy_server("brightdata")

        host.write_store(f"{NAMESPACED}={KEY2}\n")
        if starter == "invoke":
            assert (await _invoke(tools)).ok
        else:
            assert (await tools.provision({"server_name": "brightdata"})).ok
        assert npx.spawns() == [KEY, KEY2]
        await manager.disconnect_all()

    _run(scenario())


def test_connect_missing_then_a_tool_call_does_not_use_the_old_key(
    host: Host, npx: Npx
) -> None:
    """#496 item 3: connect reports the key missing; the registration stays."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store("UNRELATED=x\n")
        out = await tools.connect_server({"server_name": "brightdata"})
        assert out.auth_state == "missing_auth"
        _assert_refused_missing(await _invoke(tools))
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


def test_connect_on_a_server_with_an_old_key_says_so_and_leaves_it(
    host: Host, npx: Npx
) -> None:
    """#496 item 1."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        same = await tools.connect_server({"server_name": "brightdata"})
        assert same.ok and same.next_step is None

        host.write_store(f"{NAMESPACED}={KEY2}\n")
        out = await tools.connect_server({"server_name": "brightdata"})
        assert out.ok and "already online" in out.message
        assert "restart_server" in (out.next_step or "")
        assert KEY not in out.model_dump_json()
        assert KEY2 not in out.model_dump_json()
        assert npx.spawns() == [KEY]  # not respawned

        assert (await tools.restart_server({"server_name": "brightdata"})).ok
        assert npx.spawns() == [KEY, KEY2]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_busy_server_without_its_key_names_the_forced_stop(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    """#496 item 2."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        host.write_store("UNRELATED=x\n")
        with monkeypatch.context() as busy:
            busy.setattr(manager, "get_pending_requests", lambda _n=None: [object()])
            out = await getattr(tools, f"{action}_server")(
                {"server_name": "brightdata"}
            )
        assert not out.ok and out.auth_state == "missing_auth"
        assert manager.is_server_online("brightdata")
        assert "force=true" in (out.next_step or "")
        assert "gateway.disconnect_server" in (out.next_step or "")

        # The named step does stop it.
        assert (
            await tools.disconnect_server({"server_name": "brightdata", "force": True})
        ).ok
        assert not manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# #497: config_status answers from the live lookup
# --------------------------------------------------------------------------- #


def test_config_status_reports_a_store_that_became_unreadable(
    host: Host, npx: Npx
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok

        async def entry() -> Any:
            entries = (await tools.config_status()).entries
            return {e.name: e for e in entries}["brightdata"]

        assert (await entry()).auth_state == "none"
        host.store.unlink()
        host.store.mkdir()
        found = await entry()
        connected = await tools.connect_server({"server_name": "brightdata"})
        assert connected.auth_state == "credential_unavailable"
        assert found.auth_state == connected.auth_state
        assert found.credential_reason == connected.credential_reason
        assert found.credential_reason == "store_unreadable"

        # And the other way: a snapshot taken while it was unreadable.
        assert (await tools.refresh({"reason": "test"})).ok
        assert (await entry()).auth_state == "credential_unavailable"
        host.store.rmdir()
        host.write_store(f"{NAMESPACED}={KEY}\n")
        found = await entry()
        assert (found.auth_state, found.credential_reason) == ("none", None)
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# #509 N1: provision that started an install
# --------------------------------------------------------------------------- #


def test_a_started_provision_does_not_report_the_replaced_key(
    host: Host, npx: Npx
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        await _settled(manager)
        assert manager.credential_rejected("brightdata")

        def ranked(status: Any) -> ProvisionOutput:
            output = ProvisionOutput(
                ok=status != "failed", server="brightdata", message="", status=status
            )
            tools._rank_rejection(output, None)
            return output

        started = ranked("started")
        assert (started.auth_state, started.next_step) == ("none", None)
        for status in ("already_running", "failed"):
            assert ranked(status).auth_state == "credential_rejected"
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# Controls: what still starts, once, without a lock
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("name", "env"),
    [
        # No manifest entry: no credential is known to be required.
        ("own-server", {}),
        # The manifest declares FIRECRAWL_API_URL as making the key optional.
        ("firecrawl", {"FIRECRAWL_API_URL": "http://127.0.0.1:1"}),
        # The key is in the entry's own env, in no store.
        ("brightdata", {LEGACY: "literal-value"}),
    ],
)
def test_a_server_that_needs_no_stored_key_still_starts(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch, name: str, env: Any
) -> None:
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    monkeypatch.delenv("FIRECRAWL_API_URL", raising=False)
    host.write_store("UNRELATED=x\n")
    _start(host)
    if name == "firecrawl":  # or this case controls nothing
        server = load_manifest(project_root=host.root).get_server(name)
        assert server is not None and server.requires_api_key

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        package = {"brightdata": "@brightdata/mcp"}.get(name, f"{name}-mcp")
        entry = {"command": "npx", "args": ["-y", package], "env": env}
        tools = _tools(manager, host, {name: entry})
        assert (await tools.refresh({"reason": "test"})).ok
        out = await _invoke(tools, f"{name}::search")
        assert out.ok, out
        assert npx.spawns() == [env.get(LEGACY)]
        await manager.disconnect_all()

    _run(scenario())


def test_a_registered_server_no_definition_names_any_more_still_starts(
    host: Host, npx: Npx
) -> None:
    """Removed from the config since the last refresh, which is what drops it."""
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs(
            [
                ResolvedServerConfig(
                    name="removed",
                    source="custom",
                    config=LocalMcpServerConfig(command="npx", args=["-y", "removed"]),
                )
            ]
        )
        assert (await _invoke(tools, "removed::search")).ok
        assert len(npx.spawns()) == 1
        await manager.disconnect_all()

    _run(scenario())


def test_an_online_server_is_neither_gated_nor_respawned(host: Host, npx: Npx) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        assert (await _invoke(tools)).ok
        published = manager.published_configs()["brightdata"]
        host.write_store("UNRELATED=x\n")
        assert (await _invoke(tools)).ok
        # Even while its name is (still) registered for lazy start.
        manager._lazy_configs["brightdata"] = published
        unknown = await _invoke(tools, "brightdata::nope")
        assert unknown.auth_state == "none"
        assert manager.published_configs()["brightdata"] is published
        assert manager.is_server_online("brightdata")
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_concurrent_calls_share_one_start_with_the_new_key(
    host: Host, npx: Npx
) -> None:
    """Every call finds the registration stale; one start, one key."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        results = await asyncio.gather(*(_invoke(tools) for _ in range(5)))
        assert [r.ok for r in results] == [True] * 5
        assert npx.spawns() == [KEY2]
        await manager.disconnect_all()

    _run(scenario())


def test_a_start_in_flight_keeps_its_registration(host: Host, npx: Npx) -> None:
    """A key rotated while the server connects does not replace, under that
    connect, the status and the published config it is using."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        connecting, release = asyncio.Event(), asyncio.Event()
        connect = manager._connect_with_retry

        async def held(*args: Any, **kwargs: Any) -> None:
            status = manager.get_server_status("brightdata")
            assert status is not None
            status.status = ServerStatusEnum.CONNECTING
            connecting.set()
            await release.wait()
            await connect(*args, **kwargs)

        manager._connect_with_retry = held  # type: ignore[method-assign]
        first = asyncio.create_task(_invoke(tools))
        await connecting.wait()
        published = manager.published_configs()["brightdata"]
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        second = asyncio.create_task(_invoke(tools))
        # It has passed the gate once it waits for the lock.
        await eventually(lambda: len(manager._lifecycle_lock._waiters or ()) == 1)
        assert manager.published_configs()["brightdata"] is published
        status = manager.get_server_status("brightdata")
        assert status is not None and status.status == ServerStatusEnum.CONNECTING
        release.set()
        assert (await first).ok and (await second).ok
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_a_refusal_does_not_wait_for_the_lifecycle_lock(host: Host, npx: Npx) -> None:
    """The gate takes no lock (the deadlock fixed in Consiliency/pmcp#515):
    another caller may hold it for as long as its own server takes to start."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store("UNRELATED=x\n")
        async with manager._lifecycle_lock:
            # The timeout is a hang guard only: with the lock held for good,
            # a caller that waited for it would never answer.
            out = await asyncio.wait_for(_invoke(tools), timeout=30)
            _assert_refused_missing(out)
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


def test_the_gate_runs_without_the_lifecycle_lock(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An admitted start resolves and registers before it takes the lock."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        held: list[bool] = []
        for owner, method in (
            (tools, "_resolve_lifecycle_target"),
            (manager, "register_lazy_configs"),
        ):
            original = getattr(owner, method)

            def observed(*args: Any, _original: Any = original, **kwargs: Any) -> Any:
                held.append(manager._lifecycle_lock.locked())
                return _original(*args, **kwargs)

            monkeypatch.setattr(owner, method, observed)
        assert (await _invoke(tools)).ok
        # The gate, the registration, and the check once it has started.
        assert held == [False, False, False]
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# A key deleted while the server is being started, replaced or updated
# --------------------------------------------------------------------------- #


async def _install(host: Host, npx: Npx) -> str:
    """An installation of brightdata whose process waits to be adopted."""
    (npx.directory / "announce").write_text("")  # or it never reads as ready
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None
    jobs = installer.get_job_manager()
    job_id = await jobs.start_install(server, "linux", host.root)
    job = jobs.get_job(job_id)
    assert job is not None
    await eventually(lambda: job.status in ("server_ready", "failed"))
    assert job.status == "server_ready", job.error
    return str(job_id)


def _announce(target: Any, method: str) -> asyncio.Event:
    """An event set as ``target.method`` is entered.

    The call goes on in the same step, up to its first real wait. So whoever
    waits for the event sees everything the call decides before that wait.
    """
    entered = asyncio.Event()
    original = getattr(target, method)

    async def announced(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        return await original(*args, **kwargs)

    setattr(target, method, announced)
    return entered


def _assert_stopped(manager: ClientManager, out: Any) -> None:
    assert not out.ok and out.auth_state == "missing_auth"
    assert "running instance was stopped" in out.message
    assert not manager.is_server_online("brightdata")
    assert "brightdata" not in manager.get_connected_configs()


@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_deleted_key_stops_a_server_that_is_being_replaced(
    host: Host, npx: Npx, action: str
) -> None:
    """The previous instance is being taken down, and its status says OFFLINE."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        job_id = await _install(host, npx)
        replacing, release = asyncio.Event(), asyncio.Event()
        cleanup = manager._cleanup_client_io

        async def held(name: str, managed: Any) -> None:
            managed.status.status = ServerStatusEnum.OFFLINE
            replacing.set()
            await release.wait()
            await cleanup(name, managed)

        manager._cleanup_client_io = held  # type: ignore[method-assign]
        adopting = asyncio.create_task(tools.provision_status({"job_id": job_id}))
        await replacing.wait()
        host.write_store("UNRELATED=x\n")
        asked = _announce(tools, "_stop_without_credential")
        stopping = asyncio.create_task(
            getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        )
        await asked.wait()
        release.set()
        assert (await adopting).status == "complete"
        _assert_stopped(manager, await stopping)
        assert npx.spawns() == [KEY, KEY]  # nothing was started for it
        await manager.disconnect_all()

    _run(scenario())


def test_a_deleted_key_stops_a_server_whose_adoption_waits_for_the_lock(
    host: Host, npx: Npx
) -> None:
    """Nothing is registered for the server yet, and its status is not there."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        job_id = await _install(host, npx)
        await manager._lifecycle_lock.acquire()
        waiting = _announce(manager, "adopt_process")
        adopting = asyncio.create_task(tools.provision_status({"job_id": job_id}))
        await waiting.wait()
        host.write_store("UNRELATED=x\n")
        asked = _announce(tools, "_stop_without_credential")
        stopping = asyncio.create_task(
            tools.connect_server({"server_name": "brightdata"})
        )
        await asked.wait()
        manager._lifecycle_lock.release()
        assert (await adopting).status == "complete"
        assert (await stopping).auth_state == "missing_auth"
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_a_deleted_key_cancels_a_start_queued_after_the_stop_was_asked_for(
    host: Host, npx: Npx
) -> None:
    """The call passed the gate and waits for the lock. It gets the lock ahead
    of the stop, queues the shared start behind it, and is then cancelled: the
    start outlives its caller."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        await manager._lifecycle_lock.acquire()
        waiting = _announce(manager, "ensure_connected")
        caller = asyncio.create_task(_invoke(tools))
        await waiting.wait()
        begun: list[asyncio.Task[None]] = []
        register = manager._register_start

        def registered(registry: Any, name: str, task: Any) -> Any:
            if registry is manager._lazy_starts:
                begun.append(task)
                caller.cancel()
            return register(registry, name, task)

        manager._register_start = registered  # type: ignore[method-assign]
        host.write_store("UNRELATED=x\n")
        asked = _announce(tools, "_stop_without_credential")
        stopping = asyncio.create_task(
            tools.connect_server({"server_name": "brightdata"})
        )
        await asked.wait()
        manager._lifecycle_lock.release()
        with pytest.raises(asyncio.CancelledError):
            await caller
        out = await stopping
        assert out.auth_state == "missing_auth"
        assert "stopped" not in out.message  # it never ran
        (start,) = begun
        await asyncio.wait({start})
        assert npx.spawns() == []
        assert not manager.is_server_online("brightdata")
        assert manager.is_lazy_server("brightdata")  # its next start is gated
        await manager.disconnect_all()

    _run(scenario())


def test_a_cancelled_stop_still_stops_the_server(host: Host, npx: Npx) -> None:
    """Also with other work queued for the server (Consiliency/pmcp#324)."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        await _settled(manager)
        await manager._lifecycle_lock.acquire()
        waiting = _announce(manager, "restart_server")
        restarting = asyncio.create_task(
            tools.restart_server({"server_name": "brightdata"})
        )
        await waiting.wait()
        host.write_store("UNRELATED=x\n")
        asked = _announce(tools, "_stop_without_credential")
        stopping = asyncio.create_task(
            tools.connect_server({"server_name": "brightdata"})
        )
        await asked.wait()
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        restarting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await restarting
        manager._lifecycle_lock.release()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("args", [None, ["-y", "@brightdata/mcp", "--own"]])
def test_a_start_that_misses_the_stop_is_stopped_once_it_is_up(
    host: Host, npx: Npx, args: list[str] | None
) -> None:
    """Its credential is still being resolved, outside the lock, during the
    stop: there is nothing to stop yet. Also for an entry that may run without
    the manifest's key: this one was started with it."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        entries = {} if args is None else {"brightdata": {**_BRIGHT, "args": args}}
        tools = _tools(manager, host, entries)
        manager.register_lazy_configs(
            [
                _brightdata(host)
                if args is None
                else _configured(host, tools, "brightdata")
            ]
        )
        resolved, release = asyncio.Event(), asyncio.Event()
        prepare = manager.prepare_spawn

        async def held(config: ResolvedServerConfig) -> Any:
            secrets = await prepare(config)
            resolved.set()
            await release.wait()
            return secrets

        manager.prepare_spawn = held  # type: ignore[method-assign]
        calling = asyncio.create_task(_invoke(tools))
        await resolved.wait()
        host.write_store("UNRELATED=x\n")
        out = await tools.connect_server({"server_name": "brightdata"})
        assert out.auth_state == "missing_auth"
        release.set()
        _assert_refused_missing(await calling)
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("action", ["connect", "restart"])
@pytest.mark.parametrize("before", ["unknown", "lazy", "failed"])
def test_a_server_that_is_not_running_is_left_as_it_was(
    host: Host, npx: Npx, before: str, action: str
) -> None:
    """The plain answer: nothing stopped, and nothing unregistered."""
    host.write_store("UNRELATED=x\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        if before != "unknown":
            manager.register_lazy_configs([_brightdata(host)])
        if before == "failed":
            manager._servers["brightdata"].status = ServerStatusEnum.ERROR
            manager._servers["brightdata"].last_error = "npx was not found"
        out = await getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        _assert_refused_missing(out)
        assert "stopped" not in out.message
        status = manager.get_server_status("brightdata")
        if before == "unknown":
            assert status is None
        else:
            assert status is not None and status.status == ServerStatusEnum.LAZY
        assert manager.is_lazy_server("brightdata") is (before != "unknown")
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("change", ["deleted", "replaced"])
def test_an_update_does_not_restart_with_a_key_that_has_changed(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """The key changes after the update's last look at the configuration."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        await _settled(manager)

        async def probe(*_args: Any, **_kwargs: Any) -> tuple[bool, str]:
            return True, "ok"

        async def refresh(_input: dict[str, Any]) -> Any:
            return SimpleNamespace(ok=True)

        async def version(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
            host.write_store(
                "UNRELATED=x\n" if change == "deleted" else f"{NAMESPACED}={KEY2}\n"
            )
            return "9.9.9", "npm"

        monkeypatch.setattr(tools, "_run_update_probe_command", probe)
        monkeypatch.setattr(tools, "refresh", refresh)
        monkeypatch.setattr("pmcp.tools.handlers.get_package_version", version)
        out = await tools.update_server({"server_name": "brightdata"})
        assert not out.ok and not out.restarted
        assert "did not restart" in out.message
        assert npx.spawns() == [KEY]  # nothing was started for it
        if change == "deleted":
            assert "running instance was stopped" in out.message
            assert not manager.is_server_online("brightdata")
        else:
            assert "gateway.restart_server" in out.message
            assert manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("asked", [False, True])
def test_an_installed_server_is_not_adopted_after_its_key_is_deleted(
    host: Host, npx: Npx, asked: bool
) -> None:
    """Its process waits for a poll, and no lifecycle call can see it."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        job_id = await _install(host, npx)
        job = installer.get_job_manager().get_job(job_id)
        assert job is not None
        process = job.process
        assert process is not None
        host.write_store("UNRELATED=x\n")
        if asked:
            out = await tools.connect_server({"server_name": "brightdata"})
            assert out.auth_state == "missing_auth"
        polled = await tools.provision_status({"job_id": job_id})
        assert polled.status == "failed"
        assert LEGACY in (polled.error or "")
        assert KEY not in polled.model_dump_json()
        assert "brightdata" not in manager.get_connected_configs()
        assert not manager.is_server_online("brightdata")
        await asyncio.wait_for(process.wait(), timeout=30)  # a hang guard
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_an_installed_server_is_adopted_while_its_key_is_there(
    host: Host, npx: Npx
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        polled = await tools.provision_status({"job_id": await _install(host, npx)})
        assert polled.status == "complete", polled
        assert manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# A configured server that only shares its name with the manifest's
# --------------------------------------------------------------------------- #

_PACKAGES = {
    "linear": "@modelcontextprotocol/server-linear",
    "postgres": "@modelcontextprotocol/server-postgres",
    "notion": "@notionhq/notion-mcp-server",
}


@pytest.fixture
def no_keys(host: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """None of the manifest's keys these servers have is stored or exported."""
    for name in (*_PACKAGES, "github"):
        server = load_manifest(project_root=host.root).get_server(name)
        assert server is not None and server.requires_api_key and server.env_var
        monkeypatch.delenv(server.env_var, raising=False)
    host.write_store("UNRELATED=x\n")
    _start(host)


def _argv(npx: Npx) -> list[list[str]]:
    log = npx.directory / "spawns.jsonl"
    if not log.exists():
        return []
    return [json.loads(line)["argv"] for line in log.read_text().splitlines()]


@pytest.mark.parametrize(
    ("name", "args", "env"),
    [
        ("linear", ["-y", "mcp-remote", "https://mcp.linear.example/sse"], None),
        (
            "postgres",
            ["-y", _PACKAGES["postgres"], "postgresql://db.example/app"],
            None,
        ),
        (
            "notion",
            ["-y", _PACKAGES["notion"]],
            {"OPENAPI_MCP_HEADERS": '{"Authorization": "Bearer not-a-real-token"}'},
        ),
    ],
)
def test_a_server_that_authenticates_in_its_own_way_starts(
    host: Host,
    npx: Npx,
    no_keys: None,
    name: str,
    args: list[str],
    env: dict[str, str] | None,
) -> None:
    """The manifest's key is not this entry's: it says nothing about it."""

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        entry: dict[str, Any] = {"command": "npx", "args": args}
        if env is not None:
            entry["env"] = env
        tools = _tools(manager, host, {name: entry})
        assert (await tools.refresh({"reason": "test"})).ok
        out = await _invoke(tools, f"{name}::search")
        assert out.ok, out
        assert _argv(npx) == [args]
        assert manager.is_server_online(name)
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("value", ["Bearer not-a-real-token", "Bearer ${OWN_TOKEN}"])
@pytest.mark.parametrize("name", ["github", "github-remote"])
def test_a_remote_server_with_its_own_token_starts(
    host: Host,
    no_keys: None,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    value: str,
) -> None:
    """Under the name of the manifest's local or remote server."""
    monkeypatch.setenv("OWN_TOKEN", "not-a-real-token")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        entry = {
            "type": "http",
            "url": "https://api.githubcopilot.com/mcp/",
            "headers": {"Authorization": value},
        }
        tools = _tools(manager, host, {name: entry})
        assert (await tools.refresh({"reason": "test"})).ok
        started: list[str] = []

        async def ensure_connected(server: str) -> bool:
            started.append(server)  # nothing is contacted
            return False

        manager.ensure_connected = ensure_connected  # type: ignore[method-assign]
        out = await _invoke(tools, f"{name}::search")
        assert out.auth_state != "missing_auth"
        assert started == [name]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("pin", ["", "@1.2.3"])
@pytest.mark.parametrize("name", sorted(_PACKAGES))
def test_the_manifests_server_without_its_key_names_a_way_out_that_works(
    host: Host, npx: Npx, no_keys: None, name: str, pin: str
) -> None:
    """The control: the entry runs what the manifest runs, pinned or not."""

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        manifest = load_manifest(project_root=host.root).get_server(name)
        assert manifest is not None and manifest.env_var is not None
        args = [
            f"{arg}{pin}" if arg == _PACKAGES[name] else arg for arg in manifest.args
        ]
        # A placeholder, as `pmcp init` writes one, is not a credential.
        env = {manifest.env_var: f"${{{manifest.env_var}}}"}
        entry = {"command": "npx", "args": args, "env": env}
        tools = _tools(manager, host, {name: entry})
        assert (await tools.refresh({"reason": "test"})).ok

        out = await _invoke(tools, f"{name}::search")
        assert not out.ok and out.auth_state == "missing_auth"
        assert manifest.env_var in out.missing_env_vars
        assert out.next_step.startswith(f"gateway.auth_connect(server_name='{name}')")
        assert _argv(npx) == []

        declared = re.search(r"`([^`]*)`", out.next_step)
        assert declared is not None, out.next_step
        overlay = host.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        overlay.write_text(declared.group(1) + "\n")
        out = await _invoke(tools, f"{name}::search")
        assert out.ok, out
        assert _argv(npx) == [args]
        await manager.disconnect_all()

    _run(scenario())


def test_an_own_way_server_that_got_the_manifests_key_is_stopped_without_it(
    host: Host, npx: Npx
) -> None:
    """#487, #496: whatever its arguments, pmcp gave it the key it runs with."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        entry = {**_BRIGHT, "args": [*_BRIGHT["args"], "--own"]}
        tools = _tools(manager, host, {"brightdata": entry})
        assert (await tools.refresh({"reason": "test"})).ok
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY]
        host.write_store("UNRELATED=x\n")
        out = await tools.connect_server({"server_name": "brightdata"})
        assert out.auth_state == "missing_auth"
        assert "running instance was stopped" in out.message
        assert not manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# A config entry that can no longer be read is not replaced by another one
# --------------------------------------------------------------------------- #


def _filesystem(directory: str) -> dict[str, Any]:
    package = "@modelcontextprotocol/server-filesystem"
    return {"command": "npx", "args": ["-y", package, directory]}


def _document(entry: dict[str, Any] | None) -> str:
    return json.dumps({"mcpServers": {"filesystem": entry} if entry else {}})


@pytest.mark.parametrize(
    ("source", "change", "code", "says"),
    [
        # A half-saved project file has not been approved either.
        ("project", "half", "E102", "not approved"),
        ("project", "half-approved", "E102", "cannot be read"),
        ("project", "edited", "E102", "not approved"),
        ("project", "removed", "E203", "no longer in the configuration"),
        ("custom", "half", "E102", "cannot be read"),
        ("custom", "removed", "E203", "no longer in the configuration"),
        ("user", "half", "E102", "cannot be read"),
    ],
)
def test_a_tool_call_never_starts_the_manifests_server_in_a_config_entrys_place(
    host: Host,
    npx: Npx,
    approve_project_file: Callable[[Path], None],
    source: str,
    change: str,
    code: str,
    says: str,
) -> None:
    """The manifest's ``filesystem`` serves ``/``; the entry one directory."""
    _start(host)
    restricted = _filesystem("/srv/only")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        path = {
            "project": host.root / ".mcp.json",
            "custom": host.home / "pmcp.json",
            "user": host.home / ".mcp.json",
        }[source]
        saved = _document(restricted)

        def save(text: str, *, approve: bool = True) -> None:
            path.write_text(text)
            if source == "project" and approve:
                approve_project_file(path)

        save(saved)
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["filesystem"]
        assert registered.source == source
        assert registered.config.args == restricted["args"]

        if change == "removed":
            save(_document(None))
        elif change == "edited":
            save(_document(_filesystem("/srv/other")), approve=False)
        else:
            save(saved[: len(saved) // 2], approve=change == "half-approved")

        out = await _invoke(tools, "filesystem::search")
        assert not out.ok
        error = json.loads((out.errors or [""])[0])
        assert error["code"] == code
        assert says in error["message"]
        assert out.next_step
        with pytest.raises(GatewayException) as caught:
            await tools.describe({"tool_id": "filesystem::search"})
        assert caught.value.to_error().code == code
        assert _argv(npx) == []
        assert manager.lazy_configs()["filesystem"] is registered
        assert manager.published_configs()["filesystem"] is registered

        save(saved)
        out = await _invoke(tools, "filesystem::search")
        assert out.ok, out
        assert _argv(npx) == [restricted["args"]]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("removed", [True, False])
def test_another_configs_entry_stands_in_only_for_a_removed_one(
    host: Host,
    npx: Npx,
    approve_project_file: Callable[[Path], None],
    removed: bool,
) -> None:
    _start(host)
    wide = _filesystem("/srv")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, {"filesystem": wide})
        path = host.root / ".mcp.json"
        path.write_text(_document(_filesystem("/srv/only")))
        approve_project_file(path)
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["filesystem"]
        assert registered.source == "project"
        path.write_text(_document(None))
        if removed:
            approve_project_file(path)
        out = await _invoke(tools, "filesystem::search")
        assert out.ok is removed
        assert _argv(npx) == ([wide["args"]] if removed else [])
        if not removed:
            assert manager.lazy_configs()["filesystem"] is registered
        await manager.disconnect_all()

    _run(scenario())


def test_a_server_no_definition_names_does_not_start_with_a_stored_key(
    host: Host, npx: Npx
) -> None:
    """Whether that key still exists can no longer be looked up."""
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs(
            [
                ResolvedServerConfig(
                    name="removed",
                    source="custom",
                    config=LocalMcpServerConfig(
                        command="npx", args=["-y", "removed"], env={LEGACY: KEY}
                    ),
                    credential_sources={LEGACY: "user_store"},
                )
            ]
        )
        out = await _invoke(tools, "removed::search")
        assert not out.ok
        assert json.loads((out.errors or [""])[0])["code"] == "E203"
        assert KEY not in out.model_dump_json()
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


def _overlay(servers: dict[str, Any]) -> str:
    return json.dumps({"servers": servers})  # JSON is YAML


@pytest.mark.parametrize(
    ("path", "saved", "broken", "says"),
    [
        # Both files are the user's own; the other one serves /srv.
        (".mcp.json", _document(_filesystem("/srv/only")), None, "cannot be read"),
        (
            ".mcp.json",
            _document(_filesystem("/srv/only")),
            _document({"command": 5}),
            "cannot use",
        ),
        # An overlay over pmcp's own manifest, whose entry serves /.
        (
            ".pmcp/manifest.yaml",
            _overlay({"filesystem": _filesystem("/srv/only")}),
            None,
            "cannot be read",
        ),
        (
            ".pmcp/manifest.yaml",
            _overlay({"filesystem": _filesystem("/srv/only")}),
            _overlay({"filesystem": {"command": "npx", "args": [5]}}),
            "cannot use",
        ),
        (
            "project/.pmcp/manifest.yaml",
            _overlay({"filesystem": _filesystem("/srv/only")}),
            _overlay({"filesystem": _filesystem("/srv/other")}),
            "not approved",
        ),
        # It only patches the shipped entry.
        (
            ".pmcp/manifest.yaml",
            json.dumps({"server_env": {"filesystem": {"FS_MODE": "read-only"}}}),
            None,
            "cannot be read",
        ),
    ],
)
def test_a_tool_call_never_starts_what_an_unusable_file_overrode(
    host: Host,
    npx: Npx,
    approve_project_file: Callable[[Path], None],
    path: str,
    saved: str,
    broken: str | None,
    says: str,
) -> None:
    """By origin, not by its kind: the two definitions have the same source."""
    _start(host)
    of_project = path.startswith("project/")
    file = host.root / path.removeprefix("project/") if of_project else host.home / path

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        if path == ".mcp.json":
            other = host.home / ".claude" / ".mcp.json"
            other.parent.mkdir()
            other.write_text(_document(_filesystem("/srv")))

        def save() -> None:
            file.parent.mkdir(exist_ok=True)
            file.write_text(saved)
            if of_project:
                approve_project_file(file)

        save()
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["filesystem"]
        file.write_text(saved[: len(saved) // 2] if broken is None else broken)

        out = await _invoke(tools, "filesystem::search")
        assert not out.ok
        error = json.loads((out.errors or [""])[0])
        assert error["code"] == "E102"
        assert says in error["message"]
        assert _argv(npx) == []
        assert manager.lazy_configs()["filesystem"] is registered
        assert manager.published_configs()["filesystem"] is registered

        save()
        assert (await _invoke(tools, "filesystem::search")).ok
        assert _argv(npx) == [registered.config.args]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("path", [".mcp.json", ".pmcp/manifest.yaml"])
def test_what_a_removed_entry_overrode_starts(host: Host, npx: Npx, path: str) -> None:
    """The control: the file is read in full and no longer names the server."""
    _start(host)
    config = path == ".mcp.json"
    restricted = _filesystem("/srv/only")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        if config:
            other = host.home / ".claude" / ".mcp.json"
            other.parent.mkdir()
            other.write_text(_document(_filesystem("/srv")))
        file = host.home / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(
            _document(restricted) if config else _overlay({"filesystem": restricted})
        )
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["filesystem"].config
        assert registered.args == restricted["args"]
        file.write_text(_document(None) if config else _overlay({}))
        assert (await _invoke(tools, "filesystem::search")).ok
        shipped = load_manifest(project_root=host.root).get_server("filesystem")
        assert shipped is not None
        assert _argv(npx) == [_filesystem("/srv")["args"] if config else shipped.args]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("path", [".mcp.json", ".pmcp/manifest.yaml"])
def test_a_save_that_finishes_between_the_two_reads_is_not_a_removal(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """The lookup reads the half-saved file, the check after it the whole one."""
    _start(host)
    config = path == ".mcp.json"
    restricted = _filesystem("/srv/only")
    saved = _document(restricted) if config else _overlay({"filesystem": restricted})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        # The custom config is read last.
        tools = _tools(manager, host, {"filesystem": _filesystem("/srv")})
        if not config:
            _config_file(host, {})
        file = host.home / path
        file.parent.mkdir(exist_ok=True)
        file.write_text(saved)
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["filesystem"]
        assert isinstance(registered.config, LocalMcpServerConfig)
        assert registered.config.args == restricted["args"]
        file.write_text(saved[: len(saved) // 2])

        def finish_the_save(**kwargs: Any) -> Any:
            file.write_text(saved)
            return load_config_sources(**kwargs)

        with monkeypatch.context() as patched:
            patched.setattr("pmcp.tools.handlers.load_config_sources", finish_the_save)
            out = await _invoke(tools, "filesystem::search")
        assert not out.ok
        assert json.loads((out.errors or [""])[0])["code"] == "E102"
        assert file.read_text() == saved
        assert _argv(npx) == []
        assert manager.lazy_configs()["filesystem"] is registered
        assert (await _invoke(tools, "filesystem::search")).ok
        assert _argv(npx) == [restricted["args"]]
        await manager.disconnect_all()

    _run(scenario())
