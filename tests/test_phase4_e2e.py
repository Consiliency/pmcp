"""Phase 4 and v3 release-gate end-to-end smoke tests."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from pmcp.client.manager import ClientManager, ManagedClient
from pmcp.config.loader import StartupObservation, make_tool_id
from pmcp.env_store import read_env_file
from pmcp.manifest.environment import CLIInfo
from pmcp.manifest.loader import CLIAlternative, Manifest, ServerConfig
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import (
    LocalMcpServerConfig,
    ResolvedServerConfig,
    RiskHint,
    ServerStatus,
    ServerStatusEnum,
    ToolInfo,
)


import site as _site

_SRC_DIR = str(Path(__file__).parent.parent / "src")
# User site-packages may not be loaded when HOME is overridden; pin the absolute path.
_USER_SITE = _site.getusersitepackages()


def _run_pmcp(
    args: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
) -> subprocess.CompletedProcess[str]:
    """Run pmcp CLI as a subprocess and capture text output."""
    env = dict(env)
    existing = env.get("PYTHONPATH", "")
    extra = f"{_SRC_DIR}:{_USER_SITE}"
    env["PYTHONPATH"] = f"{extra}:{existing}" if existing else extra
    return subprocess.run(
        [sys.executable, "-m", "pmcp", *args],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
        check=False,
    )


@pytest.mark.asyncio
async def test_clisoak_request_capability_one_call_returns_direct_cli_guidance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One capability request should return compact direct-CLI guidance."""
    manifest = Manifest(
        version="1.0",
        cli_alternatives={
            "git": CLIAlternative(
                name="git",
                keywords=["git", "version control", "commits"],
                check_command=["git", "--version"],
                help_command=["git", "--help"],
                description="Git version control CLI",
                examples=["git status --short", "git log --oneline -5"],
            )
        },
        servers={},
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )

    monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: manifest)
    monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda **_: [])

    gateway = GatewayTools(
        client_manager=ClientManager(),
        policy_manager=PolicyManager(),
    )

    result = await gateway.request_capability(
        {"query": "git commits", "available_clis": ["git"]}
    )

    assert result.status == "use_cli"
    assert result.cli is not None
    assert result.cli.name == "git"
    assert result.cli.description == "Git version control CLI"
    assert result.cli.available is True
    assert result.cli.help_command == ["git", "--help"]
    assert result.cli.examples == ["git status --short", "git log --oneline -5"]
    assert result.cli.help_output is None
    assert "Bash/direct CLI" in result.message
    assert "not executing the command" in result.message
    assert "provisioning an MCP server" in result.message

    dumped = json.dumps(result.model_dump(exclude_none=True))
    assert "help_output" not in dumped
    assert "usage:" not in dumped


@pytest.mark.asyncio
async def test_clisoak_catalog_search_one_call_returns_direct_cli_hint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One catalog search should return compact CLI hints separate from MCP cards."""
    manifest = Manifest(
        version="1.0",
        cli_alternatives={
            "git": CLIAlternative(
                name="git",
                keywords=["git", "version control", "commits"],
                check_command=["git", "--version"],
                help_command=["git", "--help"],
                description="Git version control CLI",
                examples=["git status --short", "git log --oneline -5"],
            )
        },
        servers={},
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )
    manager = ClientManager()
    tool_id = make_tool_id("github", "list_issues")
    manager._tools[tool_id] = ToolInfo(
        tool_id=tool_id,
        server_name="github",
        tool_name="list_issues",
        description="List issues in a repository",
        short_description="List issues in a repository",
        input_schema={"type": "object"},
        tags=["github", "git", "search"],
        risk_hint=RiskHint.LOW,
    )
    github_status = ServerStatus(
        name="github",
        status=ServerStatusEnum.ONLINE,
        tool_count=1,
    )
    manager._clients["github"] = ManagedClient(
        config=ResolvedServerConfig(
            name="github",
            source="custom",
            config=LocalMcpServerConfig(command="github"),
        ),
        is_remote=True,
        write_stream=MagicMock(),
        status=github_status,
    )
    manager._servers["github"] = github_status

    monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: manifest)

    gateway = GatewayTools(
        client_manager=manager,
        policy_manager=PolicyManager(),
    )
    gateway._detected_cli_infos = {"git": CLIInfo(name="git", path="/usr/bin/git")}

    result = await gateway.catalog_search({"query": "git"})

    assert result.results
    assert result.results[0].tool_id == "github::list_issues"
    assert all("::" in card.tool_id for card in result.results)
    assert all(not card.tool_id.startswith("git::") for card in result.results)
    assert result.cli_hints
    hint = result.cli_hints[0]
    assert hint.name == "git"
    assert hint.available is True
    assert hint.path == "/usr/bin/git"
    assert hint.help_command == ["git", "--help"]
    assert hint.examples == ["git status --short", "git log --oneline -5"]
    assert hint.reason is not None

    dumped = json.dumps(result.model_dump(exclude_none=True))
    assert "help_output" not in dumped
    assert "usage:" not in dumped


@pytest.mark.asyncio
async def test_phase4_task_gateway_smoke() -> None:
    """Task-aware invocation can be observed and resolved through gateway surfaces."""
    manager = ClientManager()
    tool_id = make_tool_id("task-server", "slow")
    manager._tools[tool_id] = ToolInfo(
        tool_id=tool_id,
        server_name="task-server",
        tool_name="slow",
        description="Slow task",
        short_description="Slow task",
        input_schema={"type": "object"},
        execution={"taskSupport": "optional"},
        tags=[],
        risk_hint=RiskHint.LOW,
    )
    manager._clients["task-server"] = ManagedClient(
        config=ResolvedServerConfig(
            name="task-server",
            source="custom",
            config=LocalMcpServerConfig(command="task-server"),
        ),
        is_remote=True,
        write_stream=MagicMock(),
        status=ServerStatus(
            name="task-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=1,
            server_capabilities={"tasks": {}},
            protocol_version="2025-11-25",
        ),
    )
    manager._send_request = AsyncMock(
        side_effect=[
            {"task": {"taskId": "task-smoke", "status": "working"}},
            {"tasks": [{"taskId": "task-smoke", "status": "working"}]},
            {
                "result": {"ok": True},
                "task": {"taskId": "task-smoke", "status": "completed"},
            },
        ]
    )
    gateway = GatewayTools(client_manager=manager, policy_manager=PolicyManager())

    invoked = await gateway.invoke({"tool_id": tool_id, "arguments": {}, "task": {}})
    listed = await gateway.tasks_list({"server_name": "task-server"})
    result = await gateway.tasks_result(
        {"server_name": "task-server", "task_id": "task-smoke"}
    )

    assert invoked.ok is True
    assert invoked.task is not None
    assert invoked.task.task_id == "task-smoke"
    assert listed.ok is True
    assert listed.tasks[0].task_id == "task-smoke"
    assert result.ok is True
    assert result.result == {"ok": True}
    assert result.task is not None
    assert result.task.status == "completed"


@pytest.mark.asyncio
async def test_conformance_release_gate_gateway_smoke() -> None:
    """Protocol, task, trace, auth, and startup state surface together."""
    manager = ClientManager()
    tool_id = make_tool_id("current-server", "slow")
    manager._tools[tool_id] = ToolInfo(
        tool_id=tool_id,
        server_name="current-server",
        tool_name="slow",
        title="Slow Tool",
        description="Slow current-protocol tool",
        short_description="Slow current-protocol tool",
        input_schema={"type": "object"},
        output_schema={"type": "object"},
        annotations={"readOnlyHint": True},
        execution={"taskSupport": "optional"},
        schema_dialect="https://json-schema.org/draft/2020-12/schema",
        raw_metadata={"x-release": "kept"},
        tags=[],
        risk_hint=RiskHint.LOW,
    )
    current_status = ServerStatus(
        name="current-server",
        status=ServerStatusEnum.ONLINE,
        tool_count=1,
        protocol_version="2025-11-25",
        server_capabilities={"tasks": {}, "tools": {"listChanged": True}},
    )
    manager._clients["current-server"] = ManagedClient(
        config=ResolvedServerConfig(
            name="current-server",
            source="custom",
            config=LocalMcpServerConfig(command="current-server"),
        ),
        is_remote=True,
        write_stream=MagicMock(),
        status=current_status,
    )
    manager._servers["current-server"] = current_status
    manager._send_request = AsyncMock(
        side_effect=[
            {"task": {"taskId": "release-task", "status": "working"}},
            {
                "result": {"ok": True},
                "task": {"taskId": "release-task", "status": "completed"},
            },
        ]
    )
    gateway = GatewayTools(client_manager=manager, policy_manager=PolicyManager())

    invoked = await gateway.invoke(
        {
            "tool_id": tool_id,
            "arguments": {},
            "task": {"metadata": {"release": "conform"}},
            "_meta": {
                "traceparent": "00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-01"
            },
        }
    )
    described = await gateway.describe({"tool_id": tool_id})
    result = await gateway.tasks_result(
        {"server_name": "current-server", "task_id": "release-task"}
    )
    health = await gateway.health()

    assert invoked.ok is True
    assert invoked.task is not None
    assert invoked.task.task_id == "release-task"
    assert described.title == "Slow Tool"
    assert described.execution == {"taskSupport": "optional"}
    assert described.schema_dialect == "https://json-schema.org/draft/2020-12/schema"
    assert result.result == {"ok": True}
    current_health = next(
        server for server in health.servers if server.name == "current-server"
    )
    assert current_health.protocol_version == "2025-11-25"
    assert health.audit_events is not None
    assert health.audit_events[-1].task_id == "release-task"


@pytest.mark.asyncio
async def test_authobs_gateway_health_and_feedback_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """AUTHOBS evidence is structured, redacted, and shared across surfaces."""
    manager = ClientManager()
    gateway = GatewayTools(client_manager=manager, policy_manager=PolicyManager())
    gateway.set_startup_observations(
        {
            "remote-api": StartupObservation(
                name="remote-api",
                startup_policy="skipped",
                startup_source="project",
                startup_skip_reason="missing_auth",
                startup_env_var="REMOTE_API_TOKEN",
                missing_env_vars=["REMOTE_API_TOKEN"],
            )
        }
    )
    monkeypatch.chdir(tmp_path)
    await gateway.auth_connect(
        {
            "server_name": "custom",
            "env_var": "OPENAI_API_KEY",
            "credential": "sk-authobs-secret-token-1234567890",
            "scope": "project",
        }
    )

    health = await gateway.health()
    feedback = await gateway.submit_feedback(
        {
            "title": "AUTHOBS smoke",
            "description": "URL https://user:pass@example.test/cb?code=secret-code",
        }
    )

    remote = next(server for server in health.servers if server.name == "remote-api")
    assert remote.auth_state == "missing_auth"
    assert remote.missing_env_vars == ["REMOTE_API_TOKEN"]
    assert health.gateway_diagnostics is not None
    assert "missing_auth" in health.gateway_diagnostics.auth_state_semantics
    assert health.audit_events is not None
    assert health.audit_events[-1].auth_event == "credential_stored"
    assert "credential_stored" in feedback.issue_body
    assert "sk-authobs-secret-token-1234567890" not in feedback.issue_body
    assert "secret-code" not in feedback.issue_body


@pytest.mark.asyncio
async def test_auth_soak_local_api_key_provision_connect_retry_smoke(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local fake API-key auth reaches provision, env-store, health, and feedback."""
    project = tmp_path / "project"
    home = tmp_path / "home"
    project.mkdir()
    credential = "sk-authsoak-secret-token-1234567890"
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "needs-key": ServerConfig(
                name="needs-key",
                description="Needs key",
                keywords=["auth"],
                install={},
                command="needs-key",
                args=[],
                requires_api_key=True,
                env_var="SOAK_TEST_KEY",
            )
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )

    class FakeJobManager:
        async def start_install(self, *args: object, **kwargs: object) -> str:
            return "job-auth-soak"

    monkeypatch.setenv("HOME", str(home))
    monkeypatch.chdir(project)
    monkeypatch.delenv("SOAK_TEST_KEY", raising=False)
    monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: manifest)
    monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda **_: [])
    monkeypatch.setattr("pmcp.tools.handlers.get_job_manager", lambda: FakeJobManager())
    monkeypatch.setattr("pmcp.env_store._read_user_store_live", lambda: None)
    gateway = GatewayTools(
        client_manager=ClientManager(),
        policy_manager=PolicyManager(),
        project_root=project,
    )

    missing = await gateway.provision({"server_name": "needs-key"})
    connected = await gateway.auth_connect(
        {
            "server_name": "needs-key",
            "credential": credential,
            "scope": "project",
        }
    )
    retry = await gateway.provision({"server_name": "needs-key"})
    health = await gateway.health()
    feedback = await gateway.submit_feedback(
        {
            "title": "Auth soak smoke",
            "description": "https://user:pass@example.test/cb?code=secret-code",
        }
    )

    assert missing.auth_state == "missing_auth"
    assert connected.ok is True
    assert read_env_file(project / ".env.pmcp") == {"SOAK_TEST_KEY": credential}
    assert retry.ok is True
    assert retry.job_id == "job-auth-soak"
    assert health.audit_events is not None
    assert health.audit_events[-1].auth_event == "credential_stored"
    rendered = "\n".join(
        [
            missing.model_dump_json(),
            connected.model_dump_json(),
            retry.model_dump_json(),
            health.model_dump_json(),
            feedback.model_dump_json(),
        ]
    )
    assert credential not in rendered
    assert "secret-code" not in rendered


@pytest.mark.asyncio
async def test_phase4_lifecycle_refuses_and_forces_active_tasks() -> None:
    """Default refresh refuses active task work; forced refresh cancels it first."""
    manager = ClientManager()
    manager._clients["task-server"] = ManagedClient(
        config=ResolvedServerConfig(
            name="task-server",
            source="custom",
            config=LocalMcpServerConfig(command="task-server"),
        ),
        is_remote=True,
        write_stream=MagicMock(),
        status=ServerStatus(
            name="task-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=0,
            server_capabilities={"tasks": {}},
        ),
    )
    manager._send_request = AsyncMock(
        return_value={"task": {"taskId": "active", "status": "cancelled"}}
    )
    manager._record_task(
        "task-server",
        manager._task_info_from_payload({"taskId": "active", "status": "working"}),
        requestor_context=None,
        connection=None,
    )
    gateway = GatewayTools(client_manager=manager, policy_manager=PolicyManager())

    refused = await gateway.refresh({})
    forced = await gateway.refresh({"force": True})

    assert refused.ok is False
    assert refused.mcp_tasks_refused == 1
    assert forced.mcp_tasks_cancelled == 1


def test_phase4_setup_writes_opencode_sse_config(tmp_path: Path) -> None:
    """pmcp setup writes OpenCode SSE config and exits successfully."""
    home = tmp_path / "home"
    home.mkdir(parents=True)

    env = os.environ.copy()
    env["HOME"] = str(home)

    result = _run_pmcp(
        ["setup", "--client", "opencode", "--mode", "sse", "--write"],
        env=env,
        cwd=tmp_path,
    )

    assert result.returncode == 0, result.stderr
    assert "Wrote PMCP setup to:" in result.stdout

    config_path = home / ".config" / "opencode" / "opencode.json"
    parsed = json.loads(config_path.read_text())
    assert parsed["mcp"]["pmcp"] == {
        "type": "remote",
        "url": "http://127.0.0.1:3344/mcp",
        "enabled": True,
    }


def test_phase4_doctor_handles_stale_lock_gracefully(tmp_path: Path) -> None:
    """A leftover lock file nobody holds is reported as harmless, and doctor
    keeps a successful exit (the file persists between runs;
    Consiliency/pmcp#372 round 32)."""
    home = tmp_path / "home"
    project = tmp_path / "project"
    lock_file = home / ".pmcp" / "gateway.lock"

    project.mkdir(parents=True)
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("99999")

    env = os.environ.copy()
    env["HOME"] = str(home)

    result = _run_pmcp(["doctor", "--project", str(project)], env=env, cwd=project)

    assert result.returncode == 0, result.stderr
    assert "PMCP Doctor" in result.stdout
    assert "[OK] lock: No gateway holds the singleton lock" in result.stdout
    assert "[FAIL]" not in result.stdout
    assert lock_file.read_text() == "99999"  # doctor never takes or changes it


def test_phase4_doctor_warns_when_a_gateway_holds_the_lock(tmp_path: Path) -> None:
    from pmcp import identity

    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir(parents=True)
    lock_dir = home / ".pmcp"
    lock_dir.mkdir(parents=True)
    (lock_dir / "gateway.lock").write_text("")
    holder = open(lock_dir / "gateway.lock", "r+")
    try:
        identity._lock_fd_exclusive(holder)
        env = os.environ.copy()
        env["HOME"] = str(home)
        result = _run_pmcp(["doctor", "--project", str(project)], env=env, cwd=project)
        assert result.returncode == 0, result.stderr
        assert "[WARN] lock: A gateway holds the singleton lock" in result.stdout
    finally:
        holder.close()


def test_phase4_doctor_warns_for_unreachable_http_health(tmp_path: Path) -> None:
    """pmcp doctor warns when gateway /health is unreachable."""
    home = tmp_path / "home"
    project = tmp_path / "project"
    project.mkdir(parents=True)
    home.mkdir(parents=True)

    (project / ".mcp.json").write_text(json.dumps({"mcpServers": {}}))

    env = os.environ.copy()
    env["HOME"] = str(home)
    env["PMCP_GATEWAY_URL"] = "http://127.0.0.1:9/mcp"

    result = _run_pmcp(
        ["doctor", "--project", str(project), "--timeout", "0.2"],
        env=env,
        cwd=project,
    )

    assert result.returncode == 0
    assert "[WARN] http:" in result.stdout
    assert "http://127.0.0.1:9/health" in result.stdout


def test_phase4_secrets_reports_missing_and_success_paths(
    tmp_path: Path, approve_project_file
) -> None:
    """pmcp secrets handles set/check/sync outcomes with stable exit codes."""
    home = tmp_path / "home"
    project = tmp_path / "project"
    home.mkdir(parents=True)
    project.mkdir(parents=True)

    config = {
        "mcpServers": {
            "github": {
                "command": "npx",
                "args": ["-y", "@modelcontextprotocol/server-github"],
                "env": {
                    "OPENAI_API_KEY": "${OPENAI_API_KEY}",
                    "GITHUB_TOKEN": "$GITHUB_TOKEN",
                },
            }
        }
    }
    (project / ".mcp.json").write_text(json.dumps(config))
    # A project-scoped .mcp.json is read only once approved (CONSENT, see #230).
    # This test drives `pmcp` in a SUBPROCESS under its own HOME, so the approval
    # has to be recorded in that home rather than the autouse isolated one --
    # the subprocess resolves the trust store from the HOME it is given.
    approve_project_file(project / ".mcp.json", home)

    env = os.environ.copy()
    env["HOME"] = str(home)
    own_key = "GITHUB_PERSONAL_ACCESS_TOKEN"  # which the catalog lists for `github`
    for name in ("OPENAI_API_KEY", own_key):
        env.pop(name, None)

    set_result = _run_pmcp(
        [
            "secrets",
            "set",
            "OPENAI_API_KEY",
            "sk-test",
            "--scope",
            "project",
            "--project",
            str(project),
        ],
        env=env,
        cwd=project,
    )
    assert set_result.returncode == 0, set_result.stderr
    set_output = json.loads(set_result.stdout)
    assert set_output["ok"] is True
    assert set_output["command"] == "secrets.set"

    env_path = project / ".env.pmcp"
    assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    def _check(**exported: str) -> dict[str, Any]:
        check_result = _run_pmcp(
            ["secrets", "check", "--project", str(project)],
            env={**env, **exported},
            cwd=project,
        )
        assert check_result.returncode == 0, check_result.stderr
        return dict(json.loads(check_result.stdout))

    # `"A": "${A}"` passes on what is exported, so the stored value does not count.
    check_output = _check()
    assert check_output["ok"] is False
    assert "OPENAI_API_KEY" in check_output["project_scope"]["keys"]
    assert check_output["missing_keys"] == [own_key, "GITHUB_TOKEN", "OPENAI_API_KEY"]
    assert "Export it there" in check_output["env_notes"]["github"]["OPENAI_API_KEY"]

    check_output = _check(OPENAI_API_KEY="sk-exported")
    assert check_output["ok"] is False
    assert check_output["missing_keys"] == [own_key, "GITHUB_TOKEN"]
    assert "OPENAI_API_KEY" in check_output["available_keys"]
    assert check_output["env_notes"] == {}

    # `$NAME` is never filled in: the entry needs the value itself.
    config["mcpServers"]["github"]["env"]["GITHUB_TOKEN"] = "sk-written"
    (project / ".mcp.json").write_text(json.dumps(config))
    approve_project_file(project / ".mcp.json", home)
    check_output = _check(OPENAI_API_KEY="sk-exported", **{own_key: "sk-own"})
    assert check_output["ok"] is True and check_output["missing_keys"] == []

    sync_result = _run_pmcp(
        ["secrets", "sync", "--from-scope", "project", "--to-scope", "project"],
        env=env,
        cwd=project,
    )
    assert sync_result.returncode == 0, sync_result.stderr
    sync_output = json.loads(sync_result.stdout)
    assert sync_output["ok"] is False
    assert "must differ" in sync_output["error"]
