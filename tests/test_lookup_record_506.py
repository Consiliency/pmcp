# ruff: noqa: F811 - the imported fixtures
"""One lookup record: round 2 of the panel on Consiliency/pmcp#506 (D1-D6).

``test_every_surface_agrees`` is the table: every kind of entry, in every
state of life, for every answer its credential lookup can give, through every
operation, with health, config status, invoke and the lifecycle call compared.
Below it, each reviewer's reproduction by name.

Uses the fakes of ``tests/test_auth_check_487.py``: nothing is contacted, the
real ``op`` never runs and no credential is real.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest

from pmcp import auth_check, secret_refs
from pmcp.client.manager import ClientManager
from pmcp.credential_state import (
    FOUND,
    CredentialUnavailableError,
    LookupAnswer,
    LookupRecords,
)
from pmcp.manifest import installer
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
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

NAME = "brightdata"
BRIGHT = {"command": "npx", "args": ["-y", "@brightdata/mcp"]}
REFUSED = "[ERROR] 401: Unauthorized"  # op's, i.e. auth_failed
KEYS = [NAMESPACED, LEGACY]


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


def _tools(manager: Any, host: Host, config: Path | None = None) -> GatewayTools:
    tools = GatewayTools(
        client_manager=manager,
        policy_manager=PolicyManager(),
        project_root=host.root,
        custom_config_path=config,
    )
    tools._load_provisioned_registry = lambda: {}  # type: ignore[method-assign]
    return tools


def _config(host: Host, entry: str) -> Path:
    path = host.home / "pmcp.json"
    servers = {} if entry == "manifest" else {NAME: BRIGHT}
    document: dict[str, Any] = {"mcpServers": servers}
    if entry == "autostart":
        document["autoStart"] = [NAME]
    path.write_text(json.dumps(document))
    return path


async def _health(tools: GatewayTools) -> Any:
    found = [s for s in (await tools.health()).servers if s.name == NAME]
    return found[0] if found else None


async def _entry(tools: GatewayTools) -> Any:
    return {e.name: e for e in (await tools.config_status()).entries}[NAME]


#: The audit event that goes with each state.
EVENTS = {
    "none": None,
    "missing_auth": "missing_credential",
    "credential_unavailable": "credential_unavailable",
    "credential_rejected": "credential_rejected",
}


def _assert_view(view: Any, state: str, reason: str | None) -> None:
    assert view.auth_state == state
    assert view.credential_reason == reason
    assert view.missing_env_vars == (KEYS if state == "missing_auth" else [])
    step = view.next_step or ""
    if state == "none":
        assert view.next_step is None
    elif state == "missing_auth":
        assert "auth_connect" in step
    elif state == "credential_rejected":
        assert "rejected" in step
    else:
        assert reason is not None and reason in step


async def _assert_agree(
    tools: GatewayTools, manager: ClientManager, state: str, reason: str | None = None
) -> None:
    """Health, config status and invoke (reading only) report the same."""
    health = await _health(tools)
    if health is not None or state != "none":
        _assert_view(health, state, reason)
    _assert_view(await _entry(tools), state, reason)
    lazy = manager.is_lazy_server
    # As a reader: a lazy start would be an attempt of its own.
    manager.is_lazy_server = lambda _name: False  # type: ignore[method-assign]
    try:
        invoked = await tools.invoke({"tool_id": f"{NAME}::nope", "arguments": {}})
    finally:
        manager.is_lazy_server = lazy  # type: ignore[method-assign]
    assert not invoked.ok
    _assert_view(invoked, state, reason)
    assert tools._audit_events[-1].auth_event == EVENTS[state]


def _assert_call(
    tools: GatewayTools, out: Any, state: str, reason: str | None = None
) -> None:
    """A lifecycle call's own output and audit event agree."""
    _assert_view(out, state, reason)
    audit = [e for e in tools._audit_events if e.method.endswith("_server")][-1]
    assert (audit.auth_state, audit.auth_event) == (state, EVENTS[state])


# --------------------------------------------------------------------------- #
# The table
# --------------------------------------------------------------------------- #

ENTRIES = ["configured_lazy", "autostart", "manifest"]
LIVES = ["never_run", "stopped", "running"]
ANSWERS = [
    "missing",
    "unavailable_static",
    "unavailable_runtime",
    "found_200",
    "found_401",
    "found_enoent",
    "key_returned",
]
OPERATIONS = [
    "refresh_once",
    "refresh_twice",
    "connect",
    "restart",
    "overlap",
    "refresh_while_pending",
]


def _impossible(life: str, answer: str, operation: str) -> str | None:
    if answer == "key_returned" and life == "running":
        return "recording the missing key (a refresh) stops a running server"
    if operation in ("overlap", "refresh_while_pending") and answer in (
        "missing",
        "unavailable_static",
    ):
        return "refused before any lookup is pending"
    if operation == "overlap" and answer == "unavailable_runtime":
        return "the newer lookup must succeed"
    return None


CELLS = [
    pytest.param(
        *cell,
        id="-".join(cell),
        marks=[pytest.mark.skip(reason=why)]
        if (why := _impossible(cell[1], cell[2], cell[3]))
        else [],
    )
    for cell in (
        (e, li, a, o)
        for e in ENTRIES
        for li in LIVES
        for a in ANSWERS
        for o in OPERATIONS
    )
]


class Gate:
    """``resolve_spawn_env`` whose first call waits; later ones answer as the
    cell's lookup does."""

    def __init__(self, runtime_fails: bool, env: dict[str, str]) -> None:
        self.first: asyncio.Future[None] | None = None
        self.runtime_fails = runtime_fails
        self.env = env

    async def __call__(self, config: Any) -> dict[str, str]:
        if self.first is None:
            self.first = asyncio.get_running_loop().create_future()
            await self.first
            raise CredentialUnavailableError("timeout")
        if self.runtime_fails:
            raise CredentialUnavailableError("auth_failed")
        return dict(self.env)


@pytest.mark.parametrize("entry, life, answer, operation", CELLS)
def test_every_surface_agrees(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
    life: str,
    answer: str,
    operation: str,
) -> None:
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])
    host.write_token()
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    path = _config(host, entry)

    async def provider(credential: Any) -> int:
        return 401 if credential.value == KEY2 and answer == "found_401" else 200

    auth_check._test_overrides["transport"] = provider

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)

        def online() -> bool:
            return manager.is_server_online(NAME)

        # --- life ---------------------------------------------------------
        if life != "never_run":
            assert (await tools.refresh({"reason": "setup"})).ok
            assert (await tools.connect_server({"server_name": NAME})).ok
            await _settled(manager)
            if life == "stopped":
                await manager.disconnect_server(NAME)
        # --- the answer ----------------------------------------------------
        if answer == "key_returned":
            host.write_store("UNRELATED=x\n")
            await tools.refresh({"reason": "setup"})
            await _assert_agree(tools, manager, "missing_auth")
        host.write_store(
            {
                "missing": "UNRELATED=x\n",
                "unavailable_static": f"{NAMESPACED}=op://v/i\n",
                "unavailable_runtime": f"{NAMESPACED}={REF}\n",
            }.get(answer, f"{NAMESPACED}={KEY2}\n")
        )
        if answer == "unavailable_runtime":
            host.op.table({"*": {"exit": 1, "stderr": REFUSED}})
        if answer == "found_enoent":
            (npx.directory / "npx").unlink()
            monkeypatch.setenv("PATH", str(npx.directory))
        was_running = online()
        eager = entry == "autostart"
        runtime = answer == "unavailable_runtime"
        # What a started server of this cell shows once it was checked.
        started = "credential_rejected" if answer == "found_401" else "none"
        spawns = answer in ("found_200", "found_401", "key_returned")

        # --- the operation, and what it must leave behind ------------------
        state, reason, runs = "none", None, False
        if operation.startswith("refresh_once") or operation == "refresh_twice":
            for _ in range(2 if operation == "refresh_twice" else 1):
                await tools.refresh({"reason": "cell"})
                await _settled(manager)
            if answer == "missing":
                state = "missing_auth"
            elif answer == "unavailable_static":
                runs = was_running  # kept: nothing new is spawned
                if not runs:
                    state, reason = "credential_unavailable", "reference_unsupported"
            elif runtime and eager:
                runs = was_running
                if not runs:
                    state, reason = "credential_unavailable", "auth_failed"
            elif spawns and eager:
                runs, state = True, started
            # Otherwise down with nothing known against it: an unresolved
            # reference, or a plain value nobody has tried.
        elif operation in ("connect", "restart"):
            call = getattr(tools, f"{operation}_server")
            out = await call({"server_name": NAME})
            if answer == "missing":
                state = "missing_auth"
                _assert_call(tools, out, state)
            elif answer == "unavailable_static":
                runs = was_running
                _assert_call(
                    tools, out, "credential_unavailable", "reference_unsupported"
                )
                if not runs:
                    state, reason = "credential_unavailable", "reference_unsupported"
            elif operation == "connect" and was_running:
                runs = True  # already online: nothing is looked up for it
                _assert_call(tools, out, "none")
            elif runtime:
                runs = was_running
                _assert_call(tools, out, "credential_unavailable", "auth_failed")
                if not runs:
                    state, reason = "credential_unavailable", "auth_failed"
            elif spawns:
                assert out.ok, out
                runs, state = True, started
            else:
                assert not out.ok
                _assert_call(tools, out, "none")
            await _settled(manager)
        else:
            gate = Gate(runtime, {})
            monkeypatch.setattr(secret_refs, "resolve_spawn_env", gate)
            older = asyncio.ensure_future(tools.restart_server({"server_name": NAME}))
            await eventually(lambda: gate.first is not None)
            if operation == "overlap":
                newer = await tools.restart_server({"server_name": NAME})
                await _settled(manager)
                assert newer.ok is spawns
                assert newer.credential_reason is None
                runs, state = spawns, started if spawns else "none"
            else:
                await tools.refresh({"reason": "cell"})
                await _settled(manager)
                if spawns and eager:
                    runs, state = True, started
                elif runtime and eager:
                    runs = was_running
                    if not runs:
                        state, reason = "credential_unavailable", "auth_failed"
                elif runtime:
                    # The load resolved nothing, so the pending lookup is
                    # still the newest one.
                    state, reason = "credential_unavailable", "timeout"
            assert gate.first is not None
            gate.first.set_result(None)
            out = await older
            assert not out.ok
            # Its own attempt, whatever the record says by now.
            _assert_call(tools, out, "credential_unavailable", "timeout")

        assert online() is runs
        await _assert_agree(tools, manager, state, reason)
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# D1: the record
# --------------------------------------------------------------------------- #


def test_the_record_ignores_an_older_attempt() -> None:
    records = LookupRecords()
    older, newer = records.begin(), records.begin()
    assert records.write("s", newer, FOUND)
    assert not records.write("s", older, LookupAnswer.unavailable("timeout"))
    assert records.get("s").answer is FOUND  # type: ignore[union-attr]
    assert records.write("s", newer, None)  # the same attempt may refine


def test_found_is_stored_not_absent() -> None:
    records = LookupRecords()
    assert records.get("s") is None
    records.write("s", records.begin(), FOUND)
    assert records.get("s") is not None


def test_the_record_is_pruned_with_the_config() -> None:
    records = LookupRecords()
    late = records.begin()
    for name in ("kept", "gone"):
        records.write(name, records.begin(), FOUND)
    records.prune({"kept"}, records.begin())
    # An answer still on its way is refused, and leaves nothing to read.
    assert not records.write("gone", late, LookupAnswer.unavailable("timeout"))
    assert records.get("gone").answer is None  # type: ignore[union-attr]
    records.prune({"kept"}, records.begin())
    assert records.names() == ["kept"]


def test_a_returning_name_is_not_dropped_by_the_next_prune() -> None:
    records = LookupRecords()
    records.write("s", records.begin(), FOUND)
    records.prune((), records.begin())
    records.prune({"s"}, records.begin())
    records.write("s", records.begin(), FOUND)
    records.prune({"s"}, records.begin())
    assert records.get("s").answer is FOUND  # type: ignore[union-attr]


def test_an_unresolvable_name_writes_nothing(host: Host) -> None:
    _start(host)
    manager = ClientManager(project_root=host.root)
    tools = _tools(manager, host)
    for call in (tools.connect_server, tools.restart_server, tools.provision):
        _run(call({"server_name": "no-such-server"}))
    _run(tools.invoke({"tool_id": "no-such-server::t", "arguments": {}}))
    assert "no-such-server" not in manager.lookups.names()


# --------------------------------------------------------------------------- #
# D2: the startup load
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("entry", ENTRIES)
def test_the_startup_load_writes_the_record(
    host: Host, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from pmcp.server import GatewayServer

    _start(host)
    server = GatewayServer(
        project_root=host.root,
        custom_config_path=_config(host, entry),
        cache_dir=host.home / "cache",
    )

    async def no_summary(*_a: Any, **_k: Any) -> str:
        return ""

    monkeypatch.setattr("pmcp.server.generate_capability_summary", no_summary)

    async def scenario() -> None:
        await server.initialize()
        try:
            record = server._client_manager.lookups.get(NAME)
            assert record is not None and record.answer is not None
            assert record.answer == LookupAnswer.missing(KEYS)
            await _assert_agree(
                server._gateway_tools, server._client_manager, "missing_auth"
            )
        finally:
            await server._client_manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# Reviewer reproductions, by name
# --------------------------------------------------------------------------- #


def test_claude_q1_a_fixed_lookup_never_hides_a_rejection(host: Host, npx: Npx) -> None:
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(401, 401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        await _assert_agree(
            tools, manager, "credential_unavailable", "op_not_configured"
        )
        host.write_token()
        assert (await tools.connect_server({"server_name": NAME})).ok
        await _settled(manager)
        await _assert_agree(tools, manager, "credential_rejected")
        assert (await tools.restart_server({"server_name": NAME})).ok
        await _settled(manager)
        await _assert_agree(tools, manager, "credential_rejected")
        await manager.disconnect_all()

    _run(scenario())


def test_claude_p1_the_first_config_changed_is_recorded(host: Host) -> None:
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        manager._record_unavailable(NAME, "config_changed")
        await _assert_agree(
            _tools(manager, host), manager, "credential_unavailable", "config_changed"
        )

    _run(scenario())


def test_claude_p1b_connect_reports_the_first_config_changed(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        monkeypatch.setattr(manager, "_stale", lambda *_: True)
        for _ in range(2):
            out = await tools.connect_server({"server_name": NAME})
            _assert_call(tools, out, "credential_unavailable", "config_changed")
            await _assert_agree(
                tools, manager, "credential_unavailable", "config_changed"
            )
        await manager.disconnect_all()

    _run(scenario())


def test_claude_p2_a_refresh_is_no_success_for_a_reference(
    host: Host, npx: Npx
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        host.op.table({"*": {"exit": 1, "stderr": REFUSED}})
        out = await tools.connect_server({"server_name": NAME})
        _assert_call(tools, out, "credential_unavailable", "auth_failed")
        for _ in range(2):
            assert (await tools.refresh({"reason": "x"})).ok
            await _assert_agree(tools, manager, "credential_unavailable", "auth_failed")
        # Another reference: what is known describes a value nobody uses.
        host.write_store(f"{NAMESPACED}=op://v/other/f\n")
        assert (await tools.refresh({"reason": "x"})).ok
        await _assert_agree(tools, manager, "none")
        await manager.disconnect_all()

    _run(scenario())


def test_claude_p3_enoent_after_a_fixed_token(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(200)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        host.write_token()
        assert (await tools.connect_server({"server_name": NAME})).ok
        await _settled(manager)
        await _assert_agree(tools, manager, "none")
        await manager.disconnect_server(NAME)
        await _assert_agree(tools, manager, "none")
        (npx.directory / "npx").unlink()
        monkeypatch.setenv("PATH", str(npx.directory))
        out = await tools.connect_server({"server_name": NAME})
        assert not out.ok
        _assert_call(tools, out, "none")
        await _assert_agree(tools, manager, "none")
        await manager.disconnect_all()

    _run(scenario())


def test_claude_p7_a_refresh_never_discards_a_pending_failure(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        gate = Gate(True, {})
        monkeypatch.setattr(secret_refs, "resolve_spawn_env", gate)
        call = asyncio.ensure_future(tools.connect_server({"server_name": NAME}))
        await eventually(lambda: gate.first is not None)
        assert (await tools.refresh({"reason": "x"})).ok
        assert gate.first is not None
        gate.first.set_result(None)
        _assert_call(tools, await call, "credential_unavailable", "timeout")
        await _assert_agree(tools, manager, "credential_unavailable", "timeout")

    _run(scenario())


def test_claude_p8_provision_records_missing_auth(host: Host, npx: Npx) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": NAME})).ok
        await _settled(manager)
        assert manager.credential_rejected(NAME)
        await manager.disconnect_server(NAME)
        host.write_store("UNRELATED=x\n")
        out = await tools.provision({"server_name": NAME})
        assert out.auth_state == "missing_auth"
        assert not manager.credential_rejected(NAME)
        await _assert_agree(tools, manager, "missing_auth")
        host.write_store(f"{NAMESPACED}=op://v/i\n")
        out = await tools.provision({"server_name": NAME})
        assert out.job_id  # the install job fails on its own lookup
        await _assert_agree(
            tools, manager, "credential_unavailable", "reference_unsupported"
        )
        await manager.disconnect_all()

    _run(scenario())


def test_astra_r2_a1_repeated_refresh_keeps_missing(host: Host, npx: Npx) -> None:
    """Also Gemini R2-02.2 and Grok R2-2 (manifest; configured below)."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        assert (await tools.connect_server({"server_name": NAME})).ok
        await _settled(manager)
        await manager.disconnect_server(NAME)
        host.write_store("UNRELATED=x\n")
        for _ in range(3):
            assert (await tools.refresh({"reason": "x"})).ok
            await _assert_agree(tools, manager, "missing_auth")
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("before", ["rejected", "accepted", "auth_failed", "restart"])
def test_gemini_r2_02_2_grok_r2_2_a_second_refresh_keeps_missing(
    host: Host, npx: Npx, before: str
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF if before == 'auth_failed' else KEY}\n")
    _start(host)
    _transport(200 if before == "accepted" else 401)
    if before == "auth_failed":
        host.op.table({"*": {"exit": 1, "stderr": REFUSED}})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.connect_server({"server_name": NAME})
        await _settled(manager)
        host.write_store("UNRELATED=x\n")
        if before == "restart":
            await tools.restart_server({"server_name": NAME})
        for _ in range(2):
            assert (await tools.refresh({"reason": "x"})).ok
            await _assert_agree(tools, manager, "missing_auth")
        await manager.disconnect_all()

    _run(scenario())


def test_astra_r2_a2_a_success_supersedes_the_refresh_observation(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}=op://v/i\n")
    _start(host)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        assert (await tools.refresh({"reason": "x"})).ok
        await _assert_agree(
            tools, manager, "credential_unavailable", "reference_unsupported"
        )
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        (npx.directory / "npx").unlink()
        monkeypatch.setenv("PATH", str(npx.directory))
        out = await tools.restart_server({"server_name": NAME})
        assert not out.ok
        _assert_call(tools, out, "none")
        await _assert_agree(tools, manager, "none")
        await manager.disconnect_all()

    _run(scenario())


def test_astra_r2_a3_an_older_call_reports_its_own_failure(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(200)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        gate = Gate(False, {})
        monkeypatch.setattr(secret_refs, "resolve_spawn_env", gate)
        older = asyncio.ensure_future(tools.restart_server({"server_name": NAME}))
        await eventually(lambda: gate.first is not None)
        assert (await tools.restart_server({"server_name": NAME})).ok
        assert gate.first is not None
        gate.first.set_result(None)
        out = await older
        assert not out.ok
        _assert_call(tools, out, "credential_unavailable", "timeout")
        await _settled(manager)
        await _assert_agree(tools, manager, "none")
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("order", [0, 1])
def test_gemini_r2_01_1_a_static_refusal_of_an_untracked_server_is_recorded(
    host: Host, order: int
) -> None:
    host.write_token()
    _start(host)
    cases = [("op://v/i", "reference_unsupported"), (REF, "auth_failed")]
    host.op.table({"*": {"exit": 1, "stderr": REFUSED}})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        for value, reason in cases if order == 0 else reversed(cases):
            host.write_store(f"{NAMESPACED}={value}\n")
            out = await tools.connect_server({"server_name": NAME})
            _assert_call(tools, out, "credential_unavailable", reason)
            await _assert_agree(tools, manager, "credential_unavailable", reason)

    _run(scenario())


def test_gemini_r2_01_2_a_skipped_server_s_refusals_are_recorded(host: Host) -> None:
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "autostart"))
        await tools.refresh({"reason": "init"})
        await _assert_agree(tools, manager, "missing_auth")
        host.write_store(f"{NAMESPACED}=op://v/i\n")
        out = await tools.connect_server({"server_name": NAME})
        _assert_call(tools, out, "credential_unavailable", "reference_unsupported")
        await _assert_agree(
            tools, manager, "credential_unavailable", "reference_unsupported"
        )

    _run(scenario())


def test_gemini_r2_01_3_config_changed_agrees_with_the_status(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """For a server the manager does not track yet, and for a lazy start."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        with monkeypatch.context() as patched:
            patched.setattr(manager, "_stale", lambda *_: True)
            assert await manager.connect_server(_brightdata(host), retry=False)
        await _assert_agree(tools, manager, "credential_unavailable", "config_changed")
        await tools.refresh({"reason": "x"})
        monkeypatch.setattr(manager, "_stale", lambda *_: True)
        invoked = await tools.invoke({"tool_id": f"{NAME}::search", "arguments": {}})
        _assert_view(invoked, "credential_unavailable", "config_changed")
        await _assert_agree(tools, manager, "credential_unavailable", "config_changed")

    _run(scenario())


def test_gemini_r2_03_missing_names_are_the_full_list(host: Host) -> None:
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "autostart"))
        await tools.refresh({"reason": "x"})
        assert (await _health(tools)).missing_env_vars == KEYS
        assert (await _entry(tools)).missing_env_vars == KEYS

    _run(scenario())


def test_grok_r2_3_a_refused_connect_reaches_the_listings(host: Host) -> None:
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        out = await tools.connect_server({"server_name": NAME})
        _assert_call(tools, out, "missing_auth")
        await _assert_agree(tools, manager, "missing_auth")

    _run(scenario())


# --------------------------------------------------------------------------- #
# The rest of the brief
# --------------------------------------------------------------------------- #


def test_a_lazy_start_reports_its_own_failure(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D5 for invoke: another attempt's answer is never this call's."""
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})

        async def failing(_config: Any) -> dict[str, str]:
            # A newer attempt answers before this one fails.
            manager.lookups.write(NAME, manager.lookups.begin() + 5, FOUND)
            raise CredentialUnavailableError("rate_limited")

        monkeypatch.setattr(secret_refs, "resolve_spawn_env", failing)
        invoked = await tools.invoke({"tool_id": f"{NAME}::search", "arguments": {}})
        _assert_view(invoked, "credential_unavailable", "rate_limited")
        await _assert_agree(tools, manager, "none")

    _run(scenario())


def test_a_lazy_start_that_fails_otherwise_is_not_a_lookup_failure(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        (npx.directory / "npx").unlink()
        monkeypatch.setenv("PATH", str(npx.directory))
        # Another attempt's failure, newer than this start's success.
        manager.lookups.write(NAME, 10_000, LookupAnswer.unavailable("timeout"))
        invoked = await tools.invoke({"tool_id": f"{NAME}::search", "arguments": {}})
        assert not invoked.ok
        _assert_view(invoked, "none", None)

    _run(scenario())


def test_a_lazy_start_without_a_credential_is_unchanged(host: Host, npx: Npx) -> None:
    """Today's behaviour, as on main (Consiliency/pmcp#507 is filed for it):
    invoke starts a lazy server whose credential is missing."""
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, _config(host, "configured_lazy"))
        await tools.refresh({"reason": "x"})
        await _assert_agree(tools, manager, "missing_auth")
        invoked = await tools.invoke({"tool_id": f"{NAME}::search", "arguments": {}})
        assert invoked.ok
        assert npx.spawns() == [None]
        await _assert_agree(tools, manager, "none")  # it runs
        await manager.disconnect_all()

    _run(scenario())


_REPLACED = """servers:
  brightdata:
    command: npx
    args: ["-y", "other"]
    install: {linux: ["npx", "-y", "other"]}
    env_var: OTHER_TOKEN
    secret_key: OTHER_TOKEN
"""


@pytest.mark.parametrize("ambient, kept", [(KEY, True), (KEY2, False)])
def test_claude_n4_adoption_reads_the_child_s_whole_environment(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    ambient: str,
    kept: bool,
) -> None:
    """A replaced entry declares another variable, but the child really
    received ``API_TOKEN`` from the gateway's own environment."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)
    (npx.directory / "announce").write_text("")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        await manager.connect_server(_brightdata(host), retry=False)
        await _settled(manager)
        assert manager.credential_rejected(NAME)
        await manager.disconnect_server(NAME)
        overlay = host.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        overlay.write_text(_REPLACED)
        host.write_store("OTHER_TOKEN=other-value-0001\n")
        monkeypatch.setenv(LEGACY, ambient)
        server = load_manifest(project_root=host.root).get_server(NAME)
        assert server is not None
        jobs = installer.get_job_manager()
        job_id = await jobs.start_install(server, "linux", host.root)
        job = jobs.get_job(job_id)
        assert job is not None
        await eventually(lambda: job.status in ("server_ready", "failed"))
        out = await tools.provision_status({"job_id": job_id})
        assert out.status == "complete", out
        assert npx.spawns()[-1] == ambient
        assert manager.credential_rejected(NAME) is kept
        await manager.disconnect_all()

    _run(scenario())


def test_a_resolved_reference_is_found(host: Host, npx: Npx) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        assert await manager.connect_server(_brightdata(host), retry=False) == []
        record = manager.lookups.get(NAME)
        assert record is not None and record.answer is FOUND
        assert npx.spawns() == [VALUE]
        await manager.disconnect_all()

    _run(scenario())
