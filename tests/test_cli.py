"""Tests for CLI module."""

from __future__ import annotations

import argparse
import io
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from pmcp.cli import async_main, parse_args, setup_logging
from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.manifest import version_checker
from pmcp.manifest.npm_resolver import NpmResolution


class TestParseArgs:
    """Tests for argument parsing."""

    def test_default_args(self) -> None:
        """Test default argument values."""
        with patch("sys.argv", ["mcp-gateway"]):
            args = parse_args()

        assert args.command is None
        assert args.project is None
        assert args.config is None
        assert args.policy is None
        assert args.log_level == "info"
        assert args.debug is False
        assert args.quiet is False

    def test_debug_flag(self) -> None:
        """Test debug flag parsing."""
        with patch("sys.argv", ["mcp-gateway", "--debug"]):
            args = parse_args()
        assert args.debug is True

    def test_quiet_flag(self) -> None:
        """Test quiet flag parsing."""
        with patch("sys.argv", ["mcp-gateway", "-q"]):
            args = parse_args()
        assert args.quiet is True

    def test_log_level(self) -> None:
        """Test log level argument."""
        with patch("sys.argv", ["mcp-gateway", "-l", "debug"]):
            args = parse_args()
        assert args.log_level == "debug"

    def test_project_path(self, tmp_path: Path) -> None:
        """Test project path argument."""
        with patch("sys.argv", ["mcp-gateway", "--project", str(tmp_path)]):
            args = parse_args()
        assert args.project == tmp_path

    def test_config_path(self, tmp_path: Path) -> None:
        """Test config path argument."""
        config_file = tmp_path / "config.json"
        config_file.touch()

        with patch("sys.argv", ["mcp-gateway", "--config", str(config_file)]):
            args = parse_args()
        assert args.config == config_file

    def test_policy_path(self, tmp_path: Path) -> None:
        """Test policy path argument."""
        policy_file = tmp_path / "policy.yaml"

        with patch("sys.argv", ["mcp-gateway", "--policy", str(policy_file)]):
            args = parse_args()
        assert args.policy == policy_file

    def test_refresh_command(self) -> None:
        """Test refresh subcommand."""
        with patch("sys.argv", ["mcp-gateway", "refresh"]):
            args = parse_args()
        assert args.command == "refresh"

    def test_refresh_with_server(self) -> None:
        """Test refresh with specific server."""
        with patch("sys.argv", ["mcp-gateway", "refresh", "--server", "github"]):
            args = parse_args()
        assert args.command == "refresh"
        assert args.server == "github"

    def test_refresh_with_force(self) -> None:
        """Test refresh with force flag."""
        with patch("sys.argv", ["mcp-gateway", "refresh", "--force"]):
            args = parse_args()
        assert args.command == "refresh"
        assert args.force is True

    def test_update_command_with_server(self) -> None:
        """Test update subcommand with explicit server."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch("sys.argv", ["mcp-gateway", "update", "browser-use"]):
                args = parse_args()
        assert args.command == "update"
        assert args.server == "browser-use"
        assert args.all is False

    def test_update_command_with_all(self) -> None:
        """Test update subcommand with --all."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch("sys.argv", ["mcp-gateway", "update", "--all"]):
                args = parse_args()
        assert args.command == "update"
        assert args.all is True

    def test_status_command(self) -> None:
        """Test status subcommand."""
        with patch("sys.argv", ["mcp-gateway", "status"]):
            args = parse_args()
        assert args.command == "status"

    def test_status_with_json(self) -> None:
        """Test status with json flag."""
        with patch("sys.argv", ["mcp-gateway", "status", "--json"]):
            args = parse_args()
        assert args.command == "status"
        assert args.json is True

    def test_status_with_server_filter(self) -> None:
        """Test status with specific server filter."""
        with patch("sys.argv", ["mcp-gateway", "status", "--server", "playwright"]):
            args = parse_args()
        assert args.command == "status"
        assert args.server == "playwright"

    def test_status_with_pending(self) -> None:
        """Test status with pending flag."""
        with patch("sys.argv", ["mcp-gateway", "status", "--pending"]):
            args = parse_args()
        assert args.command == "status"
        assert args.pending is True

    def test_status_with_verbose(self) -> None:
        """Test status with verbose flag."""
        with patch("sys.argv", ["mcp-gateway", "status", "-v"]):
            args = parse_args()
        assert args.command == "status"
        assert args.verbose is True

    def test_status_all_options(self) -> None:
        """Test status with all options combined."""
        with patch(
            "sys.argv",
            [
                "mcp-gateway",
                "status",
                "--json",
                "--server",
                "github",
                "--pending",
                "-v",
            ],
        ):
            args = parse_args()
        assert args.command == "status"
        assert args.json is True
        assert args.server == "github"
        assert args.pending is True
        assert args.verbose is True

    def test_guidance_with_telemetry_toggle(self) -> None:
        """Test guidance command telemetry toggle parsing."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch("sys.argv", ["pmcp", "guidance", "--telemetry", "off"]):
                args = parse_args()
        assert args.command == "guidance"
        assert args.telemetry == "off"

    def test_doctor_command(self) -> None:
        """Test doctor subcommand."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch("sys.argv", ["mcp-gateway", "doctor"]):
                args = parse_args()
        assert args.command == "doctor"

    def test_doctor_with_options(self, tmp_path: Path) -> None:
        """Test doctor command options."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "mcp-gateway",
                    "doctor",
                    "--project",
                    str(tmp_path),
                    "--timeout",
                    "5",
                ],
            ):
                args = parse_args()
        assert args.command == "doctor"
        assert args.project == tmp_path
        assert args.timeout == 5

    def test_version_flag(self, capsys: pytest.CaptureFixture[str]) -> None:
        """Test --version output uses pmcp naming."""
        with patch("sys.argv", ["pmcp", "--version"]):
            with pytest.raises(SystemExit) as exc_info:
                parse_args()

        assert exc_info.value.code == 0
        output = capsys.readouterr().out
        assert output.startswith("pmcp ")


class TestSetupLogging:
    """Tests for logging setup."""

    def test_info_logging_level(self) -> None:
        """Test info logging level maps correctly."""
        # Reset logging handlers for clean test
        root = logging.getLogger()
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        root.setLevel(logging.NOTSET)

        setup_logging("info")
        assert root.level == logging.INFO

    def test_debug_logging_level(self) -> None:
        """Test debug logging level maps correctly."""
        root = logging.getLogger()
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        root.setLevel(logging.NOTSET)

        setup_logging("debug")
        assert root.level == logging.DEBUG

    def test_error_logging_level(self) -> None:
        """Test error logging level maps correctly."""
        root = logging.getLogger()
        for handler in root.handlers[:]:
            root.removeHandler(handler)
        root.setLevel(logging.NOTSET)

        setup_logging("error")
        assert root.level == logging.ERROR


class TestMain:
    """Tests for main entry point."""

    def test_main_loads_dotenv(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test that main loads .env file.

        Run from a directory holding a regular ``.env.pmcp``: the project store is
        loaded only when present, through the confined reader, as a stream
        (Consiliency/pmcp#366 round 4).
        """
        from pmcp.cli import main

        (tmp_path / ".env.pmcp").write_text("R4_MAIN_PROBE=1\n", encoding="utf-8")
        # The user store, too, is read through the one store reader and loaded
        # as a stream only when present (Consiliency/pmcp#367).
        home = tmp_path / "home"
        (home / ".config" / "pmcp").mkdir(parents=True)
        (home / ".config" / "pmcp" / "pmcp.env").write_text(
            "R4_MAIN_USER_PROBE=1\n", encoding="utf-8"
        )
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.chdir(tmp_path)
        # The discovered `.env` is read through the store reader as well, and
        # only when one is found (Consiliency/pmcp#367 board round 1, F001).
        (tmp_path / ".env").write_text("R4_MAIN_ENV_PROBE=1\n", encoding="utf-8")
        monkeypatch.setattr("pmcp.cli.find_dotenv", lambda: str(tmp_path / ".env"))

        with (
            patch("pmcp.cli.load_store") as mock_load,
            patch("pmcp.cli.load_discovered_dotenv") as mock_discovered,
        ):
            with patch("pmcp.cli.parse_args") as mock_parse:
                mock_parse.return_value = argparse.Namespace(
                    command=None,
                    project=None,
                    config=None,
                    policy=None,
                    log_level="info",
                    debug=False,
                    quiet=False,
                )

                with patch("asyncio.run") as mock_run:
                    mock_run.side_effect = KeyboardInterrupt()

                    main()

            # main() loads the discovered .env, then the two pmcp env stores,
            # each through the one store loader with its scope: the checkout
            # files as "project" (confined), the user store as "user"; the
            # discovered .env is classified by where it is.
            mock_discovered.assert_called_once_with(tmp_path / ".env")
            assert [
                (c.args, c.kwargs.get("path")) for c in mock_load.call_args_list
            ] == [
                (("user",), None),
                (("project",), tmp_path / ".env.pmcp"),
            ]

    def test_main_handles_keyboard_interrupt(self) -> None:
        """Test that main handles KeyboardInterrupt gracefully."""
        from pmcp.cli import main

        with patch("pmcp.cli.load_store"), patch("pmcp.cli.load_discovered_dotenv"):
            with patch("pmcp.cli.parse_args") as mock_parse:
                mock_parse.return_value = argparse.Namespace(
                    command=None,
                    project=None,
                    config=None,
                    policy=None,
                    log_level="info",
                    debug=False,
                    quiet=False,
                )

                with patch("asyncio.run") as mock_run:
                    mock_run.side_effect = KeyboardInterrupt()

                    # Should not raise
                    main()

    def test_main_exits_on_error(self) -> None:
        """Test that main exits with code 1 on error."""
        from pmcp.cli import main

        with patch("pmcp.cli.load_store"), patch("pmcp.cli.load_discovered_dotenv"):
            with patch("pmcp.cli.parse_args") as mock_parse:
                mock_parse.return_value = argparse.Namespace(
                    command=None,
                    project=None,
                    config=None,
                    policy=None,
                    log_level="info",
                    debug=False,
                    quiet=False,
                )

                with patch("asyncio.run") as mock_run:
                    mock_run.side_effect = RuntimeError("Fatal error")

                    with pytest.raises(SystemExit) as exc_info:
                        main()

                    assert exc_info.value.code == 1


class TestRunStatus:
    """Tests for run_status function."""

    @pytest.fixture
    def status_args(self) -> argparse.Namespace:
        """Create default status args."""
        return argparse.Namespace(
            command="status",
            json=False,
            server=None,
            pending=False,
            verbose=False,
            project=None,
            config=None,
            policy=None,
            log_level="warn",
        )

    @pytest.mark.asyncio
    async def test_status_no_servers(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Test status output when no servers configured."""
        from pmcp.cli import run_status

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[]):
                await run_status(status_args)

        captured = capsys.readouterr()
        assert "No MCP servers configured" in captured.out

    @pytest.mark.asyncio
    async def test_status_json_no_servers(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Test JSON output when no servers configured."""
        import json

        from pmcp.cli import run_status

        status_args.json = True

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[]):
                await run_status(status_args)

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        assert output["servers"] == []
        assert output["tools"] == 0

    @pytest.mark.asyncio
    async def test_status_filters_self_referential_gateway_config(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Status should exclude gateway self-reference configs before connect."""
        from pmcp.cli import run_status
        from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

        gateway_config = ResolvedServerConfig(
            name="gateway",
            source="user",
            config=LocalMcpServerConfig(command="pmcp", args=[]),
        )

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch(
                "pmcp.config.loader.load_configs", return_value=[gateway_config]
            ):
                with patch(
                    "pmcp.client.manager.ClientManager.connect_all", new=AsyncMock()
                ) as mock_connect_all:
                    await run_status(status_args)

        captured = capsys.readouterr()
        assert "No MCP servers configured" in captured.out
        mock_connect_all.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_status_prefers_live_gateway_snapshot(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Status should use live gateway health when available."""
        from pmcp.cli import run_status

        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {"name": "context7", "status": "online", "tool_count": 2},
                {"name": "browser-use", "status": "lazy", "tool_count": 0},
            ],
            "total_tools": 2,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[]):
                await run_status(status_args)

        captured = capsys.readouterr()
        assert "PMCP Gateway: reachable" in captured.out
        assert "Downstream Server State" in captured.out
        assert "context7" in captured.out
        assert "browser-use" in captured.out
        assert "No MCP servers configured" not in captured.out

    @pytest.mark.asyncio
    async def test_status_live_snapshot_json_with_pending(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """JSON status should include pending requests from live gateway."""
        import json

        from pmcp.cli import run_status

        status_args.json = True
        status_args.pending = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [{"name": "context7", "status": "online", "tool_count": 2}],
            "total_tools": 2,
            "pending_requests": [
                {
                    "request_id": "context7::1",
                    "server_name": "context7",
                    "tool_id": "context7::search",
                    "elapsed_seconds": 1.2,
                    "state": "active",
                }
            ],
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[]):
                await run_status(status_args)

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        assert output["revision_id"] == "live-rev"
        assert output["pending_requests"][0]["request_id"] == "context7::1"

    @pytest.mark.asyncio
    async def test_status_live_snapshot_json_preserves_protocol_fields(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """JSON live status should pass protocol metadata through unchanged."""
        import json

        from pmcp.cli import run_status

        status_args.json = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "context7",
                    "status": "online",
                    "tool_count": 2,
                    "protocol_version": "2025-11-25",
                    "server_capabilities": {"tools": {"listChanged": True}},
                }
            ],
            "total_tools": 2,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        server = json.loads(captured.out)["servers"][0]
        assert server["protocol_version"] == "2025-11-25"
        assert server["server_capabilities"] == {"tools": {"listChanged": True}}

    @pytest.mark.asyncio
    async def test_conformance_status_json_preserves_release_gate_fields(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import json

        from pmcp.cli import run_status

        status_args.json = True
        status_args.pending = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "current",
                    "status": "online",
                    "tool_count": 2,
                    "protocol_version": "2025-11-25",
                    "server_capabilities": {
                        "tasks": {},
                        "tools": {"listChanged": True},
                    },
                    "startup_policy": "eager",
                    "startup_source": "project",
                    "auth_state": "none",
                },
                {
                    "name": "needs-key",
                    "status": "offline",
                    "tool_count": 0,
                    "startup_policy": "skipped",
                    "startup_source": "manifest",
                    "startup_skip_reason": "missing_auth",
                    "startup_env_var": "SOAK_TEST_KEY",
                    "auth_state": "missing_auth",
                    "auth_event": "missing_credential",
                    "next_step": "gateway.auth_connect(server_name='needs-key')",
                },
            ],
            "total_tools": 2,
            "pending_requests": [
                {
                    "request_id": "current::1",
                    "server_name": "current",
                    "tool_id": "current::slow",
                    "elapsed_seconds": 1.5,
                    "state": "pending",
                    "task_id": "task-1",
                    "task_status": "working",
                }
            ],
            "gateway_diagnostics": {
                "audit_enabled": True,
                "trace_context_supported": True,
                "protocol_version_visible": True,
                "header_compatibility": {"MCP-Protocol-Version": "accepted"},
                "auth_state_semantics": {
                    "missing_auth": {
                        "meaning": "credential missing",
                        "primary_next_action": "call gateway.auth_connect",
                        "evidence_fields": ["missing_env_vars"],
                    }
                },
            },
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        by_name = {server["name"]: server for server in output["servers"]}
        assert by_name["current"]["protocol_version"] == "2025-11-25"
        assert by_name["current"]["server_capabilities"]["tasks"] == {}
        assert by_name["current"]["startup_policy"] == "eager"
        assert by_name["needs-key"]["auth_state"] == "missing_auth"
        assert by_name["needs-key"]["auth_event"] == "missing_credential"
        assert by_name["needs-key"]["startup_skip_reason"] == "missing_auth"
        assert output["pending_requests"][0]["task_id"] == "task-1"
        assert output["gateway_diagnostics"]["trace_context_supported"] is True
        assert "auth_state_semantics" in output["gateway_diagnostics"]

    @pytest.mark.asyncio
    async def test_auth_soak_status_json_preserves_remote_auth_matrix_fields(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_status

        status_args.json = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "remote-header",
                    "status": "offline",
                    "tool_count": 0,
                    "auth_state": "missing_auth",
                    "auth_event": "missing_credential",
                    "missing_env_vars": ["REMOTE_API_TOKEN"],
                    "next_step": "gateway.auth_connect(server_name='remote-header')",
                },
                {
                    "name": "remote-scope",
                    "status": "offline",
                    "tool_count": 0,
                    "auth_state": "insufficient_scope",
                    "auth_event": "insufficient_scope",
                    "auth_challenge": {
                        "scheme": "Bearer",
                        "missing_scopes": ["read", "write"],
                        "error": "insufficient_scope",
                    },
                    "auth_metadata": {
                        "protected_resource_metadata_url": (
                            "https://auth.example/pr?token=%5BREDACTED%5D"
                        ),
                        "missing_scopes": ["read", "write"],
                    },
                },
                {
                    "name": "remote-url",
                    "status": "offline",
                    "tool_count": 0,
                    "auth_state": "elicitation_required",
                    "auth_event": "url_elicitation_required",
                    "url_elicitations": [
                        {
                            "elicitation_id": "consent-1",
                            "url": ("https://auth.example/consent?code=%5BREDACTED%5D"),
                            "next_step": "acknowledge consent",
                        }
                    ],
                    "next_step": "acknowledge consent",
                },
            ],
            "total_tools": 0,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        output = json.loads(capsys.readouterr().out)
        by_name = {server["name"]: server for server in output["servers"]}
        assert by_name["remote-header"]["missing_env_vars"] == ["REMOTE_API_TOKEN"]
        assert by_name["remote-scope"]["auth_challenge"]["missing_scopes"] == [
            "read",
            "write",
        ]
        assert by_name["remote-url"]["url_elicitations"][0]["elicitation_id"] == (
            "consent-1"
        )
        assert "secret" not in json.dumps(output)

    @pytest.mark.asyncio
    async def test_status_live_snapshot_human_with_pending_and_verbose(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Human status should render live pending and lifecycle visibility."""
        from pmcp.cli import run_status

        status_args.pending = True
        status_args.verbose = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "context7",
                    "status": "online",
                    "tool_count": 2,
                    "startup_policy": "eager",
                    "startup_source": "project",
                },
                {
                    "name": "browser-use",
                    "status": "lazy",
                    "tool_count": 0,
                    "startup_policy": "lazy",
                    "startup_source": "manifest",
                },
            ],
            "total_tools": 2,
            "pending_requests": [
                {
                    "request_id": "context7::1",
                    "server_name": "context7",
                    "tool_id": "context7::search",
                    "elapsed_seconds": 2.5,
                    "state": "pending",
                }
            ],
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        assert "PMCP Gateway: reachable" in captured.out
        assert "context7" in captured.out
        assert "browser-use" in captured.out
        assert "policy=eager" in captured.out
        assert "policy=lazy" in captured.out
        assert "Pending Requests (1)" in captured.out
        assert "context7::search" in captured.out
        assert "[pending]" in captured.out

    @pytest.mark.asyncio
    async def test_status_verbose_prints_live_startup_policy(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Verbose live status should show startup policy details."""
        from pmcp.cli import run_status

        status_args.verbose = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "context7",
                    "status": "online",
                    "tool_count": 2,
                    "startup_policy": "eager",
                    "startup_source": "project",
                },
                {
                    "name": "needs-key",
                    "status": "offline",
                    "tool_count": 0,
                    "startup_policy": "skipped",
                    "startup_source": "manifest",
                    "startup_skip_reason": "missing_auth",
                    "startup_env_var": "CONTEXT7_API_KEY",
                    "missing_env_vars": ["CONTEXT7_API_KEY"],
                    "auth_state": "missing_auth",
                    "next_step": "gateway.auth_connect(server_name='needs-key')",
                },
            ],
            "total_tools": 2,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        assert "policy=eager" in captured.out
        assert "policy=skipped" in captured.out
        assert "reason=missing_auth" in captured.out
        assert "env=CONTEXT7_API_KEY" in captured.out
        assert "missing_env=CONTEXT7_API_KEY" in captured.out
        assert "auth=missing_auth" in captured.out
        assert "gateway.auth_connect" in captured.out

    @pytest.mark.asyncio
    async def test_status_verbose_uses_auth_semantics_next_action(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_status

        status_args.verbose = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "needs-key",
                    "status": "offline",
                    "tool_count": 0,
                    "missing_env_vars": ["CONTEXT7_API_KEY"],
                    "auth_state": "missing_auth",
                    "auth_event": "missing_credential",
                },
            ],
            "total_tools": 0,
            "gateway_diagnostics": {
                "auth_state_semantics": {
                    "missing_auth": {
                        "meaning": "credential missing",
                        "primary_next_action": "call gateway.auth_connect",
                        "evidence_fields": ["missing_env_vars"],
                    }
                }
            },
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        assert "event=missing_credential" in captured.out
        assert "missing_env=CONTEXT7_API_KEY" in captured.out
        assert "next=call gateway.auth_connect" in captured.out

    @pytest.mark.asyncio
    async def test_status_verbose_prints_live_protocol_version(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Verbose live status should show protocol version when present."""
        from pmcp.cli import run_status

        status_args.verbose = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "context7",
                    "status": "online",
                    "tool_count": 2,
                    "protocol_version": "2025-11-25",
                }
            ],
            "total_tools": 2,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        assert "protocol=2025-11-25" in captured.out

    @pytest.mark.asyncio
    async def test_status_json_preserves_live_startup_policy(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """JSON live status should pass health fields through unchanged."""
        import json

        from pmcp.cli import run_status

        status_args.json = True
        live_snapshot = {
            "revision_id": "live-rev",
            "last_refresh_ts": 1_700_000_000.0,
            "servers": [
                {
                    "name": "needs-key",
                    "status": "offline",
                    "tool_count": 0,
                    "startup_policy": "skipped",
                    "startup_skip_reason": "missing_auth",
                    "startup_env_var": "CONTEXT7_API_KEY",
                    "missing_env_vars": ["CONTEXT7_API_KEY"],
                }
            ],
            "total_tools": 0,
        }

        with patch(
            "pmcp.cli._query_running_gateway_status",
            new=AsyncMock(return_value=live_snapshot),
        ):
            await run_status(status_args)

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        server = output["servers"][0]
        assert server["startup_policy"] == "skipped"
        assert server["startup_skip_reason"] == "missing_auth"
        assert server["startup_env_var"] == "CONTEXT7_API_KEY"
        assert server["missing_env_vars"] == ["CONTEXT7_API_KEY"]

    @pytest.mark.asyncio
    async def test_status_verbose_local_fallback_does_not_connect(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Verbose local fallback should not eagerly spawn configured servers."""
        from pmcp.cli import run_status
        from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

        status_args.verbose = True
        config = ResolvedServerConfig(
            name="configured",
            source="project",
            config=LocalMcpServerConfig(command="configured-cmd"),
        )

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[config]):
                with patch(
                    "pmcp.client.manager.ClientManager.connect_all", new=AsyncMock()
                ) as mock_connect_all:
                    await run_status(status_args)

        captured = capsys.readouterr()
        assert "configured" in captured.out
        assert "lazy" in captured.out
        mock_connect_all.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_status_local_fallback_json_includes_protocol_fields(
        self, status_args: argparse.Namespace, capsys: pytest.CaptureFixture[str]
    ) -> None:
        import json

        from pmcp.cli import run_status
        from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig, ServerStatus
        from pmcp.types import ServerStatusEnum

        status_args.json = True
        # P4: status is lazy by default; --probe opts into active connection,
        # which is what surfaces live protocol fields from server statuses.
        status_args.probe = True
        config = ResolvedServerConfig(
            name="configured",
            source="project",
            config=LocalMcpServerConfig(command="configured-cmd"),
        )
        server_status = ServerStatus(
            name="configured",
            status=ServerStatusEnum.ONLINE,
            tool_count=1,
            protocol_version="2025-11-25",
            server_capabilities={"tools": {"listChanged": True}},
        )

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[config]):
                with patch(
                    "pmcp.client.manager.ClientManager.connect_all", new=AsyncMock()
                ):
                    with patch(
                        "pmcp.client.manager.ClientManager.get_all_server_statuses",
                        return_value=[server_status],
                    ):
                        await run_status(status_args)

        captured = capsys.readouterr()
        server = json.loads(captured.out)["servers"][0]
        assert server["protocol_version"] == "2025-11-25"
        assert server["server_capabilities"] == {"tools": {"listChanged": True}}

    @pytest.mark.asyncio
    async def test_status_local_fallback_json_includes_missing_remote_header_vars(
        self,
        status_args: argparse.Namespace,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import json

        from pmcp.cli import run_status
        from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig, ServerStatus
        from pmcp.types import ServerStatusEnum

        status_args.json = True
        monkeypatch.delenv("REMOTE_API_TOKEN", raising=False)
        config = ResolvedServerConfig(
            name="remote-api",
            source="project",
            config=RemoteMcpServerConfig(
                url="https://example.com/sse",
                headers={"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
            ),
        )
        server_status = ServerStatus(
            name="remote-api",
            status=ServerStatusEnum.ERROR,
            tool_count=0,
        )

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[config]):
                with patch(
                    "pmcp.client.manager.ClientManager.connect_all",
                    new=AsyncMock(),
                ):
                    with patch(
                        "pmcp.client.manager.ClientManager.get_all_server_statuses",
                        return_value=[server_status],
                    ):
                        await run_status(status_args)

        captured = capsys.readouterr()
        server = json.loads(captured.out)["servers"][0]
        assert server["auth_state"] == "missing_auth"
        assert server["missing_env_vars"] == ["REMOTE_API_TOKEN"]


class TestLogsCommand:
    """Tests for logs command parsing."""

    def test_logs_command(self) -> None:
        """Test logs subcommand."""
        with patch("sys.argv", ["mcp-gateway", "logs"]):
            args = parse_args()
        assert args.command == "logs"

    def test_logs_with_follow(self) -> None:
        """Test logs with follow flag."""
        with patch("sys.argv", ["mcp-gateway", "logs", "--follow"]):
            args = parse_args()
        assert args.command == "logs"
        assert args.follow is True

    def test_logs_with_tail(self) -> None:
        """Test logs with tail option."""
        with patch("sys.argv", ["mcp-gateway", "logs", "--tail", "100"]):
            args = parse_args()
        assert args.command == "logs"
        assert args.tail == 100

    def test_logs_with_level(self) -> None:
        """Test logs with level filter."""
        with patch("sys.argv", ["mcp-gateway", "logs", "--level", "error"]):
            args = parse_args()
        assert args.command == "logs"
        assert args.level == "error"

    def test_logs_with_server(self) -> None:
        """Test logs with server filter."""
        with patch("sys.argv", ["mcp-gateway", "logs", "--server", "github"]):
            args = parse_args()
        assert args.command == "logs"
        assert args.server == "github"


class TestInitCommand:
    """Tests for init command parsing."""

    def test_init_command(self) -> None:
        """Test init subcommand."""
        with patch("sys.argv", ["mcp-gateway", "init"]):
            args = parse_args()
        assert args.command == "init"

    def test_init_with_project(self, tmp_path: Path) -> None:
        """Test init with project directory."""
        with patch("sys.argv", ["mcp-gateway", "init", "--project", str(tmp_path)]):
            args = parse_args()
        assert args.command == "init"
        assert args.project == tmp_path

    def test_init_with_force(self) -> None:
        """Test init with force flag."""
        with patch("sys.argv", ["mcp-gateway", "init", "--force"]):
            args = parse_args()
        assert args.command == "init"
        assert args.force is True


class TestRunLogs:
    """Tests for run_logs function."""

    @pytest.mark.asyncio
    async def test_logs_no_file(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test logs output when no log file exists."""
        from pmcp.cli import run_logs

        # Create args
        args = argparse.Namespace(
            command="logs",
            follow=False,
            tail=50,
            level=None,
            server=None,
        )

        # Patch LOG_FILE to non-existent path
        with patch("pmcp.cli.LOG_FILE", tmp_path / "nonexistent.log"):
            await run_logs(args)

        captured = capsys.readouterr()
        assert "No log file found" in captured.out

    @pytest.mark.asyncio
    async def test_logs_reads_file(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test logs reads existing log file."""
        from pmcp.cli import run_logs

        # Create test log file
        log_file = tmp_path / "test.log"
        log_file.write_text(
            "[2024-01-01T00:00:00] [INFO] Test message 1\n"
            "[2024-01-01T00:00:01] [INFO] Test message 2\n"
        )

        args = argparse.Namespace(
            command="logs",
            follow=False,
            tail=50,
            level=None,
            server=None,
        )

        with patch("pmcp.cli.LOG_FILE", log_file):
            await run_logs(args)

        captured = capsys.readouterr()
        assert "Test message 1" in captured.out
        assert "Test message 2" in captured.out

    @pytest.mark.asyncio
    async def test_logs_with_level_filter(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test logs filters by level."""
        from pmcp.cli import run_logs

        log_file = tmp_path / "test.log"
        log_file.write_text(
            "[2024-01-01T00:00:00] [INFO] Info message\n"
            "[2024-01-01T00:00:01] [ERROR] Error message\n"
            "[2024-01-01T00:00:02] [DEBUG] Debug message\n"
        )

        args = argparse.Namespace(
            command="logs",
            follow=False,
            tail=50,
            level="error",
            server=None,
        )

        with patch("pmcp.cli.LOG_FILE", log_file):
            await run_logs(args)

        captured = capsys.readouterr()
        assert "Error message" in captured.out
        assert "Info message" not in captured.out

    @pytest.mark.asyncio
    async def test_logs_with_server_filter(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test logs filters by server name."""
        from pmcp.cli import run_logs

        log_file = tmp_path / "test.log"
        log_file.write_text(
            "[2024-01-01T00:00:00] [INFO] [github] GitHub message\n"
            "[2024-01-01T00:00:01] [INFO] [playwright] Playwright message\n"
        )

        args = argparse.Namespace(
            command="logs",
            follow=False,
            tail=50,
            level=None,
            server="github",
        )

        with patch("pmcp.cli.LOG_FILE", log_file):
            await run_logs(args)

        captured = capsys.readouterr()
        assert "GitHub message" in captured.out
        assert "Playwright message" not in captured.out

    @pytest.mark.asyncio
    async def test_logs_with_tail_limit(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test logs respects tail limit."""
        from pmcp.cli import run_logs

        log_file = tmp_path / "test.log"
        lines = [f"[2024-01-01T00:00:{i:02d}] [INFO] Line {i}\n" for i in range(10)]
        log_file.write_text("".join(lines))

        args = argparse.Namespace(
            command="logs",
            follow=False,
            tail=3,
            level=None,
            server=None,
        )

        with patch("pmcp.cli.LOG_FILE", log_file):
            await run_logs(args)

        captured = capsys.readouterr()
        # Should only show last 3 lines
        assert "Line 7" in captured.out
        assert "Line 8" in captured.out
        assert "Line 9" in captured.out
        assert "Line 0" not in captured.out

    @staticmethod
    async def _logs(
        log_file: Path, *, tail: int = 50, level: str | None = None
    ) -> None:
        from pmcp.cli import run_logs

        args = argparse.Namespace(
            command="logs", follow=False, tail=tail, level=level, server=None
        )
        with patch("pmcp.cli.LOG_FILE", log_file):
            await run_logs(args)

    @pytest.mark.asyncio
    async def test_logs_reads_the_rotated_files_oldest_first(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Just after a rotation the current file holds almost nothing."""
        log_file = tmp_path / "gateway.log"
        for number in range(1, 6):
            (tmp_path / f"gateway.log.{number}").write_text(f"rotated {number}\n")
        log_file.write_text("current\n")

        await self._logs(log_file)
        assert capsys.readouterr().out.splitlines() == [
            "rotated 5",
            "rotated 4",
            "rotated 3",
            "rotated 2",
            "rotated 1",
            "current",
        ]

        await self._logs(log_file, tail=2)
        assert capsys.readouterr().out.splitlines() == ["rotated 1", "current"]

    @pytest.mark.asyncio
    async def test_logs_level_follows_a_record_across_a_rotation(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        log_file = tmp_path / "gateway.log"
        (tmp_path / "gateway.log.1").write_text(
            "[2024-01-01T00:00:00] [ERROR] loud\n[2024-01-01T00:00:01] [INFO] quiet\n"
        )
        log_file.write_text("continuation of quiet\n")

        await self._logs(log_file, level="error")

        assert capsys.readouterr().out.splitlines() == [
            "[2024-01-01T00:00:00] [ERROR] loud"
        ]

    @pytest.mark.parametrize("vanished", ["gateway.log.1", "gateway.log"])
    @pytest.mark.asyncio
    async def test_logs_skips_a_file_that_a_rotation_takes_away(
        self,
        vanished: str,
        capsys: pytest.CaptureFixture[str],
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
    ) -> None:
        """The file goes while the one before it is being opened."""
        from pmcp import cli

        names = ["gateway.log.2", "gateway.log.1", "gateway.log"]
        for name in names:
            (tmp_path / name).write_text(f"in {name}\n")

        def rotating_open(path: Path, *args: Any, **kwargs: Any) -> Any:
            if Path(path).name == "gateway.log.2":
                (tmp_path / vanished).unlink()
            return open(path, *args, **kwargs)

        monkeypatch.setattr(cli, "open", rotating_open, raising=False)

        await self._logs(tmp_path / "gateway.log")

        assert capsys.readouterr().out.splitlines() == [
            f"in {name}" for name in names if name != vanished
        ]

    @pytest.mark.asyncio
    async def test_logs_names_a_rotated_file_it_cannot_read(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """One unreadable old file does not hide the current log."""
        log_file = tmp_path / "gateway.log"
        (tmp_path / "gateway.log.1").mkdir()
        log_file.write_text("current\n")

        await self._logs(log_file)

        out, err = capsys.readouterr()
        assert out.splitlines() == ["current"]
        assert "gateway.log.1" in err

    @pytest.mark.parametrize(
        ("tail", "shown"),
        [(0, []), (1, ["c"]), (-1, ["b", "c"]), (-5, [])],
    )
    @pytest.mark.asyncio
    async def test_logs_tail_zero_and_negative(
        self,
        tail: int,
        shown: list[str],
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        """Zero shows nothing; a negative number leaves out that many of the
        first lines, as it always did."""
        log_file = tmp_path / "gateway.log"
        log_file.write_text("a\nb\nc\n")

        await self._logs(log_file, tail=tail)

        assert capsys.readouterr().out.splitlines() == shown

    @pytest.mark.parametrize("follow", [False, True], ids=["plain", "follow"])
    @pytest.mark.asyncio
    async def test_logs_shows_a_character_the_console_lacks(
        self, follow: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        """An undecodable byte is read as U+FFFD, which cp1252 cannot encode."""
        from pmcp import cli

        log_file = tmp_path / "gateway.log"
        log_file.write_bytes(b"before\nbroken \xff byte\nafter\n")
        raw = io.BytesIO()
        console = io.TextIOWrapper(raw, encoding="cp1252", newline="\n")
        monkeypatch.setattr("sys.stdout", console)
        monkeypatch.setattr(cli, "LOG_FILE", log_file)
        # The file is read as UTF-8 whatever this host's locale is.
        monkeypatch.setattr(
            cli,
            "open",
            lambda path, **kwargs: open(path, **{"encoding": "utf-8", **kwargs}),
            raising=False,
        )
        sleeps = 0

        async def sleep(_seconds: float) -> None:
            nonlocal sleeps
            sleeps += 1
            if sleeps > 1:
                raise KeyboardInterrupt
            with log_file.open("ab") as handle:
                handle.write(b"later \xff byte\nlast\n")

        monkeypatch.setattr(cli.asyncio, "sleep", sleep)

        await cli.run_logs(
            argparse.Namespace(
                command="logs", follow=follow, tail=50, level=None, server=None
            )
        )

        console.flush()
        lines = raw.getvalue().decode("cp1252").splitlines()
        assert lines[:3] == ["before", "broken \\ufffd byte", "after"]
        if follow:
            assert "later \\ufffd byte" in lines
            assert "last" in lines


class TestLogLevelVariable:
    """`PMCP_LOG_LEVEL` that names no level is reported, not silently `info`."""

    @staticmethod
    async def _start(
        monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str, *argv: str
    ) -> str:
        """The log file after `run_server` set up its logging."""
        from pmcp import cli

        def stop(_args: argparse.Namespace) -> None:
            raise SystemExit(0)

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("PMCP_LOG_LEVEL", value)
        monkeypatch.setattr(cli, "resolve_env_config_and_policy", stop)
        with patch("sys.argv", ["pmcp", *argv]):
            args = parse_args()
        with pytest.raises(SystemExit):
            await cli.run_server(args)
        return (tmp_path / ".pmcp/logs/gateway.log").read_text()

    @pytest.mark.parametrize(
        ("argv", "level"), [([], "INFO"), (["--debug"], "DEBUG")], ids=["env", "debug"]
    )
    @pytest.mark.asyncio
    async def test_an_unknown_level_is_warned_about_without_its_value(
        self,
        argv: list[str],
        level: str,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        log = await self._start(monkeypatch, tmp_path, "trace", *argv)

        out, err = capsys.readouterr()
        for text in (log, err):
            (line,) = [x for x in text.splitlines() if "PMCP_LOG_LEVEL" in x]
            assert "[WARNING]" in line
            for name in ("debug", "info", "warn", "warning", "error", "critical"):
                assert name in line
            assert line.endswith(f"Logging at {level}.")
        assert "trace" not in (log + out + err).lower()

    @pytest.mark.parametrize(
        "value", ["debug", "info", "warn", "warning", "error", "critical", "WaRn", ""]
    )
    @pytest.mark.asyncio
    async def test_a_known_or_empty_level_is_not_warned_about(
        self,
        value: str,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
    ) -> None:
        log = await self._start(monkeypatch, tmp_path, value)

        assert "PMCP_LOG_LEVEL" not in log + capsys.readouterr().err


class TestRunInit:
    """Tests for run_init function."""

    @pytest.mark.asyncio
    async def test_init_creates_config(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test init creates .mcp.json file."""
        from pmcp.cli import run_init

        args = argparse.Namespace(
            command="init",
            project=tmp_path,
            force=False,
        )

        # Mock user input to select no servers
        with patch("builtins.input", return_value=""):
            await run_init(args)

        config_file = tmp_path / ".mcp.json"
        assert config_file.exists()

    @pytest.mark.asyncio
    async def test_init_aborts_if_exists(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test init aborts if config already exists."""
        from pmcp.cli import run_init

        # Create existing config
        config_file = tmp_path / ".mcp.json"
        config_file.write_text('{"mcpServers": {}}')

        args = argparse.Namespace(
            command="init",
            project=tmp_path,
            force=False,
        )

        await run_init(args)

        captured = capsys.readouterr()
        assert "already exists" in captured.out

    @pytest.mark.asyncio
    async def test_init_force_overwrites(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Test init --force overwrites existing config."""
        from pmcp.cli import run_init

        # Create existing config
        config_file = tmp_path / ".mcp.json"
        config_file.write_text('{"mcpServers": {"old": {}}}')

        args = argparse.Namespace(
            command="init",
            project=tmp_path,
            force=True,
        )

        with patch("builtins.input", return_value=""):
            await run_init(args)

        # Config should be overwritten
        content = config_file.read_text()
        assert "old" not in content

    @pytest.mark.asyncio
    async def test_init_can_enable_browser_use(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Init prompt should allow enabling browser-use from manifest."""
        from pmcp.cli import run_init

        args = argparse.Namespace(
            command="init",
            project=tmp_path,
            force=False,
        )

        def _select_browser_use(prompt: str) -> str:
            if "Enable browser-use" in prompt:
                return "y"
            return ""

        with patch("builtins.input", side_effect=_select_browser_use):
            await run_init(args)

        content = (tmp_path / ".mcp.json").read_text()
        assert '"browser-use"' in content
        assert "browser-use[cli]" in content


class TestRunDoctor:
    """Tests for run_doctor function."""

    @pytest.fixture(autouse=True)
    def _no_real_gateway(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A reachable (patched) probe is followed by a /health read: never a
        gateway that happens to run on this host."""
        monkeypatch.setattr(
            "pmcp.cli.fetch_gateway_health", AsyncMock(return_value=None)
        )

    @pytest.mark.asyncio
    async def test_doctor_mode_conflict_exits(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Doctor should fail when service active with command mode config."""
        from pmcp.cli import run_doctor

        lock_file = tmp_path / ".pmcp" / "gateway.lock"
        lock_file.parent.mkdir(parents=True)
        lock_file.write_text("")

        args = argparse.Namespace(
            command="doctor", project=None, timeout=3.0, log_level="warn"
        )

        with patch("pmcp.cli.Path.home", return_value=tmp_path):
            with patch("pmcp.cli._is_pmcp_system_service_active", return_value=True):
                with patch(
                    "pmcp.cli._load_local_mcp_json",
                    return_value=(
                        tmp_path / ".mcp.json",
                        {"mcpServers": {"gateway": {"command": "pmcp", "args": []}}},
                    ),
                ):
                    with patch(
                        "pmcp.cli._probe_http_health",
                        new=AsyncMock(
                            return_value=(
                                True,
                                "http://127.0.0.1:3344/health reachable",
                            )
                        ),
                    ):
                        with pytest.raises(SystemExit) as exc_info:
                            await run_doctor(args)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "Use remote URL instead of command" in captured.out

    @pytest.mark.asyncio
    async def test_doctor_http_probe_reachable_reports_ok(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Doctor should report a named http check when /health is reachable."""
        from pmcp.cli import run_doctor

        args = argparse.Namespace(
            command="doctor", project=None, timeout=2.0, log_level="warn"
        )

        with patch("pmcp.cli.Path.home", return_value=tmp_path):
            with patch("pmcp.cli._is_pmcp_system_service_active", return_value=False):
                with patch(
                    "pmcp.cli._load_local_mcp_json",
                    return_value=(tmp_path / ".mcp.json", {"mcpServers": {}}),
                ):
                    with patch(
                        "pmcp.cli._probe_http_health",
                        new=AsyncMock(
                            return_value=(
                                True,
                                "http://127.0.0.1:3344/health reachable",
                            )
                        ),
                    ):
                        await run_doctor(args)

        captured = capsys.readouterr()
        assert "[OK] http:" in captured.out
        assert "/health" in captured.out

    @pytest.mark.asyncio
    async def test_doctor_http_probe_unreachable_warns_without_secret_leak(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Doctor should warn on HTTP reachability without leaking URL credentials."""
        from pmcp.cli import run_doctor

        args = argparse.Namespace(
            command="doctor", project=None, timeout=2.0, log_level="warn"
        )

        with patch.dict(
            "pmcp.cli.os.environ",
            {"PMCP_GATEWAY_URL": "http://user:secret-token@127.0.0.1:3344/mcp"},
        ):
            with patch("pmcp.cli.Path.home", return_value=tmp_path):
                with patch(
                    "pmcp.cli._is_pmcp_system_service_active", return_value=False
                ):
                    with patch(
                        "pmcp.cli._load_local_mcp_json",
                        return_value=(tmp_path / ".mcp.json", {"mcpServers": {}}),
                    ):
                        with patch(
                            "pmcp.cli._probe_http_health",
                            new=AsyncMock(
                                return_value=(
                                    False,
                                    "http://127.0.0.1:3344/health "
                                    "unreachable (ConnectError)",
                                )
                            ),
                        ):
                            await run_doctor(args)

        captured = capsys.readouterr()
        assert "[WARN] http:" in captured.out
        assert "http://127.0.0.1:3344/health" in captured.out
        assert "secret-token" not in captured.out
        assert "user:" not in captured.out

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "remote_type", ["remote", "sse", "http", "streamable-http"]
    )
    async def test_doctor_warns_on_missing_remote_header_env(
        self,
        capsys: pytest.CaptureFixture[str],
        tmp_path: Path,
        remote_type: str,
    ) -> None:
        """Doctor should warn when remote header interpolation is unresolved."""
        from pmcp.cli import run_doctor

        args = argparse.Namespace(
            command="doctor", project=None, timeout=2.0, log_level="warn"
        )

        with patch.dict("os.environ", {}, clear=True):
            with patch("pmcp.cli.Path.home", return_value=tmp_path):
                with patch("pmcp.env_store.Path.home", return_value=tmp_path):
                    with patch(
                        "pmcp.cli._is_pmcp_system_service_active",
                        return_value=False,
                    ):
                        with patch(
                            "pmcp.cli._load_local_mcp_json",
                            return_value=(
                                tmp_path / ".mcp.json",
                                {
                                    "mcpServers": {
                                        "remote-api": {
                                            "type": remote_type,
                                            "url": "https://example.com/sse",
                                            "headers": {
                                                "Authorization": "Bearer ${REMOTE_API_TOKEN}"
                                            },
                                        }
                                    }
                                },
                            ),
                        ):
                            with patch(
                                "pmcp.cli._probe_http_health",
                                new=AsyncMock(
                                    return_value=(
                                        True,
                                        "http://127.0.0.1:3344/health reachable",
                                    )
                                ),
                            ):
                                await run_doctor(args)

        captured = capsys.readouterr()
        assert "[WARN] remote:" in captured.out
        assert "auth=missing_auth" in captured.out
        assert "next=gateway.auth_connect(server_name='remote-api')" in captured.out
        assert "REMOTE_API_TOKEN" in captured.out

    @pytest.mark.asyncio
    async def test_doctor_accepts_remote_header_env_from_pmcp_env(
        self, capsys: pytest.CaptureFixture[str], tmp_path: Path
    ) -> None:
        """Doctor should accept ${VAR} headers resolved from user pmcp.env."""
        from pmcp.cli import run_doctor

        env_path = tmp_path / ".config" / "pmcp" / "pmcp.env"
        env_path.parent.mkdir(parents=True)
        env_path.write_text("REMOTE_API_TOKEN=test-token\n")

        args = argparse.Namespace(
            command="doctor", project=None, timeout=2.0, log_level="warn"
        )

        with patch.dict("os.environ", {}, clear=True):
            with patch("pmcp.cli.Path.home", return_value=tmp_path):
                with patch("pmcp.env_store.Path.home", return_value=tmp_path):
                    with patch(
                        "pmcp.cli._is_pmcp_system_service_active",
                        return_value=False,
                    ):
                        with patch(
                            "pmcp.cli._load_local_mcp_json",
                            return_value=(
                                tmp_path / ".mcp.json",
                                {
                                    "mcpServers": {
                                        "remote-api": {
                                            "type": "remote",
                                            "url": "https://example.com/sse",
                                            "headers": {
                                                "Authorization": "Bearer ${REMOTE_API_TOKEN}"
                                            },
                                        }
                                    }
                                },
                            ),
                        ):
                            with patch(
                                "pmcp.cli._probe_http_health",
                                new=AsyncMock(
                                    return_value=(
                                        True,
                                        "http://127.0.0.1:3344/health reachable",
                                    )
                                ),
                            ):
                                await run_doctor(args)

        captured = capsys.readouterr()
        assert "[WARN] remote:" not in captured.out
        assert (
            "[OK] remote: No remote downstream header issues detected." in captured.out
        )

    def test_doctor_metadata_url_diagnostics_use_public_auth_validation(
        self,
    ) -> None:
        from pmcp.cli_commands.doctor import collect_remote_header_diagnostics

        checks = collect_remote_header_diagnostics(
            {
                "mcpServers": {
                    "remote-api": {
                        "type": "remote",
                        "url": "https://example.com/sse",
                        "protected_resource_metadata_url": (
                            "http://auth.example/pr?session=secret-session"
                        ),
                        "authorization_server_metadata_url": (
                            "https://auth.example/as?ticket=secret-ticket"
                        ),
                    }
                }
            }
        )
        rendered = "\n".join(message for _, _, message in checks)

        assert "protected_resource_metadata_url" in rendered
        assert "authorization_server_metadata_url" in rendered
        assert "secret-session" not in rendered
        assert "secret-ticket" not in rendered
        assert "http://auth.example" in rendered
        assert "%5BREDACTED%5D" in rendered

    def test_doctor_remote_auth_diagnostics_do_not_print_header_values(self) -> None:
        from pmcp.cli_commands.doctor import collect_remote_header_diagnostics

        checks = collect_remote_header_diagnostics(
            {
                "mcpServers": {
                    "remote-api": {
                        "type": "streamable-http",
                        "url": "https://example.com/mcp",
                        "headers": {
                            "Authorization": "Bearer ${REMOTE_API_TOKEN}",
                            "X-Api-Key": "literal-secret-value",
                        },
                        "protected_resource_metadata_url": (
                            "https://auth.example/pr?ticket=secret-ticket"
                        ),
                    }
                }
            }
        )

        rendered = "\n".join(message for _, _, message in checks)
        assert "auth=missing_auth" in rendered
        assert "REMOTE_API_TOKEN" in rendered
        assert "literal-secret-value" not in rendered
        assert "secret-ticket" not in rendered
        assert "%5BREDACTED%5D" in rendered


class TestDoctorAndSecretsIntegration:
    """Integration-style tests for doctor/secrets parse and dispatch."""

    def test_parse_doctor_timeout_and_project(self, tmp_path: Path) -> None:
        """Doctor parser should accept timeout and project options."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "pmcp",
                    "doctor",
                    "--project",
                    str(tmp_path),
                    "--timeout",
                    "1.25",
                ],
            ):
                args = parse_args()

        assert args.command == "doctor"
        assert args.project == tmp_path
        assert args.timeout == 1.25

    def test_parse_secrets_sync_options(self, tmp_path: Path) -> None:
        """Secrets sync parser should bind scope and project options."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "pmcp",
                    "secrets",
                    "sync",
                    "--from-scope",
                    "project",
                    "--to-scope",
                    "user",
                    "--overwrite",
                    "--project",
                    str(tmp_path),
                ],
            ):
                args = parse_args()

        assert args.command == "secrets"
        assert args.secrets_command == "sync"
        assert args.from_scope == "project"
        assert args.to_scope == "user"
        assert args.overwrite is True
        assert args.project == tmp_path

    def test_parse_auth_connect_options(self) -> None:
        """Auth connect parser should bind auth options."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "pmcp",
                    "auth",
                    "connect",
                    "browser-use",
                    "--scope",
                    "user",
                    "--env-var",
                    "OPENAI_API_KEY",
                    "--no-provision",
                    "--json",
                ],
            ):
                args = parse_args()

        assert args.command == "auth"
        assert args.auth_command == "connect"
        assert args.server_name == "browser-use"
        assert args.scope == "user"
        assert args.env_var == "OPENAI_API_KEY"
        assert args.no_provision is True
        assert args.json is True

    def test_parse_auth_acknowledge_options(self) -> None:
        """Auth acknowledge parser should bind URL elicitation options."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "pmcp",
                    "auth",
                    "acknowledge",
                    "remote-auth",
                    "--elicitation-id",
                    "consent-1",
                    "--json",
                ],
            ):
                args = parse_args()

        assert args.command == "auth"
        assert args.auth_command == "acknowledge"
        assert args.server_name == "remote-auth"
        assert args.elicitation_id == "consent-1"
        assert args.json is True

    def test_parse_auth_acknowledge_rejects_credential(self) -> None:
        """URL-mode acknowledgement should not accept credential input."""
        with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
            with patch(
                "sys.argv",
                [
                    "pmcp",
                    "auth",
                    "acknowledge",
                    "remote-auth",
                    "--elicitation-id",
                    "consent-1",
                    "--credential",
                    "oauth-code-secret",
                ],
            ):
                with pytest.raises(SystemExit):
                    parse_args()

    @pytest.mark.asyncio
    async def test_async_main_dispatches_doctor(self) -> None:
        """async_main should invoke doctor runner for doctor command."""
        args = argparse.Namespace(command="doctor")

        with patch("pmcp.cli.run_doctor", new=AsyncMock()) as mock_run_doctor:
            await async_main(args)

        mock_run_doctor.assert_awaited_once_with(args)

    @pytest.mark.asyncio
    async def test_async_main_dispatches_secrets_set_and_prints_json(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """async_main should invoke secrets.set and print returned JSON."""
        args = argparse.Namespace(command="secrets", secrets_command="set")
        payload = {"ok": True, "command": "secrets.set", "scope": "project"}

        with patch(
            "pmcp.cli.run_secrets_set", new=AsyncMock(return_value=payload)
        ) as mock_set:
            await async_main(args)

        mock_set.assert_awaited_once_with(args)
        output = capsys.readouterr().out
        assert '"command": "secrets.set"' in output
        assert '"ok": true' in output

    @pytest.mark.asyncio
    async def test_async_main_dispatches_auth_connect(self) -> None:
        """async_main should invoke auth connect runner."""
        args = argparse.Namespace(command="auth", auth_command="connect")

        with patch("pmcp.cli.run_auth_connect", new=AsyncMock()) as mock_auth:
            await async_main(args)

        mock_auth.assert_awaited_once_with(args)

    @pytest.mark.asyncio
    async def test_async_main_dispatches_auth_acknowledge(self) -> None:
        """async_main should invoke auth acknowledge runner."""
        args = argparse.Namespace(command="auth", auth_command="acknowledge")

        with patch("pmcp.cli.run_auth_acknowledge", new=AsyncMock()) as mock_auth:
            await async_main(args)

        mock_auth.assert_awaited_once_with(args)

    @pytest.mark.asyncio
    async def test_async_main_dispatches_update(self) -> None:
        """async_main should invoke update runner."""
        args = argparse.Namespace(command="update")

        with patch("pmcp.cli.run_update", new=AsyncMock()) as mock_update:
            await async_main(args)

        mock_update.assert_awaited_once_with(args)


class TestGatewayCliRemoteConfig:
    """Tests for CLI commands that talk to the running PMCP gateway."""

    def test_get_gateway_url_prefers_new_env_var(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PMCP_GATEWAY_URL should override the legacy SSE alias."""
        from pmcp.cli import _get_gateway_url

        monkeypatch.setenv("PMCP_STATUS_SSE_URL", "http://legacy.example/mcp")
        monkeypatch.setenv("PMCP_GATEWAY_URL", "http://gateway.example/mcp")

        assert _get_gateway_url() == "http://gateway.example/mcp"

    def test_get_gateway_health_url_derives_health_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """HTTP doctor should probe /health derived from PMCP_GATEWAY_URL."""
        from pmcp.cli import _get_gateway_health_url

        monkeypatch.setenv("PMCP_GATEWAY_URL", "http://gateway.example:3344/mcp")

        assert _get_gateway_health_url() == "http://gateway.example:3344/health"

    def test_redact_url_credentials_hides_userinfo(self) -> None:
        """Printed diagnostics should not reveal URL credentials."""
        from pmcp.cli import _redact_url_credentials

        url = _redact_url_credentials("http://user:secret@gateway.example:3344/health")

        assert url == "http://gateway.example:3344/health"
        assert "secret" not in url

    def test_redact_url_credentials_hides_auth_query_keys(self) -> None:
        """Printed diagnostics should not reveal URL-mode auth query values."""
        from pmcp.cli import _redact_url_credentials

        url = _redact_url_credentials(
            "https://auth.example/cb?session=s1&sid=s2&jwt=j1"
            "&assertion=a1&saml=saml1&ticket=t1#frag"
        )

        for leaked in ["s1", "s2", "j1", "a1", "saml1", "t1", "frag"]:
            assert leaked not in url

    @pytest.mark.parametrize(
        ("configured", "shown"),
        [
            ("http://h.invalid:3344/mcp", "http://h.invalid:3344/mcp"),
            ("http://userpart:passpart@h.invalid:1/mcp", "http://h.invalid:1/mcp"),
            ("http://h.invalid:1/mcp?k=querypart#fragpart", "http://h.invalid:1/mcp"),
            ("http://h.invalid:1", "http://h.invalid:1"),
            # A path other than the gateway's own can hold a token.
            ("http://h.invalid:1/pathpart/mcp", "http://h.invalid:1, path not shown"),
            # A login encoded as it should be, and an encoded "@" after the host.
            ("http://user%40corp:pass%3Aw@gw:1/mcp", "http://gw:1/mcp"),
            ("http://h.invalid/mcp?user=a%40b.c", "http://h.invalid/mcp"),
            ("http://localhost:1/mcp?user=a%40b.c", "http://localhost:1/mcp"),
            ("http://127.0.0.1:1/mcp?user=a%40b.c", "http://127.0.0.1:1/mcp"),
            ("http://[::1]:1/mcp?user=a%40b.c", "http://[::1]:1/mcp"),
            ("http://gateway:3344/mcp?user=a%40b.c", "http://gateway:3344/mcp"),
            (
                "http://gateway:3344/t/a%40b.c/mcp",
                "http://gateway:3344, path not shown",
            ),
            # An unescaped "/", "#" or "?" in a login: what a parser takes for
            # the host is part of the credential.
            ("http://userpart/passpart@realhost:3344/mcp", None),
            ("http://userpart:12#passpart@realhost:3344/mcp", None),
            ("http://userpart:12?passpart@realhost:3344/mcp", None),
            # The "@" before the host is encoded, once or twice.
            ("http://userpart%3Apasspart%40realhost/mcp", None),
            ("http://userpart%3apasspart%2540realhost:3344/mcp", None),
            ("http://userpart%3A12/passpart/mcp", None),
        ],
    )
    @pytest.mark.asyncio
    async def test_status_prints_no_credential_from_the_gateway_url(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        configured: str,
        shown: str | None,
    ) -> None:
        from pmcp import cli

        monkeypatch.setenv("PMCP_GATEWAY_URL", configured)
        monkeypatch.setattr(
            cli, "_query_running_gateway_status", AsyncMock(return_value={})
        )
        monkeypatch.setattr(cli, "setup_logging", lambda *_a, **_k: None)
        monkeypatch.setattr(cli, "resolve_env_config_and_policy", lambda _args: None)
        await cli.run_status(
            argparse.Namespace(
                log_level="warn",
                policy=None,
                project=None,
                server=None,
                json=False,
                pending=False,
                verbose=False,
            )
        )

        out = capsys.readouterr().out
        (line,) = [x for x in out.splitlines() if x.startswith("PMCP Gateway:")]
        if shown is not None:
            assert line == f"PMCP Gateway: reachable ({shown})"
        else:
            assert "PMCP_GATEWAY_URL" in line and "%40" in line
        for part in ("userpart", "pass", "querypart", "fragpart", "pathpart"):
            assert part not in line
        assert "realhost" not in line

    def test_sanitize_cli_payload_redacts_live_status_strings(self) -> None:
        from pmcp.cli import _sanitize_cli_payload

        jwt = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiJzZWNyZXQifQ.N2QwODhmM2I4OTc1"

        payload = _sanitize_cli_payload(
            {
                "servers": [
                    {
                        "error": (
                            "Authorization: Bearer bearer-secret "
                            "https://user:pass@example.test/cb?ticket=ticket-secret "
                            f"{jwt}"
                        )
                    }
                ]
            }
        )
        rendered = json.dumps(payload)

        for leaked in ["bearer-secret", "user:pass", "ticket-secret", jwt]:
            assert leaked not in rendered

    @pytest.mark.asyncio
    async def test_run_update_exits_when_gateway_connect_fails(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """run_update should stop before tool calls when the gateway is unreachable."""
        from pmcp.cli import run_update

        args = argparse.Namespace(
            command="update",
            server="context7",
            all=False,
            json=False,
            policy=None,
            log_level="warn",
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=["Failed to connect to pmcp-gateway: boom"]),
        ) as mock_connect_all:
            with patch(
                "pmcp.client.manager.ClientManager.call_tool", new=AsyncMock()
            ) as mock_call_tool:
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    with pytest.raises(SystemExit) as exc_info:
                        await run_update(args)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "cannot reach PMCP gateway" in captured.err
        gateway_config = mock_connect_all.await_args.args[0][0]
        assert gateway_config.config.type == "streamable-http"
        mock_call_tool.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_query_running_gateway_status_returns_none_on_connect_failure(
        self,
    ) -> None:
        """Live status query failures should preserve static-config fallback."""
        from pmcp.cli import _query_running_gateway_status

        class Policy:
            def get_max_tools_per_server(self) -> int:
                return 100

        args = argparse.Namespace(server=None, pending=False)

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=["Failed to connect to pmcp-gateway: boom"]),
        ) as mock_connect_all:
            with patch(
                "pmcp.client.manager.ClientManager.call_tool", new=AsyncMock()
            ) as mock_call_tool:
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    result = await _query_running_gateway_status(args, Policy())

        assert result is None
        gateway_config = mock_connect_all.await_args.args[0][0]
        assert gateway_config.config.type == "streamable-http"
        mock_call_tool.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_auth_connect_exits_when_gateway_connect_fails(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """auth connect should use streamable HTTP and stop on connect errors."""
        from pmcp.cli import run_auth_connect

        args = argparse.Namespace(
            command="auth",
            auth_command="connect",
            server_name="browser-use",
            credential=None,
            policy=None,
            log_level="warn",
            json=False,
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=["Failed to connect to pmcp-gateway: boom"]),
        ) as mock_connect_all:
            with patch(
                "pmcp.client.manager.ClientManager.call_tool", new=AsyncMock()
            ) as mock_call_tool:
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    with pytest.raises(SystemExit) as exc_info:
                        await run_auth_connect(args)

        assert exc_info.value.code == 1
        captured = capsys.readouterr()
        assert "cannot reach PMCP gateway" in captured.err
        gateway_config = mock_connect_all.await_args.args[0][0]
        assert gateway_config.config.type == "streamable-http"
        mock_call_tool.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_run_auth_connect_url_elicitation_prints_without_acknowledging(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_auth_connect

        args = argparse.Namespace(
            command="auth",
            auth_command="connect",
            server_name="remote-auth",
            credential=None,
            env_var=None,
            scope="user",
            no_provision=False,
            policy=None,
            log_level="warn",
            json=False,
        )
        provision_payload = {
            "ok": False,
            "server": "remote-auth",
            "message": "URL-mode elicitation required.",
            "auth_required": True,
            "auth_state": "elicitation_required",
            "url_elicitations": [
                {
                    "elicitation_id": "consent-1",
                    "url": "https://auth.example/consent?code=%5BREDACTED%5D",
                    "next_step": "call gateway.auth_connect consent_acknowledged=true",
                }
            ],
        }
        call_tool = AsyncMock(
            return_value={
                "content": [{"type": "text", "text": json.dumps(provision_payload)}]
            }
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=[]),
        ):
            with patch("pmcp.client.manager.ClientManager.call_tool", new=call_tool):
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    await run_auth_connect(args)

        captured = capsys.readouterr()
        assert "https://auth.example/consent" in captured.out
        assert "consent-1" in captured.out
        assert "consent_acknowledged=true" in captured.out
        assert call_tool.await_count == 1
        assert call_tool.await_args.args[0] == "pmcp-gateway::gateway.provision"

    @pytest.mark.asyncio
    async def test_run_auth_connect_url_elicitation_json_has_no_auth_result(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_auth_connect

        args = argparse.Namespace(
            command="auth",
            auth_command="connect",
            server_name="remote-auth",
            credential=None,
            env_var=None,
            scope="user",
            no_provision=False,
            policy=None,
            log_level="warn",
            json=True,
        )
        provision_payload = {
            "ok": False,
            "server": "remote-auth",
            "auth_required": True,
            "auth_state": "elicitation_required",
            "url_elicitations": [
                {
                    "elicitation_id": "consent-1",
                    "url": "https://auth.example/consent?code=%5BREDACTED%5D",
                }
            ],
        }
        call_tool = AsyncMock(
            return_value={
                "content": [{"type": "text", "text": json.dumps(provision_payload)}]
            }
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=[]),
        ):
            with patch("pmcp.client.manager.ClientManager.call_tool", new=call_tool):
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    await run_auth_connect(args)

        payload = json.loads(capsys.readouterr().out)
        assert (
            payload["provision"]["url_elicitations"][0]["elicitation_id"] == "consent-1"
        )
        assert "auth" not in payload
        assert call_tool.await_count == 1

    @pytest.mark.asyncio
    async def test_run_auth_acknowledge_calls_gateway_auth_connect_text(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_auth_acknowledge

        args = argparse.Namespace(
            command="auth",
            auth_command="acknowledge",
            server_name="remote-auth",
            elicitation_id="consent-1",
            elicitation_url="https://auth.example/consent?code=%5BREDACTED%5D",
            policy=None,
            log_level="warn",
            json=False,
        )
        auth_payload = {
            "ok": True,
            "server": "remote-auth",
            "message": "Recorded URL-mode elicitation acknowledgement.",
            "next_step": "Retry gateway.provision(server_name='remote-auth')",
            "url_elicitation": {
                "elicitation_id": "consent-1",
                "url": "https://auth.example/consent?code=%5BREDACTED%5D",
            },
        }
        call_tool = AsyncMock(
            return_value={
                "content": [{"type": "text", "text": json.dumps(auth_payload)}]
            }
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=[]),
        ):
            with patch("pmcp.client.manager.ClientManager.call_tool", new=call_tool):
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    await run_auth_acknowledge(args)

        call_args = call_tool.await_args.args
        assert call_args[0] == "pmcp-gateway::gateway.auth_connect"
        assert call_args[1]["auth_mode"] == "url_elicitation"
        assert call_args[1]["elicitation_id"] == "consent-1"
        assert call_args[1]["consent_acknowledged"] is True
        captured = capsys.readouterr()
        assert "acknowledgement" in captured.out

    @pytest.mark.asyncio
    async def test_run_auth_acknowledge_json_outputs_auth_result(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        from pmcp.cli import run_auth_acknowledge

        args = argparse.Namespace(
            command="auth",
            auth_command="acknowledge",
            server_name="remote-auth",
            elicitation_id="consent-1",
            elicitation_url=None,
            policy=None,
            log_level="warn",
            json=True,
        )
        auth_payload = {
            "ok": False,
            "server": "remote-auth",
            "message": "consent_acknowledged=true required",
            "auth_state": "elicitation_required",
        }
        call_tool = AsyncMock(
            return_value={
                "content": [{"type": "text", "text": json.dumps(auth_payload)}]
            }
        )

        with patch(
            "pmcp.client.manager.ClientManager.connect_all",
            new=AsyncMock(return_value=[]),
        ):
            with patch("pmcp.client.manager.ClientManager.call_tool", new=call_tool):
                with patch(
                    "pmcp.client.manager.ClientManager.disconnect_all",
                    new=AsyncMock(),
                ):
                    await run_auth_acknowledge(args)

        payload = json.loads(capsys.readouterr().out)
        assert payload["auth"]["auth_state"] == "elicitation_required"


class TestRunStatusWithData:
    """Tests for run_status with actual server data."""

    @pytest.fixture
    def mock_server_status(self) -> object:
        """Create mock server status."""
        from pmcp.types import ServerStatus, ServerStatusEnum

        return ServerStatus(
            name="test-server",
            status=ServerStatusEnum.ONLINE,
            tool_count=5,
            resource_count=2,
            prompt_count=1,
        )

    @pytest.mark.asyncio
    async def test_status_shows_servers(
        self,
        capsys: pytest.CaptureFixture[str],
        mock_server_status: object,
    ) -> None:
        """Test status shows server information."""
        from pmcp.cli import run_status

        args = argparse.Namespace(
            command="status",
            json=False,
            server=None,
            pending=False,
            verbose=False,
            project=None,
            config=None,
            policy=None,
            log_level="warn",
        )

        with patch("pmcp.config.loader.load_configs", return_value=[]):
            with patch(
                "pmcp.client.ClientManager.get_all_server_statuses",
                return_value=[mock_server_status],
            ):
                with patch(
                    "pmcp.client.ClientManager.connect_all",
                    return_value=[],
                ):
                    await run_status(args)

        captured = capsys.readouterr()
        assert "test-server" in captured.out or "No MCP servers" in captured.out

    @pytest.mark.asyncio
    async def test_status_json_with_data(
        self,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Test status JSON output includes server data."""
        import json

        from pmcp.cli import run_status

        args = argparse.Namespace(
            command="status",
            json=True,
            server=None,
            pending=False,
            verbose=False,
            project=None,
            config=None,
            policy=None,
            log_level="warn",
        )

        with patch(
            "pmcp.cli._query_running_gateway_status", new=AsyncMock(return_value=None)
        ):
            with patch("pmcp.config.loader.load_configs", return_value=[]):
                await run_status(args)

        captured = capsys.readouterr()
        output = json.loads(captured.out)
        assert "servers" in output
        assert "tools" in output or "total_tools" in output


class TestCheckVersionsIdentityGate:
    """`pmcp refresh --check-versions` end to end (EC-UPDPATH-6).

    Two defects meet here. `run_refresh` computes
    `cache_path = get_cache_path(args.cache_dir)` and then calls
    `check_staleness()` with no arguments, so `--cache-dir X` silently inspects
    the DEFAULT cache instead of `X`. And `check_staleness` compares versions
    only, so a cache for one package against a config for another at the same
    version prints "All cached descriptions are up to date."

    The cache path is deliberately NOT monkeypatched -- pointing the CLI at a
    fixture cache through its own flag is the whole point of the test, and a
    test that reached past the CLI to patch it would be a unit test dressed as
    a CLI test. `get_package_version` is patched because it shells out to the
    network; `load_manifest` is patched so the assertion does not depend on
    whichever manifest overlays happen to exist on the host.
    """

    @staticmethod
    def _manifest() -> Manifest:
        return Manifest(
            version="1.0",
            cli_alternatives={},
            servers={
                "srv": ServerConfig(
                    name="srv",
                    description="",
                    keywords=[],
                    install={},
                    command="npx",
                    args=["-y", "new-pkg"],
                )
            },
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )

    @staticmethod
    def _write_cache(cache_dir: Path) -> None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "descriptions.yaml").write_text(
            yaml.safe_dump(
                {
                    "generated_at": "2025-01-01T00:00:00Z",
                    "gateway_version": "1.0.0",
                    "servers": {
                        "srv": {
                            "package": "old-pkg",
                            "package_type": "npm",
                            "version": "1.0.0",
                            "generated_at": "2025-01-01T00:00:00Z",
                            "capability_summary": "stale old-pkg summary",
                            "tools": [],
                        }
                    },
                }
            )
        )

    @pytest.mark.asyncio
    async def test_check_versions_reads_the_requested_cache_dir(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        # chdir so the DEFAULT cache location resolves under an empty tmp dir:
        # without this the pre-fix read could find a real cache in the repo.
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "fixture-cache"
        self._write_cache(cache_dir)

        with patch(
            "sys.argv",
            [
                "pmcp",
                "refresh",
                "--check-versions",
                "--cache-dir",
                str(cache_dir),
            ],
        ):
            args = parse_args()

        with patch(
            "pmcp.manifest.refresher.load_manifest", return_value=self._manifest()
        ):
            with patch(
                "pmcp.manifest.refresher.get_package_version",
                new=AsyncMock(return_value=("1.0.0", "npm")),
            ):
                await async_main(args)

        out = capsys.readouterr().out
        assert "All cached descriptions are up to date." not in out, (
            "--check-versions inspected the default cache instead of "
            "--cache-dir, so the fixture cache was never read"
        )

    @pytest.mark.asyncio
    async def test_check_versions_does_not_report_up_to_date_across_a_swap(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "fixture-cache"
        self._write_cache(cache_dir)

        with patch(
            "sys.argv",
            [
                "pmcp",
                "refresh",
                "--check-versions",
                "--cache-dir",
                str(cache_dir),
            ],
        ):
            args = parse_args()

        with patch(
            "pmcp.manifest.refresher.load_manifest", return_value=self._manifest()
        ):
            with patch(
                "pmcp.manifest.refresher.get_package_version",
                new=AsyncMock(return_value=("1.0.0", "npm")),
            ):
                await async_main(args)

        out = capsys.readouterr().out
        assert "srv" in out, (
            "a cache for old-pkg against a config for new-pkg was not "
            f"reported at all (output: {out!r})"
        )
        # Presence alone is not enough: BOTH report groups contain the server
        # name, so `"srv" in out` passes whichever group it lands in. A
        # classifiable identity mismatch at an equal version is ACTIONABLE --
        # `--force` regenerates it -- so it belongs in the stale group WITH the
        # remedy, not in the "could not confirm" group where the remedy is
        # deliberately withheld. Verified by mutation: routing an equal-version
        # pair into the unverifiable group leaves the whole suite green without
        # these two assertions (ah board review, correctness seat).
        assert "srv: 1.0.0 -> 1.0.0" in out, (
            "an identity mismatch at an equal version must be reported in the "
            f"stale group with its versions (output: {out!r})"
        )
        assert "pmcp refresh --force" in out, (
            "the stale group must keep the remedy that actually settles it "
            f"(output: {out!r})"
        )


class TestCheckVersionsUnverifiableDisplay:
    """`pmcp refresh --check-versions` splits its report in two (EC-UPDPATH-7).

    `check_staleness` returns one dict, but it holds two different things to
    say to an operator. A server with a real newer version is actionable:
    `pmcp refresh --force` settles it. A server whose latest version came back
    `"unknown"` is not: for `node /opt/srv.js` there is no package to look up,
    so the identity can never be confirmed, and the entry would be listed as
    stale on every run forever under a remedy that cannot settle it.

    The dict is the contract and it is correct -- the fix is at the point of
    display, so these drive `async_main` end to end rather than asserting on
    `check_staleness`. Fixtures follow `TestCheckVersionsIdentityGate`:
    `load_manifest` is patched so the assertions do not depend on whichever
    manifest overlays exist on the host, and `get_package_version` is patched
    because it shells out to the network.
    """

    NEWER_HEADING = "servers with newer versions"
    FORCE_FOOTER = "refresh --force"
    UNVERIFIABLE_HEADING = "could not be confirmed"

    @pytest.fixture(autouse=True)
    def _pin_the_npm_identity_path(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Make npm identity independent of what the host's `/tmp` contains.

        Consiliency/pmcp#195. `detect_package_type` now asks npm's own parser,
        and one of its refusal gates is npm's own local-prefix rule: walking up
        from the effective cwd, a `package.json` or `node_modules` in ANY
        ancestor means a project `.npmrc` (or a local bin) can redirect
        resolution, so identity refuses. These tests `chdir` into `tmp_path`,
        which pytest puts under `/tmp` -- and a stray `/tmp/package.json`, which
        this suite does not control, silently flips `npx -y some-pkg` from
        resolving to refusing and moves `pkg` from the stale group to the
        unverifiable one.

        The subject of this class is the DISPLAY split, not npm identity, so the
        identity path is pinned to the node-less tables. The resolver path is
        covered where it belongs, in `tests/test_version_checker.py`, which runs
        from the repository root.
        """

        class _NodeLess:
            def resolve(
                self, command: str, args: list[str], env: object, cwd: str | None
            ) -> NpmResolution:
                return NpmResolution(
                    status="UNAVAILABLE", reason="test: node-less host"
                )

        monkeypatch.setattr(version_checker, "get_resolver", lambda: _NodeLess())

    @staticmethod
    def _manifest(*names: str) -> Manifest:
        """A manifest of *names* drawn from a fixed two-server cast.

        `pkg` is classifiable (npx -> npm) and gets a real version back.
        `local` is not: `node` classifies as `("unknown", None)`, which is the
        whole subject of these tests.
        """
        cast = {
            "pkg": ServerConfig(
                name="pkg",
                description="",
                keywords=[],
                install={},
                command="npx",
                args=["-y", "some-pkg"],
            ),
            "local": ServerConfig(
                name="local",
                description="",
                keywords=[],
                install={},
                command="node",
                args=["/opt/srv.js"],
            ),
        }
        return Manifest(
            version="1.0",
            cli_alternatives={},
            servers={name: cast[name] for name in names},
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )

    @staticmethod
    def _write_cache(cache_dir: Path, **entries: str) -> None:
        """Write a descriptions cache of *name*`=`*cached_version* entries.

        Each entry records the package the server is configured with, so the
        identity gate is satisfied for `pkg` and the version comparison alone
        decides staleness. `local` records the `"{command} {args}"` fallback
        that `refresh_server` writes for an unclassifiable server, with the
        `"unknown"` type that makes its identity permanently unconfirmable.
        """
        packages = {
            "pkg": ("some-pkg", "npm"),
            "local": ("node /opt/srv.js", "unknown"),
        }
        cache_dir.mkdir(parents=True, exist_ok=True)
        (cache_dir / "descriptions.yaml").write_text(
            yaml.safe_dump(
                {
                    "generated_at": "2025-01-01T00:00:00Z",
                    "gateway_version": "1.0.0",
                    "servers": {
                        name: {
                            "package": packages[name][0],
                            "package_type": packages[name][1],
                            "version": version,
                            "generated_at": "2025-01-01T00:00:00Z",
                            "capability_summary": f"{name} summary",
                            "tools": [],
                        }
                        for name, version in entries.items()
                    },
                }
            )
        )

    @staticmethod
    async def _fake_version(
        command: str,
        args: list[str],
        env: object = None,
        cwd: str | None = None,
        timeout: float = 10.0,
    ) -> tuple[str | None, str]:
        """Stand in for the network: npm resolves, anything else does not."""
        if command == "npx":
            return ("2.0.0", "npm")
        return (None, "unknown")

    async def _run(self, cache_dir: Path, *names: str) -> None:
        with patch(
            "sys.argv",
            [
                "pmcp",
                "refresh",
                "--check-versions",
                "--cache-dir",
                str(cache_dir),
            ],
        ):
            args = parse_args()

        with patch(
            "pmcp.manifest.refresher.load_manifest",
            return_value=self._manifest(*names),
        ):
            with patch(
                "pmcp.manifest.refresher.get_package_version",
                new=AsyncMock(side_effect=self._fake_version),
            ):
                await async_main(args)

    @pytest.mark.asyncio
    async def test_unverifiable_only_is_not_offered_the_force_remedy(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The permanent-false-alarm case: report it, but do not prescribe.

        `pmcp refresh --force` cannot settle this entry -- the next check still
        cannot confirm the package -- so printing that footer sends an operator
        after a fix that will not hold.
        """
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "cache"
        self._write_cache(cache_dir, local="1.0.0")

        await self._run(cache_dir, "local")

        out = capsys.readouterr().out
        assert self.UNVERIFIABLE_HEADING in out, (
            f"an unconfirmable server was not reported separately: {out!r}"
        )
        assert "local" in out
        assert self.FORCE_FOOTER not in out, (
            "an unconfirmable server was offered --force, which cannot settle "
            f"it: {out!r}"
        )
        assert self.NEWER_HEADING not in out, (
            f"an unconfirmable server was reported as out of date: {out!r}"
        )

    @pytest.mark.asyncio
    async def test_genuinely_stale_still_prints_the_old_report(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """A real newer version is actionable and keeps its remedy verbatim."""
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "cache"
        self._write_cache(cache_dir, pkg="1.0.0")

        await self._run(cache_dir, "pkg")

        out = capsys.readouterr().out
        assert "Found 1 servers with newer versions:" in out, out
        assert "pkg: 1.0.0 -> 2.0.0" in out, out
        assert "Run 'pmcp refresh --force' to update." in out, out
        assert self.UNVERIFIABLE_HEADING not in out, (
            f"a genuinely stale server was reported as unconfirmable: {out!r}"
        )

    @pytest.mark.asyncio
    async def test_mixed_result_sorts_each_server_into_its_own_group(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """Membership, not mere presence -- both names print either way.

        The footer is asserted to appear once and to fall in the stale section,
        because a footer trailing the whole report reads as a remedy for the
        unconfirmable servers too.
        """
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "cache"
        self._write_cache(cache_dir, pkg="1.0.0", local="1.0.0")

        await self._run(cache_dir, "pkg", "local")

        out = capsys.readouterr().out
        assert self.UNVERIFIABLE_HEADING in out, out
        stale_section, _, unverifiable_section = out.partition(
            self.UNVERIFIABLE_HEADING
        )
        assert "pkg: 1.0.0 -> 2.0.0" in stale_section, (
            f"the genuinely stale server was not in the stale group: {out!r}"
        )
        assert "local" in unverifiable_section, (
            f"the unconfirmable server was not in its own group: {out!r}"
        )
        assert "local" not in stale_section, (
            f"the unconfirmable server was also reported as stale: {out!r}"
        )
        assert out.count(self.FORCE_FOOTER) == 1, out
        assert self.FORCE_FOOTER in stale_section, (
            "the --force footer trails the unconfirmable group, so it reads as "
            f"a remedy for it: {out!r}"
        )

    @pytest.mark.asyncio
    async def test_nothing_to_report_is_unchanged(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
    ) -> None:
        """The all-clear line is what operators grep for; leave it alone."""
        monkeypatch.chdir(tmp_path)
        cache_dir = tmp_path / "cache"
        self._write_cache(cache_dir, pkg="2.0.0")

        await self._run(cache_dir, "pkg")

        out = capsys.readouterr().out
        assert "All cached descriptions are up to date." in out, out
        assert self.UNVERIFIABLE_HEADING not in out, out
        assert self.FORCE_FOOTER not in out, out


# --- #211: the CLI must not present a relayed URL as one pmcp checked -------


async def _run_cli_auth(
    func_name: str, args: argparse.Namespace, payload: dict
) -> None:
    from pmcp import cli as cli_module

    call_tool = AsyncMock(
        return_value={"content": [{"type": "text", "text": json.dumps(payload)}]}
    )
    with patch(
        "pmcp.client.manager.ClientManager.connect_all", new=AsyncMock(return_value=[])
    ):
        with patch("pmcp.client.manager.ClientManager.call_tool", new=call_tool):
            with patch(
                "pmcp.client.manager.ClientManager.disconnect_all", new=AsyncMock()
            ):
                await getattr(cli_module, func_name)(args)


def _connect_args(as_json: bool) -> argparse.Namespace:
    return argparse.Namespace(
        command="auth",
        auth_command="connect",
        server_name="remote-auth",
        credential=None,
        env_var=None,
        scope="user",
        no_provision=False,
        policy=None,
        log_level="warn",
        json=as_json,
    )


def _provision_payload(url: str, *, url_verified: bool) -> dict:
    next_step = (
        "Open the URL out of band, complete consent."
        if url_verified
        else (
            "PMCP has not verified where this URL points -- it checks the URL's "
            "form and rejects private address literals, but it does not resolve "
            "host names. Confirm the destination yourself before opening it. "
            "Once confirmed, open the URL out of band, complete consent."
        )
    )
    return {
        "ok": False,
        "server": "remote-auth",
        "message": "URL-mode elicitation required.",
        "auth_required": True,
        "auth_state": "elicitation_required",
        "next_step": next_step,
        "url_elicitations": [
            {
                "elicitation_id": "consent-1",
                "url": url,
                "url_verified": url_verified,
                "next_step": next_step,
            }
        ],
    }


@pytest.mark.asyncio
async def test_cli_marks_an_unverified_elicitation_url_in_human_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Both halves of the operator-facing surface, asserted on emitted text.

    The URL line carries its own qualifier rather than relying on `next_step`
    alone, so a later edit to the instruction cannot silently un-qualify the URL
    an operator is looking at.
    """
    await _run_cli_auth(
        "run_auth_connect",
        _connect_args(as_json=False),
        _provision_payload("https://auth.vendor.com/consent", url_verified=False),
    )

    out = capsys.readouterr().out
    assert "https://auth.vendor.com/consent" in out
    assert "(destination not verified by pmcp)" in out
    assert "not verified where this URL points" in out


@pytest.mark.asyncio
async def test_cli_json_output_carries_the_unverified_signal_and_text(
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _run_cli_auth(
        "run_auth_connect",
        _connect_args(as_json=True),
        _provision_payload("https://auth.vendor.com/consent", url_verified=False),
    )

    out = capsys.readouterr().out
    payload = json.loads(out)["provision"]
    assert payload["url_elicitations"][0]["url_verified"] is False
    assert "not verified where this URL points" in payload["next_step"]


@pytest.mark.asyncio
async def test_cli_does_not_qualify_a_verified_elicitation_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    await _run_cli_auth(
        "run_auth_connect",
        _connect_args(as_json=False),
        _provision_payload("https://93.184.216.34/consent", url_verified=True),
    )

    out = capsys.readouterr().out
    assert "https://93.184.216.34/consent" in out
    assert "not verified" not in out


@pytest.mark.asyncio
async def test_cli_treats_a_missing_url_verified_field_as_unverified(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """An older gateway that omits the field must not read as a clean bill."""
    payload = _provision_payload("https://auth.vendor.com/consent", url_verified=False)
    del payload["url_elicitations"][0]["url_verified"]

    await _run_cli_auth("run_auth_connect", _connect_args(as_json=False), payload)

    assert "(destination not verified by pmcp)" in capsys.readouterr().out


@pytest.mark.asyncio
async def test_cli_acknowledge_qualifies_without_blaming_the_server(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The acknowledge path echoes a URL the *operator* supplied.

    So the copy has to stay provenance-neutral: "came from the server" would be
    a false statement on this path.
    """
    args = argparse.Namespace(
        command="auth",
        auth_command="acknowledge",
        server_name="remote-auth",
        elicitation_id="consent-1",
        elicitation_url="https://auth.vendor.com/consent",
        policy=None,
        log_level="warn",
        json=False,
        credential=None,
    )
    payload = {
        "ok": True,
        "server": "remote-auth",
        "message": "Recorded URL-mode elicitation acknowledgement.",
        "next_step": "Retry gateway.provision(server_name='remote-auth')",
        "url_elicitation": {
            "elicitation_id": "consent-1",
            "url": "https://auth.vendor.com/consent",
            "url_verified": False,
        },
    }

    await _run_cli_auth("run_auth_acknowledge", args, payload)

    out = capsys.readouterr().out
    assert "(destination not verified by pmcp)" in out
    assert "came from the server" not in out


def test_auth_evidence_summary_flags_an_unverified_elicitation() -> None:
    from pmcp.cli import _format_auth_evidence

    summary = _format_auth_evidence(
        {
            "auth_state": "elicitation_required",
            "url_elicitations": [
                {"elicitation_id": "consent-1", "url_verified": False}
            ],
        }
    )

    assert summary is not None
    assert "url_destination=unverified" in summary


def test_auth_evidence_summary_is_quiet_for_a_verified_elicitation() -> None:
    from pmcp.cli import _format_auth_evidence

    summary = _format_auth_evidence(
        {
            "auth_state": "elicitation_required",
            "url_elicitations": [{"elicitation_id": "consent-1", "url_verified": True}],
        }
    )

    assert summary is not None
    assert "url_destination" not in summary
