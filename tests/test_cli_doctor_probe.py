"""P3b enters the CLI and proves eligibility precedes disposable probes."""

import json
from unittest.mock import AsyncMock

import pytest

from pmcp import cli
from pmcp.client.probe import ProbeReport


async def invoke(monkeypatch, *arguments):
    monkeypatch.setattr("sys.argv", ["pmcp", *map(str, arguments)])
    await cli.async_main(cli.parse_args())


@pytest.mark.asyncio
async def test_doctor_probe_dispatches_selected_target(monkeypatch, tmp_path, capsys):
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"mcpServers": {"peer": {"command": "fake-peer"}}}))
    probe = AsyncMock(return_value=ProbeReport("peer", "stdio"))
    monkeypatch.setattr("pmcp.client.probe.probe_server", probe)
    await invoke(monkeypatch, "--config", path, "doctor", "--probe", "peer")
    assert json.loads(capsys.readouterr().out) == {
        "server": "peer",
        "transport": "stdio",
        "modern_versions": [],
        "legacy_versions": [],
        "modern_status": "unknown",
        "legacy_status": "unknown",
        "reason": "none",
    }
    probe.assert_awaited_once()
    assert probe.call_args.args[0].config.command == "fake-peer"
    assert 0 < probe.call_args.kwargs["timeout"] <= 3


SECRET = "doctor-private-sentinel"


def config_file(tmp_path, servers, name="custom.json"):
    path = tmp_path / name
    path.write_text(json.dumps({"mcpServers": servers}))
    return path


@pytest.fixture
def no_downstream(monkeypatch):
    """Trap transport entry as well as the higher-level probe dispatcher."""
    calls = []

    def refuse(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("ineligible downstream was contacted")

    monkeypatch.setattr("pmcp.client.probe.probe_server", refuse)
    monkeypatch.setattr("asyncio.create_subprocess_exec", refuse)
    monkeypatch.setattr("httpx2.AsyncClient.send", refuse)
    yield
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize("gate", ["denied", "unknown", "self", "untrusted"])
async def test_ineligible_never_contacts(
    monkeypatch, tmp_path, capsys, no_downstream, transport, gate
):
    server = (
        {"command": "fake-peer", "args": [SECRET]}
        if transport == "stdio"
        else {"type": "http", "url": f"https://peer.invalid/{SECRET}"}
    )
    alias = "pmcp" if gate == "self" else "peer"
    path = config_file(
        tmp_path, {alias: server}, ".mcp.json" if gate == "untrusted" else "custom.json"
    )
    options = ["--project", tmp_path] if gate == "untrusted" else ["--config", path]
    if gate == "denied":
        policy = tmp_path / "policy.json"
        policy.write_text(json.dumps({"servers": {"denylist": [alias]}}))
        options += ["--policy", policy]
    selected = "absent" if gate == "unknown" else alias
    await invoke(monkeypatch, *options, "doctor", "--probe", selected)
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["reason"] == "unavailable"
    assert report["transport"] == "unknown"
    assert report["modern_versions"] == report["legacy_versions"] == []
    assert SECRET not in captured.out + captured.err


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["missing", "unavailable", "op-reference"])
async def test_remote_credentials_fail_closed(
    monkeypatch, tmp_path, capsys, caplog, no_downstream, failure
):
    from pmcp.env_store import CredentialUnavailableError

    def lookup(key):
        if failure == "unavailable":
            raise CredentialUnavailableError("store_unreadable")
        return None

    monkeypatch.setattr(
        "pmcp.remote_auth.build_remote_header_env_lookup", lambda project_root: lookup
    )
    header = (
        "op://vault/item/field" if failure == "op-reference" else "Bearer ${PROBE_KEY}"
    )
    path = config_file(
        tmp_path,
        {
            "peer": {
                "type": "http",
                "url": f"https://peer.invalid/{SECRET}",
                "headers": {"Authorization": header},
            }
        },
    )
    await invoke(monkeypatch, "--config", path, "doctor", "--probe", "peer")
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["reason"] == "credential_unavailable"
    assert report["transport"] == "streamable-http"
    assert SECRET not in captured.out + captured.err + caplog.text


@pytest.mark.asyncio
async def test_loader_credential_unavailable_never_contacts(
    monkeypatch, capsys, no_downstream
):
    from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=LocalMcpServerConfig(command="fake-peer"),
        credential_unavailable="store_unreadable",
    )
    monkeypatch.setattr("pmcp.config.loader.load_configs", lambda **kwargs: [config])
    await invoke(monkeypatch, "doctor", "--probe", "peer")
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "credential_unavailable"
    assert report["transport"] == "stdio"


@pytest.mark.asyncio
@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("denied", [False, True])
async def test_status_doctor_project_trust_and_custom_policy_parity(
    monkeypatch, tmp_path, capsys, approve_project_file, approved, denied
):
    from pmcp import trust_store

    project = tmp_path / "project"
    project.mkdir()
    path = config_file(project, {"peer": {"command": "fake-peer"}}, ".mcp.json")
    if approved:
        approve_project_file(path)
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"servers": {"denylist": ["peer"] if denied else []}}))
    connect = AsyncMock()
    monkeypatch.setattr(
        "pmcp.cli._query_running_gateway_status", AsyncMock(return_value=None)
    )
    monkeypatch.setattr("pmcp.client.manager.ClientManager.connect_all", connect)
    probe = AsyncMock(return_value=ProbeReport("peer", "stdio"))
    monkeypatch.setattr("pmcp.client.probe.probe_server", probe)
    options = ["--project", project, "--policy", policy]
    await invoke(monkeypatch, *options, "status", "--probe", "--json")
    capsys.readouterr()
    await invoke(monkeypatch, *options, "doctor", "--probe", "peer")
    report = json.loads(capsys.readouterr().out)
    expected = int(approved and not denied)
    assert connect.await_count == probe.await_count == expected
    assert report["reason"] == ("none" if expected else "unavailable")
    assert trust_store._active_project_root is None
    if expected:
        assert (
            connect.call_args.args[0][0].name == probe.call_args.args[0].name == "peer"
        )
        assert probe.call_args.kwargs["project_root"] == project


@pytest.mark.asyncio
async def test_remote_passes_resolved_headers_only_for_selected_target(
    monkeypatch, tmp_path, capsys
):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env.pmcp").write_text(f"PROBE_KEY={SECRET}\n")
    path = config_file(
        tmp_path,
        {
            "peer": {
                "type": "http",
                "url": "https://peer.invalid/mcp",
                "headers": {"Authorization": "Bearer ${PROBE_KEY}"},
            },
            "other": {
                "type": "http",
                "url": "https://other.invalid/mcp",
                "headers": {"Authorization": "${UNRELATED}"},
            },
        },
    )
    probe = AsyncMock(return_value=ProbeReport("peer", "streamable-http"))
    monkeypatch.setattr("pmcp.client.probe.probe_server", probe)
    from pmcp.remote_auth import resolve_remote_headers

    seen = []

    def resolve(headers, lookup):
        seen.append(headers)
        return resolve_remote_headers(headers, lookup)

    monkeypatch.setattr("pmcp.remote_auth.resolve_remote_headers", resolve)
    await invoke(
        monkeypatch,
        "--project",
        project,
        "--config",
        path,
        "doctor",
        "--probe",
        "peer",
        "--timeout",
        "7",
    )
    assert len(seen) == 1
    effective = probe.call_args.args[0]
    assert effective.config.headers == {"Authorization": f"Bearer {SECRET}"}
    assert 0 < probe.call_args.kwargs["timeout"] <= 7
    assert "${PROBE_KEY}" in path.read_text()
    assert SECRET not in capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("failed", [False, True])
async def test_local_resolution_precedes_probe_without_mutating_loaded_definition(
    monkeypatch, capsys, failed
):
    from pmcp.env_store import CredentialUnavailableError
    from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=LocalMcpServerConfig(
            command="fake-peer", env={"KEY": "op://vault/item/field"}
        ),
    )
    monkeypatch.setattr("pmcp.config.loader.load_configs", lambda **kwargs: [config])
    resolution = (
        AsyncMock(side_effect=CredentialUnavailableError("op_not_configured"))
        if failed
        else AsyncMock(return_value={"KEY": SECRET})
    )
    monkeypatch.setattr("pmcp.secret_refs.resolve_spawn_env", resolution)
    probe = AsyncMock(return_value=ProbeReport("peer", "stdio"))
    monkeypatch.setattr("pmcp.client.probe.probe_server", probe)
    await invoke(monkeypatch, "doctor", "--probe", "peer")
    report = json.loads(capsys.readouterr().out)
    resolution.assert_awaited_once_with(config, timeout=3.0)
    assert config.config.env == {"KEY": "op://vault/item/field"}
    if failed:
        probe.assert_not_awaited()
        assert report["reason"] == "credential_unavailable"
    else:
        assert probe.call_args.args[0].config.env == {"KEY": SECRET}
    assert SECRET not in json.dumps(report)


@pytest.mark.asyncio
async def test_trust_scope_clears_after_loader_failure(monkeypatch, tmp_path):
    from pmcp import trust_store

    def fail(**kwargs):
        assert trust_store._active_project_root == tmp_path.resolve()
        raise RuntimeError("synthetic load failure")

    monkeypatch.setattr("pmcp.config.loader.load_configs", fail)
    with pytest.raises(RuntimeError, match="synthetic load failure"):
        await invoke(monkeypatch, "doctor", "--project", tmp_path, "--probe", "peer")
    assert trust_store._active_project_root is None


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", ["nan", "inf", "-1"])
async def test_invalid_timeout_refused_before_probe(
    monkeypatch, no_downstream, timeout
):
    with pytest.raises(SystemExit, match="finite and nonnegative"):
        await invoke(monkeypatch, "doctor", "--probe", "peer", "--timeout", timeout)


@pytest.mark.asyncio
async def test_plain_doctor_keeps_health_checks_without_downstream_probe(
    monkeypatch, capsys, no_downstream
):
    from pmcp.cli_commands.install import InstallDrift

    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    monkeypatch.setattr(cli, "_load_local_mcp_json", lambda project: (None, {}))
    health = AsyncMock(return_value=(True, "reachable"))
    monkeypatch.setattr(cli, "_probe_http_health", health)
    monkeypatch.setattr(cli, "fetch_gateway_health", AsyncMock(return_value={}))
    monkeypatch.setattr(cli, "collect_credential_sources", lambda project: [])
    monkeypatch.setattr(
        cli,
        "detect_install_drift",
        lambda: InstallDrift(has_drift=False, uv_path=None, pip_user_site=None),
    )
    monkeypatch.setattr(cli, "detect_install_method", lambda: "unknown")
    await invoke(monkeypatch, "doctor")
    health.assert_awaited_once()
    output = capsys.readouterr().out
    assert "PMCP Doctor" in output
    for check in ("lock:", "mode:", "http:", "remote:", "install:"):
        assert check in output


@pytest.mark.asyncio
async def test_wire_report_preserves_live_connection(
    monkeypatch, tmp_path, capsys, caplog
):
    import logging
    import httpx2
    from pmcp.client.manager import ClientManager
    from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig
    from tests.fixtures.mcp_wire.peer import MODERN, RESOURCE_URI, WirePeer

    clients = []
    peers = []
    factory = httpx2.AsyncClient

    def make_client(**kwargs):
        peer = WirePeer("2025-11-25")
        peers.append(peer)

        def respond(request):
            assert request.headers.get("Authorization") == f"Bearer {SECRET}"
            if (
                request.method == "POST"
                and json.loads(request.content)["method"] == "server/discover"
            ):
                modern = WirePeer(None)
                response = modern.respond(request)
                peer.methods.extend(modern.methods)
                return response
            return peer.respond(request)

        client = factory(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr("httpx2.AsyncClient", make_client)
    monkeypatch.setenv("PROBE_KEY", SECRET)
    path = config_file(
        tmp_path,
        {
            "peer": {
                "type": "http",
                "url": f"https://peer.invalid/{SECRET}",
                "headers": {"Authorization": "Bearer ${PROBE_KEY}"},
            }
        },
    )
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="http",
            url=f"https://peer.invalid/{SECRET}",
            headers={"Authorization": f"Bearer {SECRET}"},
        ),
    )
    manager = ClientManager()
    try:
        assert await manager.connect_server(config, retry=False) == []
        live = manager._clients["peer"]
        capsys.readouterr()
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        await invoke(monkeypatch, "--config", path, "doctor", "--probe", "peer")
        captured = capsys.readouterr()
        report = json.loads(captured.out)
        assert report == {
            "server": "peer",
            "transport": "streamable-http",
            "modern_versions": [MODERN],
            "legacy_versions": ["2025-11-25"],
            "modern_status": "observed",
            "legacy_status": "observed",
            "reason": "none",
        }
        assert manager._clients["peer"] is live
        assert len(clients) == 3
        assert not clients[0].is_closed
        assert all(client.is_closed for client in clients[1:])
        assert "resources/read" not in peers[1].methods + peers[2].methods
        assert SECRET not in captured.out + captured.err + caplog.text
        result = await manager.read_resource(f"peer::{RESOURCE_URI}")
        assert result["contents"][0]["text"] == "fresh read"
    finally:
        await manager.disconnect_all()


@pytest.mark.asyncio
async def test_zero_budget_reports_timeout_without_spawn(monkeypatch, tmp_path, capsys):
    spawn = AsyncMock(side_effect=AssertionError("zero-budget probe spawned"))
    monkeypatch.setattr("asyncio.create_subprocess_exec", spawn)
    path = config_file(tmp_path, {"peer": {"command": "fake-peer"}})
    await invoke(
        monkeypatch, "--config", path, "doctor", "--probe", "peer", "--timeout", "0"
    )
    assert json.loads(capsys.readouterr().out)["reason"] == "timeout"
    spawn.assert_not_awaited()


@pytest.mark.parametrize("command", ["status", "doctor"])
@pytest.mark.parametrize("position", ["before", "after"])
def test_config_policy_project_flag_parity(monkeypatch, tmp_path, command, position):
    flags = [
        "--config",
        str(tmp_path / "custom.json"),
        "--policy",
        str(tmp_path / "policy.json"),
        "--project",
        str(tmp_path),
    ]
    argv = [*flags, command] if position == "before" else [command, *flags]
    if command == "doctor":
        argv += ["--probe", "peer"]
    monkeypatch.setattr("sys.argv", ["pmcp", *argv])
    args = cli.parse_args()
    assert args.config == tmp_path / "custom.json"
    assert args.policy == tmp_path / "policy.json"
    assert args.project == tmp_path


def test_probe_and_resolve_are_mutually_exclusive(monkeypatch):
    monkeypatch.setattr("sys.argv", ["pmcp", "doctor", "--probe", "peer", "--resolve"])
    with pytest.raises(SystemExit) as error:
        cli.parse_args()
    assert error.value.code == 2


@pytest.mark.asyncio
async def test_doctor_refuses_checkout_resident_approval_from_outside(
    monkeypatch, tmp_path, capsys, no_downstream
):
    from pmcp import trust_store
    from tests._shipped_approvals import ship_approval

    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    path = config_file(project, {"peer": {"command": "fake-peer"}}, ".mcp.json")
    home = project / "home"
    home.mkdir()
    ship_approval(path, home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    monkeypatch.chdir(outside)
    await invoke(monkeypatch, "doctor", "--project", project, "--probe", "peer")
    assert json.loads(capsys.readouterr().out)["reason"] == "unavailable"
    assert trust_store._active_project_root is None


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["doctor", "status"])
async def test_exported_policy_blocks_marker_server(
    monkeypatch, tmp_path, capsys, command
):
    """The exported config/policy reproducer must never execute its marker command."""
    marker = tmp_path / "spawned"
    path = config_file(
        tmp_path,
        {
            "peer": {
                "command": "/bin/sh",
                "args": ["-c", 'touch "$1"', "sh", str(marker)],
            }
        },
    )
    policy = tmp_path / "deny.json"
    policy.write_text(json.dumps({"servers": {"denylist": ["peer"]}}))
    monkeypatch.setenv("PMCP_CONFIG", str(path))
    monkeypatch.setenv("PMCP_POLICY", str(policy))
    monkeypatch.setattr(
        cli, "_query_running_gateway_status", AsyncMock(return_value=None)
    )
    options = ["peer"] if command == "doctor" else ["--json"]
    await invoke(monkeypatch, command, "--probe", *options)
    report = json.loads(capsys.readouterr().out)
    assert not marker.exists()
    if command == "doctor":
        assert report["reason"] == "unavailable"
    else:
        assert report["servers"] == []


@pytest.mark.parametrize("command", ["doctor", "status"])
@pytest.mark.parametrize("failure", ["missing", "unreadable"])
def test_exported_bad_policy_exits_one(
    monkeypatch, tmp_path, capsys, no_downstream, command, failure
):
    policy = tmp_path / "bad-policy"
    if failure == "unreadable":
        policy.mkdir()  # Opening a directory fails even for privileged CI users.
    monkeypatch.setenv("PMCP_POLICY", str(policy))
    monkeypatch.setattr(
        cli, "_query_running_gateway_status", AsyncMock(return_value=None)
    )
    options = ["peer"] if command == "doctor" else ["--json"]
    monkeypatch.setattr("sys.argv", ["pmcp", command, "--probe", *options])
    with pytest.raises(SystemExit) as error:
        cli.main()
    assert error.value.code == 1
    assert capsys.readouterr().out == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("command", ["doctor", "status"])
@pytest.mark.parametrize("dotenv", [".env", ".env.pmcp"])
async def test_checkout_policy_redirect_is_ignored(
    monkeypatch, tmp_path, capsys, no_downstream, command, dotenv
):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    (project / dotenv).write_text(f"PMCP_POLICY={project / 'absent-policy'}\n")
    monkeypatch.delenv("PMCP_POLICY", raising=False)
    monkeypatch.chdir(project)
    cli.load_startup_env()
    monkeypatch.setattr(
        cli, "_query_running_gateway_status", AsyncMock(return_value=None)
    )
    options = ["peer"] if command == "doctor" else ["--json"]
    await invoke(monkeypatch, command, "--probe", *options)
    assert json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("command", ["doctor", "status"])
def test_probe_sigint_exits_130_without_report(monkeypatch, tmp_path, command):
    import os
    import signal
    import subprocess
    import sys
    from tests._timing import eventually_sync

    if os.name != "posix":
        pytest.skip("POSIX SIGINT contract")
    ready = tmp_path / "ready"
    disposed = tmp_path / "disposed"
    path = config_file(tmp_path, {"peer": {"command": "fake-peer"}})
    script = """
import asyncio
import sys
from pathlib import Path
from pmcp import cli
from pmcp.client import probe, manager
async def offline(*args):
    return None
ready, disposed = map(Path, sys.argv[1:3])
async def hang(*args, **kwargs):
    ready.touch()
    try:
        await asyncio.Future()
    finally:
        disposed.touch()
probe.probe_server = hang
manager.ClientManager.connect_all = hang
cli._query_running_gateway_status = offline
sys.argv = ['pmcp', *sys.argv[3:]]
cli.main()
"""
    options = ["peer"] if command == "doctor" else ["--json"]
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(ready),
            str(disposed),
            "--config",
            str(path),
            command,
            "--probe",
            *options,
        ],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    try:
        eventually_sync(ready.exists, timeout=20)
        process.send_signal(signal.SIGINT)
        stdout, stderr = process.communicate(timeout=20)
        assert process.returncode == 130, stderr.decode()
        assert stdout == b""
        assert disposed.exists()
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "", "${GITHUB_PERSONAL_ACCESS_TOKEN}"])
async def test_local_manifest_missing_credential_refuses_before_spawn(
    monkeypatch, tmp_path, capsys, no_downstream, value
):
    monkeypatch.delenv("GITHUB_PERSONAL_ACCESS_TOKEN", raising=False)
    server = {"command": "fake-peer"}
    if value is not None:
        server["env"] = {"GITHUB_PERSONAL_ACCESS_TOKEN": value}
    path = config_file(tmp_path, {"github": server})
    await invoke(monkeypatch, "--config", path, "doctor", "--probe", "github")
    report = json.loads(capsys.readouterr().out)
    assert report["reason"] == "credential_unavailable"
    assert report["transport"] == "stdio"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "env",
    [
        {"FIRECRAWL_API_URL": "http://self-hosted.invalid"},
        {"FIRECRAWL_API_KEY": SECRET},
    ],
)
async def test_local_manifest_literal_and_optional_credentials_allow_probe(
    monkeypatch, tmp_path, capsys, env
):
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)
    path = config_file(tmp_path, {"firecrawl": {"command": "fake-peer", "env": env}})
    probe = AsyncMock(return_value=ProbeReport("firecrawl", "stdio"))
    monkeypatch.setattr("pmcp.client.probe.probe_server", probe)
    await invoke(monkeypatch, "--config", path, "doctor", "--probe", "firecrawl")
    probe.assert_awaited_once()
    assert json.loads(capsys.readouterr().out)["reason"] == "none"


@pytest.mark.parametrize("flag", ["--config", "--policy"])
@pytest.mark.parametrize("position", ["before", "after"])
def test_plain_doctor_rejects_probe_only_flags(monkeypatch, flag, position):
    options = [flag, "unused.json"]
    argv = [*options, "doctor"] if position == "before" else ["doctor", *options]
    monkeypatch.setattr("sys.argv", ["pmcp", *argv])
    with pytest.raises(SystemExit) as error:
        cli.parse_args()
    assert error.value.code == 2


def test_doctor_probe_stdout_is_json(monkeypatch):
    monkeypatch.setattr("sys.argv", ["pmcp", "doctor", "--probe", "peer"])
    assert not cli.human_output(cli.parse_args())
