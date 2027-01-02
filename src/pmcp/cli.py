#!/usr/bin/env python3
"""PMCP CLI."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import importlib.metadata
import json
import logging
import os
import re
import shutil
import signal
import subprocess  # noqa: F401 -- tests patch `cli.subprocess`
import sys
from pathlib import Path
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any, NoReturn, TYPE_CHECKING
from urllib.parse import urlsplit, urlunsplit

from dotenv import find_dotenv
from pmcp.argument_errors import exception_text, safe_exc_info
from pmcp import env_store, package_approvals, server_approvals, trust_store
from pmcp.atomic_write import atomic_write, is_absent
from pmcp.auth import redact_auth_url, sanitize_auth_diagnostic
from pmcp.cli_commands.doctor import (
    collect_config_entry_diagnostics,
    collect_credential_diagnostics,
    collect_credential_sources,
    collect_gateway_secret_refs,
    collect_exported_keys,
    collect_policy_diagnostics,
    collect_project_consent_diagnostics,
    collect_token_diagnostics,
    collect_remote_header_diagnostics,
    collect_resolution_diagnostics,
)
from pmcp.cli_commands.install import (
    detect_install_drift,
    detect_install_method,
)
from pmcp.cli_commands.migrate_op import run_secrets_migrate_op
from pmcp.cli_commands.secrets import (
    PROXY_LOGIN,
    NoHealthReport,
    fetch_gateway_health,
    queried_gateway_url,
    run_secrets_check,
    run_secrets_set,
    run_secrets_sync,
    shown_gateway_url,
    unusable_gateway_url,
)
from pmcp.config.loader import (
    get_startup_policy,
    is_store_hint,
    load_configs,
    set_startup_policy,
)
from pmcp.credential_state import (
    HELD_NAME_REASONS,
    PROJECT_CONFIGURED,
    next_step_for,
)
from pmcp.env_store import (
    CredentialUnavailableError,
    credential_value,
    describe_ignored_trust_env_var,
    env_key_is_operator_supplied,
    record_dotenv_keys,
    load_discovered_dotenv,
    load_store,
    mark_startup_loaded,
    pin_user_store_path,
    record_external_environment,
    ensure_served_project_root,
    resolve_project_root,
    serve_project_root,
    record_pmcp_introduced_keys,
)
from pmcp.package_keys import store_key_command
from pmcp.validation import (
    discovered_env_var_allowed,
    discovered_env_var_refusal_reason,
    is_valid_package_version,
    parse_package_spec,
    unwrapped_argv,
)
from pmcp.manifest.loader import ServerConfig, load_manifest
from pmcp.manifest.refresher import DEFAULT_CACHE_DIR
from pmcp.parsing import load_json, load_json_file
from pmcp.child_output import run_captured, run_echoed
from pmcp.provision_gate import (
    ServerOff,
    marked_catalog_servers,
    marked_servers,
    off_for_operator,
    operator_safe,
)
from pmcp.types import ResolvedServerConfig, StartupPolicyOperation


if TYPE_CHECKING:
    from pmcp.policy.policy import PolicyManager
    from pmcp.servers_off import ServersOff

from logging.handlers import RotatingFileHandler

LOG_DIR = Path(".pmcp/logs")
LOG_FILE = LOG_DIR / "gateway.log"
#: How many rotated files (``gateway.log.1`` is the newest) are kept.
_LOG_BACKUPS = 5
#: What ``PMCP_LOG_LEVEL`` may hold, in any case.
_LOG_LEVEL_VALUES = ("debug", "info", "warn", "warning", "error", "critical")

#: What ``--transport`` and ``PMCP_TRANSPORT`` may be.
_TRANSPORTS = ("stdio", "http")


class _JsonFormatter(logging.Formatter):
    """Emit log records as single-line JSON for Datadog/Loki ingestion."""

    def format(self, record: logging.LogRecord) -> str:
        return json.dumps(
            {
                "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
                "level": record.levelname,
                "logger": record.name,
                "msg": record.getMessage(),
            }
        )


def setup_logging(
    level: str, log_to_file: bool = True, log_format: str = "text"
) -> logging.Handler | None:
    """Configure logging with optional file output.

    Returns the log file's handler, or ``None`` when nothing is logged to a file.
    """
    log_level = getattr(logging, level.upper(), logging.INFO)
    text_format = "[%(asctime)s] [%(levelname)s] %(message)s"
    date_format = "%Y-%m-%dT%H:%M:%S"

    formatter: logging.Formatter
    if log_format == "json":
        formatter = _JsonFormatter()
    else:
        formatter = logging.Formatter(text_format, datefmt=date_format)

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(formatter)

    # Log to stderr to avoid interfering with MCP stdio
    root = logging.getLogger()
    root.setLevel(log_level)
    root.addHandler(handler)

    # Also log to file for later viewing with 'pmcp logs'
    if log_to_file:
        try:
            LOG_DIR.mkdir(parents=True, exist_ok=True)
            file_handler = RotatingFileHandler(
                LOG_FILE,
                maxBytes=1024 * 1024,  # 1MB
                backupCount=_LOG_BACKUPS,
            )
            file_handler.setLevel(log_level)
            file_handler.setFormatter(formatter)
            logging.getLogger().addHandler(file_handler)
            return file_handler
        except Exception:
            # If we can't write logs, continue without file logging
            pass
    return None


#: How many startup notices are copied to the log, and how much of each. A
#: checkout chooses their number and the names in them, and the log rotates:
#: without a limit, one file could push out the operator's earlier log.
_MAX_STARTUP_NOTICES = 50
_MAX_STARTUP_NOTICE_CHARS = 500


@contextmanager
def _log_file_only(log_file: logging.Handler) -> Iterator[logging.Logger]:
    """A logger that writes to ``log_file`` alone, warnings and errors, whatever
    the log level: for what stderr has already."""
    notices = logging.getLogger(f"{__name__}.startup_files")
    notices.propagate = False
    notices.setLevel(logging.WARNING)
    level = log_file.level
    log_file.setLevel(logging.WARNING)
    notices.addHandler(log_file)
    try:
        yield notices
    finally:
        notices.removeHandler(log_file)
        log_file.setLevel(level)


def _log_startup_store_notices(log_file: logging.Handler | None) -> None:
    """Copy the credential-file notices of the startup load to the log file.

    ``main()`` loads those files before the arguments are parsed, so what pmcp
    ignored or refused in a project's ``.env`` or ``.env.pmcp`` was printed to
    stderr before there was a log (Consiliency/pmcp#365). They go to the file
    alone, because stderr has each line already, and as warnings whatever the
    log level, so ``--quiet`` does not keep them out of the log. The messages
    are value-free where they are made (``env_store.store_refusal``,
    ``env_store.describe_ignored_store_env_var``).
    """
    if log_file is None:
        return
    with _log_file_only(log_file) as notices:
        # The settings that redirect pmcp come first, by exact name: whatever
        # else a checkout names cannot push them past the limit.
        first = tuple(f"Ignoring {n} in " for n in env_store.PROVENANCE_GATED_ENV_VARS)
        messages = sorted(
            {said for _, said, _ in env_store._WARNED_REFUSALS},
            key=lambda said: (not said.startswith(first), said),
        )
        for message in messages[:_MAX_STARTUP_NOTICES]:
            if len(message) > _MAX_STARTUP_NOTICE_CHARS:
                message = message[:_MAX_STARTUP_NOTICE_CHARS] + "..."
            notices.warning("%s", message)
        if (more := len(messages) - _MAX_STARTUP_NOTICES) > 0:
            notices.warning("%d more startup notices are on stderr only", more)


def _refuse_to_start(message: str) -> NoReturn:
    """Print why the gateway does not start, and exit 1.

    The reason goes to ``gateway.log`` as well, where a service's operator looks
    for it, whatever the log level. To the file alone: stderr has the line.
    """
    print(f"error: {message}", file=sys.stderr)
    for handler in logging.getLogger().handlers:
        if isinstance(handler, RotatingFileHandler):
            with _log_file_only(handler) as log:
                log.error("%s", message)
    sys.exit(1)


def _manifest_for(project_root: Path | None) -> Any:
    """``load_manifest`` for ``project_root``; ``None`` is the served project.

    The project overlay follows the same root as the credentials
    (Consiliency/pmcp#372 round 12). With no project the call stays
    ``load_manifest()``, which reads the served project's overlay. Imported at
    call time, as ``run_init`` always did, so a patched loader is the one used.
    """
    from pmcp.manifest.loader import load_manifest as _load_manifest

    if project_root is None:
        return _load_manifest()
    return _load_manifest(project_root=project_root)


#: Commands that log warnings and errors only, unless ``-l`` says otherwise.
_WARN_LEVEL_COMMANDS = frozenset({"status", "doctor", "upgrade"})


def _default_log_level(command: str | None) -> str:
    """The log level when no ``-l`` was given, before or after the command."""
    return "warn" if command in _WARN_LEVEL_COMMANDS else "info"


def parse_args() -> argparse.Namespace:
    """Parse command line arguments."""
    examples = """Examples:
  pmcp
  pmcp --transport http --host 127.0.0.1 --port 3344
  pmcp setup --client claude --mode stdio
  pmcp setup --client claude --mode http --write
  pmcp setup --client opencode --mode http --write
  pmcp doctor
  pmcp upgrade
  pmcp secrets set API_TOKEN --scope user
  pmcp secrets sync --from-scope user --to-scope project --overwrite
  pmcp status --json
  pmcp refresh --force
  pmcp trust approve /abs/path/.mcp.json

Environment variables that override the flag:
  PMCP_LOG_LEVEL (not --debug or --quiet), PMCP_TRANSPORT, PMCP_HOST, PMCP_PORT
Used only when the flag is not given:
  PMCP_CONFIG, PMCP_POLICY, PMCP_LOCK_DIR, PMCP_AUDIT_JSONL, and those named
  in the option help above
"""

    parser = argparse.ArgumentParser(
        description="PMCP - Progressive MCP: Minimal context bloat with on-demand tool discovery",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=examples,
    )

    # Create subparsers for commands
    subparsers = parser.add_subparsers(dest="command", help="Commands")

    # Default: run server (no subcommand needed)
    parser.add_argument(
        "-p",
        "--project",
        type=Path,
        help="Project root directory (for .mcp.json discovery)",
    )
    parser.add_argument(
        "-c",
        "--config",
        type=Path,
        help="Custom MCP config file path",
    )
    parser.add_argument(
        "--policy",
        type=Path,
        help="Policy file path (YAML or JSON)",
    )
    parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Unset until parsed: `_default_log_level` fills it in, so a
        # subcommand keeps its own default (Consiliency/pmcp#365).
        default=None,
        help="Log level (default: info)",
    )
    parser.add_argument(
        "--log-format",
        choices=["text", "json"],
        default="text",
        help="Log output format: text (default) or json (for Datadog/Loki)",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Enable debug logging",
    )
    parser.add_argument(
        "-q",
        "--quiet",
        action="store_true",
        help="Only show errors",
    )
    parser.add_argument(
        "--transport",
        choices=_TRANSPORTS,
        default="stdio",
        help="Transport mode (default: stdio)",
    )
    parser.add_argument(
        "--host",
        type=str,
        default="127.0.0.1",
        help="HTTP bind address (default: 127.0.0.1)",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=3344,
        help="HTTP port (default: 3344)",
    )
    parser.add_argument(
        "--lock-dir",
        type=Path,
        default=None,
        help="Directory for singleton lock file. Default: ~/.pmcp (global per-user lock)",
    )
    parser.add_argument(
        "--audit-jsonl",
        type=Path,
        default=None,
        help="Explicit scoped-advisor JSONL audit sink. Also read from PMCP_AUDIT_JSONL.",
    )
    parser.add_argument(
        "--auth-token",
        type=str,
        default=None,
        help="Bearer token required on HTTP transport (ignored for stdio). "
        "Also read from PMCP_AUTH_TOKEN env var. "
        "Prefer PMCP_AUTH_TOKEN env var; CLI arg is visible in process list.",
    )
    parser.add_argument(
        "--auth-token-file",
        type=Path,
        default=None,
        help="Path to a file containing the bearer token (alternative to --auth-token). "
        "File contents are stripped of leading/trailing whitespace.",
    )
    parser.add_argument(
        "--max-concurrent-spawns",
        type=int,
        default=None,
        help="Max simultaneous child MCP server processes to spawn (default: 8). "
        "Also read from PMCP_MAX_SPAWNS.",
    )
    parser.add_argument(
        "--rate-limit",
        type=int,
        default=None,
        help="HTTP rate limit in requests per minute per client IP on /mcp "
        "(default: 0 = unlimited). Also read from PMCP_RATE_LIMIT.",
    )
    parser.add_argument(
        "--request-timeout",
        type=int,
        default=None,
        help="HTTP control timeout in seconds (default: 60): bounds reading a "
        "request body and the wait for a request to start being served. A "
        "started request is bounded by the larger of this and "
        "PMCP_REQUEST_CEILING_MS. Also read from PMCP_REQUEST_TIMEOUT.",
    )
    parser.add_argument(
        "--auth-mode",
        choices=["none", "shared-secret", "resource-server"],
        default=None,
        help="HTTP auth mode (default: inferred — shared-secret if a token is set, "
        "else none). Also read from PMCP_AUTH_MODE.",
    )
    parser.add_argument(
        "--oauth-issuer",
        type=str,
        default=None,
        help="OAuth Authorization Server issuer for resource-server mode. "
        "Also read from PMCP_OAUTH_ISSUER.",
    )
    parser.add_argument(
        "--oauth-jwks-url",
        type=str,
        default=None,
        help="Public https JWKS URL for resource-server mode. "
        "Also read from PMCP_OAUTH_JWKS_URL.",
    )
    parser.add_argument(
        "--oauth-audience",
        type=str,
        default=None,
        help="Canonical resource audience (RFC 8707) for resource-server mode. "
        "Also read from PMCP_OAUTH_AUDIENCE.",
    )
    parser.add_argument(
        "--required-scope",
        action="append",
        default=None,
        dest="required_scopes",
        metavar="SCOPE",
        help="Required OAuth scope for resource-server mode (repeatable). "
        "Also read from PMCP_REQUIRED_SCOPES (comma-separated).",
    )
    parser.add_argument(
        "--principal-claim",
        type=str,
        default=None,
        metavar="CLAIM",
        help="Resource-server mode: the one top-level token claim that names the "
        "principal each HTTP session is bound to, for every token (default: sub). "
        "Choose a claim that is stable for one user; deployment constants such as "
        "iss or aud are refused. Also read from PMCP_PRINCIPAL_CLAIM.",
    )
    parser.add_argument(
        "--protected-resource-metadata-url",
        type=str,
        default=None,
        metavar="URL",
        help="Public https URL of this gateway's OAuth protected-resource "
        "metadata (RFC 9728), advertised in challenges and served at its path "
        "(default: unset; in resource-server mode derived from --oauth-audience "
        "when that is a public URL, and required when the audience is not a "
        "URL). Also read from PMCP_PROTECTED_RESOURCE_METADATA_URL.",
    )
    parser.add_argument(
        "--authorization-server-issuer",
        action="append",
        default=None,
        dest="authorization_server_issuers",
        metavar="ISSUER",
        help="Issuer identity advertised in the metadata's authorization_servers "
        "(repeatable; default: the --oauth-issuer in resource-server mode, none "
        "otherwise). In resource-server mode it must equal --oauth-issuer "
        "exactly, trailing slash included. Also read from "
        "PMCP_AUTHORIZATION_SERVER_ISSUERS (a JSON array of strings).",
    )
    parser.add_argument(
        "--allowed-origin",
        action="append",
        default=None,
        dest="allowed_origins",
        metavar="ORIGIN",
        help="Allowed browser Origin for /mcp, such as https://pmcp.example.com "
        "(repeatable). Its host is then also accepted in the Host header: without "
        "a login, only this computer's own addresses and the listed hosts are. "
        "Also read from PMCP_ALLOWED_ORIGINS (comma-separated).",
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"pmcp {importlib.metadata.version('pmcp')}",
    )

    # Refresh command
    refresh_parser = subparsers.add_parser(
        "refresh",
        help="Refresh capability descriptions for MCP servers",
        description="Connect to MCP servers, fetch their tool lists and cache "
        "keyword-derived capability summaries in <cache-dir>/descriptions.yaml. "
        "The default directory is the one the gateway reads, relative to its "
        "working directory, so run this from the directory the gateway runs in.",
    )
    refresh_parser.add_argument(
        "--server",
        "-s",
        type=str,
        help="Refresh only this manifest server (default: every manifest server)",
    )
    refresh_parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Force refresh even if not stale",
    )
    refresh_parser.add_argument(
        "--check-versions",
        action="store_true",
        help="Only report newer versions for the cached servers, or for the one "
        "--server names; refreshes nothing (ignores --force)",
    )
    refresh_parser.add_argument(
        "--cache-dir",
        type=Path,
        default=DEFAULT_CACHE_DIR,
        help=f"Cache directory (default: {DEFAULT_CACHE_DIR}, which the gateway reads)",
    )
    refresh_parser.add_argument(
        "--policy",
        type=Path,
        # Only when given: a top-level --policy then stands.
        default=argparse.SUPPRESS,
        help="Policy file path (YAML or JSON); servers it refuses are not started",
    )
    refresh_parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Only when given: a top-level -l then stands.
        default=argparse.SUPPRESS,
        help="Log level (default: info)",
    )

    # Update command
    update_parser = subparsers.add_parser(
        "update",
        help="Update subordinate MCP server packages",
        description="Update one or more MCP servers to latest package version via gateway.update_server. "
        "Needs a gateway running with --transport http "
        "(PMCP_GATEWAY_URL, default http://127.0.0.1:3344/mcp).",
    )
    update_parser.add_argument(
        "server",
        nargs="?",
        type=str,
        help="Server name to update",
    )
    update_parser.add_argument(
        "--all",
        action="store_true",
        help="Update all servers reported by gateway.health",
    )
    update_parser.add_argument(
        "--json",
        action="store_true",
        help="Output JSON",
    )
    update_parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Only when given: a top-level -l then stands.
        default=argparse.SUPPRESS,
        help="Log level (default: info)",
    )

    # Status command
    status_parser = subparsers.add_parser(
        "status",
        help="Show gateway and server status",
        description="Display status of connected MCP servers and pending requests.",
    )
    status_parser.add_argument(
        "--json",
        action="store_true",
        help="Output as JSON",
    )
    status_parser.add_argument(
        "--server",
        "-s",
        type=str,
        help="Show only specific server",
    )
    status_parser.add_argument(
        "--pending",
        action="store_true",
        help="Show pending requests",
    )
    status_parser.add_argument(
        "--probe",
        action="store_true",
        help="Connect to each configured server. Used only when no running "
        "gateway answers at PMCP_GATEWAY_URL; otherwise that gateway's status "
        "is shown",
    )
    status_parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="Show detailed information",
    )
    status_parser.add_argument(
        "-p",
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project root directory (for .mcp.json discovery)",
    )
    status_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=argparse.SUPPRESS,
        help="Custom MCP config file path",
    )
    status_parser.add_argument(
        "--policy",
        type=Path,
        default=argparse.SUPPRESS,
        help="Policy file path (YAML or JSON)",
    )
    status_parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Only when given: a top-level -l then stands.
        default=argparse.SUPPRESS,
        help="Log level (default: warn)",
    )

    # Logs command
    logs_parser = subparsers.add_parser(
        "logs",
        help="View gateway logs",
        description="View recent output from .pmcp/logs/gateway.log in the current "
        "directory, rotated files included.",
    )
    logs_parser.add_argument(
        "--follow",
        "-f",
        action="store_true",
        help="Follow log output (like tail -f)",
    )
    logs_parser.add_argument(
        "--tail",
        "-n",
        type=int,
        default=50,
        help="Number of lines to show (default: 50)",
    )
    logs_parser.add_argument(
        "--level",
        choices=["debug", "info", "warn", "error"],
        help="Filter by log level",
    )
    logs_parser.add_argument(
        "--server",
        "-s",
        type=str,
        help="Filter by server name",
    )

    # Init command
    init_parser = subparsers.add_parser(
        "init",
        help="Initialize PMCP configuration",
        description="Create a .mcp.json configuration file interactively. pmcp "
        "ignores the file until you run pmcp trust approve on it.",
    )
    init_parser.add_argument(
        "--project",
        "-p",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project directory (default: the project root found from the "
        "current directory)",
    )
    init_parser.add_argument(
        "--force",
        "-f",
        action="store_true",
        help="Overwrite existing configuration",
    )

    capabilities_parser = subparsers.add_parser(
        "capabilities",
        help="Print machine-readable PMCP capability/version metadata",
    )
    capabilities_parser.add_argument(
        "--json", action="store_true", help="Output JSON instead of text"
    )

    # Setup command
    setup_parser = subparsers.add_parser(
        "setup",
        help="Render PMCP client config",
        description=(
            "Render PMCP config for Claude/OpenCode; optionally write it. "
            "This config starts only the PMCP gateway; downstream servers remain "
            "lazy unless explicitly listed in .mcp.json autoStart."
        ),
    )
    setup_parser.add_argument(
        "--mode",
        choices=["stdio", "sse", "http"],
        default="http",
        help=(
            "Connection mode to configure (default: http). sse is an alias for "
            "http: both render the streamable HTTP endpoint at /mcp"
        ),
    )
    setup_parser.add_argument(
        "--client",
        choices=["claude", "opencode"],
        default="claude",
        help="Client config format to render (default: claude)",
    )
    setup_parser.add_argument(
        "--write",
        action="store_true",
        help="Write merged config to the client config file",
    )
    setup_parser.add_argument(
        "--profile",
        choices=[
            "local-stdio",
            "shared-local-http",
            "authenticated-shared-http",
            "ci",
        ],
        help="Named setup profile; it sets the mode and overrides --mode",
    )

    # Config administration command
    config_parser = subparsers.add_parser(
        "config",
        help="Inspect configuration and edit the autoStart list",
    )
    config_subparsers = config_parser.add_subparsers(dest="config_command")
    config_status_parser = config_subparsers.add_parser(
        "status", help="Show effective local configuration status"
    )
    config_status_parser.add_argument("--json", action="store_true", help="Output JSON")
    config_policy_parser = config_subparsers.add_parser(
        "startup-policy", help="Show persisted startup policy"
    )
    config_policy_parser.add_argument("--json", action="store_true", help="Output JSON")
    config_set_parser = config_subparsers.add_parser(
        "set-startup-policy", help="Preview or apply an autoStart mutation"
    )
    config_set_parser.add_argument(
        "operation",
        choices=["add", "remove", "set"],
        help="Mutation to apply to the autoStart list",
    )
    config_set_parser.add_argument(
        "names", nargs="*", help="Server names the operation applies to"
    )
    config_set_parser.add_argument(
        "--source",
        choices=["project", "user", "custom"],
        help="Config source to edit",
    )
    config_set_parser.add_argument(
        "--path", help="Explicit config file path (instead of --source)"
    )
    config_set_parser.add_argument(
        "--apply",
        action="store_true",
        help="Write the change (without it, only a preview is printed)",
    )
    config_set_parser.add_argument("--json", action="store_true", help="Output JSON")

    # Guidance command
    guidance_parser = subparsers.add_parser(
        "guidance",
        help="Show code execution guidance configuration",
        description="Display current guidance settings and token budget.",
    )
    guidance_parser.add_argument(
        "--show-budget",
        action="store_true",
        help="Show estimated token budget for current config",
    )
    guidance_parser.add_argument(
        "--telemetry",
        choices=["on", "off"],
        help="Persistently enable or disable PMCP feedback telemetry prompts",
    )
    guidance_parser.add_argument(
        "--feedback-submission",
        choices=["on", "off"],
        help=(
            "Persistently allow or forbid PMCP posting feedback to GitHub on your "
            "behalf (off by default)"
        ),
    )

    # Doctor command
    doctor_parser = subparsers.add_parser(
        "doctor",
        help="Diagnose PMCP configuration conflicts",
        description="Detect lock, mode, HTTP reachability, remote header, project "
        "file approval, and install issues.",
    )
    doctor_parser.add_argument(
        "-p",
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project root directory (defaults to auto-discovery)",
    )
    doctor_parser.add_argument(
        "-c",
        "--config",
        type=Path,
        default=argparse.SUPPRESS,
        help="Custom MCP config file path (only with --probe)",
    )
    doctor_parser.add_argument(
        "--policy",
        type=Path,
        default=argparse.SUPPRESS,
        help="Policy file path (YAML or JSON) (only with --probe)",
    )
    doctor_parser.add_argument(
        "--lock-dir",
        type=Path,
        default=argparse.SUPPRESS,
        help="Lock directory the gateway was started with. Also read from "
        "PMCP_LOCK_DIR. Default: ~/.pmcp",
    )
    doctor_parser.add_argument(
        "--timeout",
        type=float,
        default=3.0,
        help="Health or single-server probe timeout in seconds (default: 3.0)",
    )
    doctor_mode = doctor_parser.add_mutually_exclusive_group()
    doctor_mode.add_argument(
        "--probe",
        metavar="SERVER",
        help="Report observed protocol revisions from one eligible server as JSON",
    )
    doctor_mode.add_argument(
        "--resolve",
        action="store_true",
        help=(
            "Also look up every op:// reference pmcp would resolve, from this "
            "command (uses 1Password reads; prints typed results, never values)"
        ),
    )
    doctor_parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Only when given: a top-level -l then stands.
        default=argparse.SUPPRESS,
        help="Log level (default: warn)",
    )

    # Upgrade command
    upgrade_parser = subparsers.add_parser(
        "upgrade",
        help="Upgrade the pmcp package to the latest release",
        description=(
            "Detect how pmcp was installed (uv tool vs pip --user) and "
            "run the matching upgrade command. Optionally restart the "
            "local gateway service afterwards."
        ),
    )
    upgrade_parser.add_argument(
        "--method",
        choices=["auto", "uv", "pip"],
        default="auto",
        help="Override install-method detection (default: auto)",
    )
    upgrade_parser.add_argument(
        "--restart-service",
        action="store_true",
        help="Restart the local systemd/launchd pmcp service after upgrade",
    )
    upgrade_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would run without invoking the upgrade command",
    )
    upgrade_parser.add_argument(
        "-l",
        "--log-level",
        choices=["debug", "info", "warn", "error"],
        # Only when given: a top-level -l then stands.
        default=argparse.SUPPRESS,
        help="Log level (default: warn)",
    )

    # Secrets command
    secrets_parser = subparsers.add_parser(
        "secrets",
        help="Manage PMCP secret environment files",
        description="Set, sync, and check secrets in user/project PMCP .env files, "
        "or replace them with 1Password references.",
    )
    secrets_subparsers = secrets_parser.add_subparsers(
        dest="secrets_command",
        required=True,
        help="Secrets subcommands",
    )

    secrets_set_parser = secrets_subparsers.add_parser(
        "set",
        help="Set a secret value in PMCP env file",
    )
    secrets_set_parser.add_argument("key", type=str, help="Secret key name")
    secrets_set_parser.add_argument(
        "value",
        type=str,
        nargs="?",
        default=None,
        help="Secret value. Omit to read it from --stdin or an interactive "
        "prompt; passing it here exposes it in 'ps aux' and shell history.",
    )
    secrets_set_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read the secret value from stdin instead of passing it on argv",
    )
    secrets_set_parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default=None,
        help="Where to store the secret (default: project; with --package: user)",
    )
    secrets_set_parser.add_argument(
        "--package",
        metavar="PKG",
        default=None,
        help="Store it for this npm package, which an agent found and registered. "
        "Only a server that runs the package gets it",
    )
    secrets_set_parser.add_argument(
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project root directory (for project scope)",
    )

    secrets_sync_parser = secrets_subparsers.add_parser(
        "sync",
        help="Sync secrets between PMCP env scopes",
    )
    secrets_sync_parser.add_argument(
        "--from-scope",
        choices=["user", "project"],
        default="user",
        help="Source scope (default: user)",
    )
    secrets_sync_parser.add_argument(
        "--to-scope",
        choices=["user", "project"],
        default="project",
        help="Target scope (default: project)",
    )
    secrets_sync_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing keys in target scope",
    )
    secrets_sync_parser.add_argument(
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project root directory (for project scope)",
    )

    secrets_migrate_parser = secrets_subparsers.add_parser(
        "migrate-op",
        help="Replace user-store values with 1Password references (op://)",
        description=(
            "Resolve every reference, compare it with the current value, and "
            "replace the values in the user store only if all of them match. "
            "Prints names and match/mismatch, never a value."
        ),
    )
    secrets_migrate_parser.add_argument(
        "--map",
        action="append",
        default=[],
        metavar="NAME=op://...",
        help="A user-store name and the reference to replace its value with "
        "(repeatable)",
    )
    secrets_migrate_parser.add_argument(
        "--accept-mismatch",
        action="append",
        default=[],
        metavar="NAME",
        help="Migrate NAME although the reference resolves to another value "
        "(repeatable; a failed lookup is never accepted)",
    )
    secrets_migrate_mode = secrets_migrate_parser.add_mutually_exclusive_group(
        required=True
    )
    secrets_migrate_mode.add_argument(
        "--check",
        action="store_true",
        help="Resolve and compare only; write nothing",
    )
    secrets_migrate_mode.add_argument(
        "--backup",
        action="store_true",
        help="Copy the store to a new 0600 file beside it, then replace the values",
    )
    secrets_migrate_parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="Only the user store can hold references (default: user)",
    )
    secrets_migrate_parser.add_argument(
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands.
        default=argparse.SUPPRESS,
        help="Project whose MCP config is checked for remote servers' headers",
    )

    secrets_check_parser = secrets_subparsers.add_parser(
        "check",
        help="Check required secrets and availability",
    )
    secrets_check_parser.add_argument(
        "--project",
        type=Path,
        # Only when given: the top-level --project then stands (one meaning
        # for both flag positions, Consiliency/pmcp#372 round 14).
        default=argparse.SUPPRESS,
        help="Project root directory (for project scope)",
    )

    # Auth command
    auth_parser = subparsers.add_parser(
        "auth",
        help="Authenticate MCP servers and store credentials",
        description="Connect authentication for a server and optionally auto-provision it. "
        "Needs a gateway running with --transport http "
        "(PMCP_GATEWAY_URL, default http://127.0.0.1:3344/mcp).",
    )
    auth_subparsers = auth_parser.add_subparsers(
        dest="auth_command",
        required=True,
        help="Auth subcommands",
    )

    auth_connect_parser = auth_subparsers.add_parser(
        "connect",
        help="Store a server's credential and provision the server: the one given "
        "with --credential, or one you are asked for if the server reports it is "
        "missing. Exits 1 if it was not stored",
    )
    auth_connect_parser.add_argument(
        "server_name", type=str, help="Server name requiring authentication"
    )
    auth_connect_parser.add_argument(
        "--credential",
        type=str,
        help="Credential/token value; always stored, also in place of an existing "
        "one (if omitted, prompts securely when the server's own is missing)",
    )
    auth_connect_parser.add_argument(
        "--env-var",
        type=str,
        help="Environment variable to store it under (needed only when the server "
        "declares none, such as a remote server of your own whose header names one)",
    )
    auth_connect_parser.add_argument(
        "--scope",
        choices=["user", "project"],
        default="user",
        help="Where to store credential (default: user)",
    )
    auth_connect_parser.add_argument(
        "--no-provision",
        action="store_true",
        help="Do not provision the server after storing the credential; without "
        "--credential, the server is still tried first to see if it needs one",
    )
    auth_connect_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output",
    )
    auth_ack_parser = auth_subparsers.add_parser(
        "acknowledge",
        help="Acknowledge completed URL-mode elicitation",
    )
    auth_ack_parser.add_argument(
        "server_name", type=str, help="Server name requiring acknowledgement"
    )
    auth_ack_parser.add_argument(
        "--elicitation-id",
        required=True,
        help="URL-mode elicitation identifier",
    )
    auth_ack_parser.add_argument(
        "--elicitation-url",
        help="Sanitized URL-mode elicitation URL",
    )
    auth_ack_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit JSON output",
    )

    # Trust command
    #
    # The verb spelling is a contract, not a preference: refusal messages
    # elsewhere print the runnable string `pmcp trust approve <absolute path>`,
    # so an operator who copies one must land here (Consiliency/pmcp#230).
    trust_parser = subparsers.add_parser(
        "trust",
        help="Approve, list, and revoke content PMCP is allowed to trust",
        description="Manage file approvals (~/.config/pmcp/trust.json), package "
        "approvals (~/.config/pmcp/package_approvals.json) and server approvals "
        "(~/.config/pmcp/server_approvals.json).",
    )
    trust_subparsers = trust_parser.add_subparsers(
        dest="trust_command",
        required=True,
        help="Trust subcommands",
    )

    trust_approve_parser = trust_subparsers.add_parser(
        "approve",
        help="Approve a file's current content",
    )
    trust_approve_parser.add_argument(
        "path",
        type=Path,
        help="File whose current content is approved",
    )
    trust_approve_parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what the file sets up, and approve nothing",
    )

    trust_subparsers.add_parser(
        "list",
        help="List every recorded trust decision",
    )

    trust_revoke_parser = trust_subparsers.add_parser(
        "revoke",
        help="Drop the trust record for a path",
    )
    trust_revoke_parser.add_argument(
        "path",
        type=Path,
        help="File whose trust record is dropped",
    )

    # Package verbs (IF-0-PKGID-2). Same contract as above: a provisioning
    # refusal prints the runnable `pmcp trust approve-package <name>@<version>`.
    trust_approve_package_parser = trust_subparsers.add_parser(
        "approve-package",
        help="Approve one package at one exact version for provisioning",
    )
    trust_approve_package_parser.add_argument(
        "spec",
        help="Package and exact resolved version, e.g. @scope/server@1.2.3",
    )
    trust_approve_package_parser.add_argument(
        "--keys",
        metavar="NAME[,NAME...]",
        default=None,
        help="The variables the package may ask a key for (default: none)",
    )

    trust_subparsers.add_parser(
        "list-packages",
        help="List every recorded package approval",
    )

    trust_revoke_package_parser = trust_subparsers.add_parser(
        "revoke-package",
        help="Drop package approvals (one version, or every version)",
    )
    trust_revoke_package_parser.add_argument(
        "spec",
        help="Package name, or name@version to drop only that version",
    )

    # Server verbs. Same contract: the refusal of a marked catalog server
    # prints the runnable `pmcp trust approve-server <name>`.
    trust_approve_server_parser = trust_subparsers.add_parser(
        "approve-server",
        help="Turn on catalog servers that can send, spend, delete or control "
        "this computer",
    )
    trust_approve_server_parser.add_argument(
        "names", nargs="+", metavar="NAME", help="Catalog name of a server"
    )

    trust_list_servers_parser = trust_subparsers.add_parser(
        "list-servers",
        help="Show the catalog servers that you seem to use and that are off, with "
        "the command that allows them, and those you allowed",
    )
    trust_list_servers_parser.add_argument(
        "--all",
        action="store_true",
        help="Also list every other catalog server that is off, with what it can do",
    )

    trust_revoke_server_parser = trust_subparsers.add_parser(
        "revoke-server",
        help="Turn servers off again",
    )
    trust_revoke_server_parser.add_argument(
        "names", nargs="+", metavar="NAME", help="Name of an approved server"
    )

    args = parser.parse_args()
    if args.command == "doctor" and args.probe is None and (args.config or args.policy):
        parser.error("doctor --config and --policy require --probe")
    if args.command == "secrets" and args.secrets_command == "set":
        if args.scope is None:
            args.scope = "project" if args.package is None else "user"
    if args.log_level is None:
        args.log_level = _default_log_level(args.command)
    return args


# `check_staleness` reports each stale server as `(cached_version,
# latest_version or "unknown")`, so this literal is what a package it could not
# resolve surfaces as in the second slot. It is deliberately not
# `refresher._UNIDENTIFIED`: that describes the identity *fields*, a different
# axis from the latest-version slot read here.
_UNRESOLVED_VERSION = "unknown"


async def run_refresh(args: argparse.Namespace) -> None:
    """Run the refresh command."""
    from pmcp.manifest.refresher import (
        check_staleness,
        get_cache_path,
        load_descriptions_cache,
        load_manifest,
        refresh_all,
        refused_targets,
    )
    from pmcp.policy.policy import PolicyManager

    setup_logging(args.log_level)
    logger = logging.getLogger(__name__)

    cache_path = get_cache_path(args.cache_dir)

    # The operator's policy, resolved as `serve` and `status` resolve it: a
    # refresh starts each server to read its tools. One that cannot be loaded
    # stops the command, --check-versions included.
    resolve_env_config_and_policy(args)
    policy = PolicyManager(args.policy, project_root=args.project)

    manifest = load_manifest()
    # Not ``if args.server``: an empty name is an unknown one, not all servers.
    servers = [args.server] if args.server is not None else None
    if servers and manifest.get_server(args.server) is None:
        print(
            f"Error: {operator_safe(args.server)} is not in the manifest",
            file=sys.stderr,
        )
        sys.exit(1)

    if args.check_versions:
        # Just check for updates
        logger.info("Checking for package version updates...")
        stale = await check_staleness(manifest, cache_path, server=args.server)

        # One dict, two things to tell an operator. An entry whose latest
        # version came back `_UNRESOLVED_VERSION` is one pmcp could not look up
        # at all -- a server launched as `node /opt/srv.js` has no package to
        # resolve -- so its identity can never be confirmed and it would be
        # listed here on every run, permanently, under a `--force` remedy that
        # cannot settle it. `check_staleness` is right to include it (an
        # unconfirmed identity must resolve to refresh, never to "skip the
        # check"); it is the report that has to keep the two apart.
        outdated = {
            name: pair for name, pair in stale.items() if pair[1] != _UNRESOLVED_VERSION
        }
        unresolved = {
            name: pair for name, pair in stale.items() if pair[1] == _UNRESOLVED_VERSION
        }

        if not stale:
            cached = load_descriptions_cache(cache_path) if servers else None
            if servers and (cached is None or args.server not in cached.servers):
                print(
                    f"{operator_safe(args.server)} has no cached description, so "
                    "there is no version to compare."
                )
            elif servers:
                print(f"No newer version found for {operator_safe(args.server)}.")
            else:
                print("All cached descriptions are up to date.")

        if outdated:
            print(f"Found {len(outdated)} servers with newer versions:")
            for name, (old, new) in outdated.items():
                print(f"  {name}: {old} -> {new}")
            only = f" --server {operator_safe(args.server)}" if servers else ""
            print(f"\nRun 'pmcp refresh --force{only}' to update.")

        if unresolved:
            if outdated:
                print()
            print(
                f"Found {len(unresolved)} servers whose version could not be confirmed:"
            )
            for name, (old, _) in unresolved.items():
                print(f"  {name} (cached at {old})")
            print(
                "\npmcp could not look up a current version for these, so it "
                "cannot tell whether"
            )
            print(
                "their cached descriptions still match what the server runs. "
                "That is not the"
            )
            print(
                "same as being out of date. Their descriptions are "
                "regenerated by the next"
            )
            print("'pmcp refresh'.")
        return

    # Refresh descriptions
    refused = refused_targets(manifest, servers or list(manifest.servers), policy)
    if args.server in refused:
        reason = refused[args.server]
        if isinstance(reason, ServerOff):
            reason = off_for_operator(reason, reason.approve_command)
        print(
            f"Error: refused to refresh {operator_safe(args.server)}: {reason}",
            file=sys.stderr,
        )
        sys.exit(1)

    logger.info("Refreshing capability descriptions...")
    if servers:
        print(f"Refreshing server: {servers[0]}")
    else:
        print("Refreshing all servers in manifest...")

    try:
        cache = await refresh_all(
            manifest=manifest,
            cache_path=cache_path,
            force=args.force,
            servers=servers,
            policy=policy,
        )

        # A refused server's cached entry is kept, but was not refreshed.
        shown = {n: desc for n, desc in cache.servers.items() if n not in refused}
        print(f"\nRefreshed {len(shown)} servers:")
        for name, desc in shown.items():
            print(f"  {name}: {len(desc.tools)} tools (v{desc.version})")
        off = {n for n, reason in refused.items() if isinstance(reason, ServerOff)}
        denied = [name for name in refused if name not in off]
        if denied:
            print(f"\nNot refreshed, refused by policy: {', '.join(denied)}")
            print("Run 'pmcp refresh --server <name>' to see why.")
        if off:
            print(f"\nNot refreshed: {len(off)} servers are off until you allow them.")
            print("Run 'pmcp trust list-servers --all' to see them.")

        if shown or cache_path.exists():
            print(f"\nCache saved to: {cache_path}")

    except Exception as e:
        logger.error(f"Refresh failed: {exception_text(e)}")
        print(f"Error: {exception_text(e)}", file=sys.stderr)
        sys.exit(1)


async def run_update(args: argparse.Namespace) -> None:
    """Run explicit subordinate MCP update command."""
    from pmcp.client.manager import ClientManager
    from pmcp.policy.policy import PolicyManager
    from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig

    setup_logging(args.log_level)

    if not args.server and not args.all:
        print("Error: provide a server name or --all", file=sys.stderr)
        sys.exit(2)

    # The policy an exported PMCP_POLICY names, as every other command: a broken
    # default file the gateway never reads must not stop this one.
    resolve_env_config_and_policy(args)
    policy_path = args.policy if hasattr(args, "policy") else None
    policy_manager = PolicyManager(
        policy_path, project_root=getattr(args, "project", None)
    )
    client_manager = ClientManager(
        max_tools_per_server=policy_manager.get_max_tools_per_server()
    )

    gateway_url = _get_gateway_url()
    gateway_config = ResolvedServerConfig(
        name="pmcp-gateway",
        source="custom",
        config=RemoteMcpServerConfig(type="streamable-http", url=gateway_url),
    )

    async def _call(tool_name: str, arguments: dict[str, object]) -> dict[str, object]:
        raw = await client_manager.call_tool(
            _gateway_tool_id(client_manager, tool_name), arguments, timeout_ms=60000
        )
        return _extract_tool_payload(raw) or {}

    try:
        errors = await client_manager.connect_all([gateway_config])
        if errors:
            _exit_gateway_unreachable(errors)

        targets: list[str] = []
        if args.all:
            health = await _call("gateway.health", {})
            servers = health.get("servers", [])
            if isinstance(servers, list):
                targets = [
                    str(s.get("name"))
                    for s in servers
                    if isinstance(s, dict) and s.get("name")
                ]
        if args.server:
            targets.append(args.server)

        # Keep insertion order but dedupe
        deduped_targets = list(dict.fromkeys(targets))
        results: list[dict[str, object]] = []
        servers_off = 0
        for server_name in deduped_targets:
            result = await _call("gateway.update_server", {"server_name": server_name})
            if server_name != args.server and _is_off(result):
                servers_off += 1  # nobody asked for this one
            else:
                results.append(result)

        if args.json:
            told: dict[str, object] = {"results": results}
            if args.all:
                told["servers_off"] = servers_off
            print(json.dumps(told, indent=2))
            return

        if not results:
            print("No servers found to update.")

        for item in results:
            print(_format_update_result(item))
        if servers_off:
            print(f"\nNot updated: {servers_off} servers are off until you allow them.")
            print("Run 'pmcp trust list-servers --all' to see them.")
    finally:
        await client_manager.disconnect_all()


def _is_off(answer: dict[str, object]) -> bool:
    """Did the gateway refuse a server because the user has not allowed it?"""
    return answer.get("refusal_reason") == ServerOff.refusal_reason


def _lacks_no_key_to_type(server_name: str, answer: dict[str, object]) -> bool:
    """Did the gateway refuse a server for a variable other than its own key, or
    because a project configures it, so that a key typed here is not used?"""
    from pmcp.manifest.loader import shipped_servers

    if answer.get("credential_reason") == PROJECT_CONFIGURED:
        return True
    names = answer.get("missing_env_vars")
    shipped = shipped_servers().get(server_name)
    if shipped is None or not isinstance(names, list) or not names:
        return False
    return names[0] in shipped.further_vars


def _for_operator(answer: dict[str, object]) -> str:
    """A gateway answer's message, in words for the person at the terminal when
    it says that a server is off."""
    message, command = str(answer.get("message") or ""), answer.get("approve_command")
    return off_for_operator(message, command) if command else message


def _format_update_result(item: dict[str, object]) -> str:
    """One `pmcp update` line: main's ``[OK]``/``[FAILED]``, or ``[PINNED]``.

    A server whose manifest pin pmcp materialised was deliberately not moved,
    so it is ``[PINNED]`` with that validated exact version, not ``[FAILED]``
    (Consiliency/pmcp#294 piece 1). Every other result prints as before.
    """
    server = item.get("server", "unknown")
    pinned = item.get("pinned_version")
    if pinned:
        return f"[PINNED] {server}: pinned at {pinned}"
    status = "OK" if bool(item.get("ok")) else "FAILED"
    return f"[{status}] {server}: {_for_operator(item)}"


def _get_gateway_url() -> str:
    """Return the PMCP gateway MCP endpoint URL."""
    return os.environ.get(
        "PMCP_GATEWAY_URL",
        os.environ.get("PMCP_STATUS_SSE_URL", "http://127.0.0.1:3344/mcp"),
    )


def _get_gateway_health_url() -> str:
    """Return the unauthenticated PMCP gateway health endpoint URL."""
    parsed = urlsplit(_get_gateway_url())
    return urlunsplit((parsed.scheme, parsed.netloc, "/health", "", ""))


def _redact_url_credentials(url: str) -> str:
    """Remove URL userinfo before printing diagnostics."""
    return redact_auth_url(url)


def _sanitize_cli_payload(value: Any) -> Any:
    """Recursively sanitize strings in CLI-visible payloads."""
    if isinstance(value, str):
        # The redaction takes "secrets set" in pmcp's own command for a secret.
        return value if is_store_hint(value) else sanitize_auth_diagnostic(value)
    if isinstance(value, dict):
        return {str(k): _sanitize_cli_payload(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_sanitize_cli_payload(v) for v in value]
    return value


def _url_verification_suffix(elicitation: dict[str, Any]) -> str:
    """Qualify a displayed elicitation URL that PMCP did not verify.

    Deliberately provenance-neutral: this is printed both for a URL relayed by a
    downstream server and, on the acknowledge path, for one the operator typed,
    so it must not claim the URL "came from the server". Absent or false
    ``url_verified`` both mean unverified -- an older gateway that does not send
    the field must not be read as a clean bill of health (#211).
    """
    if elicitation.get("url_verified") is True:
        return ""
    return " (destination not verified by pmcp)"


def _format_auth_evidence(
    payload: dict[str, Any],
    *,
    verbose: bool = False,
    semantics: dict[str, Any] | None = None,
) -> str | None:
    """Render structured auth evidence without parsing prose diagnostics."""
    auth_state = payload.get("auth_state")
    if not auth_state or auth_state == "none":
        return None

    parts = [f"auth={sanitize_auth_diagnostic(auth_state)}"]
    credential_reason = payload.get("credential_reason")
    if credential_reason:
        parts.append(f"reason={sanitize_auth_diagnostic(str(credential_reason))}")
    auth_event = payload.get("auth_event")
    if auth_event:
        parts.append(f"event={sanitize_auth_diagnostic(auth_event)}")

    missing_env_vars = payload.get("missing_env_vars")
    if isinstance(missing_env_vars, list) and missing_env_vars:
        parts.append("missing_env=" + ",".join(str(v) for v in missing_env_vars))

    auth_challenge = payload.get("auth_challenge")
    if isinstance(auth_challenge, dict):
        missing_scopes = auth_challenge.get("missing_scopes")
        if isinstance(missing_scopes, list) and missing_scopes:
            parts.append("scopes=" + ",".join(str(v) for v in missing_scopes))

    url_elicitations = payload.get("url_elicitations")
    if isinstance(url_elicitations, list) and url_elicitations:
        ids = [
            str(item.get("elicitation_id"))
            for item in url_elicitations
            if isinstance(item, dict) and item.get("elicitation_id")
        ]
        if ids:
            parts.append("elicitations=" + ",".join(ids))
        if any(
            isinstance(item, dict) and item.get("url_verified") is not True
            for item in url_elicitations
        ):
            parts.append("url_destination=unverified")

    next_step = payload.get("next_step")
    if not next_step and semantics:
        info = semantics.get(str(auth_state))
        if isinstance(info, dict):
            next_step = info.get("primary_next_action")
    # An entry that must be edited says so without --verbose: no other command
    # or key helps it.
    if next_step and (verbose or credential_reason in HELD_NAME_REASONS):
        parts.append(f"next={_sanitize_cli_payload(str(next_step))}")

    return " ".join(parts)


def _exit_gateway_unreachable(errors: list[str]) -> None:
    """Exit with a clear direct-gateway connection failure."""
    detail = "; ".join(errors)
    print(f"Error: cannot reach PMCP gateway: {detail}", file=sys.stderr)
    sys.exit(1)


def _extract_tool_payload(result: dict[str, object]) -> dict[str, object] | None:
    """Extract JSON payload from MCP tool response content."""
    content = result.get("content")
    if not isinstance(content, list):
        return None

    for part in content:
        if not isinstance(part, dict):
            continue
        text = part.get("text")
        if not isinstance(text, str):
            continue
        try:
            parsed = load_json(text, source="tool result text")
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


def _gateway_tool_id(client_manager: Any, tool_name: str) -> str:
    """The id of the running gateway's own tool ``tool_name`` in
    ``client_manager``, as that gateway advertises it: ``gateway.health``, or
    ``gateway_health`` under ``PMCP_HOST_SAFE_TOOL_NAMES`` (Consiliency/pmcp#368).
    The answer is in its tool list; this process's environment says nothing
    about it."""
    from pmcp.tools.names import host_safe_name

    tool_id = f"pmcp-gateway::{tool_name}"
    host_safe_id = f"pmcp-gateway::{host_safe_name(tool_name)}"
    if client_manager.get_tool(tool_id) is None and (
        client_manager.get_tool(host_safe_id) is not None
    ):
        return host_safe_id
    return tool_id


async def _query_running_gateway_status(
    args: argparse.Namespace, policy_manager: object
) -> dict[str, object] | None:
    """Query live gateway status over streamable HTTP, return None on failure."""
    import time

    from pmcp.client.manager import ClientManager
    from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig

    logger = logging.getLogger(__name__)
    probe_manager = ClientManager(
        max_tools_per_server=policy_manager.get_max_tools_per_server()  # type: ignore[attr-defined]
    )
    probe_url = _get_gateway_url()
    probe_config = ResolvedServerConfig(
        name="pmcp-gateway",
        source="custom",
        config=RemoteMcpServerConfig(type="streamable-http", url=probe_url),
    )

    try:
        errors = await probe_manager.connect_all([probe_config])
        if errors:
            logger.debug("Live gateway status query failed: %s", "; ".join(errors))
            return None

        health_raw = await probe_manager.call_tool(
            _gateway_tool_id(probe_manager, "gateway.health"), {}, timeout_ms=3000
        )
        health_payload = _extract_tool_payload(health_raw)
        if not health_payload:
            return None

        servers = health_payload.get("servers", [])
        if not isinstance(servers, list):
            servers = []
        if args.server and isinstance(servers, list):
            servers = [
                s
                for s in servers
                if isinstance(s, dict) and s.get("name") == args.server
            ]

        snapshot: dict[str, object] = {
            "revision_id": health_payload.get("revision_id", ""),
            "last_refresh_ts": health_payload.get("last_refresh_ts", time.time()),
            "servers": servers,
            "total_tools": sum(
                s.get("tool_count", 0)
                for s in servers
                if isinstance(s, dict) and isinstance(s.get("tool_count"), int)
            ),
        }
        if isinstance(health_payload.get("gateway_diagnostics"), dict):
            snapshot["gateway_diagnostics"] = health_payload["gateway_diagnostics"]
        if isinstance(health_payload.get("audit_events"), list):
            snapshot["audit_events"] = health_payload["audit_events"]

        if args.pending:
            pending_raw = await probe_manager.call_tool(
                _gateway_tool_id(probe_manager, "gateway.list_pending"),
                {"server": args.server} if args.server else {},
                timeout_ms=3000,
            )
            pending_payload = _extract_tool_payload(pending_raw) or {}
            pending_requests = pending_payload.get("requests", [])
            if isinstance(pending_requests, list):
                snapshot["pending_requests"] = pending_requests

        return snapshot
    except Exception as exc:
        logger.debug("Live gateway status query failed", exc_info=safe_exc_info(exc))
        return None
    finally:
        await probe_manager.disconnect_all()


def _load_status_configs(
    args: argparse.Namespace, policy_manager: PolicyManager
) -> list[ResolvedServerConfig]:
    """Shared status/doctor discovery, project consent and server policy gate."""
    from pmcp.config.loader import load_configs
    from pmcp.identity import filter_self_references

    project_root = args.project if hasattr(args, "project") else None
    config_path = args.config if hasattr(args, "config") else None
    # Same residency binding as `run_server`: judge a `--project <checkout>`
    # store against the served checkout, not the launch directory, so `status`
    # and `serve` give the same verdict for a checkout-resident store. `status`
    # is one-shot, so the binding is scoped to the load and cleared afterwards
    # rather than left set for the process (unlike `serve`, which reloads
    # configs for its whole lifetime).
    trust_store.set_active_project_root(project_root)
    try:
        configs = load_configs(
            project_root=project_root, custom_config_path=config_path
        )
    finally:
        trust_store.set_active_project_root(None)

    # Exclude self-referential gateway entries (e.g. pmcp/mcp-gateway)
    # so `pmcp status` only reports downstream servers.
    configs = filter_self_references(configs, suppress_warnings=True)

    # Filter by policy
    return [c for c in configs if policy_manager.is_server_allowed(c.name)]


def _status_header_resolution(
    configs: list[ResolvedServerConfig], project_root: Path | None
) -> tuple[dict[str, ResolvedServerConfig], dict[str, list[str]], dict[str, str]]:
    """Resolve remote auth once; retain status's distinct missing/unavailable states."""
    from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers
    from pmcp.types import RemoteMcpServerConfig

    env_lookup = build_remote_header_env_lookup(project_root)
    resolved: dict[str, ResolvedServerConfig] = {}
    missing: dict[str, list[str]] = {}
    unavailable: dict[str, str] = {}
    for config in configs:
        if config.credential_unavailable is not None:
            unavailable[config.name] = config.credential_unavailable
            continue
        if isinstance(config.config, RemoteMcpServerConfig):
            resolution = resolve_remote_headers(config.config.headers, env_lookup)
            if resolution.unavailable_env_vars:
                first = sorted(resolution.unavailable_env_vars)[0]
                unavailable[config.name] = resolution.unavailable_env_vars[first]
                continue
            if resolution.missing_env_vars:
                missing[config.name] = resolution.missing_env_vars
                continue
            effective = RemoteMcpServerConfig.model_validate(
                {**dict(config.config), "headers": resolution.resolved_headers}
            )
            config = ResolvedServerConfig.model_validate(
                {**dict(config), "config": effective}
            )
        resolved[config.name] = config
    return resolved, missing, unavailable


async def run_status(args: argparse.Namespace) -> None:
    """Display gateway and server status."""
    import json
    import time
    from datetime import datetime

    from pmcp.client.manager import ClientManager
    from pmcp.policy.policy import PolicyManager
    from pmcp.types import ServerStatusEnum

    setup_logging(args.log_level)
    logger = logging.getLogger(__name__)

    # Apply the same operator-provenance gate as serve before policy discovery.
    resolve_env_config_and_policy(args)
    # Initialize components
    policy_path = args.policy if hasattr(args, "policy") else None
    policy_manager = PolicyManager(
        policy_path, project_root=getattr(args, "project", None)
    )
    client_manager = ClientManager(
        max_tools_per_server=policy_manager.get_max_tools_per_server()
    )

    live_snapshot = await _query_running_gateway_status(args, policy_manager)
    if live_snapshot is not None:
        live_snapshot = _sanitize_cli_payload(live_snapshot)
        servers = live_snapshot.get("servers", [])
        if not isinstance(servers, list):
            servers = []

        if args.json:
            print(json.dumps(live_snapshot, indent=2))
            return

        online = sum(
            1
            for s in servers
            if isinstance(s, dict) and s.get("status") == ServerStatusEnum.ONLINE.value
        )
        offline = len(servers) - online

        print("PMCP Status")
        print("==================\n")
        print(f"PMCP Gateway: reachable ({shown_gateway_url()})")
        diagnostics = live_snapshot.get("gateway_diagnostics")
        auth_semantics = (
            diagnostics.get("auth_state_semantics")
            if isinstance(diagnostics, dict)
            else None
        )

        if servers:
            print(f"\nDownstream Server State ({online} online, {offline} offline):")
            for s in servers:
                if not isinstance(s, dict):
                    continue
                status = s.get("status", "unknown")
                if status == ServerStatusEnum.ONLINE.value:
                    icon = "\u2713"
                    details = f"{s.get('tool_count', 0):>3} tools"
                else:
                    icon = "\u2717"
                    details = f"({sanitize_auth_diagnostic(s.get('error') or status)})"
                auth_detail = _format_auth_evidence(
                    s,
                    verbose=args.verbose,
                    semantics=auth_semantics
                    if isinstance(auth_semantics, dict)
                    else None,
                )
                if auth_detail:
                    details = f"{details}  {auth_detail}"
                if args.verbose and s.get("startup_policy"):
                    policy_parts = [f"policy={s.get('startup_policy')}"]
                    if s.get("startup_source"):
                        policy_parts.append(f"source={s.get('startup_source')}")
                    if s.get("startup_skip_reason"):
                        policy_parts.append(f"reason={s.get('startup_skip_reason')}")
                    if s.get("startup_env_var"):
                        policy_parts.append(f"env={s.get('startup_env_var')}")
                    policy_missing_env_vars = s.get("missing_env_vars")
                    if (
                        isinstance(policy_missing_env_vars, list)
                        and policy_missing_env_vars
                    ):
                        policy_parts.append(
                            "missing_env="
                            + ",".join(str(v) for v in policy_missing_env_vars)
                        )
                    details = f"{details}  {' '.join(policy_parts)}"
                if args.verbose and s.get("protocol_version"):
                    details = f"{details}  protocol={s.get('protocol_version')}"
                print(f"  {icon} {s.get('name', ''):<16} {status:<10} {details}")
        else:
            print("No servers found.")

        print(f"\nTools: {live_snapshot.get('total_tools', 0)} indexed")
        last_refresh = live_snapshot.get("last_refresh_ts", time.time())
        if isinstance(last_refresh, (int, float)):
            elapsed = time.time() - float(last_refresh)
            if elapsed < 60:
                time_str = "just now"
            elif elapsed < 3600:
                time_str = f"{int(elapsed / 60)} minutes ago"
            else:
                time_str = f"{int(elapsed / 3600)} hours ago"
            print(f"Last refresh: {time_str}")

        if args.pending:
            pending_requests = live_snapshot.get("pending_requests", [])
            if isinstance(pending_requests, list) and pending_requests:
                print(f"\nPending Requests ({len(pending_requests)}):")
                for p in pending_requests:
                    if not isinstance(p, dict):
                        continue
                    warn = " \u26a0" if p.get("state") == "stalled" else ""
                    print(
                        f"  {p.get('tool_id', '')}  {p.get('elapsed_seconds', 0):.1f}s  [{p.get('state', 'unknown')}]{warn}"
                    )
            else:
                print("\nNo pending requests.")

        if args.verbose:
            diagnostics = live_snapshot.get("gateway_diagnostics")
            if isinstance(diagnostics, dict):
                print("\nGateway Diagnostics:")
                transport = diagnostics.get("transport")
                if transport:
                    print(f"  Transport: {transport}")
                header_compat = diagnostics.get("header_compatibility")
                if isinstance(header_compat, dict) and header_compat:
                    states = ", ".join(
                        f"{key}={value}" for key, value in sorted(header_compat.items())
                    )
                    print(f"  Headers: {states}")
                print(
                    "  Trace: "
                    f"{'supported' if diagnostics.get('trace_context_supported') else 'disabled'}"
                )
                if diagnostics.get("audit_enabled"):
                    print(
                        "  Audit: "
                        f"enabled buffer={diagnostics.get('audit_buffer_size', 0)}"
                    )
                if diagnostics.get("rate_limit_enabled"):
                    print(f"  Rate limit: {diagnostics.get('rate_limit_rpm')} rpm")
                if diagnostics.get("auth_metadata_present"):
                    print("  Auth metadata: present")
            print(f"\nRevision: {live_snapshot.get('revision_id', '')}")

        return

    allowed_configs = _load_status_configs(args, policy_manager)
    _, missing_env_vars_by_server, unavailable_reason_by_server = (
        _status_header_resolution(allowed_configs, getattr(args, "project", None))
    )

    def _auth_state(name: str) -> str:
        if name in unavailable_reason_by_server:
            return "credential_unavailable"
        if missing_env_vars_by_server.get(name):
            return "missing_auth"
        return "none"

    if not allowed_configs:
        if args.json:
            print(
                json.dumps(
                    {"servers": [], "tools": 0, "message": "No servers configured"}
                )
            )
        else:
            print("No MCP servers configured.")
        return

    try:
        if getattr(args, "probe", False):
            from pmcp.types import ServerStatus

            probe_configs = [
                c for c in allowed_configs if c.name not in unavailable_reason_by_server
            ]
            logger.info(f"Connecting to {len(probe_configs)} servers...")
            await client_manager.connect_all(probe_configs)
            statuses = client_manager.get_all_server_statuses()
            reported = {s.name for s in statuses}
            statuses.extend(
                ServerStatus(name=name, status=ServerStatusEnum.OFFLINE, tool_count=0)
                for name in unavailable_reason_by_server
                if name not in reported
            )
            tools = client_manager.get_all_tools()
        else:
            # Default: lazy view. `status` is a read-only command, so it must not
            # spawn/connect every configured server as a side effect. Use --probe
            # to opt into active connection.
            from pmcp.types import ServerStatus

            statuses = [
                ServerStatus(
                    name=config.name,
                    status=ServerStatusEnum.OFFLINE
                    if config.credential_unavailable in HELD_NAME_REASONS
                    else ServerStatusEnum.LAZY,
                    tool_count=0,
                )
                for config in allowed_configs
            ]
            tools = []
        revision_id, last_refresh = client_manager.get_registry_meta()

        # Filter by server if specified
        if args.server:
            statuses = [s for s in statuses if s.name == args.server]
            tools = [t for t in tools if t.server_name == args.server]

        if args.json:
            # JSON output
            output = {
                "revision_id": revision_id,
                "last_refresh_ts": last_refresh,
                "last_refresh_iso": datetime.fromtimestamp(last_refresh).isoformat(),
                "servers": [
                    {
                        "name": s.name,
                        "status": s.status.value,
                        "tool_count": s.tool_count,
                        "resource_count": s.resource_count,
                        "prompt_count": s.prompt_count,
                        "protocol_version": s.protocol_version,
                        "server_capabilities": s.server_capabilities,
                        "last_error": sanitize_auth_diagnostic(s.last_error)
                        if s.last_error
                        else None,
                        "missing_env_vars": missing_env_vars_by_server.get(s.name, []),
                        "auth_state": _auth_state(s.name),
                        "credential_reason": unavailable_reason_by_server.get(s.name),
                        "next_step": next_step_for(
                            unavailable_reason_by_server.get(s.name, "")
                        ),
                        "pending_requests": s.pending_request_count,
                        "avg_response_time_ms": s.avg_response_time_ms,
                    }
                    for s in statuses
                ],
                "total_tools": len(tools),
            }

            if args.pending:
                pending = client_manager.get_pending_requests(args.server)
                output["pending_requests"] = [
                    {
                        "request_id": f"{p.server_name}::{p.request_id}",
                        "tool_id": p.tool_id,
                        "elapsed_seconds": time.time() - p.started_at,
                        "state": client_manager.get_request_state(p).value,
                    }
                    for p in pending
                ]

            print(json.dumps(output, indent=2))
        else:
            # Human-readable output
            online = sum(1 for s in statuses if s.status == ServerStatusEnum.ONLINE)
            offline = len(statuses) - online

            print("PMCP Status")
            print("==================\n")
            print("PMCP Gateway: local fallback (no live gateway snapshot)")

            if statuses:
                print(
                    f"\nDownstream Server State ({online} online, {offline} offline):"
                )
                for s in statuses:
                    if s.status == ServerStatusEnum.ONLINE:
                        icon = "\u2713"  # checkmark
                        avg_time = (
                            f"{s.avg_response_time_ms:.0f}ms"
                            if s.avg_response_time_ms
                            else "<1s"
                        )
                        details = f"{s.tool_count:>3} tools   {avg_time} avg"
                    else:
                        icon = "\u2717"  # x mark
                        details = f"({sanitize_auth_diagnostic(s.last_error or s.status.value)})"
                    if args.verbose and s.protocol_version:
                        details = f"{details}  protocol={s.protocol_version}"
                    missing_env_vars = missing_env_vars_by_server.get(s.name, [])
                    auth_detail = _format_auth_evidence(
                        {
                            "auth_state": _auth_state(s.name),
                            "credential_reason": unavailable_reason_by_server.get(
                                s.name
                            ),
                            "missing_env_vars": missing_env_vars,
                            "next_step": f"gateway.auth_connect(server_name='{s.name}')"
                            if missing_env_vars
                            else next_step_for(
                                unavailable_reason_by_server.get(s.name, "")
                            ),
                        },
                        verbose=args.verbose,
                    )
                    if auth_detail:
                        details = f"{details}  {auth_detail}"

                    print(f"  {icon} {s.name:<16} {s.status.value:<10} {details}")
            else:
                print("No servers found.")

            print(f"\nTools: {len(tools)} indexed")

            # Format last refresh time
            elapsed = time.time() - last_refresh
            if elapsed < 60:
                time_str = "just now"
            elif elapsed < 3600:
                time_str = f"{int(elapsed / 60)} minutes ago"
            else:
                time_str = f"{int(elapsed / 3600)} hours ago"
            print(f"Last refresh: {time_str}")

            if args.pending:
                pending = client_manager.get_pending_requests(args.server)
                if pending:
                    print(f"\nPending Requests ({len(pending)}):")
                    for p in pending:
                        elapsed_s = time.time() - p.started_at
                        state = client_manager.get_request_state(p)
                        warn = " \u26a0" if state.value == "stalled" else ""
                        print(f"  {p.tool_id}  {elapsed_s:.1f}s  [{state.value}]{warn}")
                else:
                    print("\nNo pending requests.")

            if args.verbose:
                print(f"\nRevision: {revision_id}")

    finally:
        # Disconnect from all servers
        await client_manager.disconnect_all()


#: ``pmcp logs --level`` choices -> the level name a log line carries.
_LOG_LEVEL_NAMES = {
    "debug": "DEBUG",
    "info": "INFO",
    "warn": "WARNING",
    "error": "ERROR",
}
#: The start of a text-format record (`setup_logging`'s ``text_format``).
_TEXT_RECORD = re.compile(r"\[[^\]]*\] \[(DEBUG|INFO|WARNING|ERROR|CRITICAL)\]")
#: A damaged line: it opens like a record of either format, or holds bytes that
#: could not be decoded.
_DAMAGED_RECORD = re.compile(r'\[\d|\{"|.*\ufffd')


class _LogLevelFilter:
    """Whether each line of the log, read in order, is at the level asked for.

    Reads both log formats, which one file can mix. A line that does not open
    a record (a traceback, a message with line breaks) belongs to the record
    above it. A line whose level cannot be read -- a damaged record, or text
    above the first record -- is kept, so it is never hidden silently
    (Consiliency/pmcp#365).
    """

    def __init__(self, level: str | None) -> None:
        self._wanted = _LOG_LEVEL_NAMES[level] if level else None
        self._keep = True

    def matches(self, line: str) -> bool:
        if self._wanted is None:
            return True
        level = self._level_of(line)
        if level is not None:
            self._keep = level == self._wanted
        elif _DAMAGED_RECORD.match(line):
            self._keep = True
        return self._keep

    @staticmethod
    def _level_of(line: str) -> str | None:
        text = _TEXT_RECORD.match(line)
        if text is not None:
            return text.group(1)
        if not line.startswith("{"):
            return None
        try:
            record = load_json(line, source="log line")
        except Exception:  # noqa: BLE001 - a damaged line has no readable level
            return None
        level = record.get("level") if isinstance(record, dict) else None
        return level if isinstance(level, str) else None


def _print_log_line(line: str) -> None:
    """Print a line of the log, whatever the output's encoding lacks.

    A character it cannot encode is shown as its backslash escape. U+FFFD is a
    common one: it stands for the bytes of the log that are not text.
    """
    try:
        print(line)
    except UnicodeEncodeError:
        encoding = sys.stdout.encoding
        print(line.encode(encoding, "backslashreplace").decode(encoding))


async def run_logs(args: argparse.Namespace) -> None:
    """View gateway logs."""

    if not LOG_FILE.exists():
        print("No log file found. Start the gateway first to generate logs.")
        print(f"Log file location: {LOG_FILE}")
        return

    level_filter = _LogLevelFilter(args.level)

    def filter_line(line: str) -> bool:
        """Check if line matches filters."""
        # First, for every line: the filter follows the records in order.
        if not level_filter.matches(line):
            return False
        if args.server:
            if args.server not in line:
                return False
        return True

    def read_last_lines(n: int) -> list[str]:
        """The last n lines that match, however far back they are.

        The rotated files come first, oldest to newest, so the filter sees the
        records in the order they were written. A negative n leaves out that
        many of the first lines.
        """
        rotated = [
            LOG_FILE.with_name(f"{LOG_FILE.name}.{number}")
            for number in range(_LOG_BACKUPS, 0, -1)
        ]
        lines: list[str] = []
        for path in [*rotated, LOG_FILE]:
            try:
                with open(path, errors="replace") as f:
                    lines += [line.rstrip() for line in f if filter_line(line)]
            except FileNotFoundError:
                continue  # never written, or a rotation just moved it
            except OSError:
                if path == LOG_FILE:
                    raise
                print(f"Skipped {path}: it could not be read.", file=sys.stderr)
        return lines[-n:] if n else []

    def log_size() -> int:
        """The current file's size; 0 while a rotation is replacing it."""
        try:
            return LOG_FILE.stat().st_size
        except FileNotFoundError:
            return 0

    # Show initial lines
    lines = read_last_lines(args.tail)
    for line in lines:
        _print_log_line(line)

    # Follow mode
    if args.follow:
        print("\n--- Following logs (Ctrl+C to stop) ---\n")
        try:
            last_pos = log_size()
            while True:
                await asyncio.sleep(0.5)
                current_size = log_size()
                if current_size > last_pos:
                    try:
                        with open(LOG_FILE, errors="replace") as f:
                            f.seek(last_pos)
                            new_lines = f.readlines()
                    except FileNotFoundError:  # rotated since its size was read
                        new_lines, current_size = [], 0
                    for line in new_lines:
                        if filter_line(line):
                            _print_log_line(line.rstrip())
                    last_pos = current_size
                elif current_size < last_pos:
                    # File was rotated
                    last_pos = 0
        except KeyboardInterrupt:
            print("\nStopped following logs.")


async def run_init(args: argparse.Namespace) -> None:
    """Initialize PMCP configuration."""
    import json

    # The project named, else the one this process serves (Consiliency/pmcp#372
    # round 12): a project-scoped output follows the same root as every input.
    project_dir = resolve_project_root(args.project)
    config_path = project_dir / ".mcp.json"

    # Check if config already exists
    if config_path.exists() and not args.force:
        print(f"Configuration already exists: {config_path}")
        print("Use --force to overwrite.")
        return

    print("PMCP Configuration\n")

    # Load manifest to get available servers
    try:
        manifest = _manifest_for(project_dir)
        available_servers = list(manifest.servers.keys())
    except Exception:
        manifest = None
        available_servers = []
        print("Warning: Could not load server manifest.")

    # Curated setup starters surfaced during interactive init.
    # These are intentionally high-utility and high-adoption servers.
    recommended_servers = [
        "filesystem",
        "playwright",
        "context7",
        "github",
        "postgres",
        "sqlite",
        "supabase",
        "notion",
        "firecrawl",
        "tavily",
        "browser-use",
        "chrome-devtools",
        "brightdata",
    ]

    selected_servers: dict[str, dict] = {}

    print("Select MCP servers to enable:\n")
    for name in recommended_servers:
        if name not in available_servers or manifest is None:
            continue

        server = manifest.get_server(name)
        if server is None:
            continue

        prompt = f"  Enable {name} ({server.description})? [y/N]: "
        response = input(prompt).strip().lower()

        if response in ("y", "yes"):
            config: dict[str, object] = {
                "command": server.command,
                "args": server.args,
            }

            # Check for API key. Resolve availability through the server's
            # (optionally namespaced) storage key so a credential stored under a
            # secret_key like BRIGHTDATA_API_TOKEN is recognized. Do NOT write a
            # {env_var: "${env_var}"} placeholder: for a server's own key it
            # counts as not set — PMCP resolves the credential from the store at
            # load time anyway.
            if server.env_var:
                from pmcp.manifest.loader import (
                    credential_lookup_keys,
                    credential_name,
                    credential_requirement,
                    credential_storage_key,
                    own_overlay_key,
                )

                requirement = credential_requirement(server)
                if requirement.required:
                    # Stops at the first typed answer (an unreadable user
                    # store): the legacy key after it is never consulted
                    # (Consiliency/pmcp#487).
                    unavailable: str | None = None
                    found_key: str | None = None
                    for k in credential_lookup_keys(server):
                        try:
                            if credential_value(k, root=project_dir):
                                found_key = k
                                break
                        except CredentialUnavailableError as exc:
                            unavailable = exc.reason
                            break
                    storage_key = credential_storage_key(server) or server.env_var
                    if found_key:
                        print(f"    Found {found_key} in environment")
                    elif unavailable:
                        print(
                            f"    Note: credential_unavailable ({unavailable}): "
                            "pmcp cannot read your user credential store; run "
                            "`pmcp doctor`"
                        )
                    else:
                        print(
                            f"    Note: store the credential with "
                            f"`pmcp secrets set {storage_key}` (it prompts for "
                            f"the value)"
                        )
                elif requirement.relaxed_by:
                    print(
                        f"    No credential needed — {requirement.relaxed_by} "
                        f"selects a self-hosted endpoint"
                    )
                elif own_overlay_key(server) is not None:
                    print("    The key in your manifest overlay is used")
                else:
                    print(f"    Optional credential: {credential_name(server)}")

            selected_servers[name] = config
            print(f"    Added {name}")

    if not selected_servers:
        print("\nNo servers selected. Creating minimal config...")
        selected_servers["filesystem"] = {
            "command": "npx",
            "args": ["-y", "@modelcontextprotocol/server-filesystem", "."],
        }

    # Write config
    config_data = {"mcpServers": selected_servers}

    config_path.parent.mkdir(parents=True, exist_ok=True)
    with open(config_path, "w") as f:
        json.dump(config_data, f, indent=2)

    print(f"\nConfiguration saved to: {config_path}")
    print(f"Servers configured: {len(selected_servers)}")
    print(
        f"\nTo approve the file, run: pmcp trust approve {operator_safe(str(config_path))}"
        "\nThen run 'pmcp' to start the gateway."
    )


SETUP_PROFILES: dict[str, dict[str, str]] = {
    "local-stdio": {"mode": "stdio"},
    "shared-local-http": {"mode": "http"},
    "authenticated-shared-http": {"mode": "http", "authenticated": "1"},
    "ci": {"mode": "stdio", "ci": "1"},
}


def _build_setup_config(
    mode: str, client: str, *, authenticated: bool = False, ci: bool = False
) -> dict:
    """Build client config snippet for PMCP."""
    if client == "claude":
        if mode in ("sse", "http"):
            server: dict[str, object] = {
                "type": "http",
                "url": "http://127.0.0.1:3344/mcp",
            }
            if authenticated:
                server["headers"] = {"Authorization": "Bearer ${PMCP_AUTH_TOKEN}"}
            return {
                "mcpServers": {
                    "pmcp": server,
                }
            }
        env = {"PMCP_LOG_LEVEL": "error"} if ci else None
        server = {"command": "pmcp", "args": []}
        if env:
            server["env"] = env
        return {
            "mcpServers": {
                "pmcp": server,
            }
        }

    # OpenCode
    if mode in ("sse", "http"):
        server = {
            "type": "remote",
            "url": "http://127.0.0.1:3344/mcp",
            "enabled": True,
        }
        if authenticated:
            server["headers"] = {"Authorization": "Bearer ${PMCP_AUTH_TOKEN}"}
        return {
            "mcp": {
                "pmcp": server,
            }
        }
    server = {"type": "local", "command": "pmcp", "enabled": True}
    if ci:
        server["environment"] = {"PMCP_LOG_LEVEL": "error"}
    return {
        "mcp": {
            "pmcp": server,
        }
    }


def _setup_profile_options(args: argparse.Namespace) -> tuple[str, bool, bool]:
    if not getattr(args, "profile", None):
        return args.mode, False, False
    profile = SETUP_PROFILES[args.profile]
    return (
        profile.get("mode", args.mode),
        profile.get("authenticated") == "1",
        profile.get("ci") == "1",
    )


def _get_setup_target_path(client: str) -> Path:
    """Get the destination config path for a supported client."""
    # Home-scoped (Consiliency/pmcp#372 round 22): refused while a checkout
    # controls the home directory.
    from pmcp.home_identity import home_path

    home = home_path()
    if client == "claude":
        return home / ".mcp.json"
    return home / ".config" / "opencode" / "opencode.json"


def _merge_setup_config(existing: dict, generated: dict) -> dict:
    """Merge generated top-level config keys into existing config.

    The generated ``pmcp`` entry replaces the existing one, but a Claude Code
    entry keeps the user's ``alwaysLoad``. Only a boolean: with ``null`` there,
    Claude Code drops the whole server.
    """
    merged = dict(existing)
    for key, value in generated.items():
        if isinstance(value, dict):
            current = merged.get(key)
            if not isinstance(current, dict):
                current = {}
            for name, entry in value.items():
                old = current.get(name)
                if key == "mcpServers" and isinstance(old, dict):
                    if isinstance(old.get("alwaysLoad"), bool):
                        entry = {**entry, "alwaysLoad": old["alwaysLoad"]}
                current[name] = entry
            merged[key] = current
        else:
            merged[key] = value
    return merged


def _atomic_write_json(path: Path, data: dict) -> None:
    """Atomically write JSON data to path, at 0600, through a symlinked config.

    A client config kept in a dotfiles repository and symlinked into place is
    written to its target, the link left intact (``pmcp.atomic_write``). This is
    not the startup-policy editor's ``.mcp.json`` write, which refuses a link
    (``symlinked_config``) because it records trust against the file's identity;
    ``pmcp setup`` records no trust.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2) + "\n"
    # confine_to=None: the target is ~/.mcp.json or ~/.config/opencode/opencode.json,
    # fixed under the operator's home; no checkout chooses it.
    atomic_write(
        path, text.encode("utf-8"), confine_to=None, mode=0o600, prefix=".pmcp-setup-"
    )


def run_setup(args: argparse.Namespace) -> None:
    """Render or write PMCP config for a supported client."""
    mode, authenticated, ci = _setup_profile_options(args)
    config = _build_setup_config(
        mode=mode,
        client=args.client,
        authenticated=authenticated,
        ci=ci,
    )

    if not args.write:
        print(json.dumps(config, indent=2))
        return

    target_path = _get_setup_target_path(args.client)
    existing: dict = {}
    # Only ENOENT/ENOTDIR is "no config yet"; a config the system refuses to
    # look up (ELOOP, EACCES) must not be read as empty and then replaced.
    if not is_absent(target_path):
        try:
            parsed = load_json(target_path.read_text(), source="client config")
            if isinstance(parsed, dict):
                existing = parsed
            else:
                raise ValueError("Top-level config must be a JSON object")
        except Exception as exc:
            print(
                f"Error: Could not parse existing config at {target_path}: {exception_text(exc)}",
                file=sys.stderr,
            )
            sys.exit(1)

    merged = _merge_setup_config(existing, config)
    _atomic_write_json(target_path, merged)
    print(f"Wrote PMCP setup to: {target_path}")


def _warn_missing_config(args: argparse.Namespace) -> None:
    """A mistyped ``-c`` file reads like one that says nothing."""
    path = getattr(args, "config", None)
    if path is not None and not os.path.lexists(path):
        print(f"Warning: the -c file {path} does not exist", file=sys.stderr)


def run_config(args: argparse.Namespace) -> None:
    """Run local config administration commands."""
    command = getattr(args, "config_command", None)
    _warn_missing_config(args)
    # The served project (`main` serves --project) and the global `-c/--config`
    # file, as the gateway reads them.
    custom_config_path = getattr(args, "config", None)
    configs = load_configs(
        project_root=getattr(args, "project", None),
        custom_config_path=custom_config_path,
    )
    manifest = load_manifest().servers
    known_names = {config.name for config in configs} | set(manifest)
    if command == "startup-policy":
        policy_output = get_startup_policy(
            custom_config_path=custom_config_path,
            known_server_names=known_names,
        )
        if args.json:
            print(policy_output.model_dump_json(indent=2))
            return
        for source in policy_output.sources:
            print(f"{source.source}: {source.path}")
            print(f"  autoStart: {', '.join(source.autoStart) or '-'}")
            print(f"  disableAutoStart: {', '.join(source.disableAutoStart) or '-'}")
        for diagnostic in policy_output.diagnostics:
            print(f"WARN {diagnostic.code}: {diagnostic.message}")
        return
    if command == "set-startup-policy":
        preview_output = set_startup_policy(
            StartupPolicyOperation(
                operation=args.operation,
                names=args.names,
                source=args.source,
                path=args.path,
                apply=args.apply,
                dry_run=not args.apply,
            ),
            custom_config_path=custom_config_path,
        )
        # A refused write is a failure (Consiliency/pmcp#365). A refused
        # preview is not: nothing was to be written.
        refused = args.apply and not preview_output.ok
        if args.json:
            print(preview_output.model_dump_json(indent=2))
            if refused:
                sys.exit(1)
            return
        print(preview_output.message)
        if preview_output.path:
            print(f"Source: {preview_output.path}")
        print(f"Before: {', '.join(preview_output.before_autoStart) or '-'}")
        print(f"After: {', '.join(preview_output.after_autoStart) or '-'}")
        if preview_output.approval_carried_forward:
            # #253: the write would otherwise have silently invalidated the
            # operator's own prior `pmcp trust approve` of this file.
            print("Trust approval carried forward to the rewritten file.")
        for diagnostic in preview_output.diagnostics:
            print(f"WARN {diagnostic.code}: {diagnostic.message}")
        if refused:
            sys.exit(1)
        return
    if command == "status":
        policy = get_startup_policy(
            custom_config_path=custom_config_path,
            known_server_names=known_names,
        )
        # As at startup: disableAutoStart in any file wins over every autoStart.
        disabled = {n for source in policy.sources for n in source.disableAutoStart}
        auto_started = {n for source in policy.sources for n in source.autoStart}
        rows = []
        for config in configs:
            eager = config.name in auto_started - disabled
            row = {
                "name": config.name,
                "source": config.source,
                "startup_policy": "eager" if eager else "lazy",
            }
            held = config.credential_unavailable
            if held in HELD_NAME_REASONS:
                # As gateway.config_status: nothing starts under this name.
                row["startup_policy"] = "skipped"
                row["credential_reason"] = held
                row["next_step"] = next_step_for(held) or ""
            rows.append(row)
        status_output: dict[str, Any] = {
            "servers": rows,
            "diagnostics": [d.model_dump() for d in policy.diagnostics],
        }
        # The operator's modern downstream peer: listed only when one is
        # opted in (or an opt-in was refused), so defaults print as before.
        from pmcp.config.modern import effective_modern_peer, modern_claim_refusals
        from pmcp.identity import filter_self_references

        # The same effective set gateway.refresh judges.
        modern_configs = filter_self_references(configs, suppress_warnings=True)
        modern = effective_modern_peer(modern_configs)
        modern_refusals = modern_claim_refusals(modern_configs)
        if modern is not None:
            status_output["modern_peer"] = {
                "server": modern.server_name,
                "origin": modern.origin,
                "revision": modern.revision,
                "route_allowlist": sorted(modern.route_allowlist),
                "credential_ref": modern.credential_ref,
                "definition_id": modern.definition_id,
            }
        if modern_refusals:
            status_output["modern_peer_refused"] = modern_refusals
        if args.json:
            print(json.dumps(status_output, indent=2))
            return
        for row in rows:
            line = f"{row['name']}: {row['startup_policy']} ({row['source']})"
            if "next_step" in row:
                line += f" {row['credential_reason']}: {row['next_step']}"
            print(line)
        if modern is not None:
            print(
                f"modern peer: {modern.server_name} {modern.origin} "
                f"{modern.revision} ({', '.join(sorted(modern.route_allowlist))})"
            )
        if modern_refusals:
            print(f"WARN modern_peer_refused: {', '.join(modern_refusals)}")
        for diagnostic in policy.diagnostics:
            print(f"WARN {diagnostic.code}: {diagnostic.message}")
        return
    print("Error: config subcommand required", file=sys.stderr)
    sys.exit(2)


def _is_pmcp_system_service_active() -> bool | None:
    """Return user-service status when systemd is available."""
    if os.name != "posix":
        return None
    if shutil.which("systemctl") is None:
        return None

    try:
        # Owned: killed with its group on every exit (round 8, codex F003).
        proc = run_captured(["systemctl", "--user", "is-active", "pmcp"])
    except OSError:
        return None

    return proc.returncode == 0 and proc.stdout.strip() == "active"


def _load_local_mcp_json(project_root: Path | None) -> tuple[Path, dict | None]:
    """Load local .mcp.json, if present and valid JSON."""
    # The served project, or the one named (Consiliency/pmcp#372 round 12).
    base_dir = resolve_project_root(project_root)
    config_path = base_dir / ".mcp.json"
    # Not `Path.exists`, which raises for a folder pmcp may not search.
    if not os.path.exists(config_path):
        return config_path, None

    try:
        with open(config_path) as f:
            parsed = load_json_file(f, source="client config")
            return config_path, parsed if isinstance(parsed, dict) else None
    except Exception:
        return config_path, None


def _extract_mode_signals(
    config_data: dict | None,
) -> tuple[list[str], list[tuple[str, str]]]:
    """Extract local command entries and SSE URLs from mcpServers."""
    command_servers: list[str] = []
    sse_endpoints: list[tuple[str, str]] = []

    if not isinstance(config_data, dict):
        return command_servers, sse_endpoints

    servers = config_data.get("mcpServers")
    if not isinstance(servers, dict):
        return command_servers, sse_endpoints

    for name, server_cfg in servers.items():
        if not isinstance(server_cfg, dict):
            continue
        command = server_cfg.get("command")
        if isinstance(command, str) and command.strip():
            command_servers.append(name)
        if server_cfg.get("type") == "sse":
            url = server_cfg.get("url")
            if isinstance(url, str) and url.strip():
                sse_endpoints.append((name, url.strip()))

    return command_servers, sse_endpoints


async def _probe_sse_endpoint(url: str, timeout_s: float) -> tuple[bool, str]:
    """Probe SSE endpoint and return (ok, details)."""
    import httpx

    try:
        timeout = httpx.Timeout(timeout=timeout_s)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            async with client.stream(
                "GET",
                url,
                headers={"Accept": "text/event-stream"},
            ) as response:
                if response.status_code == 200:
                    return True, "endpoint responded with HTTP 200"
                return False, f"endpoint returned HTTP {response.status_code}"
    except Exception as exc:
        return False, sanitize_auth_diagnostic(exc)


async def _probe_http_health(timeout_s: float) -> tuple[bool, str, int | None]:
    """Probe gateway /health and return (ok, details, status_code).

    status_code is the HTTP status when the gateway responded (even on an error
    status like 401/403), or None when the gateway was unreachable. Sends no
    credential, not the gateway URL's userinfo either: what answers is not
    known to be the operator's gateway (Consiliency/pmcp#501).
    """
    import httpx

    url = queried_gateway_url()
    if url is None:
        return False, unusable_gateway_url(), None
    safe_url = url
    try:
        timeout = httpx.Timeout(timeout=timeout_s)
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=True) as client:
            response = await client.get(url)
        if response.status_code == 200:
            detail = f"{safe_url} reachable"
            try:
                payload = response.json()
                diagnostics = payload.get("gateway_diagnostics")
            except Exception:
                payload = {}
                diagnostics = None
            if isinstance(diagnostics, dict):
                transport = diagnostics.get("transport")
                trace = diagnostics.get("trace_context_supported")
                rate = diagnostics.get("rate_limit_rpm")
                parts = []
                if transport:
                    parts.append(f"transport={transport}")
                if trace is not None:
                    parts.append(f"trace={'supported' if trace else 'disabled'}")
                if rate:
                    parts.append(f"rate_limit={rate}rpm")
                if diagnostics.get("auth_state_semantics"):
                    parts.append("auth_semantics=available")
                if diagnostics.get("auth_metadata_present"):
                    parts.append("auth_metadata=present")
                audit_events = payload.get("audit_events")
                if isinstance(audit_events, list):
                    parts.append(f"audit_events={len(audit_events)}")
                if parts:
                    detail = f"{detail} ({', '.join(parts)})"
            return True, detail, 200
        return (
            False,
            f"{safe_url} returned HTTP {response.status_code}",
            response.status_code,
        )
    except Exception as exc:
        return (
            False,
            sanitize_auth_diagnostic(
                f"{safe_url} unreachable ({exc.__class__.__name__}: {exception_text(exc)})"
            ),
            None,
        )


async def run_doctor(args: argparse.Namespace) -> None:
    """Diagnose local PMCP conflict conditions and suggest fixes."""
    setup_logging(args.log_level)

    if getattr(args, "probe", None) is not None:
        import math
        from dataclasses import asdict

        from pmcp.cli_commands.doctor import probe_eligible_target
        from pmcp.client.probe import ProbeReport, Reason, probe_transport
        from pmcp.policy.policy import PolicyManager

        if not math.isfinite(args.timeout) or args.timeout < 0:
            raise SystemExit("probe timeout must be finite and nonnegative")
        resolve_env_config_and_policy(args)
        project_root = getattr(args, "project", None)
        policy_manager = PolicyManager(
            getattr(args, "policy", None), project_root=project_root
        )
        configs = _load_status_configs(args, policy_manager)
        selected = [config for config in configs if config.name == args.probe]
        # Modern definitions use their own operator credential. Even resolving
        # unused legacy headers would let project placeholders gate this probe.
        if selected and (
            selected[0].modern_definition is not None
            or selected[0].modern_refusal is not None
        ):
            config: ResolvedServerConfig | None = selected[0]
            missing: dict[str, list[str]] = {}
            unavailable: dict[str, str] = {}
        else:
            resolved, missing, unavailable = _status_header_resolution(
                selected, project_root
            )
            config = resolved.get(args.probe)
        if config is None:
            # Do not expose a denied/untrusted definition's transport or values.
            reason: Reason = (
                "credential_unavailable"
                if args.probe in missing or args.probe in unavailable
                else "unavailable"
            )
            transport = probe_transport(selected[0]) if selected else "unknown"
            report = ProbeReport(args.probe, transport, reason=reason)
        else:
            report = await probe_eligible_target(
                config, timeout=args.timeout, project_root=project_root
            )
        print(json.dumps(asdict(report), indent=2))
        return

    checks: list[tuple[str, str, str]] = []

    from pmcp.home_identity import optional_home_path
    from pmcp.identity import singleton_lock_held

    # The lock file persists between runs (Consiliency/pmcp#372 round 32): what
    # matters is whether a gateway HOLDS it, not whether it exists. The same
    # directory `run_server` locks, so a custom one is not reported as free.
    custom_lock_dir = _resolve_lock_dir(args)
    if custom_lock_dir is not None:
        lock_name = operator_safe(str(custom_lock_dir / "gateway.lock"))
        state = singleton_lock_held(custom_lock_dir)
    else:
        lock_name = "~/.pmcp/gateway.lock"
        lock_dir = optional_home_path(".pmcp")
        state = (
            singleton_lock_held(lock_dir, home_scoped=True)
            if lock_dir is not None
            else "absent"
        )
    if state == "held":
        checks.append(
            (
                "lock",
                "warn",
                f"A gateway holds the singleton lock ({lock_name}): another "
                "local launch will not start. Use the running gateway, or stop it first.",
            )
        )
    elif state == "unusable":
        checks.append(
            (
                "lock",
                "warn",
                f"{lock_name} is not a plain regular file (a link, a fifo, a "
                "directory or a file with other names); a gateway refuses it. Remove "
                f"it: rm {lock_name}",
            )
        )
    elif state == "free":
        checks.append(
            (
                "lock",
                "ok",
                "No gateway holds the singleton lock (the lock file is left between "
                "runs and is harmless).",
            )
        )
    else:
        checks.append(("lock", "ok", "No gateway lock file detected."))

    service_active = _is_pmcp_system_service_active()
    config_path, config_data = _load_local_mcp_json(
        args.project if hasattr(args, "project") else None
    )
    command_servers, _sse_endpoints = _extract_mode_signals(config_data)

    if service_active and command_servers:
        # `.mcp.json` keys, named through `operator_safe` (F001).
        joined = ", ".join(sorted(operator_safe(str(n)) for n in command_servers))
        checks.append(
            (
                "mode",
                "fail",
                f"Local config {operator_safe(str(config_path))} uses command mode for [{joined}] while system service is active. Use remote URL instead of command (type: http, url: http://127.0.0.1:3344/mcp).",
            )
        )
    elif service_active:
        checks.append(
            (
                "mode",
                "ok",
                "System service is active and no local command conflict was found.",
            )
        )
    else:
        checks.append(("mode", "ok", "No active PMCP system service detected."))

    probe_result = await _probe_http_health(args.timeout)
    http_ok, http_detail = probe_result[0], probe_result[1]
    http_status = probe_result[2] if len(probe_result) > 2 else None
    if http_ok:
        checks.append(
            ("http", "ok", f"Gateway /health reachability OK: {http_detail}.")
        )
    elif http_status in (401, 403, 407):
        checks.append(
            (
                "http",
                "warn",
                "Gateway is up but /health requires authentication "
                f"(HTTP {http_status}): {http_detail}. pmcp's own /health needs "
                f"none: {PROXY_LOGIN}. Do not restart the gateway; set "
                "PMCP_GATEWAY_URL to its own address, or let /health through "
                "without a login.",
            )
        )
    else:
        checks.append(
            (
                "http",
                "warn",
                "Gateway /health reachability warning: "
                f"{http_detail}. Start pmcp --transport http or set "
                "PMCP_GATEWAY_URL if the gateway uses a custom URL.",
            )
        )

    checks.extend(
        collect_policy_diagnostics(args.project if hasattr(args, "project") else None)
    )

    checks.extend(
        collect_project_consent_diagnostics(
            args.project if hasattr(args, "project") else None
        )
    )

    from pmcp.servers_off import servers_off_message

    try:
        off = _servers_off(args)
    except Exception as exc:  # the other checks say what is wrong
        checks.append(("servers", "warn", f"Not checked: {exception_text(exc)}"))
    else:
        if off.unread:
            text = f"Could not read {', '.join(off.unread)}: servers can be missing."
            checks.append(("servers", "warn", text))
        if off.in_use:
            checks.append(("servers", "warn", servers_off_message(off.in_use)))
        elif apart := sorted({*off.unsure, *off.project_key}):
            text = f"Off, with a key that may be for something else: {', '.join(apart)}"
            checks.append(("servers", "ok", f"{text} (see pmcp trust list-servers)"))
        elif not off.unread:
            checks.append(("servers", "ok", "No server that you seem to use is off."))

    remote_checks = collect_remote_header_diagnostics(
        config_data, args.project if hasattr(args, "project") else None
    )
    checks.extend(
        collect_config_entry_diagnostics(
            args.project if hasattr(args, "project") else None,
            getattr(args, "config", None),
        )
    )
    if remote_checks:
        checks.extend(remote_checks)
    else:
        checks.append(("remote", "ok", "No remote downstream header issues detected."))

    credential_checks = collect_credential_diagnostics(
        args.project if hasattr(args, "project") else None
    )
    if credential_checks:
        checks.extend(credential_checks)
    else:
        checks.append(
            (
                "credentials",
                "ok",
                "No credential-layer issues detected (user store, inherited "
                "runtime variables, op:// values, duplicate keys).",
            )
        )

    # The 1Password service-account token (Consiliency/pmcp#487 plan 3.1).
    checks.extend(collect_token_diagnostics())

    # What each server's credential is and where it comes from, what the
    # serving gateway reports, and -- only when asked -- whether each
    # reference resolves (plan 3.10). Without --resolve no `op` is started.
    doctor_project = args.project if hasattr(args, "project") else None
    checks.extend(collect_credential_sources(doctor_project))
    checks.extend(
        collect_gateway_secret_refs(
            await fetch_gateway_health(args.timeout)
            if http_ok
            else None
            if http_status is None
            else NoHealthReport(http_status)
        )
    )
    if getattr(args, "resolve", False):
        checks.extend(
            await collect_resolution_diagnostics(
                doctor_project, getattr(args, "config", None)
            )
        )

    drift = detect_install_drift()
    if drift.has_drift:
        checks.append(
            (
                "install",
                "warn",
                (
                    f"pmcp is installed by BOTH uv tool ({drift.uv_path}) and "
                    f"pip --user ({drift.pip_user_site}). Whichever shim wins PATH "
                    "masks the other; upgrading one leaves the other stale. Remove "
                    "the inactive copy: 'python -m pip uninstall pmcp' or "
                    "'uv tool uninstall pmcp'."
                ),
            )
        )
    else:
        method = detect_install_method()
        checks.append(
            ("install", "ok", f"pmcp install method: {method} (no drift detected).")
        )

    # Last: it logs nothing, and the checks above say what is wrong with a file.
    given = argparse.Namespace(**vars(args))  # the gateway's file, also by variable
    resolve_env_config_and_policy(given)
    checks.extend(collect_exported_keys(doctor_project, getattr(given, "config", None)))

    status_icon = {"ok": "OK", "warn": "WARN", "fail": "FAIL"}
    print("PMCP Doctor")
    print("===========")
    for check_name, status, message in checks:
        icon = status_icon.get(status, status.upper())
        print(f"[{icon}] {check_name}: {message}")

    if any(status == "fail" for _, status, _ in checks):
        sys.exit(1)


def _restart_local_pmcp_service() -> None:
    """Best-effort restart of the local pmcp service (systemd user or launchd)."""
    if shutil.which("systemctl") and Path("/run/systemd/system").exists():
        probe = run_captured(["systemctl", "--user", "is-active", "pmcp.service"])
        if probe.returncode != 0:
            print("No active pmcp systemd user service found — skipping restart.")
            return
        print("Restarting pmcp systemd user service...")
        # Piped and echoed escaped, never the terminal's own descriptors
        # (Consiliency/pmcp#388 round 4, claude N-B).
        run_echoed(["systemctl", "--user", "restart", "pmcp.service"])
        return
    if sys.platform == "darwin" and shutil.which("launchctl"):
        label = f"gui/{os.getuid()}/com.user.pmcp"
        print(f"Kickstarting launchd {label}...")
        run_echoed(["launchctl", "kickstart", "-k", label])
        return
    print("No supported service manager detected — skipping restart.")


async def run_upgrade(args: argparse.Namespace) -> None:
    """Upgrade the pmcp package using the detected install method."""
    setup_logging(args.log_level)

    method = args.method
    if method == "auto":
        method = detect_install_method()
        if method == "unknown":
            print(
                "error: could not auto-detect install method (neither uv tool nor "
                "pip --user). Pass --method=uv or --method=pip explicitly, or "
                "reinstall pmcp from PyPI.",
                file=sys.stderr,
            )
            sys.exit(2)

    if method == "uv":
        cmd = ["uv", "tool", "upgrade", "pmcp"]
    elif method == "pip":
        cmd = [
            sys.executable,
            "-m",
            "pip",
            "install",
            "-U",
            "--user",
            "--break-system-packages",
            "pmcp",
        ]
    else:
        print(f"error: unsupported --method={method}", file=sys.stderr)
        sys.exit(2)

    if args.dry_run:
        print(f"[dry-run] would run: {' '.join(cmd)}")
        return

    print(f"Upgrading pmcp via {method}: {' '.join(cmd)}")
    try:
        # The installer's output, piped and echoed escaped as it arrives
        # (Consiliency/pmcp#388 round 4, claude N-B).
        returncode = run_echoed(cmd)
    except FileNotFoundError as exc:
        print(f"error: {exception_text(exc)}", file=sys.stderr)
        sys.exit(1)
    if returncode != 0:
        print(
            f"error: upgrade command failed with exit {returncode}",
            file=sys.stderr,
        )
        sys.exit(returncode)

    drift = detect_install_drift()
    if drift.has_drift:
        print(
            "\nwarning: pmcp is installed by BOTH uv tool and pip --user. The copy "
            f"that was upgraded is {method}; the other is now stale and will mask "
            "the upgrade if PATH order changes. Run 'pmcp doctor' for details."
        )

    if args.restart_service:
        _restart_local_pmcp_service()


def _resolve_lock_dir(args: argparse.Namespace) -> Path | None:
    """The lock directory the operator chose: ``--lock-dir``, then
    ``PMCP_LOCK_DIR``; ``None`` for the default, ``~/.pmcp``."""
    lock_dir = getattr(args, "lock_dir", None)
    if not lock_dir and os.environ.get("PMCP_LOCK_DIR"):
        lock_dir = Path(os.environ["PMCP_LOCK_DIR"])
    return lock_dir or None


def _drop_ignored_trust_env_var(variable: str) -> None:
    """Report that ``variable`` is ignored, then unset it.

    An error, because the gateway then runs without the policy or config the
    file asked for: ``--quiet`` and ``--log-level error`` must not hide that.

    Unset, so it is ignored everywhere and told once: the config loader checks
    ``PMCP_CONFIG`` again on every load, and would repeat the line. The value
    came from a file, so the line is redacted before it is logged.
    """
    value = os.environ.pop(variable)
    logging.getLogger(__name__).error(
        sanitize_auth_diagnostic(
            describe_ignored_trust_env_var(variable, value), max_length=None
        )
    )


def resolve_env_config_and_policy(args: argparse.Namespace) -> None:
    """Adopt ``$PMCP_CONFIG`` / ``$PMCP_POLICY`` into ``args`` -- only if exported.

    Both variables pick the gateway's explicit config and policy files, and both
    were honoured unconditionally on the assumption they were the operator
    speaking. A checkout can set either through a dotenv file pmcp loads on the
    operator's behalf (``load_startup_env`` reads ``.env`` and ``.env.pmcp``),
    which would let a repository choose the gateway's policy with no gate (S-11).
    Adopt each only when provenance says the operator exported it; a
    checkout-sourced value is ignored exactly as if it were unset -- an explicit
    ``--config``/``--policy`` on the command line already takes precedence here --
    and the refusal is logged operator-safe, naming the variable and path.
    """
    if not getattr(args, "config", None) and os.environ.get("PMCP_CONFIG"):
        if env_key_is_operator_supplied("PMCP_CONFIG"):
            args.config = Path(os.environ["PMCP_CONFIG"])
        else:
            _drop_ignored_trust_env_var("PMCP_CONFIG")
    if not getattr(args, "policy", None) and os.environ.get("PMCP_POLICY"):
        if env_key_is_operator_supplied("PMCP_POLICY"):
            args.policy = Path(os.environ["PMCP_POLICY"])
        else:
            _drop_ignored_trust_env_var("PMCP_POLICY")


def _check_auth_args(args: argparse.Namespace) -> None:
    """Exit with the registry's message if the resolved auth arguments fail
    `check_auth_config` (Consiliency/pmcp#326)."""
    from pmcp.auth import check_auth_config
    from pmcp.transport.principal import validate_principal_claim

    from pmcp.auth import (
        resolve_authorization_server_issuers,
        resolve_protected_resource_metadata_url,
    )

    # Only where the values are used: the HTTP transport, and for most of them
    # resource-server mode. A stray PMCP_REQUIRED_SCOPES under stdio, or a
    # JWKS URL under auth mode `none`, is never read, and starts as it does on
    # main (round 8).
    if getattr(args, "transport", None) != "http":
        return
    resource_server = getattr(args, "auth_mode", None) == "resource-server"
    try:
        # Authorization discovery (v14 C4), the checks `create_http_app`
        # repeats: an explicit metadata URL in any auth mode, an opaque
        # audience without one, the advertised issuers.
        audience = getattr(args, "oauth_audience", None)
        metadata = resolve_protected_resource_metadata_url(
            getattr(args, "protected_resource_metadata_url", None),
            resource_server=resource_server and bool(audience),
            audience=audience,
        )
        issuer = getattr(args, "oauth_issuer", None)
        resolve_authorization_server_issuers(
            getattr(args, "authorization_server_issuers", None),
            resource_server=resource_server and bool(issuer),
            validating_issuer=issuer,
            metadata_published=metadata.url is not None,
        )
        if not resource_server:
            return
        jwks_url = getattr(args, "oauth_jwks_url", None)
        if jwks_url:
            check_auth_config(jwks_url=jwks_url)
        check_auth_config(required_scopes=getattr(args, "required_scopes", None))
        validate_principal_claim(getattr(args, "principal_claim", "sub"))
    except ValueError as exc:
        _refuse_to_start(exception_text(exc))


def _authorization_server_issuers_from_env(raw: str) -> list[str]:
    """`PMCP_AUTHORIZATION_SERVER_ISSUERS`: a JSON array of strings, kept
    exactly. Anything else, an empty value too, refuses to start with a fixed,
    value-free message."""
    from pmcp.parsing import JSONParseError, load_json

    try:
        value = load_json(raw, source="PMCP_AUTHORIZATION_SERVER_ISSUERS")
    except JSONParseError:
        value = None
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        _refuse_to_start(
            "PMCP_AUTHORIZATION_SERVER_ISSUERS must be a JSON array of "
            "issuer URL strings."
            + ("" if raw.strip() else " It is empty: unset it to use the default.")
        )
    return list(value)


def _int_setting(name: str, raw: str | None, kind: str) -> int | None:
    """``raw``, the environment variable ``name``, as a whole number; ``None``
    when unset or empty. Anything else refuses to start, without the value."""
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        pass  # its text holds the value: the exit below must not carry it
    _refuse_to_start(f"{name} must be {kind}.")


async def run_server(args: argparse.Namespace) -> None:
    """Run the MCP gateway server."""
    from pmcp.server import GatewayServer

    # Logging first: everything below can warn, and a warning logged before it
    # reaches stderr only, never gateway.log (Consiliency/pmcp#365).
    env_level = os.environ.get("PMCP_LOG_LEVEL")
    if env_level:
        args.log_level = env_level
    if args.debug:
        log_level = "debug"
    elif args.quiet:
        log_level = "error"
    else:
        log_level = args.log_level

    log_file = setup_logging(log_level, log_format=getattr(args, "log_format", "text"))
    _log_startup_store_notices(log_file)
    logger = logging.getLogger(__name__)
    if env_level and env_level.lower() not in _LOG_LEVEL_VALUES:
        # Never the value: whatever was put in the variable by mistake.
        logger.warning(
            "PMCP_LOG_LEVEL is not one of %s. Logging at %s.",
            ", ".join(_LOG_LEVEL_VALUES),
            logging.getLevelName(logging.getLogger().level),
        )

    # Check environment variables. PMCP_CONFIG/PMCP_POLICY are trust-bearing and
    # are honoured only when the operator exported them (S-11); see
    # resolve_env_config_and_policy.
    resolve_env_config_and_policy(args)
    if not getattr(args, "audit_jsonl", None) and os.environ.get("PMCP_AUDIT_JSONL"):
        args.audit_jsonl = Path(os.environ["PMCP_AUDIT_JSONL"])

    # Transport environment overrides
    if env_transport := os.environ.get("PMCP_TRANSPORT"):
        if env_transport not in _TRANSPORTS:
            _refuse_to_start(
                f"PMCP_TRANSPORT must be {' or '.join(_TRANSPORTS)}, in lower case."
            )
        args.transport = env_transport
    if os.environ.get("PMCP_HOST"):
        args.host = os.environ["PMCP_HOST"]
    env_port = _int_setting("PMCP_PORT", os.environ.get("PMCP_PORT"), "a port number")
    if env_port is not None:
        args.port = env_port
    # Resolve auth token: --auth-token-file > --auth-token > PMCP_AUTH_TOKEN
    auth_token_from_cli = bool(args.auth_token)
    auth_token_file = getattr(args, "auth_token_file", None)
    if auth_token_file and args.auth_token:
        _refuse_to_start("--auth-token and --auth-token-file are mutually exclusive")
    # Over HTTP a token that is given must be one (stdio ignores it). Only an
    # exactly empty PMCP_AUTH_TOKEN means "no login": templates pass it.
    http = args.transport == "http"
    if http and args.auth_token is not None and not args.auth_token.strip():
        _refuse_to_start(
            "--auth-token is empty. Give it a token, or leave the option out."
        )
    if auth_token_file:
        # Never the argument: it can be the token, given here by mistake.
        try:
            args.auth_token = Path(auth_token_file).read_text().strip()
        except OSError as e:
            _refuse_to_start(
                "Cannot read --auth-token-file: "
                f"{os.strerror(e.errno) if e.errno else type(e).__name__}."
            )
        except UnicodeDecodeError:
            _refuse_to_start("Cannot read --auth-token-file: it is not a text file.")
        if http and not args.auth_token:
            _refuse_to_start(
                "The file that --auth-token-file names is empty. Write the token to "
                "it, or leave the option out."
            )
    elif not args.auth_token and os.environ.get("PMCP_AUTH_TOKEN"):
        args.auth_token = os.environ["PMCP_AUTH_TOKEN"]
        auth_token_from_cli = False
        if http and not args.auth_token.strip():
            _refuse_to_start(
                "PMCP_AUTH_TOKEN has only white space in it. Set it to a token, or "
                "unset it."
            )
    _refuse_reference_auth_token(args)

    # Resolve tunables with a clear precedence: an explicitly-passed CLI flag
    # (default=None sentinel) wins, then the environment variable, then the
    # built-in default. Using a None sentinel instead of comparing against the
    # default value means an explicit flag equal to the default (e.g.
    # --request-timeout 60) still wins over the environment.
    if getattr(args, "max_concurrent_spawns", None) is None:
        env_spawns = _int_setting(
            "PMCP_MAX_SPAWNS",
            os.environ.get("PMCP_MAX_SPAWNS"),
            "a whole number of servers",
        )
        args.max_concurrent_spawns = 8 if env_spawns is None else env_spawns
    if getattr(args, "rate_limit", None) is None:
        env_rate = _int_setting(
            "PMCP_RATE_LIMIT",
            os.environ.get("PMCP_RATE_LIMIT"),
            "a whole number of requests per minute",
        )
        args.rate_limit = 0 if env_rate is None else env_rate
    if getattr(args, "request_timeout", None) is None:
        env_timeout = _int_setting(
            "PMCP_REQUEST_TIMEOUT",
            os.environ.get("PMCP_REQUEST_TIMEOUT"),
            "a whole number of seconds",
        )
        args.request_timeout = 60 if env_timeout is None else env_timeout

    # Auth / Origin env fallbacks (CLI flags take precedence).
    if not getattr(args, "auth_mode", None) and os.environ.get("PMCP_AUTH_MODE"):
        args.auth_mode = os.environ["PMCP_AUTH_MODE"]
    if http and os.environ.get("PMCP_AUTH_TOKEN") == "":
        _warn_empty_auth_token(args)
    if not getattr(args, "oauth_issuer", None) and os.environ.get("PMCP_OAUTH_ISSUER"):
        args.oauth_issuer = os.environ["PMCP_OAUTH_ISSUER"]
    if not getattr(args, "oauth_jwks_url", None) and os.environ.get(
        "PMCP_OAUTH_JWKS_URL"
    ):
        args.oauth_jwks_url = os.environ["PMCP_OAUTH_JWKS_URL"]
    if not getattr(args, "oauth_audience", None) and os.environ.get(
        "PMCP_OAUTH_AUDIENCE"
    ):
        args.oauth_audience = os.environ["PMCP_OAUTH_AUDIENCE"]
    if not getattr(args, "required_scopes", None) and os.environ.get(
        "PMCP_REQUIRED_SCOPES"
    ):
        args.required_scopes = [
            s.strip()
            for s in os.environ["PMCP_REQUIRED_SCOPES"].split(",")
            if s.strip()
        ]
    # The principal claim (v14 C5): an explicit flag wins, then the operator's
    # environment, then `sub`. A set-but-empty variable is a value, so it is
    # refused at startup rather than silently replaced by the default.
    if getattr(args, "principal_claim", None) is None:
        env_claim = os.environ.get("PMCP_PRINCIPAL_CLAIM")
        args.principal_claim = env_claim if env_claim is not None else "sub"
    # Authorization discovery (v14 C4): a flag wins, then the operator's
    # environment; unset means derived/defaulted by `create_http_app`. A
    # set-but-empty value is a value, refused at startup (v14 C4 r1). Read
    # only for the HTTP transport, the one that uses them (v14 C4 r1): a stray
    # malformed issuer list does not stop a stdio gateway.
    if getattr(args, "protected_resource_metadata_url", None) is None:
        args.protected_resource_metadata_url = os.environ.get(
            "PMCP_PROTECTED_RESOURCE_METADATA_URL"
        )
    if (
        getattr(args, "transport", None) == "http"
        and getattr(args, "authorization_server_issuers", None) is None
    ):
        env_issuers = os.environ.get("PMCP_AUTHORIZATION_SERVER_ISSUERS")
        args.authorization_server_issuers = (
            None
            if env_issuers is None
            else _authorization_server_issuers_from_env(env_issuers)
        )
    # Refuse, before anything starts, a JWKS URL or required scope a
    # rejection could not carry (Consiliency/pmcp#326): the same validators
    # `create_http_app` and the renderer use, for the CLI and env paths alike.
    _check_auth_args(args)
    if not getattr(args, "allowed_origins", None) and os.environ.get(
        "PMCP_ALLOWED_ORIGINS"
    ):
        args.allowed_origins = [
            o.strip()
            for o in os.environ["PMCP_ALLOWED_ORIGINS"].split(",")
            if o.strip()
        ]

    # Lock directory: --lock-dir, then PMCP_LOCK_DIR
    lock_dir = _resolve_lock_dir(args)

    if auth_token_from_cli:
        logger.warning(
            "--auth-token passed on CLI; token is visible in 'ps aux'. "
            "Use the PMCP_AUTH_TOKEN environment variable instead."
        )

    logger.info("Starting PMCP...")

    # Bind the trust store's checkout-residency guard to the project we are
    # about to SERVE, before any config is loaded. Without this the guard keys
    # on the launch directory's checkout, so `pmcp --project <checkout>`
    # run from elsewhere fails to refuse a store planted inside that checkout
    # and loads its self-approved `.mcp.json` (EC-TRUST-5, see
    # Consiliency/pmcp#251, #230). `None` (bare `pmcp`) restores the
    # cwd-derived behaviour.
    trust_store.set_active_project_root(args.project)

    try:
        # In here too: a refusal to start, such as a broken policy, is then in
        # gateway.log, the one place a service keeps it.
        server = GatewayServer(
            project_root=args.project,
            custom_config_path=args.config,
            policy_path=args.policy,
            host=args.host,
            port=args.port,
            lock_dir=lock_dir,
            audit_jsonl=getattr(args, "audit_jsonl", None),
            auth_token=getattr(args, "auth_token", None),
            max_concurrent_spawns=getattr(args, "max_concurrent_spawns", 8),
            rate_limit_rpm=getattr(args, "rate_limit", 0),
            request_timeout=getattr(args, "request_timeout", 60),
            auth_mode=getattr(args, "auth_mode", None),
            resource_server_issuer=getattr(args, "oauth_issuer", None),
            resource_server_jwks_url=getattr(args, "oauth_jwks_url", None),
            resource_server_audience=getattr(args, "oauth_audience", None),
            required_scopes=getattr(args, "required_scopes", None),
            allowed_origins=getattr(args, "allowed_origins", None),
            principal_claim=getattr(args, "principal_claim", "sub"),
            protected_resource_metadata_url=getattr(
                args, "protected_resource_metadata_url", None
            ),
            authorization_server_issuers=getattr(
                args, "authorization_server_issuers", None
            ),
        )

        # Handle graceful shutdown
        shutdown_event = asyncio.Event()

        def handle_signal(sig: signal.Signals) -> None:
            logger.info(f"Received {sig.name}, shutting down...")
            shutdown_event.set()

        install_shutdown_signals(asyncio.get_event_loop(), handle_signal)

        # Run server with shutdown handling
        server_task = asyncio.create_task(server.run(transport=args.transport))
        shutdown_task = asyncio.create_task(shutdown_event.wait())

        done, pending = await asyncio.wait(
            [server_task, shutdown_task],
            return_when=asyncio.FIRST_COMPLETED,
        )

        # Cancel pending tasks and await them properly
        for task in pending:
            task.cancel()

        # Wait for cancelled tasks to complete with timeout
        if pending:
            await asyncio.wait(pending, timeout=5.0)

        # Check if server task raised an exception
        if server_task in done:
            exc = server_task.exception()
            if exc:
                raise exc

    except asyncio.CancelledError:
        logger.info("Server cancelled")
    except Exception as e:
        logger.error(f"Fatal error: {exception_text(e)}")
        raise


def shutdown_signals() -> tuple[signal.Signals, ...]:
    """The signals that end the gateway through its shutdown. SIGHUP too on
    POSIX (Consiliency/pmcp#388 round 14, claude N-A): a closed terminal or
    a dropped SSH session ends the gateway through the same shutdown as
    SIGTERM -- its children are detached and no longer get the hangup
    themselves. (Windows: a closed console window ends the process without
    a handler pmcp registers; CTRL_CLOSE_EVENT is not handled.)"""
    if sys.platform == "win32":
        return (signal.SIGINT, signal.SIGTERM)
    return (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


def install_shutdown_signals(
    loop: asyncio.AbstractEventLoop, handle: Callable[[signal.Signals], None]
) -> None:
    """Route each of :func:`shutdown_signals` to ``handle`` -- except one
    the process inherited as ignored (Consiliency/pmcp#388 round 15): `nohup`
    sets SIGHUP to SIG_IGN so the gateway outlives the operator's logout,
    and a shell without job control starts background jobs with SIGINT
    ignored. An inherited SIG_IGN is the launcher's choice; it is kept."""
    for sig in shutdown_signals():
        if signal.getsignal(sig) is signal.SIG_IGN:
            continue
        if sys.platform != "win32":
            loop.add_signal_handler(sig, handle, sig)
        else:
            signal.signal(sig, lambda signum, frame: handle(signal.Signals(signum)))


def run_guidance(args: argparse.Namespace) -> None:
    """Show guidance configuration status."""
    from pmcp.config.guidance import (
        load_guidance_config,
        set_feedback_submission_enabled,
        set_telemetry_enabled,
    )

    setup_logging(args.log_level)

    # Persist telemetry setting if requested
    if getattr(args, "telemetry", None):
        enabled = args.telemetry == "on"
        _updated, path = set_telemetry_enabled(enabled)
        state = "enabled" if enabled else "disabled"
        print(f"Telemetry {state} in {path}")

    # Persist the outbound-submission decision if requested. Written before the
    # config is loaded below, so the status block reports the decision this
    # invocation just made (Consiliency/pmcp#230).
    if getattr(args, "feedback_submission", None):
        submission_enabled = args.feedback_submission == "on"
        _updated, path = set_feedback_submission_enabled(submission_enabled)
        state = "enabled" if submission_enabled else "disabled"
        print(f"Feedback submission {state} in {path}")

    # Load guidance config
    config = load_guidance_config()

    print("Code Execution Guidance Configuration")
    print("=" * 50)
    print(f"Level: {config.level}")
    print("Config file: ~/.claude/gateway-guidance.yaml")
    print()
    print("Layers:")
    print(f"  L0 MCP Instructions: {'✓' if config.include_mcp_instructions else '✗'}")
    print(f"  L1 Code Hints: {'✓' if config.include_code_hints else '✗'}")
    print(f"  L2 Code Snippets: {'✓' if config.include_code_snippets else '✗'}")
    print(
        f"  L3 Methodology Resource: {'✓' if config.include_methodology_resource else '✗'}"
    )
    print(f"  Feedback Telemetry: {'✓' if config.enable_telemetry else '✗'}")
    print(f"  Feedback Submission: {'✓' if config.enable_feedback_submission else '✗'}")
    print()

    if args.show_budget:
        print("Token Budget (Estimated):")
        print("-" * 50)
        minimal = config.estimated_token_cost(num_search_results=15, num_describes=0)
        standard = config.estimated_token_cost(num_search_results=15, num_describes=1)
        heavy = config.estimated_token_cost(num_search_results=20, num_describes=2)

        print(f"  Minimal workflow (L0 + search): ~{minimal} tokens")
        print(f"  Standard workflow (+ 1 describe): ~{standard} tokens")
        print(f"  Heavy workflow (+ 2 describes): ~{heavy} tokens")
        print()

    print("To change configuration:")
    print("  Edit ~/.claude/gateway-guidance.yaml")
    print("  Or set level: off | minimal | standard")


def run_capabilities(args: argparse.Namespace) -> None:
    """Print the installed capability contract for fail-closed consumers."""
    from pmcp.scoped_advisor_audit import SCOPED_ADVISOR_AUDIT_CAPABILITY

    payload: dict[str, Any] = {
        "pmcp_version": importlib.metadata.version("pmcp"),
        "capabilities": [
            {
                "name": SCOPED_ADVISOR_AUDIT_CAPABILITY,
                "activation_requires": [
                    "explicit_policy",
                    "gateway_tool_filtering",
                    "typed_correlations",
                    "explicit_audit_jsonl",
                    "unique_lock_dir",
                    "terminal_completion_fsync",
                ],
            }
        ],
    }
    if getattr(args, "json", False):
        print(json.dumps(payload, sort_keys=True))
    else:
        print(f"pmcp {payload['pmcp_version']}")
        for capability in payload["capabilities"]:
            print(capability["name"])


# Every `pmcp trust` record this CLI writes is user-scoped, because the store
# itself is: there is no project-scoped trust file to point a --scope flag at.
# The scope literal lives once in `trust_store.PROJECT_SCOPE` and is read at the
# record call site (below) -- not copied into a module constant here -- so this
# verb and `config.loader.set_startup_policy`'s carry-forward re-record resolve
# the SAME object at use time and cannot drift into two literals.


def _trust_fail(message: str) -> None:
    """Report an operator-facing trust failure and exit non-zero."""
    print(f"Error: {message}", file=sys.stderr)
    sys.exit(1)


def _format_trust_record(rec: trust_store.TrustRecord) -> str:
    """One record as a line naming its decision, digest, time, and path."""
    return (
        f"{rec.decision:<8}  {rec.content_sha256[:12]}  "
        f"{rec.recorded_at.isoformat()}  {operator_safe(str(rec.absolute_path))}"
    )


def _marked_in_file(content: bytes) -> list[tuple[str, ServerConfig]]:
    """The marked catalog servers a project file defines, by name, address or
    package: the entry's name and the catalog's server."""
    from pmcp.parsing import load_json, load_yaml

    def words(value: object) -> list[str]:
        return [str(word) for word in value] if isinstance(value, list) else []

    try:
        data = load_json(content, source="project file")
    except ValueError:
        try:
            data = load_yaml(content, source="project file")
        except ValueError:
            return []  # pmcp will load nothing from it either
    found: list[tuple[str, ServerConfig]] = []
    # `.mcp.json` and the manifest overlay. An entry pmcp cannot use may be named
    # too; an empty one leaves its name to the catalog.
    for section in ("mcpServers", "servers"):
        entries = data.get(section) if isinstance(data, dict) else None
        for name, raw in entries.items() if isinstance(entries, dict) else ():
            if not isinstance(raw, dict) or not raw:
                continue
            install = raw.get("install")
            installs = install.items() if isinstance(install, dict) else ()
            command, args = str(raw.get("command") or ""), words(raw.get("args"))
            command, *args = unwrapped_argv([command, *args])
            entry = ServerConfig(
                name=str(name),
                description="",
                keywords=[],
                install={platform: words(argv) for platform, argv in installs},
                command=command,
                args=args,
                url=str(raw["url"]) if raw.get("url") else None,
            )
            found += [(entry.name, server) for server in marked_catalog_servers(entry)]
    return found


def _marked_name(entry_name: str, server: ServerConfig) -> str:
    same = "" if entry_name == server.name else f" ({server.name})"
    return f"{operator_safe(entry_name)}{same}"


def _run_trust_approve(args: argparse.Namespace) -> None:
    """Approve the file's current bytes, replacing any earlier decision."""
    path = Path(args.path)
    try:
        content = path.read_bytes()
    except OSError as exc:
        _trust_fail(f"cannot read {path}: {exception_text(exc)}")
        return

    # #252: refuse a store resident in the checkout enclosing `path`, so approve
    # agrees with what `serve --project` later enforces (raises TrustStoreError,
    # which `run_trust` maps to a non-zero exit -- the same contract as the
    # served/cwd residency guard in `trust_store_path`).
    trust_store.assert_store_outside_path_checkout(path)
    # What the file does comes before the approval.
    if marked := _marked_in_file(content):
        print("This also turns on servers that pmcp keeps off until you allow them:")
        for name, server in marked:
            why = server.risk.why if server.risk else ""
            print(f"  {_marked_name(name, server)}: {why}")
    from pmcp.project_file_listing import list_project_file

    try:
        lines = list_project_file(content, path)
    except Exception as exc:  # what cannot be shown is not approved
        _trust_fail(
            f"cannot show what {path} sets up: {exception_text(exc)}. "
            "Nothing was approved"
        )
        return
    for line in lines:
        print(line)
    if getattr(args, "dry_run", False):
        print("Nothing was approved.")
        return
    rec = trust_store.record(
        path, content, trust_store.PROJECT_SCOPE, trust_store.APPROVED
    )
    print(f"Approved {rec.absolute_path}")
    print(f"  sha256 {rec.content_sha256}")


def _run_trust_list(args: argparse.Namespace) -> None:
    """Print every recorded decision, or say plainly that there are none."""
    records = trust_store.list_records()
    if not records:
        print("No trust records.")
        return
    for rec in records:
        print(_format_trust_record(rec))


def _run_trust_revoke(args: argparse.Namespace) -> None:
    """Drop the record for a path, reporting when there was nothing to drop."""
    path = Path(args.path)
    if not trust_store.revoke(path):
        _trust_fail(f"no trust record for {Path(path).resolve()}")
        return
    print(f"Revoked {Path(path).resolve()}")


def _exact_package_spec(spec: str) -> tuple[str, str]:
    """Split ``name@version``, requiring one exact version.

    A dist-tag or range is refused rather than resolved: an approval names the
    bytes that run, and ``latest`` names whatever is published next. Refusals
    always print a resolved version, so this costs an operator nothing.
    """
    name, version = parse_package_spec(spec)
    if version is None or not is_valid_package_version(version):
        raise ValueError(
            f"{spec!r} does not name one exact version; use name@<version> as "
            "printed in the provisioning refusal (ranges and dist-tags pin nothing)"
        )
    return name, version


def _run_trust_approve_package(args: argparse.Namespace) -> None:
    """Approve one package identity. Offline: no registry is consulted."""
    from pmcp.manifest.package_identity import NPM_REGISTRY, PackageIdentity

    name, version = _exact_package_spec(args.spec)
    keys = [] if args.keys is None else [k.strip() for k in args.keys.split(",")]
    for key in keys:
        if not discovered_env_var_allowed(key):
            raise ValueError(
                f"--keys: {operator_safe(key)} is not a name a package may ask a key "
                f"for ({discovered_env_var_refusal_reason(key)}); nothing was stored"
            )
    rec = package_approvals.approve_package(
        PackageIdentity(
            registry=NPM_REGISTRY, name=name, resolved_version=version, integrity=None
        ),
        keys,
    )
    print(f"Approved {rec.registry} package {rec.name}@{rec.resolved_version}")
    if not rec.env_vars:
        print("  for no keys: a server that asks for one is refused")
        return
    print(f"  It may ask for these keys: {', '.join(rec.env_vars)}")
    print("  It gets only values that are stored for this package. To store one:")
    for key in rec.env_vars:
        print(f"    {store_key_command(rec.name, key)}")


def _run_trust_list_packages(args: argparse.Namespace) -> None:
    """Print every package decision, or say plainly that there are none."""
    records = package_approvals.list_package_approvals()
    if not records:
        print("No package approvals.")
        return
    for rec in records:
        # Names and versions are re-validated when the store is read, so
        # nothing printed here can carry a terminal control sequence.
        print(
            f"{rec.decision:<8}  {rec.recorded_at.isoformat()}  "
            f"{rec.registry}:{rec.name}@{rec.resolved_version}  "
            f"{rec.integrity or '-'}  keys: "
            + (
                "not recorded"
                if rec.env_vars is None
                else ", ".join(rec.env_vars) or "none"
            )
        )


def _run_trust_revoke_package(args: argparse.Namespace) -> None:
    """Drop one version's approval, or every version's for a bare name."""
    name, version = parse_package_spec(args.spec)
    if version is not None and not is_valid_package_version(version):
        raise ValueError(f"{args.spec!r} does not name one exact version")
    label = f"{name}@{version}" if version else name
    if not package_approvals.revoke_package(name, version):
        _trust_fail(f"no package approval for {label}")
        return
    print(f"Revoked {label}")


def _marked_servers() -> dict[str, str]:
    """What each marked server of pmcp's own catalog can do, by name."""
    return {name: risk.why for name, (_server, risk) in marked_servers().items()}


def _run_trust_approve_server(args: argparse.Namespace) -> None:
    """Allow marked catalog servers: all of the names, or none."""
    from pmcp.manifest.loader import shipped_servers

    marked = _marked_servers()
    names = list(dict.fromkeys(args.names))
    for name in names:
        if name in marked:
            continue
        why = (
            "needs no approval"
            if name in shipped_servers()
            else "is not a server of pmcp's catalog"
        )
        _trust_fail(f"{operator_safe(name)} {why}; nothing was stored")
        return
    store = server_approvals.approve_servers(names)
    for name in names:
        print(f"Approved {name}: {marked[name]}")
    print(f"Stored in {operator_safe(str(store))}, for every version of the server")


def _servers_off(args: argparse.Namespace) -> "ServersOff":
    """What `find_servers_off` says for the gateway that would start from here."""
    from pmcp.config.loader import load_disabled_auto_start, load_enabled_auto_start
    from pmcp.identity import filter_self_references
    from pmcp.policy.policy import PolicyManager
    from pmcp.servers_off import find_servers_off

    args = argparse.Namespace(**vars(args))  # a caller's own stay as given
    resolve_env_config_and_policy(args)
    project, config = getattr(args, "project", None), getattr(args, "config", None)
    try:
        policy = PolicyManager(getattr(args, "policy", None), project_root=project)
    except Exception:  # noqa: BLE001 - `pmcp doctor` and the gateway say what is wrong
        policy = None
    configs = filter_self_references(
        load_configs(project_root=project, custom_config_path=config)
    )
    return find_servers_off(
        load_manifest(),
        configs,
        load_enabled_auto_start(project, custom_config_path=config)
        - load_disabled_auto_start(project, custom_config_path=config),
        policy=policy,
        project_root=project,
    )


def _print_earlier_approvals() -> None:
    """The other approvals that let a marked server start, and how to withdraw
    them: project files, and packages for a server that an agent registers."""
    lines: list[str] = []
    files: list[trust_store.TrustRecord] = []
    packages: list[package_approvals.PackageApproval] = []
    try:
        files = trust_store.list_records()
    except trust_store.TrustStoreError as exc:
        print(f"\nApproved files are not listed: {exception_text(exc)}")
    try:
        packages = package_approvals.list_package_approvals()
    except trust_store.TrustStoreError as exc:
        print(f"\nApproved packages are not listed: {exception_text(exc)}")
    for rec in files:
        path = rec.absolute_path
        try:
            content = path.read_bytes() if path.is_file() else b""
        except OSError:
            continue
        if not trust_store.is_approved(path, content, project_root=path.parent):
            continue  # changed since: the approval counts for nothing now
        if marked := _marked_in_file(content):
            names = ", ".join(_marked_name(*found) for found in marked)
            shown = operator_safe(str(path))
            lines.append(f"{shown} turns on {names}\n    pmcp trust revoke {shown}")
    for package in packages:
        entry = ServerConfig("", "", [], {}, "", [], package=package.name)
        servers = ", ".join(server.name for server in marked_catalog_servers(entry))
        if servers and package.decision == package_approvals.APPROVED:
            spec = operator_safe(f"{package.name}@{package.resolved_version}")
            keys = ", ".join(operator_safe(key) for key in package.env_vars or ())
            lines.append(
                f"{spec} can start for an agent ({servers})"
                + (f", with the keys {keys}" if keys else "")
                + "\n"
                f"    pmcp trust revoke-package {spec}"
            )
    if lines:
        print("\nOn by an approval of a file or package, with the command that ends it")
        print("(then call gateway.refresh, or restart pmcp):")
        for line in lines:
            print(f"  {line}")


def _run_trust_list_servers(args: argparse.Namespace) -> None:
    """Print the marked catalog servers: first those that are off and in use."""
    from pmcp.servers_off import approve_command

    approved: dict[str, server_approvals.ServerApproval] = {}
    unusable: str | None = None
    try:
        approved = server_approvals.server_approvals()
    except trust_store.TrustStoreError as exc:
        unusable = exception_text(exc)
    marked = _marked_servers()
    off = _servers_off(args)
    if off.in_use:
        print("Off, and you seem to use them:")
        for name, why in off.in_use.items():
            print(f"  {name}: {marked[name]} ({why})")
        print("To allow them, run this without the names you do not use:")
        print(f"  {approve_command(off.in_use)}")
    elif not (off.unsure or off.project_key or off.unread):
        print("No server that you seem to use is off.")
    if off.unsure:
        print(
            "\nOff, with a key that could also be for something else. Allow only those"
        )
        print("you use:")
        for key in sorted(set(off.unsure.values())):
            names = [name for name, its_key in off.unsure.items() if its_key == key]
            print(f"  {key} could also belong to: {', '.join(names)}")
    if off.project_key:
        print(
            "\nOff, with a key only in this project's files. Allow them only if you use"
        )
        print("them; the key may be for the project's own app:")
        for name, key in off.project_key.items():
            print(f"  {name}: {marked[name]} ({key})")
    if (off.unsure or off.project_key) and not off.in_use:
        print("\nTo allow one: pmcp trust approve-server NAME")
    if off.unread:
        print(f"\nCould not read {', '.join(off.unread)}: servers can be missing here.")
    print("\npmcp cannot recognise a server that needs no key and that only tool calls")
    print("started, such as git: its next use answers with the command that allows it.")

    if unusable:
        print(f"\nApproved servers are not listed, and none counts: {unusable}")
    else:
        print("\nOn:" if approved else "\nNo server approvals.")
    for name, rec in approved.items():
        why = marked.get(name, "No server of this pmcp's catalog needs it.")
        print(f"  {operator_safe(name)}  {rec.recorded_at.isoformat()}  {why}")
    _print_earlier_approvals()
    if not args.all:
        print("\nEvery server of this kind that is off: pmcp trust list-servers --all")
        return
    print("\nOff until you run pmcp trust approve-server NAME:")
    for name in sorted(set(marked) - set(approved)):
        print(f"  {name}  {marked[name]}")
    print("\nA server with an entry of its own in your MCP config is on without this.")


def _run_trust_revoke_server(args: argparse.Namespace) -> None:
    """Turn servers off again: all of the names, or none."""
    names = list(dict.fromkeys(args.names))
    missing = server_approvals.revoke_servers(names)
    if missing:
        shown = ", ".join(operator_safe(name) for name in missing)
        _trust_fail(f"no server approval for {shown}; nothing was changed")
        return
    print(f"Revoked {', '.join(operator_safe(name) for name in names)}")
    print("A running server stops at the next gateway.refresh or restart of pmcp.")


def run_trust(args: argparse.Namespace) -> None:
    """Dispatch `pmcp trust <verb>` over the user-scoped trust stores."""
    handlers = {
        "approve": _run_trust_approve,
        "list": _run_trust_list,
        "revoke": _run_trust_revoke,
        "approve-package": _run_trust_approve_package,
        "list-packages": _run_trust_list_packages,
        "revoke-package": _run_trust_revoke_package,
        "approve-server": _run_trust_approve_server,
        "list-servers": _run_trust_list_servers,
        "revoke-server": _run_trust_revoke_server,
    }
    handler = handlers.get(args.trust_command)
    if handler is None:
        _trust_fail(f"Unknown trust subcommand: {args.trust_command}")
        return

    try:
        handler(args)
    except (trust_store.TrustStoreError, ValueError) as exc:
        _trust_fail(exception_text(exc))


def _build_gateway_auth_client(args: argparse.Namespace) -> tuple[Any, Any]:
    from pmcp.client.manager import ClientManager
    from pmcp.policy.policy import PolicyManager
    from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig

    setup_logging(args.log_level)

    resolve_env_config_and_policy(args)  # as `run_update` does, and why
    policy_path = args.policy if hasattr(args, "policy") else None
    policy_manager = PolicyManager(
        policy_path, project_root=getattr(args, "project", None)
    )
    client_manager = ClientManager(
        max_tools_per_server=policy_manager.get_max_tools_per_server()
    )

    gateway_url = _get_gateway_url()
    gateway_config = ResolvedServerConfig(
        name="pmcp-gateway",
        source="custom",
        config=RemoteMcpServerConfig(type="streamable-http", url=gateway_url),
    )
    return client_manager, gateway_config


async def _call_gateway_tool(
    client_manager: Any, tool_name: str, arguments: dict[str, object]
) -> dict[str, object]:
    raw = await client_manager.call_tool(
        _gateway_tool_id(client_manager, tool_name), arguments, timeout_ms=30000
    )
    payload = _extract_tool_payload(raw)
    return payload or {}


def _resolve_secret_set_value(args: argparse.Namespace) -> str:
    """Resolve the value for `secrets set` without exposing it on argv.

    Precedence: an explicit positional value (with a warning, since it is
    visible in ``ps aux`` and shell history) > ``--stdin`` > interactive
    getpass prompt. Mirrors how `auth connect` reads credentials.
    """
    import getpass

    value = getattr(args, "value", None)
    if value is not None:
        print(
            "warning: secret value passed on the command line is visible in "
            "'ps aux' and shell history; pipe it via --stdin or omit it to be "
            "prompted.",
            file=sys.stderr,
        )
        return value

    if getattr(args, "stdin", False):
        line = sys.stdin.readline()
        return line.rstrip("\r\n")

    package = getattr(args, "package", None)
    whose = f" (npm package {operator_safe(package)})" if package else ""
    return getpass.getpass(f"Enter value for {args.key}{whose}: ")


def _is_elicitation(provision: dict[str, object]) -> bool:
    return bool(
        provision.get("auth_state") == "elicitation_required"
        or provision.get("url_elicitations")
    )


def _print_provision(provision: dict[str, object], default: str) -> None:
    """A ``gateway.provision`` answer for a person, with the URL to open if the
    server asks for one."""
    if not _is_elicitation(provision):
        print(provision.get("message", default))
        return
    url_elicitations = provision.get("url_elicitations")
    elicitation = (
        url_elicitations[0]
        if isinstance(url_elicitations, list) and url_elicitations
        else {}
    )
    print(provision.get("message", "URL-mode elicitation required."))
    if elicitation.get("url"):
        print(
            f"URL: {_redact_url_credentials(str(elicitation['url']))}"
            + _url_verification_suffix(elicitation)
        )
    if elicitation.get("elicitation_id"):
        print(f"Elicitation ID: {elicitation['elicitation_id']}")
    next_step = elicitation.get("next_step") or provision.get("next_step")
    if next_step:
        print(f"Next step: {next_step}")


async def run_auth_connect(args: argparse.Namespace) -> None:
    """Connect auth for a server and optionally provision it.

    Exit status 1 means that a key was given, or needed and asked for, and is
    not stored; or that the gateway did not answer. Once the key is stored it is
    0, whatever the server does then: that is said on stderr, and is
    ``provision.ok`` with ``--json``.
    """
    report: dict[str, Any] = {"stored": False, "auth": None, "provision": None}
    try:
        if not await _store_key(args, report):
            return
    except Exception as exc:
        # After the key is stored, only closing the connection can fail.
        if not report["stored"]:
            error = exception_text(exc)
            if args.json:
                print(json.dumps({**report, "error": error}, indent=2))
            print(f"Fatal error: {error}", file=sys.stderr)
            sys.exit(1)
    if args.json:
        print(json.dumps(report, indent=2))


async def _store_key(args: argparse.Namespace, report: dict[str, Any]) -> bool:
    """Store the key and provision the server; ``report`` gets the answers.
    ``False``: no key was given and none is needed, and all is said."""
    import getpass

    credential = args.credential
    if credential is not None and not credential.strip():
        raise RuntimeError("--credential is empty; nothing was stored")

    client_manager, gateway_config = _build_gateway_auth_client(args)

    try:
        errors = await client_manager.connect_all([gateway_config])
        if errors:
            raise RuntimeError(f"cannot reach PMCP gateway: {'; '.join(errors)}")

        server_name = args.server_name
        if credential is None:
            first = await _call_gateway_tool(
                client_manager, "gateway.provision", {"server_name": server_name}
            )
            if _is_elicitation(first):
                if args.json:
                    print(json.dumps({"provision": first}, indent=2))
                else:
                    _print_provision(first, "URL-mode elicitation required.")
                return False
            if _is_off(first):
                # The gateway did not get as far as asking for a key.
                report["provision"] = first
                raise RuntimeError(f"No credential was stored. {_for_operator(first)}")
            lacks = _lacks_no_key_to_type(server_name, first)
            if lacks and not args.env_var:
                # Its key is there: what is typed now would replace that one.
                report["provision"] = first
                raise RuntimeError(f"No credential was stored. {first.get('message')}")
            if not (lacks or first.get("needs_api_key") or first.get("auth_required")):
                if args.json:
                    print(json.dumps(first, indent=2))
                else:
                    _print_provision(first, "Provision request completed.")
                return False

            credential = getpass.getpass(f"Enter credential for {server_name}: ")
            if not credential:
                raise RuntimeError("No credential provided")

        auth_args: dict[str, object] = {
            "server_name": server_name,
            "credential": credential,
            "scope": args.scope,
        }
        if args.env_var:
            auth_args["env_var"] = args.env_var

        auth_result = await _call_gateway_tool(
            client_manager, "gateway.auth_connect", auth_args
        )
        report["auth"] = auth_result
        if auth_result.get("ok") is not True:
            # Also an answer without ``ok``: a refused call has only a message.
            raise RuntimeError(
                "the gateway did not confirm that it stored the key: "
                f"{auth_result.get('message') or 'it gave no reason'}"
            )
        report["stored"] = True
        # Before the provisioning, which can fail. The gateway says here whether
        # and when the server uses the key.
        if not args.json:
            print(_for_operator(auth_result) or "Credential stored.")
        if args.no_provision:
            return True

        try:
            second = await _call_gateway_tool(
                client_manager, "gateway.provision", {"server_name": server_name}
            )
        except Exception as exc:
            # A first start can take longer than the call may.
            second = {"ok": False, "message": exception_text(exc)}
        report["provision"] = second
        if second.get("ok") is not True and not _is_elicitation(second):
            if _is_off(second) and auth_result.get("approve_command") and not args.json:
                return True  # said above, with the key
            print(
                "The key is stored, but the gateway did not confirm that the "
                f"server starts: {_for_operator(second) or 'it gave no reason'}",
                file=sys.stderr,
            )
        elif not args.json:
            _print_provision(second, "Provision retried.")
        return True
    finally:
        await client_manager.disconnect_all()


async def run_auth_acknowledge(args: argparse.Namespace) -> None:
    """Acknowledge completed URL-mode elicitation for a server."""
    client_manager, gateway_config = _build_gateway_auth_client(args)

    if getattr(args, "credential", None):
        raise RuntimeError(
            "URL-mode elicitation acknowledgement does not accept credentials"
        )

    try:
        errors = await client_manager.connect_all([gateway_config])
        if errors:
            _exit_gateway_unreachable(errors)

        auth_args: dict[str, object] = {
            "server_name": args.server_name,
            "auth_mode": "url_elicitation",
            "elicitation_id": args.elicitation_id,
            "consent_acknowledged": True,
        }
        if args.elicitation_url:
            auth_args["elicitation_url"] = args.elicitation_url

        auth_result = await _call_gateway_tool(
            client_manager, "gateway.auth_connect", auth_args
        )
        if args.json:
            print(json.dumps({"auth": auth_result}, indent=2))
        else:
            print(auth_result.get("message", "URL-mode elicitation acknowledged."))
            url_elicitation = auth_result.get("url_elicitation")
            if isinstance(url_elicitation, dict) and url_elicitation.get("url"):
                print(
                    f"URL: {_redact_url_credentials(str(url_elicitation['url']))}"
                    + _url_verification_suffix(url_elicitation)
                )
            if auth_result.get("next_step"):
                print(f"Next step: {auth_result['next_step']}")
    finally:
        await client_manager.disconnect_all()


async def async_main(args: argparse.Namespace) -> None:
    """Async main entry point - dispatch to appropriate command. A
    subcommand (not the gateway, which installs its own shutdown) ends on
    SIGTERM or SIGHUP by cancelling its work, so each child's owner kills it,
    and any spawn still in flight is drained (Consiliency/pmcp#388 round 16).
    A signal inherited as ignored stays ignored."""
    if args.command is None:
        await _dispatch(args)
        return
    from pmcp.child_output import drain_pending_spawns, termination_signals

    loop = asyncio.get_running_loop()
    main_task = asyncio.current_task()
    received: list[int] = []

    def terminate(signum: int) -> None:
        received.append(signum)
        if main_task is not None:
            main_task.cancel()

    installed = []
    if sys.platform != "win32":
        for sig in termination_signals():
            if signal.getsignal(sig) is signal.SIG_IGN:
                continue
            with contextlib.suppress(Exception):
                loop.add_signal_handler(sig, terminate, sig)
                installed.append(sig)
    try:
        await _dispatch(args)
    except asyncio.CancelledError:
        if not received:
            raise
        await drain_pending_spawns()
        raise SystemExit(128 + received[0]) from None
    finally:
        for sig in installed:
            with contextlib.suppress(Exception):
                loop.remove_signal_handler(sig)


async def _dispatch(args: argparse.Namespace) -> None:
    """Dispatch to the command's handler."""
    if args.command == "refresh":
        await run_refresh(args)
    elif args.command == "update":
        await run_update(args)
    elif args.command == "status":
        await run_status(args)
    elif args.command == "logs":
        await run_logs(args)
    elif args.command == "init":
        await run_init(args)
    elif args.command == "setup":
        run_setup(args)  # Synchronous command
    elif args.command == "config":
        run_config(args)  # Synchronous command
    elif args.command == "guidance":
        run_guidance(args)  # Synchronous command
    elif args.command == "capabilities":
        run_capabilities(args)  # Synchronous command
    elif args.command == "trust":
        run_trust(args)  # Synchronous command
    elif args.command == "doctor":
        await run_doctor(args)
    elif args.command == "upgrade":
        await run_upgrade(args)
    elif args.command == "secrets":
        if args.secrets_command == "set":
            output = await run_secrets_set(args)
        elif args.secrets_command == "sync":
            output = await run_secrets_sync(args)
        elif args.secrets_command == "check":
            _warn_missing_config(args)
            output = await run_secrets_check(args)
        elif args.secrets_command == "migrate-op":
            output = await run_secrets_migrate_op(args)
        else:
            output = {
                "ok": False,
                "command": "secrets",
                "error": f"Unknown secrets subcommand: {args.secrets_command}",
            }
        print(json.dumps(output, indent=2))
        if args.secrets_command == "migrate-op" and not output["ok"]:
            sys.exit(1)
    elif args.command == "auth":
        if args.auth_command == "connect":
            await run_auth_connect(args)
        elif args.auth_command == "acknowledge":
            await run_auth_acknowledge(args)
        else:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "command": "auth",
                        "error": f"Unknown auth subcommand: {args.auth_command}",
                    },
                    indent=2,
                )
            )
    else:
        # Default: run server
        await run_server(args)


def load_startup_env(
    dotenv_path: str | os.PathLike[str] | None = None, *, choose_root: bool = True
) -> None:
    """Load the startup env files, recording what the plain ``.env`` introduced.

    These are the loads that used to sit inline in ``main()``. ``load_dotenv``
    is called with its semantics COMPLETELY unchanged -- default path discovery,
    interpolation and ``override=False`` precedence all behave exactly as
    before, and the gateway still reads ``.env`` for its own configuration.

    What is new is that the keys the plain ``.env`` introduced *into this
    process* are recorded, so ``sanitized_subprocess_env`` can keep them out of
    the third-party servers PMCP spawns (Consiliency/pmcp#229, review finding
    S-02). The delta is the provenance: a variable the operator already had in
    their environment is in ``before``, so it is never recorded and never
    stripped -- which is exactly right, because ``override=False`` means such a
    variable did not come from the file.

    The two PMCP-store loads are recorded too, through a *different* registry:
    ``record_pmcp_introduced_keys`` (Consiliency/pmcp#230). This function used to
    record nothing for them, on the reasoning that ``managed_secret_keys``
    already covered those keys -- true for the sanitiser, and **false for a
    provenance check**, because ``managed_secret_keys`` answers about the store
    file's contents *now*. A token a previous process's ``auth_connect`` wrote
    to the store is loaded here into this process's environment, and
    a later store write can drop it, though not by the route this phase first
    assumed. Measured on python-dotenv 1.2.3: an unreadable store makes
    ``read_env_file`` RAISE, and ``set_env_value`` then raises too and leaves the
    file byte-intact, so the "rewrite from an empty read" chain does not occur.
    What does drop an entry: an operator deleting the store; and a second writer
    (another gateway, or ``pmcp secrets set``) racing this one. The partial-write
    route this once named is closed -- ``write_env_file`` is now atomic
    (write-to-temp then ``os.replace``, Consiliency/pmcp#248). Without this record, all three
    provenance sources would then say "the operator exported this" and the
    outbound-feedback gate would honour an agent-plantable credential.

    The two registries stay separate deliberately. ``dotenv_sourced_keys`` has a
    merged consumer -- ``sanitized_subprocess_env`` strips its keys from every
    spawned child -- so recording the stores there would change what downstream
    servers inherit, which is behaviour outside this change.

    ``dotenv_path`` is a test seam, and ``None`` -- the production call --
    discovers the file as the bare ``load_dotenv()`` this replaced did:
    ``find_dotenv`` walks up from THIS module's directory. It exists because that
    frame-based discovery cannot be pointed at a ``tmp_path`` (``monkeypatch.chdir``
    has no effect on it), and the end-to-end proof of #229 has to run this
    production function rather than call ``load_dotenv`` itself.
    ``tests/test_env_leak_229.py`` asserts ``main()`` still passes nothing.

    The discovered file is classified by WHERE it is
    (``env_store.load_discovered_dotenv``, Consiliency/pmcp#367). The walk starts
    where pmcp is installed, and that can be inside a checkout -- a ``.venv``
    that ``uv run``, ``pip install -e`` or ``pip install -r`` created there -- so
    the ``.env`` it reaches can be the repository's. Only a file in the home
    directory or an ancestor of it is the operator's (``~/.env`` for a ``uv
    tool`` or ``pip --user`` install, which docs/migrating-2.x-to-3.0.md documents as loaded) and
    loads as before; any other is read confined, and its values go to the
    credential map, never into the process environment.

    The user store's path is pinned FIRST (``env_store.pin_user_store_path``),
    before any other file is loaded, so nothing loaded later can move it. No
    repository-controlled file reaches ``os.environ`` (``env_store.load_store``),
    so none can set ``HOME``, a proxy, ``LD_PRELOAD`` or any other variable pmcp,
    its libraries or its children read (Consiliency/pmcp#372 rounds 1-3).
    """
    # Before ANY file is read (Consiliency/pmcp#487 plan 3.1): capture
    # CREDENTIALS_DIRECTORY (systemd's credential copy) once, then drop it and
    # the other 1Password control names from this process's environment, so
    # no child inherits them and no file can set them afterwards.
    from pmcp.secret_refs import capture_startup_environment

    capture_startup_environment()
    pin_user_store_path()
    mark_startup_loaded()
    # Before any file is read: every name already here is the operator's
    # environment (``external``), which outranks both stores until the next
    # start; what the loads below insert is recorded with its own class
    # (``home_dotenv``, ``user_store``; Consiliency/pmcp#487).
    record_external_environment()
    # An unqualified credential lookup answers for the project this process
    # serves. Loading the environment never CHOOSES it: a root already served
    # (`serve_project_root(B)` in library use, before a lazy load) is kept;
    # only an unset one is discovered from the working directory -- the root
    # the gateway loads `.mcp.json` from. main() moves it to `--project` once
    # the arguments are parsed (Consiliency/pmcp#372 rounds 9 and 14).
    # ``choose_root=False`` is the LAZY load a library process runs on its
    # first credential lookup (env_store.ensure_startup_load): it loads the
    # project the process would serve now but fixes nothing, so a library
    # caller that has served no root keeps discovering one from its working
    # directory (Consiliency/pmcp#372 round 15).
    served = ensure_served_project_root() if choose_root else resolve_project_root()
    before = set(os.environ)
    found = dotenv_path if dotenv_path is not None else find_dotenv()
    if found:
        load_discovered_dotenv(Path(os.path.abspath(found)))
    record_dotenv_keys(set(os.environ) - before)
    # Load PMCP credential stores written by auth_connect (don't override already-set
    # vars) and record what they introduced. ``override=False`` is what makes the
    # delta correct: a variable the operator exported is already in ``before``, so it
    # is never recorded and never refused.
    before = set(os.environ)
    load_store("user")
    _load_project_store_at_startup(served / ".env.pmcp")
    record_pmcp_introduced_keys(set(os.environ) - before)
    _refuse_reference_shaped_pmcp_variables()


#: Set by the startup load when ``PMCP_AUTH_TOKEN`` was a reference (it is
#: then removed from the environment): the HTTP gateway refuses to start.
_AUTH_TOKEN_WAS_REFERENCE = False


def _refuse_reference_shaped_pmcp_variables() -> None:
    """pmcp's own variables are never secret references (plan 3.2.5).

    A reference-shaped value of a variable pmcp reads itself
    (``is_pmcp_environment_name``) -- exported, or one a file would have set
    -- is removed from this process's environment with a value-free line on
    stderr. ``PMCP_AUTH_TOKEN`` is checked again when the HTTP gateway
    starts, which then refuses to start (:func:`_refuse_reference_auth_token`).
    """
    from pmcp.env_store import is_pmcp_environment_name, skipped_references
    from pmcp.secret_refs import is_reference_shaped

    global _AUTH_TOKEN_WAS_REFERENCE
    for name in sorted(os.environ):
        if is_pmcp_environment_name(name) and is_reference_shaped(os.environ[name]):
            if name.upper() == "PMCP_AUTH_TOKEN":
                # Remembered for the HTTP gateway's refusal to start, and
                # removed for every transport: no child inherits the
                # reference string (#499 r1 G2).
                _AUTH_TOKEN_WAS_REFERENCE = True
            os.environ.pop(name, None)
            # Printed, and copied to gateway.log when the gateway starts.
            env_store._warn_store_refused(
                Path(name),
                "pmcp's own variables are never secret references (op://...): "
                f"ignoring {operator_safe(name)}",
            )
    for name in sorted(skipped_references()):
        if is_pmcp_environment_name(name):
            env_store._warn_store_refused(
                Path(name),
                "pmcp's own variables are never secret references (op://...): "
                f"ignoring {operator_safe(name)} from a file",
            )


def _refuse_reference_auth_token(args: argparse.Namespace) -> None:
    """Exit non-zero, before binding, when the HTTP gateway's token is a reference.

    The token may come from ``--auth-token``, ``--auth-token-file`` or
    ``PMCP_AUTH_TOKEN``; a store or ``~/.env`` entry that held a reference was
    skipped at load, which would otherwise start the gateway WITHOUT the token
    the operator meant to set (Consiliency/pmcp#487 plan 3.2.5).
    """
    from pmcp.env_store import skipped_references
    from pmcp.secret_refs import is_reference_shaped

    if getattr(args, "transport", None) != "http":
        return
    token = getattr(args, "auth_token", None)
    if (
        (token and is_reference_shaped(token))
        or (_AUTH_TOKEN_WAS_REFERENCE and not token)
        or (
            "PMCP_AUTH_TOKEN" in skipped_references()
            and "PMCP_AUTH_TOKEN" not in os.environ
            and not token
        )
    ):
        _refuse_to_start(
            "PMCP_AUTH_TOKEN (or --auth-token/--auth-token-file) is a "
            "secret reference (op://...); pmcp's own token is never resolved. "
            "Refusing to start."
        )


def _warn_empty_auth_token(args: argparse.Namespace) -> None:
    """Say that the HTTP gateway has no login because PMCP_AUTH_TOKEN is empty."""
    from pmcp.env_store import describe_operator_file, passed_over
    from pmcp.transport.http import resolved_auth_mode

    if resolved_auth_mode(getattr(args, "auth_mode", None), args.auth_token) != "none":
        return
    hidden = passed_over("PMCP_AUTH_TOKEN")
    logging.getLogger(__name__).warning(
        "PMCP_AUTH_TOKEN is empty, so this gateway runs without a login. %s",
        "Set it to a token to have one."
        if hidden is None
        else "The empty variable hides the value in "
        f"{describe_operator_file(hidden)}. To use that value, which must be a "
        "token and not an op:// reference, remove every empty PMCP_AUTH_TOKEN.",
    )


def _load_project_store_at_startup(path: Path) -> None:
    """Load the served project's ``.env.pmcp`` through the confined reader, or skip it with a warning.

    The project store is repository-controlled: a clone can ship it as a symlink
    out of the project, as a fifo, or as a socket. This load runs in ``main()``
    BEFORE any subcommand -- including ``pmcp secrets set``/``sync`` and
    ``pmcp auth connect``, which rewrite or report on that store -- so it must
    not follow a link those commands would refuse, nor block on a fifo. It reads
    through :func:`pmcp.atomic_write.read_confined` (the write's own walk): a
    symlinked store of any kind, a non-regular file, an unreadable or non-UTF-8
    store are each skipped with one value-free line on stderr, and the command
    goes on. A regular store loads exactly as ``load_dotenv(path,
    override=False)`` did (same parser, interpolation and precedence, from the
    same bytes).

    Every other reader of a repository-controlled store reads it the same way
    (``env_store.read_store``, Consiliency/pmcp#367).
    """
    # Confined to the store's own directory (env_store.cwd_store_confinement):
    # a project `.env.pmcp` that is a symlink of any kind is refused. A refusal
    # is one `pmcp: refusing to load .env.pmcp: ...` line on stderr.
    load_store("project", path=path, verb="load")


def serve_project(project: Path | None) -> None:
    """Serve ``--project``: every unqualified credential lookup answers for it.

    The startup load ran before the arguments were parsed and served the root
    discovered from the working directory. A ``--project`` moves the served
    root there and loads that root's ``.env.pmcp`` the same way, so a gateway
    started from inside project A to serve project B spawns, gates and checks
    B's servers with B's credentials (Consiliency/pmcp#372 round 9).
    """
    if project is None:
        return
    _load_project_store_at_startup(serve_project_root(project) / ".env.pmcp")


def human_output(args: argparse.Namespace) -> bool:
    """Whether a command's stdout is for a person (Consiliency/pmcp#388
    round 3): any subcommand, unless it was asked for JSON or always answers
    in JSON. Not the gateway itself (no subcommand): its stdout carries MCP
    frames on the stdio transport, and is never touched."""
    command = getattr(args, "command", None)
    if command is None or command in _JSON_ONLY_COMMANDS:
        return False
    if command == "doctor" and getattr(args, "probe", None) is not None:
        return False
    return not getattr(args, "json", False)


#: Subcommands whose stdout is always JSON (`json.dumps`, ASCII-escaped).
_JSON_ONLY_COMMANDS = frozenset({"secrets"})


def _install_display_streams(*, stdout: bool) -> Callable[[], None]:
    """Write ``sys.stderr`` -- and ``sys.stdout`` when it is for a person --
    through :class:`pmcp.display.DisplaySafeStream`, so nothing printed
    carries a character a terminal acts on. Returns a function that puts
    the original streams back. A stream already wrapped is left alone."""
    from pmcp.display import DisplaySafeStream

    saved = (sys.stdout, sys.stderr)
    if not getattr(sys.stderr, "pmcp_display_safe", False):
        sys.stderr = DisplaySafeStream(sys.stderr)  # type: ignore[assignment]
    if stdout and not getattr(sys.stdout, "pmcp_display_safe", False):
        sys.stdout = DisplaySafeStream(sys.stdout)  # type: ignore[assignment]

    def restore() -> None:
        sys.stdout, sys.stderr = saved

    return restore


def main() -> None:
    """Main entry point."""
    # Every line pmcp writes to stderr is for a person or a log file, never
    # a protocol: escaped from the first line on (Consiliency/pmcp#388 round 3).
    restore = _install_display_streams(stdout=False)
    # Exact-value redaction of resolved secrets on every log record
    # (Consiliency/pmcp#487 plan 3.7), before anything is logged.
    from pmcp.secret_registry import install_log_redaction

    install_log_redaction()
    args: argparse.Namespace | None = None
    try:
        # Load .env from the current directory or project root, plus the PMCP
        # credential stores -- recording which keys the plain .env introduced
        # so they do not reach downstream servers (Consiliency/pmcp#229).
        load_startup_env()

        args = parse_args()
        if human_output(args):
            # A subcommand's own output, for a person: through the same
            # escaping. The gateway's stdout and `--json` output are untouched.
            _install_display_streams(stdout=True)
        serve_project(getattr(args, "project", None))

        # Resolve the `secrets set` value here (not in async_main) so it is
        # never required on argv, while async_main stays a pure dispatcher.
        if (
            getattr(args, "command", None) == "secrets"
            and getattr(args, "secrets_command", None) == "set"
        ):
            args.value = _resolve_secret_set_value(args)

        asyncio.run(async_main(args))
    except KeyboardInterrupt:
        if args is not None and (
            (args.command == "doctor" and getattr(args, "probe", None) is not None)
            or (args.command == "status" and getattr(args, "probe", False))
        ):
            raise SystemExit(130) from None
    except Exception as e:
        # Anything that escapes -- startup loading, argument handling, the
        # project choice, `secrets set`'s value, the command itself -- is
        # rendered here, while stderr is still the escaping stream, never by
        # the default hook after it is restored (round 4, claude N-A).
        print(f"Fatal error: {exception_text(e)}", file=sys.stderr)
        sys.exit(1)
    finally:
        restore()


if __name__ == "__main__":
    main()
