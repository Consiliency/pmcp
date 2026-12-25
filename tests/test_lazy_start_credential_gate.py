# ruff: noqa: F811 - the imported fixtures
"""A tool call never starts a server with a missing or stale required credential.

Consiliency/pmcp#507, #496, #497 and #509 (N1). The lazy start behind
``gateway.invoke``, ``gateway.describe`` and ``gateway.provision`` starts the
definition that was registered, with the credential its own lookup finds now.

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
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcp.client.manager import (
    ClientManager,
    StartRefusedError,
    next_lifecycle_request,
)
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    with_current_credential,
)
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
    REF,
    VALUE,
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
    if out.errors[0].startswith("{"):  # a tool call's
        assert json.loads(out.errors[0])["retryable"] is True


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
        assert json.loads(out.errors[0])["retryable"] is False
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
            (tools, "_check_registered"),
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


#: What the operator's overlay sets for the server besides its stored key: it
#: must not keep a server that has the deleted key. (The reference cannot be
#: resolved: there is no token.)
_with_overlay = pytest.mark.parametrize(
    "own",
    [
        pytest.param(None, id="no overlay"),
        pytest.param("overlay-value", id="overlay value"),
        pytest.param(REF, id="overlay reference"),
    ],
)


@_with_overlay
@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_deleted_key_stops_a_server_that_is_being_replaced(
    host: Host, npx: Npx, action: str, own: str | None
) -> None:
    """The previous instance is being taken down, and its status says OFFLINE."""
    if own is not None:
        _own_value(host, opted=True, value=own)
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
        await asyncio.wait_for(asked.wait(), timeout=10)  # a hang guard
        release.set()
        assert (await adopting).status == "complete"
        _assert_stopped(manager, await stopping)
        assert npx.spawns() == [KEY, KEY]  # nothing was started for it
        await manager.disconnect_all()

    _run(scenario())


@_with_overlay
@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_deleted_key_stops_a_server_whose_adoption_waits_for_the_lock(
    host: Host, npx: Npx, action: str, own: str | None
) -> None:
    """Nothing is registered for the server yet, and its status is not there."""
    if own is not None:
        _own_value(host, opted=True, value=own)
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
            getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        )
        await asyncio.wait_for(asked.wait(), timeout=10)  # a hang guard
        manager._lifecycle_lock.release()
        assert (await adopting).status == "complete"
        assert (await stopping).auth_state == "missing_auth"
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@_with_overlay
@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_deleted_key_stops_an_adoption_that_is_about_to_get_the_lock(
    host: Host, npx: Npx, action: str, own: str | None
) -> None:
    """The lock is released, and the adoption has not run since."""
    if own is not None:
        _own_value(host, opted=True, value=own)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        job_id = await _install(host, npx)
        await manager._lifecycle_lock.acquire()
        adopting = asyncio.create_task(tools.provision_status({"job_id": job_id}))
        await eventually(lambda: bool(manager._lifecycle_lock._waiters))
        host.write_store("UNRELATED=x\n")
        manager._lifecycle_lock.release()
        assert not manager._lifecycle_lock.locked()
        out = await getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        assert out.auth_state == "missing_auth"
        await adopting
        assert not manager.is_server_online("brightdata")
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("action", ["connect", "restart"])
@pytest.mark.parametrize("own", ["overlay-value", REF])
def test_a_deleted_key_stops_a_start_that_has_no_client_yet(
    host: Host, npx: Npx, action: str, own: str
) -> None:
    """As between two attempts of a start: only the manager knows of it."""
    _own_value(host, opted=True, value=own)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        (call,), release = await _calls_in_one_start(host, manager, tools, 1)
        assert "brightdata" not in manager.get_connected_configs()
        asked = _announce(tools, "_stop_without_credential")
        asking = asyncio.create_task(
            getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        )
        await asyncio.wait_for(asked.wait(), timeout=10)  # a hang guard
        release.set()
        assert (await asking).auth_state == "missing_auth"
        assert not (await call).ok
        assert not manager.is_server_online("brightdata")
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
def test_a_call_that_resolves_its_key_during_the_stop_is_refused(
    host: Host, npx: Npx, args: list[str] | None
) -> None:
    """Its credential is still being resolved, outside the lock, during the
    stop: there is nothing to stop yet. The stop was asked for later, so the
    start is superseded: nothing runs with the deleted key, and the call is
    told which key is missing. (Before Consiliency/pmcp#359 the server
    came up with the old key and was then stopped.)"""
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
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


async def _calls_in_one_start(
    host: Host,
    manager: ClientManager,
    tools: GatewayTools,
    calls: int,
    *,
    tool: str = TOOL,
    store: str = "UNRELATED=x\n",
) -> tuple[list[asyncio.Task[Any]], asyncio.Event]:
    """That many calls waiting for one start, whose key was deleted while it
    connects (``store``: what is stored then). The connect goes on when the
    event is set."""
    connecting, release = asyncio.Event(), asyncio.Event()
    connect = manager._connect_with_retry

    async def held(*args: Any, **kwargs: Any) -> None:
        connecting.set()
        await release.wait()
        await connect(*args, **kwargs)

    manager._connect_with_retry = held  # type: ignore[method-assign]
    waiting: list[asyncio.Task[Any]] = []
    joined = 0
    ensure = manager.ensure_connected

    async def counted(*args: Any, **kwargs: Any) -> bool:
        nonlocal joined
        joined += 1
        return await ensure(*args, **kwargs)

    manager.ensure_connected = counted  # type: ignore[method-assign]
    for _ in range(calls):
        waiting.append(asyncio.create_task(_invoke(tools, tool)))
    await connecting.wait()
    await eventually(lambda: joined == calls)
    host.write_store(store)
    return waiting, release


@pytest.mark.parametrize("calls", [1, 2])
def test_a_start_whose_callers_were_cancelled_is_still_checked(
    host: Host, npx: Npx, calls: int, caplog: pytest.LogCaptureFixture
) -> None:
    """The start outlives its callers (Consiliency/pmcp#491), and so does the
    check that stops a server whose key was deleted meanwhile."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        waiting, release = await _calls_in_one_start(host, manager, tools, calls)
        start = manager._lazy_starts["brightdata"]
        for call in waiting:
            call.cancel()
        for call in waiting:
            with pytest.raises(asyncio.CancelledError):
                await call
        release.set()
        await asyncio.wait({start})
        assert npx.spawns() == [KEY]  # it did come up
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        await manager.disconnect_all()

    _run(scenario())
    assert "Stopping brightdata: missing_auth" in caplog.text
    assert KEY not in caplog.text


@pytest.mark.parametrize("leaving", [False, True])
def test_every_caller_of_a_start_that_is_stopped_gets_the_refusal(
    host: Host, npx: Npx, leaving: bool
) -> None:
    """Also when the call that began the start is cancelled."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        waiting, release = await _calls_in_one_start(host, manager, tools, 3)
        if leaving:
            first = waiting.pop(0)
            first.cancel()
            with pytest.raises(asyncio.CancelledError):
                await first
        release.set()
        for out in await asyncio.gather(*waiting):
            _assert_refused_missing(out)
            assert "running instance was stopped" in out.errors[0]
        assert not manager.is_server_online("brightdata")
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_a_start_that_another_stop_reaches_first_is_still_refused(
    host: Host, npx: Npx
) -> None:
    """The other stop is ahead of the start's own check in the lock's queue,
    and cancels what runs for the server."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        waiting, release = await _calls_in_one_start(host, manager, tools, 2)
        asked = _announce(tools, "_stop_without_credential")
        stopping = asyncio.create_task(
            tools.connect_server({"server_name": "brightdata"})
        )
        await asked.wait()
        release.set()
        assert (await stopping).auth_state == "missing_auth"
        for out in await asyncio.gather(*waiting):
            _assert_refused_missing(out)
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_a_refresh_during_a_start_does_not_leave_the_server_without_its_key(
    host: Host, npx: Npx, servers: dict[str, Any]
) -> None:
    """The key is deleted and a refresh registers the server without it, while
    the call resolves the old registration: the start takes the new one."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, servers)
        assert (await tools.refresh({"reason": "test"})).ok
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
        assert (await tools.refresh({"reason": "test"})).ok
        release.set()
        _assert_refused_missing(await calling)
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert KEY not in npx.spawns()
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


@_with_overlay
@pytest.mark.parametrize("change", ["deleted", "replaced"])
def test_an_update_does_not_restart_with_a_key_that_has_changed(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    own: str | None,
) -> None:
    """The key changes after the update's last look at the configuration."""
    if own is not None:
        _own_value(host, opted=True, value=own)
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

        async def ensure_connected(server: str, *, check: Any = None) -> bool:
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
        assert "gateway.refresh" in out.next_step
        assert (await tools.refresh({"reason": "test"})).ok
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
# What starts is what was registered, whatever the files say now
# --------------------------------------------------------------------------- #


def _filesystem(directory: str) -> dict[str, Any]:
    package = "@modelcontextprotocol/server-filesystem"
    return {"command": "npx", "args": ["-y", package, directory]}


def _document(entry: dict[str, Any] | None) -> str:
    return json.dumps({"mcpServers": {"filesystem": entry} if entry else {}})


def _overlay(**sections: Any) -> str:
    return json.dumps(sections)  # JSON is YAML


def _env(config: ResolvedServerConfig) -> dict[str, str]:
    assert isinstance(config.config, LocalMcpServerConfig)
    return config.config.env or {}


_ONLY = _document(_filesystem("/srv/only"))
_OVERLAY_ONLY = _overlay(servers={"filesystem": _filesystem("/srv/only")})
_URL = {"FIRECRAWL_API_URL": "http://127.0.0.1:1"}


@pytest.mark.parametrize("starter", ["invoke", "describe", "provision"])
@pytest.mark.parametrize(
    ("path", "saved", "now"),
    [
        # A project file, half-saved, edited but not approved, or without the
        # entry; the user's own file, or the manifest, has a wider one.
        ("project/.mcp.json", _ONLY, _ONLY[:40]),
        ("project/.mcp.json", _ONLY, _document(_filesystem("/srv/other"))),
        ("project/.mcp.json", _ONLY, _document(None)),
        ("pmcp.json", _ONLY, _ONLY[:40]),
        ("pmcp.json", _ONLY, _document(None)),
        (".mcp.json", _ONLY, _ONLY[:40]),
        (".mcp.json", _ONLY, _document({"command": 5})),
        # An overlay over pmcp's own manifest, whose entry serves /.
        (".pmcp/manifest.yaml", _OVERLAY_ONLY, _OVERLAY_ONLY[:40]),
        (".pmcp/manifest.yaml", _OVERLAY_ONLY, _overlay(servers={"filesystem": 5})),
        (".pmcp/manifest.yaml", _OVERLAY_ONLY, _overlay()),
        (
            "project/.pmcp/manifest.yaml",
            _OVERLAY_ONLY,
            _overlay(servers={"filesystem": _filesystem("/srv/other")}),
        ),
        # One that only patches the shipped entry, then with an invalid line.
        (
            ".pmcp/manifest.yaml",
            _overlay(server_env={"firecrawl": _URL}),
            _overlay(server_env={"firecrawl": {"FIRECRAWL_API_URL": [1]}}),
        ),
        (
            ".pmcp/manifest.yaml",
            _overlay(server_version={"filesystem": "1.2.3"}),
            _overlay(server_version={"filesystem": [1]}),
        ),
    ],
)
@pytest.mark.parametrize("wider", ["manifest", "user"])
def test_what_was_registered_starts_and_nothing_wider(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
    wider: str,
    path: str,
    saved: str,
    now: str,
    starter: str,
) -> None:
    """``filesystem`` is restricted to one directory; what the name finds once
    the file is unusable serves ``/srv``, or ``/`` in pmcp's own manifest."""
    if wider == "user" and ("manifest" in path or path == "pmcp.json"):
        pytest.skip("no config file is below this one")
    for name in ("FIRECRAWL_API_KEY", "FIRECRAWL_API_URL"):
        monkeypatch.delenv(name, raising=False)
    _start(host)
    of_project = path.startswith("project/")
    file = host.root / path.removeprefix("project/") if of_project else host.home / path
    name = "firecrawl" if "firecrawl" in saved else "filesystem"

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        # `_tools` writes the custom config, which any other file overrides.
        other = {"filesystem": _filesystem("/srv")} if wider == "user" else {}
        tools = _tools(manager, host, other)
        if wider == "user" and path == ".mcp.json":
            second = host.home / ".claude" / ".mcp.json"
            second.parent.mkdir()
            second.write_text(_document(_filesystem("/srv")))
        file.parent.mkdir(exist_ok=True)
        file.write_text(saved)
        if of_project:
            approve_project_file(file)
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()[name]
        assert isinstance(registered.config, LocalMcpServerConfig)
        if saved in (_ONLY, _OVERLAY_ONLY):
            assert registered.config.args[-1] == "/srv/only"
        if "1.2.3" in saved:
            assert "@1.2.3" in " ".join(registered.config.args)
        file.write_text(now)
        if now == _document(None) and of_project:
            approve_project_file(file)

        if starter == "invoke":
            out = await _invoke(tools, f"{name}::search")
            assert out.ok, out
        elif starter == "describe":
            await tools.describe({"tool_id": f"{name}::search"})
        else:
            provisioned = await tools.provision({"server_name": name})
            assert provisioned.ok and provisioned.status == "complete", provisioned

        assert _argv(npx) == [registered.config.args]
        running = manager.get_connected_configs()[name]
        assert _env(running) == _env(registered)
        if name == "firecrawl":
            assert _URL.items() <= _env(running).items()
        await manager.disconnect_all()

    _run(scenario())


_PRIVATE = {
    "command": "npx",
    "args": ["-y", "@brightdata/mcp", "--read-only"],
    "requires_api_key": True,
    "env_var": LEGACY,
    "secret_key": "BRIGHTDATA_READONLY_TOKEN",
}


@pytest.mark.parametrize("change", ["kept", "rotated", "deleted"])
@pytest.mark.parametrize("origin", ["config", "overlay"])
def test_a_registration_whose_entry_is_gone_has_its_key_checked_again(
    host: Host, npx: Npx, origin: str, change: str
) -> None:
    key = NAMESPACED if origin == "config" else str(_PRIVATE["secret_key"])
    name = "brightdata" if origin == "config" else "private-server"
    host.write_store(f"{key}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        pinned = {**_BRIGHT, "args": ["-y", "@brightdata/mcp@1.2.3"]}
        tools = _tools(manager, host, {name: pinned} if origin == "config" else {})
        overlay = host.home / ".pmcp" / "manifest.yaml"
        if origin == "overlay":
            overlay.parent.mkdir()
            overlay.write_text(_overlay(servers={name: _PRIVATE}))
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()[name].config
        assert isinstance(registered, LocalMcpServerConfig)
        if origin == "config":
            _config_file(host, {})
        else:
            overlay.unlink()
        value = {"kept": KEY, "rotated": KEY2}.get(change)
        host.write_store(f"{key}={value}\n" if value else "UNRELATED=x\n")

        out = await _invoke(tools, f"{name}::search")
        assert out.ok is (value is not None), out
        assert npx.spawns() == ([value] if value else [])
        assert _argv(npx) == ([registered.args] if value else [])
        if value is None:
            assert out.auth_state == "missing_auth"
            assert key in out.missing_env_vars
        assert KEY not in out.model_dump_json()
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("starter", ["invoke", "provision"])
@pytest.mark.parametrize("configured", [True, False])
@pytest.mark.parametrize("broken", [True, False])
def test_a_key_the_manifest_names_only_now_is_never_injected(
    host: Host, npx: Npx, starter: str, configured: bool, broken: bool
) -> None:
    """The overlay names a narrower key; without it the shipped entry's, which
    is stored too, would be found."""
    narrow = str(_PRIVATE["secret_key"])
    stored = {narrow: KEY, NAMESPACED: KEY2, "BRIGHTDATA_OTHER_TOKEN": KEY2}
    host.write_store("".join(f"{key}={value}\n" for key, value in stored.items()))
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        own = {"command": "npx", "args": _PRIVATE["args"]}
        tools = _tools(manager, host, {"brightdata": own} if configured else {})
        overlay = host.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        saved = _overlay(servers={"brightdata": _PRIVATE})
        overlay.write_text(saved)
        assert (await tools.refresh({"reason": "test"})).ok
        registered = manager.lazy_configs()["brightdata"]
        assert _env(registered) == {LEGACY: KEY}
        overlay.write_text(
            saved[: len(saved) // 2]
            if broken
            else saved.replace(narrow, "BRIGHTDATA_OTHER_TOKEN")
        )

        out: Any = (
            await _invoke(tools)
            if starter == "invoke"
            else await tools.provision({"server_name": "brightdata"})
        )
        assert not out.ok and out.auth_state == "credential_unavailable"
        assert "gateway.refresh" in out.next_step
        assert KEY2 not in out.model_dump_json()
        assert npx.spawns() == []
        assert manager.lazy_configs()["brightdata"] is registered

        overlay.write_text(saved)
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY]
        assert _argv(npx) == [_PRIVATE["args"]]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("change", ["kept", "rotated", "deleted"])
@pytest.mark.parametrize("unset", [f"${{{LEGACY}}}", f"${LEGACY}", ""])
def test_an_overlay_placeholder_leaves_the_key_to_the_store(
    host: Host, npx: Npx, servers: dict[str, Any], unset: str, change: str
) -> None:
    """``server_env`` names the variable without a value of its own: the load
    injects the stored key, so a tool call looks that key up again."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, servers)
        overlay = host.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        overlay.write_text(_overlay(server_env={"brightdata": {LEGACY: unset}}))
        assert (await tools.refresh({"reason": "test"})).ok
        assert _env(manager.lazy_configs()["brightdata"])[LEGACY] == KEY
        value = {"kept": KEY, "rotated": KEY2}.get(change)
        host.write_store(f"{NAMESPACED}={value}\n" if value else "UNRELATED=x\n")

        out = await _invoke(tools)
        if value is None:
            _assert_refused_missing(out)
        else:
            assert out.ok, out
        assert npx.spawns() == ([value] if value else [])
        await manager.disconnect_all()

    _run(scenario())


_OWN = "overlay-value-4c1d7e90b2"


def _own_value(host: Host, *, opted: bool = False, value: str = _OWN) -> None:
    """The operator's overlay sets the variable the server reads."""
    overlay = host.home / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    run = ["npx", *_PRIVATE["args"]]
    entry = {
        **_PRIVATE,
        "secret_key": NAMESPACED,
        "resolve_secret_refs": True,
        "install": {"linux": run, "mac": run},
    }
    overlay.write_text(
        _overlay(
            servers={"brightdata": entry} if opted else {},
            server_env={"brightdata": {LEGACY: value}},
        )
    )


@pytest.mark.parametrize("opted", [False, True])
@pytest.mark.parametrize("stored", ["before the load", "after the load"])
def test_an_overlay_value_is_used_again_once_the_stored_key_is_deleted(
    host: Host, npx: Npx, stored: str, opted: bool, caplog: pytest.LogCaptureFixture
) -> None:
    """The stored key wins while it is there. Deleted, it leaves the server
    with the operator's own value, as a restart does."""
    _own_value(host, opted=opted)
    if stored == "before the load":
        host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)
    caplog.set_level(logging.DEBUG)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok
        host.write_store(f"{NAMESPACED}={KEY}\n")
        config, failure = tools._check_registered(manager.lazy_configs()["brightdata"])
        assert failure is None
        assert _env(config) == {LEGACY: KEY}
        manager.register_lazy_configs([config])

        host.write_store("UNRELATED=x\n")
        out = await _invoke(tools)

        assert out.ok, out
        assert npx.spawns() == [_OWN]
        # Exactly what a restarted gateway registers.
        running = manager.get_connected_configs()["brightdata"]
        assert running == _brightdata(host)
        said = out.model_dump_json() + (await tools.health()).model_dump_json()
        assert _OWN not in said and KEY not in said
        await manager.disconnect_all()

    _run(scenario())
    assert _OWN not in caplog.text and KEY not in caplog.text


def test_the_kept_overlay_value_is_not_shown(host: Host) -> None:
    _own_value(host)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    config = _brightdata(host)
    assert _env(config) == {LEGACY: KEY}
    host.write_store("UNRELATED=x\n")
    assert _env(with_current_credential(config, host.root)[0]) == {LEGACY: _OWN}
    for shown in (
        repr(config),
        str(config),
        repr(config.credential_fallback),
        str(config.model_dump()),
        str(config.model_dump(include={"credential_fallback"})),
        config.model_dump_json(),
        ClientManager._fingerprint(config),
    ):
        assert _OWN not in shown
    # Not even that there is one.
    assert config.credential_fallback is not None
    assert "credential_fallback" not in repr(config)
    assert "credential_fallback" not in config.model_dump()


def test_an_overlay_placeholder_is_not_put_back_for_a_deleted_key(
    host: Host, npx: Npx
) -> None:
    """It is no value: a server that may run without the key gets none."""
    overlay = host.home / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    entry = {**_PRIVATE, "secret_key": NAMESPACED, "requires_api_key": False}
    overlay.write_text(
        _overlay(
            servers={"brightdata": entry},
            server_env={"brightdata": {LEGACY: "${X}"}},
        )
    )
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok
        assert _env(manager.lazy_configs()["brightdata"]) == {LEGACY: KEY}
        host.write_store("UNRELATED=x\n")
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [None]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize(
    ("origin", "kept"),
    [
        ("operator_overlay", True),
        ("env_overlay", True),
        ("project_overlay", False),
        ("shipped_manifest", False),
        ("discovered", False),
        (None, False),
    ],
)
def test_only_the_operators_own_value_replaces_a_deleted_key(
    host: Host, origin: str | None, kept: bool
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None
    server = replace(
        server,
        extra_env={LEGACY: _OWN},
        extra_env_sources={} if origin is None else {LEGACY: origin},
    )
    config = manifest_server_to_config(server, host.root)
    assert _env(config) == {LEGACY: KEY}
    host.write_store("UNRELATED=x\n")
    current, found = with_current_credential(config, host.root)
    assert not found
    assert _env(current) == ({LEGACY: _OWN} if kept else {})
    # A key stored again wins again; the deleted one never comes back.
    host.write_store(f"{NAMESPACED}={KEY2}\n")
    again, found = with_current_credential(current, host.root)
    assert found and _env(again) == {LEGACY: KEY2}
    host.write_store("UNRELATED=x\n")
    assert _env(with_current_credential(again, host.root)[0]) == _env(current)


@pytest.mark.parametrize("opted", [False, True])
def test_an_overlay_value_does_not_keep_a_server_with_the_deleted_key(
    host: Host, npx: Npx, opted: bool
) -> None:
    """The key was deleted while the server started with it: that server is
    stopped. The overlay's value is for the next one."""
    _own_value(host, opted=opted)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        (call,), release = await _calls_in_one_start(host, manager, tools, 1)
        release.set()
        assert (await call).auth_state == "missing_auth"
        assert npx.spawns() == [KEY]
        assert not manager.is_server_online("brightdata")
        assert (await tools.refresh({"reason": "test"})).ok
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY, _OWN]
        await manager.disconnect_all()

    _run(scenario())


#: An overlay's reference, and why it cannot be resolved (``None``: it can).
_REFERENCES = [
    pytest.param(REF, "op_not_configured", id="no token"),
    pytest.param("op://bad", "reference_unsupported", id="malformed"),
    pytest.param(REF, None, id="resolvable"),
]


@pytest.mark.parametrize(("reference", "reason"), _REFERENCES)
def test_an_overlay_reference_does_not_keep_a_server_with_the_deleted_key(
    host: Host, npx: Npx, reference: str, reason: str | None
) -> None:
    """As for a plain value: whether the reference can be resolved says
    nothing about the server that is running with the deleted key."""
    if reason is None:
        host.write_token()
    _own_value(host, opted=True, value=reference)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        (call,), release = await _calls_in_one_start(host, manager, tools, 1)
        release.set()
        out = await call
        assert npx.spawns() == [KEY]
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        _assert_refused_missing(out)

        assert (await tools.refresh({"reason": "test"})).ok
        assert (await _invoke(tools)).ok is (reason is None)
        assert npx.spawns() == ([KEY, VALUE] if reason is None else [KEY])
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize(("reference", "reason"), _REFERENCES)
def test_a_server_that_is_not_running_answers_for_the_overlays_reference(
    host: Host, npx: Npx, reference: str, reason: str | None
) -> None:
    if reason is None:
        host.write_token()
    _own_value(host, opted=True, value=reference)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store("UNRELATED=x\n")
        out = await _invoke(tools)
        if reason is None:
            assert out.ok, out
            assert npx.spawns() == [VALUE]
        else:
            assert not out.ok and out.auth_state == "credential_unavailable"
            assert reason in " ".join(out.errors or [])
            assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# The key is deleted while the server starts with it
# --------------------------------------------------------------------------- #


@_with_overlay
@pytest.mark.parametrize("action", ["connect", "restart"])
def test_a_request_that_read_the_key_before_it_was_deleted_does_not_keep_it(
    host: Host, npx: Npx, action: str, own: str | None
) -> None:
    """A connect or restart waits behind the start, and has read the key too."""
    if own is not None:
        _own_value(host, opted=True, value=own)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        (call,), release = await _calls_in_one_start(
            host, manager, tools, 1, store=f"{NAMESPACED}={KEY}\n"
        )
        asking = asyncio.create_task(
            getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        )
        await eventually(lambda: bool(manager._lifecycle_lock._waiters))
        host.write_store("UNRELATED=x\n")
        release.set()
        assert (await call).auth_state == "missing_auth"
        await asking
        assert not manager.is_server_online("brightdata")
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


def test_the_overlays_value_counts_once_a_stop_has_ended_what_had_the_key(
    host: Host, npx: Npx
) -> None:
    """The server was never started, only registered, with the deleted key."""
    _own_value(host)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        host.write_store("UNRELATED=x\n")
        name = {"server_name": "brightdata"}
        assert (await tools.connect_server(name)).auth_state == "missing_auth"
        assert npx.spawns() == []
        assert (await tools.connect_server(name)).ok
        assert npx.spawns() == [_OWN]
        await manager.disconnect_all()

    _run(scenario())


def test_a_stop_does_not_cover_a_later_start_with_the_same_key(
    host: Host, npx: Npx
) -> None:
    """The key comes back after the stop, and is deleted during a new start."""
    _own_value(host)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        manager.register_lazy_configs([_brightdata(host)])
        name = {"server_name": "brightdata"}
        host.write_store("UNRELATED=x\n")
        assert (await tools.connect_server(name)).auth_state == "missing_auth"
        host.write_store(f"{NAMESPACED}={KEY}\n")
        (call,), release = await _calls_in_one_start(host, manager, tools, 1)
        asking = asyncio.create_task(tools.connect_server(name))
        await eventually(lambda: bool(manager._lifecycle_lock._waiters))
        release.set()
        assert (await asking).auth_state == "missing_auth"
        assert not (await call).ok
        assert not manager.is_server_online("brightdata")
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


_OURS, _OTHER = "OPENAI_API_KEY", "ANTHROPIC_API_KEY"
_BROWSER = {"server_name": "browser-use"}


@pytest.fixture
def browser(host: Host, monkeypatch: pytest.MonkeyPatch) -> Host:
    """browser-use, which may run with either key and is given the first."""
    for key in (_OURS, _OTHER):
        monkeypatch.delenv(key, raising=False)
    overlay = host.home / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    entry = {**_BRIGHT, "requires_api_key": True, "env_var": _OURS}
    overlay.write_text(_overlay(servers={"browser-use": entry}))
    host.write_store(f"{_OURS}={KEY}\n{_OTHER}={KEY2}\n")
    _start(host)
    return host


async def _browser_call(
    host: Host, store: str
) -> tuple[ClientManager, GatewayTools, asyncio.Task[Any], asyncio.Event]:
    """A tool call that starts browser-use, and what is stored meanwhile."""
    manager = ClientManager(project_root=host.root)
    tools = _tools(manager, host)
    assert (await tools.refresh({"reason": "test"})).ok
    (call,), release = await _calls_in_one_start(
        host, manager, tools, 1, tool="browser-use::search", store=store
    )
    return manager, tools, call, release


def test_a_key_deleted_during_a_start_counts_although_another_would_do(
    browser: Host, npx: Npx
) -> None:
    async def scenario() -> None:
        manager, tools, call, release = await _browser_call(
            browser, f"{_OTHER}={KEY2}\n"
        )
        release.set()
        out = await call
        assert not out.ok and out.auth_state == "missing_auth"
        assert "The running instance was stopped" in out.errors[0]
        assert out.next_step.startswith("gateway.connect_server(")
        assert "browser-use" not in manager.get_connected_configs()
        assert KEY not in out.model_dump_json() and KEY2 not in out.model_dump_json()

        assert (await tools.connect_server(_BROWSER)).ok
        running = manager.get_connected_configs()["browser-use"]
        assert _OURS not in _env(running)
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("force", [False, True])
def test_a_later_restart_is_not_undone_for_the_deleted_key(
    browser: Host, npx: Npx, force: bool
) -> None:
    """It needs no stop: it starts the server without that key, and lasts."""

    async def scenario() -> None:
        manager, tools, call, release = await _browser_call(
            browser, f"{_OTHER}={KEY2}\n"
        )
        asking = asyncio.create_task(tools.restart_server({**_BROWSER, "force": force}))
        await eventually(lambda: bool(manager._lifecycle_lock._waiters))
        release.set()
        assert (await asking).ok
        await call
        running = manager.get_connected_configs()["browser-use"]
        assert manager.is_server_online("browser-use")
        assert _OURS not in _env(running)
        await manager.disconnect_all()

    _run(scenario())


def test_the_stop_for_a_deleted_key_gives_way_to_a_restart_that_took_effect(
    browser: Host, npx: Npx
) -> None:
    """The server is the restart's then, and the call goes on with it."""

    async def scenario() -> None:
        manager = ClientManager(project_root=browser.root)
        tools = _tools(manager, browser)
        assert (await tools.connect_server(_BROWSER)).ok
        request = next_lifecycle_request()
        assert (await tools.restart_server(_BROWSER)).ok
        browser.write_store(f"{_OTHER}={KEY2}\n")
        await tools._recheck_lazy_start("browser-use", request)
        assert manager.is_server_online("browser-use")
        with pytest.raises(StartRefusedError):
            await tools._recheck_lazy_start("browser-use", next_lifecycle_request())
        assert not manager.is_server_online("browser-use")
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize(
    "store",
    [
        pytest.param(f"{_OURS}={KEY}\n", id="the other key deleted"),
        pytest.param(f"{_OURS}={KEY}\n{_OTHER}=new\n", id="the other key replaced"),
        pytest.param(None, id="unreadable"),
    ],
)
def test_a_start_whose_own_key_is_not_known_to_be_deleted_goes_on(
    browser: Host, npx: Npx, store: str | None
) -> None:
    async def scenario() -> None:
        manager, _tools_, call, release = await _browser_call(browser, store or "")
        if store is None:
            browser.store.unlink()
            browser.store.mkdir()
        release.set()
        assert (await call).ok
        assert manager.is_server_online("browser-use")
        await manager.disconnect_all()

    _run(scenario())


def test_a_busy_server_with_the_deleted_key_is_not_reported_as_stopped(
    browser: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        manager, _tools_, call, release = await _browser_call(
            browser, f"{_OTHER}={KEY2}\n"
        )
        with monkeypatch.context() as busy:
            busy.setattr(manager, "get_pending_requests", lambda *_args: [object()])
            release.set()
            out = await call
        assert not out.ok
        assert "stopped" not in out.errors[0]
        assert "still uses the removed credential" in out.next_step
        assert manager.is_server_online("browser-use")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# The overlay's value is the only one: a tool call, connect and restart agree
# --------------------------------------------------------------------------- #


async def _start_by(tools: GatewayTools, starter: str) -> Any:
    if starter == "invoke":
        return await _invoke(tools)
    call = getattr(tools, f"{starter}_server")
    return await call({"server_name": "brightdata"})


_STARTERS = ["invoke", "connect", "restart"]


@pytest.mark.parametrize("opted", [False, True])
@pytest.mark.parametrize("starter", _STARTERS)
def test_every_start_accepts_the_overlays_own_value(
    host: Host, npx: Npx, starter: str, opted: bool
) -> None:
    _own_value(host, opted=opted)
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok
        out = await _start_by(tools, starter)
        assert out.ok, out
        assert _OWN not in out.model_dump_json()
        assert npx.spawns() == [_OWN]
        assert manager.is_server_online("brightdata")
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("starter", _STARTERS)
@pytest.mark.parametrize(
    ("value", "state"),
    [("${X}", "missing_auth"), ("", "missing_auth"), (REF, "credential_unavailable")],
)
def test_no_start_accepts_an_overlay_without_a_usable_value(
    host: Host, npx: Npx, starter: str, value: str, state: str
) -> None:
    _own_value(host, opted=True, value=value)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok
        host.write_store("UNRELATED=x\n")
        if starter != "invoke":  # The registered config still had the key.
            out = await _start_by(tools, starter)
            assert not out.ok and out.auth_state == "missing_auth"
        out = await _start_by(tools, starter)
        assert not out.ok and out.auth_state == state
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("starter", _STARTERS)
def test_no_start_accepts_the_value_of_an_unapproved_project_overlay(
    host: Host, npx: Npx, starter: str
) -> None:
    overlay = host.root / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    overlay.write_text(_overlay(server_env={"brightdata": {LEGACY: _OWN}}))
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.refresh({"reason": "test"})).ok
        out = await _start_by(tools, starter)
        assert not out.ok and out.auth_state == "missing_auth"
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("starter", ["connect", "restart"])
def test_a_remote_server_does_not_take_its_key_from_the_overlays_server_env(
    host: Host, npx: Npx, starter: str
) -> None:
    """It would never get it: a remote server has no environment."""
    overlay = host.home / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    entry = {
        "description": "Bright Data",
        "keywords": ["brightdata"],
        "url": "https://mcp.example.com/mcp",
        "requires_api_key": True,
        "env_var": LEGACY,
    }
    overlay.write_text(
        _overlay(
            servers={"brightdata": entry}, server_env={"brightdata": {LEGACY: _OWN}}
        )
    )
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        server = load_manifest(project_root=host.root).get_server("brightdata")
        assert server is not None and server.url
        assert server.extra_env == {LEGACY: _OWN}
        out = await _start_by(_tools(manager, host), starter)
        assert not out.ok and out.auth_state == "missing_auth"
        await manager.disconnect_all()

    _run(scenario())


def test_an_overlay_value_does_not_adopt_an_installation_with_the_deleted_key(
    host: Host, npx: Npx
) -> None:
    _own_value(host)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        job_id = await _install(host, npx)
        host.write_store("UNRELATED=x\n")
        polled = await tools.provision_status({"job_id": job_id})
        assert polled.status == "failed"
        assert "brightdata" not in manager.get_connected_configs()
        assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize(
    "force", [None, False, True], ids=["connect", "restart", "forced"]
)
@pytest.mark.parametrize(
    ("value", "token"),
    [
        pytest.param(_OWN, False, id="value"),
        pytest.param(REF, False, id="reference without a token"),
        pytest.param("op://bad", False, id="malformed reference"),
        pytest.param(REF, True, id="resolvable reference"),
    ],
)
def test_an_overlay_value_does_not_leave_the_deleted_key_running(
    host: Host, npx: Npx, force: bool | None, value: str, token: bool
) -> None:
    """The server is stopped whether or not the overlay's value can be used,
    and the next connect starts it with that value."""
    if token:
        host.write_token()
    _own_value(host, opted=True, value=value)
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200, 200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        host.write_store("UNRELATED=x\n")
        name = {"server_name": "brightdata"}
        if force is None:
            out = await tools.connect_server(name)
        else:
            out = await tools.restart_server({**name, "force": force})
        _assert_stopped(manager, out)
        assert not (await _invoke(tools)).ok
        assert npx.spawns() == [KEY]

        out = await tools.connect_server(name)
        if value == _OWN or token:
            assert out.ok, out
            assert npx.spawns() == [KEY, VALUE if token else _OWN]
        else:
            assert out.auth_state == "credential_unavailable"
            assert npx.spawns() == [KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("written", [" ", "\t", " ${API_TOKEN} ", "${API_TOKEN"])
@pytest.mark.parametrize("where", ["entry", "overlay"])
def test_connect_and_a_tool_call_agree_on_what_is_no_key(
    host: Host, npx: Npx, written: str, where: str
) -> None:
    """The gates count such a value as no key, and find the stored one: the
    server gets that one, not the text, however it is started."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)
    entry = {**_BRIGHT, "env": {LEGACY: written}} if where == "entry" else _BRIGHT
    if where == "overlay":
        overlay = host.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        overlay.write_text(_overlay(server_env={"brightdata": {LEGACY: written}}))

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, {"brightdata": entry})
        assert _env(_configured(host, tools, "brightdata"))[LEGACY] == KEY
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        assert (await tools.disconnect_server({"server_name": "brightdata"})).ok
        assert (await _invoke(tools)).ok
        assert npx.spawns() == [KEY, KEY]
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("written", ["literal-value", " padded-value ", "a$API_TOKEN"])
def test_a_key_written_in_the_entry_is_not_replaced(host: Host, written: str) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    entry = {**_BRIGHT, "env": {LEGACY: written}}
    tools = _tools(ClientManager(project_root=host.root), host, {"brightdata": entry})
    assert _env(_configured(host, tools, "brightdata"))[LEGACY] == written


def test_an_edit_waits_for_a_refresh(host: Host, npx: Npx) -> None:
    """A definition that is valid, and different, is not picked up either."""
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, {"filesystem": _filesystem("/srv/only")})
        assert (await tools.refresh({"reason": "test"})).ok
        _config_file(host, {"filesystem": _filesystem("/srv/other")})
        assert (await _invoke(tools, "filesystem::search")).ok
        assert (await tools.refresh({"reason": "test"})).ok
        assert (await _invoke(tools, "filesystem::search")).ok
        assert [argv[-1] for argv in _argv(npx)] == ["/srv/only", "/srv/other"]
        await manager.disconnect_all()

    _run(scenario())


def test_a_registration_that_does_not_say_which_keys_does_not_start(
    host: Host, npx: Npx
) -> None:
    """It carries a stored credential, and nothing tells where to check it."""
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
        assert not out.ok and out.auth_state == "credential_unavailable"
        assert "gateway.refresh" in out.next_step
        assert KEY not in out.model_dump_json()
        assert npx.spawns() == []
        await manager.disconnect_all()

    _run(scenario())
