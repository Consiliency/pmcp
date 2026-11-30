# ruff: noqa: F811 - the imported fixtures
"""Round 1 of the panel on Consiliency/pmcp#506 (items X1-X6).

Uses the fake endpoint, transport, ``npx`` and ``op`` of
``tests/test_auth_check_487.py``; nothing is contacted and no credential is
real.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
from pathlib import Path
from typing import Any

import pytest

from pmcp import auth_check, secret_registry
from pmcp.auth_check import run_auth_check
from pmcp.client.manager import ClientManager
from pmcp.config.loader import load_configs
from pmcp.manifest import installer
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
)
from tests._timing import eventually
from tests.test_auth_check_487 import (  # noqa: F401 - fixtures
    CHECK,
    DECLARED,
    KEY,
    KEY2,
    Npx,
    _brightdata,
    _credential,
    _settled,
    _transport,
    never_times_out,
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


async def _health(tools: GatewayTools, name: str = "brightdata") -> Any:
    found = [s for s in (await tools.health()).servers if s.name == name]
    return found[0] if found else None


async def _rejected(host: Host, manager: ClientManager) -> None:
    assert await manager.connect_server(_brightdata(host), retry=False) == []
    await _settled(manager)
    assert manager.credential_rejected("brightdata")


# --------------------------------------------------------------------------- #
# X1: the process-wide redaction registry
# --------------------------------------------------------------------------- #

COMMON = ["credential_unavailable", "inputSchema"]


@pytest.mark.parametrize("value", COMMON)
@pytest.mark.parametrize(
    "source", ["env_pmcp", "dotenv", "user_store", "tenant", "auth_connect"]
)
def test_a_plain_credential_never_rewrites_another_server_s_output(
    host: Host, npx: Npx, source: str, value: str
) -> None:
    if source == "env_pmcp":
        (host.root / ".env.pmcp").write_text(f"{NAMESPACED}={value}\n")
    elif source == "dotenv":
        (host.root / ".env").write_text(f"{NAMESPACED}={value}\n")
    elif source == "user_store":
        host.write_store(f"{NAMESPACED}={value}\n")
    _start(host)
    transport = _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        if source == "auth_connect":
            stored = await tools.auth_connect(
                {"server_name": "brightdata", "credential": value, "scope": "user"}
            )
            assert stored.ok, stored
        if source == "tenant":
            config = ResolvedServerConfig(
                name="brightdata",
                source="manifest",
                config=LocalMcpServerConfig(
                    command="npx", args=["-y", "@brightdata/mcp"], env={LEGACY: value}
                ),
                credential_sources={LEGACY: "tenant"},
                auth_check=CHECK,
            )
        else:
            config = _brightdata(host)
        assert await manager.connect_server(config, retry=False) == []
        await _settled(manager)
        assert transport.values == [value]
        other = {"inputSchema": {"type": "object"}, "state": "credential_unavailable"}
        text = json.dumps(other)
        assert secret_registry.redact_registered(text) == text
        assert secret_registry.redact_registered_in(other) == other
        processed = PolicyManager().process_output(other, redact=False)
        assert processed["result"] == other
        await manager.disconnect_all()

    _run(scenario())


def test_a_resolved_reference_is_still_redacted(host: Host, npx: Npx) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        await _rejected(host, manager)
        assert secret_registry.redact_registered(f"x {VALUE}") == "x [REDACTED]"
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# X2: adoption
# --------------------------------------------------------------------------- #

#: A replaced entry: no shipped check, whatever variable it declares.
_REPLACED = """servers:
  brightdata:
    command: npx
    args: ["-y", "other"]
    install: {{linux: ["npx", "-y", "other"]}}
    env_var: {env_var}
    secret_key: {secret_key}
"""


async def _adopt(host: Host, manager: ClientManager) -> None:
    tools = _tools(manager, host)
    server = load_manifest(project_root=host.root).get_server("brightdata")
    assert server is not None
    jobs = installer.get_job_manager()
    job_id = await jobs.start_install(server, "linux", host.root)
    job = jobs.get_job(job_id)
    assert job is not None
    await eventually(lambda: job.status in ("server_ready", "failed"))
    out = await tools.provision_status({"job_id": job_id})
    assert out.status == "complete", out


@pytest.mark.parametrize("entry", ["shipped", "overlay", "explicit_path"])
@pytest.mark.parametrize(
    "child, kept",
    [("same", True), ("different", False), ("header_unsafe", False), ("absent", False)],
)
def test_adoption_compares_what_the_child_really_received(
    host: Host,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    entry: str,
    child: str,
    kept: bool,
) -> None:
    if entry == "shipped" and child == "absent":
        pytest.skip("the shipped entry needs its credential to be installed")
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401, 503)  # the adoption's own check: no answer
    (npx.directory / "announce").write_text("")

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        await _rejected(host, manager)
        await manager.disconnect_server("brightdata")
        if entry != "shipped":
            absent = child == "absent"
            path = host.home / ".pmcp" / "manifest.yaml"
            if entry == "explicit_path":
                path = host.home / "explicit.yaml"
                monkeypatch.setenv("PMCP_MANIFEST_PATH", str(path))
            path.parent.mkdir(exist_ok=True)
            path.write_text(
                _REPLACED.format(
                    env_var="OTHER_TOKEN" if absent else LEGACY,
                    secret_key="OTHER_TOKEN" if absent else NAMESPACED,
                )
            )
        value = {"same": KEY, "different": KEY2, "header_unsafe": "has a space"}.get(
            child, "other-value-0001"
        )
        key = "OTHER_TOKEN" if child == "absent" else NAMESPACED
        host.write_store(f"{key}={value!r}\n" if " " in value else f"{key}={value}\n")
        await _adopt(host, manager)
        await _settled(manager)
        assert npx.spawns()[-1] == (None if child == "absent" else value)
        assert manager.credential_rejected("brightdata") is kept
        await manager.disconnect_all()

    _run(scenario())
    assert transport.values[0] == KEY


def test_adoption_with_unknown_evidence_keeps_the_rejection(
    host: Host, npx: Npx
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        await _rejected(host, manager)
        await manager.disconnect_server("brightdata")
        process = await asyncio.create_subprocess_exec(
            str(npx.directory / "npx"),
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            start_new_session=True,
        )
        await manager.adopt_process("brightdata", process, _brightdata(host))
        assert manager.credential_rejected("brightdata")
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# X3: the credential is gone
# --------------------------------------------------------------------------- #


def _assert_missing(view: Any) -> None:
    assert view.auth_state == "missing_auth"
    assert "auth_connect" in (view.next_step or "")
    assert LEGACY in view.missing_env_vars


@pytest.mark.parametrize("action", ["restart", "connect"])
@pytest.mark.parametrize("stopped_before", [False, True])
def test_a_deleted_key_is_missing_not_rejected(
    host: Host, npx: Npx, action: str, stopped_before: bool
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        await _rejected(host, manager)
        if stopped_before:
            await manager.disconnect_server("brightdata")
        host.write_store("UNRELATED=x\n")
        out = await getattr(tools, f"{action}_server")({"server_name": "brightdata"})
        assert not out.ok
        _assert_missing(out)
        audit = tools._audit_events[-1]
        assert audit.auth_state == "missing_auth"
        assert audit.auth_event == "missing_credential"
        assert not manager.credential_rejected("brightdata")
        _assert_missing(await _health(tools))
        entries = {e.name: e for e in (await tools.config_status()).entries}
        assert entries["brightdata"].auth_state == "missing_auth"
        assert LEGACY in entries["brightdata"].missing_env_vars
        invoked = await tools.invoke({"tool_id": "brightdata::search", "arguments": {}})
        assert not invoked.ok
        _assert_missing(invoked)
        assert tools._audit_events[-1].auth_event == "missing_credential"
        # A later start is a newer lookup: nothing of it is left.
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        assert (await tools.connect_server({"server_name": "brightdata"})).ok
        await _settled(manager)
        assert (await _health(tools)).auth_state == "none"
        await manager.disconnect_all()

    _run(scenario())


def test_a_running_rejected_server_keeps_the_plan_s_precedence(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its key is gone but the stop is refused: it still runs rejected."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        await _rejected(host, manager)
        host.write_store("UNRELATED=x\n")
        with monkeypatch.context() as patched:
            patched.setattr(manager, "get_pending_requests", lambda _n=None: [object()])
            out = await tools.restart_server({"server_name": "brightdata"})
        assert manager.is_server_online("brightdata")
        assert out.auth_state == "credential_rejected"
        assert tools._audit_events[-1].auth_event == "credential_rejected"
        assert (await _health(tools)).auth_state == "credential_rejected"
        await manager.disconnect_all()

    _run(scenario())


def _config(host: Host, servers: dict[str, Any]) -> Path:
    path = host.home / "pmcp.json"
    path.write_text(json.dumps({"mcpServers": servers}))
    return path


_BRIGHT = {"command": "npx", "args": ["-y", "@brightdata/mcp"]}


def test_refresh_drops_the_rejection_of_a_server_it_stops_for_its_key(
    host: Host, npx: Npx
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)
    path = _config(host, {"brightdata": _BRIGHT})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)
        (config,) = [
            c
            for c in load_configs(project_root=host.root, custom_config_path=path)
            if c.name == "brightdata"
        ]
        await manager.connect_server(config, retry=False)
        await _settled(manager)
        assert manager.credential_rejected("brightdata")
        host.write_store("UNRELATED=x\n")
        out = await tools.refresh({"reason": "test"})
        assert out.ok, out
        assert not manager.is_server_online("brightdata")
        assert not manager.credential_rejected("brightdata")
        assert (await _health(tools)).auth_state == "missing_auth"
        entries = {e.name: e for e in (await tools.config_status()).entries}
        assert entries["brightdata"].auth_state == "missing_auth"
        # The key comes back: the next refresh's lookup is the newest one.
        host.write_store(f"{NAMESPACED}={KEY2}\n")
        out = await tools.refresh({"reason": "test"})
        assert out.ok, out
        assert (await _health(tools)).auth_state == "none"
        await manager.disconnect_all()

    _run(scenario())


async def _configured_rejected(host: Host, manager: ClientManager, path: Path) -> None:
    (config,) = [
        c
        for c in load_configs(project_root=host.root, custom_config_path=path)
        if c.name == "brightdata"
    ]
    assert await manager.connect_server(config, retry=False) == []
    await _settled(manager)
    assert manager.credential_rejected("brightdata")


def test_a_refresh_that_cannot_stop_it_keeps_the_rejection(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)
    path = _config(host, {"brightdata": _BRIGHT})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)
        await _configured_rejected(host, manager, path)
        host.write_store("UNRELATED=x\n")

        async def refused(_name: str, force: bool = False) -> Any:
            return (False, 0, "still there")

        with monkeypatch.context() as patched:
            patched.setattr(manager, "disconnect_server", refused)
            await tools.refresh({"reason": "test"})
        assert manager.is_server_online("brightdata")
        assert (await _health(tools)).auth_state == "credential_rejected"
        await manager.disconnect_all()

    _run(scenario())


def test_a_stopped_configured_server_is_still_listed_as_missing(
    host: Host, npx: Npx
) -> None:
    """Its lazy registration, and so its status, is dropped with the stop."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)
    path = _config(host, {"brightdata": _BRIGHT})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)
        await _configured_rejected(host, manager, path)
        host.write_store("UNRELATED=x\n")
        _assert_missing(await tools.restart_server({"server_name": "brightdata"}))
        assert manager.get_server_status("brightdata") is None
        _assert_missing(await _health(tools))
        entries = {e.name: e for e in (await tools.config_status()).entries}
        assert entries["brightdata"].auth_state == "missing_auth"
        await manager.disconnect_all()

    _run(scenario())


def test_a_ticket_from_before_a_reset_never_counts() -> None:
    states = auth_check.CredentialStates()
    old = states.spawned("s", {"API_TOKEN": KEY}, _credential(KEY))
    states.forget("s")
    assert states.spawned("s", {"API_TOKEN": KEY2}, _credential(KEY2)) is not None
    assert old is not None and not states.answer(old, "rejected")
    assert not states.rejected("s")


# --------------------------------------------------------------------------- #
# X4: another kind of server, or none, under the name
# --------------------------------------------------------------------------- #


def test_a_remote_connect_resets_the_name(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(401)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        await _rejected(host, manager)
        host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
        await manager.disconnect_server("brightdata")
        assert await manager.connect_server(_brightdata(host), retry=False)
        assert (await _health(tools)).auth_state == "credential_unavailable"

        async def owner(_n: Any, _t: Any, _c: Any, ready: Any, shutdown: Any) -> None:
            ready.set_result((None, None))
            await shutdown.wait()

        async def nothing(*_a: Any) -> None:
            return None

        async def no_capabilities(_m: Any) -> tuple[int, int, int]:
            return (0, 0, 0)

        monkeypatch.setattr(manager, "_own_remote_transport", owner)
        monkeypatch.setattr(manager, "_read_sse", nothing)
        monkeypatch.setattr(manager, "_send_initialize", nothing)
        monkeypatch.setattr(manager, "_index_capabilities", no_capabilities)
        remote = ResolvedServerConfig(
            name="brightdata",
            source="custom",
            config=RemoteMcpServerConfig(type="sse", url="https://mcp.example.com/sse"),
        )
        # Straight to the connect, past a preparation that clears the lookup.
        await manager._connect_server(remote)
        assert manager.is_server_online("brightdata")
        assert not manager.credential_rejected("brightdata")
        assert (await _health(tools)).auth_state == "none"
        manager._servers["brightdata"].status = type(
            manager._servers["brightdata"].status
        ).ERROR  # down again: no older lookup comes back
        assert (await _health(tools)).auth_state == "none"
        await manager.disconnect_all()

    _run(scenario())


@pytest.mark.parametrize("through", ["gateway.refresh", "manager.refresh"])
@pytest.mark.parametrize("state", ["rejected", "lookup"])
def test_a_name_removed_from_the_config_is_reset_at_refresh(
    host: Host, npx: Npx, through: str, state: str
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(401)
    path = _config(host, {"brightdata": _BRIGHT})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)
        (configured,) = [
            c
            for c in load_configs(project_root=host.root, custom_config_path=path)
            if c.name == "brightdata"
        ]
        if state == "rejected":
            assert await manager.connect_server(configured, retry=False) == []
            await _settled(manager)
            assert manager.credential_rejected("brightdata")
            await manager.disconnect_server("brightdata")
        else:
            host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
            assert await manager.connect_server(configured, retry=False)
            assert (await _health(tools)).auth_state == "credential_unavailable"
        if through == "gateway.refresh":
            _config(host, {})
            out = await tools.refresh({"reason": "test"})
            assert out.ok, out
        else:
            await manager.refresh([])
        assert not manager.credential_rejected("brightdata")
        info = await _health(tools)
        assert info is None or info.auth_state == "none"
        await manager.disconnect_all()

    _run(scenario())


def test_a_removed_entry_that_still_runs_keeps_its_rejection(
    host: Host, npx: Npx
) -> None:
    """The shipped manifest offers the same spawn: refresh leaves it running."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    _transport(401)
    path = _config(host, {"brightdata": _BRIGHT})

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host, path)
        (config,) = [
            c
            for c in load_configs(project_root=host.root, custom_config_path=path)
            if c.name == "brightdata"
        ]
        await manager.connect_server(config, retry=False)
        await _settled(manager)
        _config(host, {})
        out = await tools.refresh({"reason": "test"})
        assert out.ok, out
        assert manager.is_server_online("brightdata")
        assert (await _health(tools)).auth_state == "credential_rejected"
        await manager.disconnect_all()

    _run(scenario())


# --------------------------------------------------------------------------- #
# X5: a lookup failure belongs to its attempt
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("later", ["enoent", "pending", "missing"])
def test_a_later_different_failure_is_not_credential_unavailable(
    host: Host, npx: Npx, monkeypatch: pytest.MonkeyPatch, later: str
) -> None:
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)
    _transport(200, 200)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        if later == "pending":
            await manager.connect_server(_brightdata(host), retry=False)
        host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
        failed = await tools.restart_server({"server_name": "brightdata"})
        assert failed.auth_state == "credential_unavailable"
        assert failed.credential_reason
        assert failed.credential_reason in (failed.next_step or "")
        assert tools._audit_events[-1].auth_event == "credential_unavailable"
        host.op.table({"*": {"stdout": VALUE}})
        if later == "enoent":
            (npx.directory / "npx").unlink()
            monkeypatch.setenv("PATH", str(npx.directory))
            out = await tools.restart_server({"server_name": "brightdata"})
            expected = "none"
        elif later == "pending":
            with monkeypatch.context() as patched:
                patched.setattr(
                    manager, "get_pending_requests", lambda _n=None: [object()]
                )
                out = await tools.restart_server({"server_name": "brightdata"})
            expected = "none"
        else:
            host.write_store("UNRELATED=x\n")
            out = await tools.restart_server({"server_name": "brightdata"})
            expected = "missing_auth"
        assert not out.ok
        assert out.auth_state == expected
        assert out.credential_reason is None
        info = await _health(tools)
        assert info.auth_state == expected
        assert info.credential_reason is None
        await manager.disconnect_all()

    _run(scenario())


def test_an_older_attempt_never_overwrites_a_newer_answer(
    host: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older failure after a newer success, and the reverse."""
    from pmcp import secret_refs
    from pmcp.credential_state import CredentialUnavailableError

    host.write_store(f"{NAMESPACED}={REF}\n")
    host.write_token()
    _start(host)
    gates: list[asyncio.Future[dict[str, str]]] = []

    async def resolving(_config: Any) -> dict[str, str]:
        gate = asyncio.get_running_loop().create_future()
        gates.append(gate)
        return await gate

    monkeypatch.setattr(secret_refs, "resolve_spawn_env", resolving)

    async def scenario() -> None:
        config = _brightdata(host)
        for newer_fails in (False, True):
            gates.clear()
            manager = ClientManager(project_root=host.root)
            tasks = []
            for _ in range(2):
                tasks.append(asyncio.ensure_future(manager.prepare_spawn(config)))
                await eventually(lambda: len(gates) == len(tasks))
            for index in (1, 0):
                if (index == 1) is newer_fails:
                    gates[index].set_exception(CredentialUnavailableError("timeout"))
                else:
                    gates[index].set_result({LEGACY: VALUE})
                await asyncio.wait({tasks[index]})
                tasks[index].exception()
            record = manager.lookups.get("brightdata")
            assert record is not None and record.answer is not None
            assert (record.answer.kind == "unavailable") is newer_fails

    _run(scenario())


def test_every_reported_lookup_failure_agrees(host: Host, npx: Npx) -> None:
    """Static and resolved failures; lifecycle, health and invoke."""
    host.write_token()
    host.write_store(f"{NAMESPACED}={REF}\n")
    _start(host)

    async def scenario() -> None:
        manager = ClientManager(project_root=host.root)
        tools = _tools(manager, host)
        host.op.table({"*": {"exit": 1, "stderr": "[ERROR] 401: Unauthorized"}})
        for reason in ("auth_failed", "reference_unsupported"):
            if reason == "reference_unsupported":
                host.write_store(f"{NAMESPACED}=op://v/i\n")
            out = await tools.connect_server({"server_name": "brightdata"})
            event = tools._audit_events[-1].auth_event
            invoked = await tools.invoke(
                {"tool_id": "brightdata::search", "arguments": {}}
            )
            assert tools._audit_events[-1].auth_event == "credential_unavailable"
            assert event == "credential_unavailable"
            for view in (out, invoked, await _health(tools)):
                assert view.auth_state == "credential_unavailable"
                assert view.credential_reason == reason
                assert reason in (view.next_step or "")

    _run(scenario())


# --------------------------------------------------------------------------- #
# X6: preparation threads
# --------------------------------------------------------------------------- #


def _live_workers() -> int:
    return sum(t.name == "pmcp-auth-check" for t in threading.enumerate())


def test_stalled_lookups_are_bounded_until_they_exit(
    never_times_out: None,
) -> None:
    release = threading.Event()
    calls: list[str] = []

    def stalled(name: str) -> list[str]:
        calls.append(name)
        release.wait(60)
        return []

    auth_check._test_overrides.clear()
    auth_check._test_overrides["resolve"] = stalled
    cap = auth_check.MAX_WORKERS
    assert cap == 4

    async def scenario() -> None:
        for _ in range(cap):
            task = asyncio.ensure_future(run_auth_check(_credential()))
            before = len(calls)
            await eventually(lambda: len(calls) > before)
            task.cancel()  # the thread cannot be: it keeps its slot
            await asyncio.wait({task})
        for _ in range(20):
            # A hang guard, never a measurement: a check over the cap answers.
            over = asyncio.ensure_future(run_auth_check(_credential()))
            done, _ = await asyncio.wait({over}, timeout=10)
            assert done and over.result() is None
        assert _live_workers() == cap and len(calls) == cap
        release.set()
        await eventually(lambda: _live_workers() == 0)
        # Nothing was queued, and the slots are free again.
        assert len(calls) == cap
        last = asyncio.ensure_future(run_auth_check(_credential()))
        done, _ = await asyncio.wait({last}, timeout=10)
        assert done and last.result() is None
        assert len(calls) == cap + 1

    try:
        _run(scenario())
    finally:
        release.set()


def test_a_failing_preparation_frees_its_slot() -> None:
    def failing(_name: str) -> list[str]:
        raise OSError("no such host")

    auth_check._test_overrides.clear()
    auth_check._test_overrides["resolve"] = failing

    async def scenario() -> None:
        for _ in range(auth_check.MAX_WORKERS * 3):
            check = asyncio.ensure_future(run_auth_check(_credential()))
            done, _ = await asyncio.wait({check}, timeout=10)
            assert done and check.result() is None
            await eventually(lambda: _live_workers() == 0)

    _run(scenario())
    assert auth_check._workers.acquire(blocking=False)
    auth_check._workers.release()


# --------------------------------------------------------------------------- #
# The smaller items
# --------------------------------------------------------------------------- #


def test_a_cancelled_handshake_cancels_its_check(
    host: Host, npx: Npx, never_times_out: None
) -> None:
    """F4."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    _start(host)
    transport = _transport(401)
    script = npx.directory / "npx"
    script.write_text(f"#!{sys.executable}\nimport sys\nfor line in sys.stdin: pass\n")

    async def scenario() -> None:
        transport.gate = asyncio.Event()
        manager = ClientManager(project_root=host.root)
        connect = asyncio.ensure_future(manager._connect_stdio(_brightdata(host)))
        await eventually(lambda: transport.values == [KEY])
        connect.cancel()
        await asyncio.wait({connect})
        await eventually(lambda: transport.cancelled == [KEY])

    _run(scenario())


@pytest.mark.parametrize(
    "declared",
    [
        {"auth_check": None, "authCheck": DECLARED},
        {"auth_check": DECLARED, "authCheck": None},
    ],
)
def test_the_alias_next_to_a_null_is_still_diagnosed(
    host: Host, declared: dict[str, Any]
) -> None:
    """N5."""
    path = _config(host, {"svc": {"command": "true", **declared}})
    _start(host)
    (config,) = [
        c
        for c in load_configs(project_root=host.root, custom_config_path=path)
        if c.name == "svc"
    ]
    assert config.auth_check_refused == "auth_check_not_allowed_here"


@pytest.mark.parametrize(
    "args",
    [
        ["--registry", "x", "@brightdata/mcp"],
        ["-p", "evil", "@brightdata/mcp"],
        ["--registry=https://r.example.com", "@brightdata/mcp"],
        ["--", "@brightdata/mcp"],
    ],
)
def test_an_argv_pmcp_cannot_place_is_not_checked(host: Host, args: list[str]) -> None:
    """F5: the package slot as provisioning reads it."""
    host.write_store(f"{NAMESPACED}={KEY}\n")
    path = _config(host, {"brightdata": {"command": "npx", "args": args}})
    _start(host)
    (config,) = [
        c
        for c in load_configs(project_root=host.root, custom_config_path=path)
        if c.name == "brightdata"
    ]
    assert config.auth_check is None
