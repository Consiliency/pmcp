"""Manifest provisioning test suite.

Fast unit tier (~300 parametrized cases, <10s):
- Schema completeness for manifest servers
- Install command consistency (linux[0] == server.command)
- Mocked provision routing for all servers

Live smoke tier (opt-in, ``pytest -m live``):
- Actually runs start_install() for no-API-key servers
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

import pmcp.manifest.loader as _loader_module
from pmcp.cli import parse_args
from pmcp.manifest.installer import JobManager
from pmcp.manifest.loader import credential_name, load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools

# ---------------------------------------------------------------------------
# Module-level manifest load — shared across all parametrized cases
#
# Loaded with an explicit manifest_path so NO private/custom overlay applies
# (load_manifest() only merges overlays for its no-arg default path). Without
# this, a developer's real ~/.pmcp/manifest.yaml server_env patch (e.g.
# pointing firecrawl at a self-hosted FIRECRAWL_API_URL) would change
# _api_key_servers' effective-requirement behaviour under test — the shipped
# manifest's api_key_optional_when field (Consiliency/pmcp#114) makes that
# overlay load-bearing for the first time, where before P5 it was inert for
# gating purposes.
# ---------------------------------------------------------------------------

_SHIPPED_MANIFEST_PATH = Path(_loader_module.__file__).parent / "manifest.yaml"
_manifest = load_manifest(_SHIPPED_MANIFEST_PATH)
_all_servers = list(_manifest.servers.values())
_api_key_servers = [s for s in _all_servers if s.requires_api_key]
_no_key_servers = [s for s in _all_servers if not s.requires_api_key]
_remote_servers = [s for s in _all_servers if s.url]
_installable_servers = [s for s in _all_servers if not s.url]
_no_key_installable_servers = [
    s for s in _installable_servers if not s.requires_api_key
]
_no_key_remote_servers = [s for s in _remote_servers if not s.requires_api_key]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


class _MinimalClientManager:
    """Minimal client manager — no online servers, no tools."""

    def get_all_tools(self):
        return []

    def get_tool(self, tool_id):
        return None

    def is_server_online(self, name):
        return False

    def is_lazy_server(self, name):
        return False

    def get_all_server_statuses(self):
        return []

    def get_registry_meta(self):
        return ("test-rev", 0.0)

    async def call_tool(self, tool_id, args, timeout_ms):
        return {"content": [{"type": "text", "text": ""}]}

    async def refresh(self, configs):
        return []

    async def connect_all(self, configs, retry=True):
        return []


def _make_gateway_tools() -> GatewayTools:
    return GatewayTools(
        client_manager=_MinimalClientManager(),  # type: ignore[arg-type]
        policy_manager=PolicyManager(),
    )


# ---------------------------------------------------------------------------
# Class 1 — Schema completeness
# ---------------------------------------------------------------------------


class TestManifestSchemaCompleteness:
    """Every server entry must be well-formed."""

    @pytest.mark.parametrize("server", _all_servers, ids=lambda s: s.name)
    def test_common_fields_valid(self, server):
        failures: list[str] = []
        if not (isinstance(server.description, str) and server.description.strip()):
            failures.append(
                f"description must be a non-empty string (got {server.description!r})"
            )
        if not (isinstance(server.keywords, list) and len(server.keywords) > 0):
            failures.append(
                f"keywords must be a non-empty list (got {server.keywords!r})"
            )
        if not isinstance(server.args, list):
            failures.append(f"args must be a list (got {type(server.args).__name__})")
        assert not failures, (
            f"Server '{server.name}' common schema errors: {'; '.join(failures)}"
        )

    @pytest.mark.parametrize("server", _installable_servers, ids=lambda s: s.name)
    def test_installable_fields_valid(self, server):
        failures: list[str] = []
        if not (isinstance(server.install, dict) and len(server.install) > 0):
            failures.append(
                f"install must be a non-empty dict (got {server.install!r})"
            )
        if not (isinstance(server.install, dict) and "linux" in server.install):
            failures.append("missing 'linux' key in install")
        if not (isinstance(server.command, str) and server.command.strip()):
            failures.append(
                f"command must be a non-empty string (got {server.command!r})"
            )
        assert not failures, (
            f"Server '{server.name}' installable schema errors: {'; '.join(failures)}"
        )

    @pytest.mark.parametrize("server", _api_key_servers, ids=lambda s: s.name)
    def test_api_key_fields_valid(self, server):
        failures: list[str] = []
        if not server.env_var:
            failures.append("requires_api_key=True but env_var is empty")
        if not server.env_instructions:
            failures.append("requires_api_key=True but env_instructions is empty")
        assert not failures, (
            f"Server '{server.name}' API key schema errors: {'; '.join(failures)}"
        )

    def test_no_instruction_puts_a_secret_on_the_command_line(self):
        """`pmcp secrets set NAME VALUE` leaves VALUE in the shell history and
        the process list; without VALUE it prompts (Consiliency/pmcp#357)."""
        suggested = {
            server.name: command
            for server in _all_servers
            for command in re.findall(
                r"pmcp secrets set[^`]*", server.env_instructions or ""
            )
        }
        assert "pangram" in suggested
        for name, command in suggested.items():
            with patch("sys.argv", command.split()):
                assert parse_args().value is None, name

    @pytest.mark.parametrize("server", _remote_servers, ids=lambda s: s.name)
    def test_remote_servers_have_url_and_transport(self, server):
        failures: list[str] = []
        if not server.url:
            failures.append("remote server url is empty")
        if server.transport not in {"remote", "sse", "http", "streamable-http"}:
            failures.append(f"invalid remote transport {server.transport!r}")
        assert not failures, (
            f"Server '{server.name}' remote schema errors: {'; '.join(failures)}"
        )


# ---------------------------------------------------------------------------
# Class 2 — Install command consistency
# ---------------------------------------------------------------------------


class TestManifestInstallCommandConsistency:
    """server.install['linux'][0] must equal server.command."""

    @pytest.mark.parametrize("server", _installable_servers, ids=lambda s: s.name)
    def test_linux_install_first_token_matches_command(self, server):
        linux_cmd = server.install["linux"]
        assert linux_cmd, f"Server '{server.name}': linux install list is empty"
        assert linux_cmd[0] == server.command, (
            f"Server '{server.name}': install['linux'][0]={linux_cmd[0]!r} "
            f"!= command={server.command!r}"
        )


# ---------------------------------------------------------------------------
# Class 3 — Provision routing (mocked)
# ---------------------------------------------------------------------------


class TestProvisionRoutingAllServers:
    """Provision routing returns correct shape for every server — no I/O."""

    @pytest.mark.parametrize(
        "server", _no_key_installable_servers, ids=lambda s: s.name
    )
    async def test_provision_no_key_server(self, server, monkeypatch):
        """No-API-key servers should start installation and return status='started'."""
        tools = _make_gateway_tools()

        fake_jm = MagicMock()
        fake_jm.start_install = AsyncMock(return_value="fake-job-id")

        monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: _manifest)
        monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda **_: [])
        monkeypatch.setattr("pmcp.tools.handlers.get_job_manager", lambda: fake_jm)

        result = await tools.provision({"server_name": server.name})

        assert result.ok is True, f"[{server.name}] provision failed: {result.message}"
        assert result.status == "started", (
            f"[{server.name}] expected status='started', got {result.status!r}"
        )
        assert result.job_id == "fake-job-id"
        assert result.server == server.name

    @pytest.mark.parametrize("server", _no_key_remote_servers, ids=lambda s: s.name)
    async def test_provision_no_key_remote_server(self, server, monkeypatch):
        """No-API-key remote servers should connect directly without installer jobs."""
        tools = _make_gateway_tools()

        fake_jm = MagicMock()
        fake_jm.start_install = AsyncMock(return_value="fake-job-id")

        monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: _manifest)
        monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda **_: [])
        monkeypatch.setattr("pmcp.tools.handlers.get_job_manager", lambda: fake_jm)
        monkeypatch.setattr(tools, "_save_provisioned_registry", lambda: None)

        result = await tools.provision({"server_name": server.name})

        assert result.ok is True, f"[{server.name}] provision failed: {result.message}"
        assert result.status == "complete"
        assert result.job_id is None
        assert result.server == server.name
        fake_jm.start_install.assert_not_awaited()

    # One without an address of its own is refused for that first.
    @pytest.mark.parametrize(
        "server",
        [s for s in _api_key_servers if "${" not in (s.url or "")],
        ids=lambda s: s.name,
    )
    async def test_provision_missing_api_key(self, server, monkeypatch):
        """API-key servers with no key set should return auth_required=True."""
        tools = _make_gateway_tools()

        monkeypatch.setattr("pmcp.tools.handlers.load_manifest", lambda **_k: _manifest)
        monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda **_: [])
        monkeypatch.setattr("pmcp.env_store._read_user_store_live", lambda: None)
        # Force all env-var checks to miss
        monkeypatch.setattr(
            tools,
            "_check_any_api_key_available",
            lambda env_vars: False,
        )

        result = await tools.provision({"server_name": server.name})

        assert result.ok is False, (
            f"[{server.name}] expected ok=False when API key missing"
        )
        assert result.auth_required is True, (
            f"[{server.name}] expected auth_required=True"
        )
        assert result.needs_api_key is True, (
            f"[{server.name}] expected needs_api_key=True"
        )
        # The name to store the key under: not a variable other services use too.
        asked = credential_name(server)
        assert result.env_var == asked, (
            f"[{server.name}] env_var mismatch: {result.env_var!r} != {asked!r}"
        )
        assert result.status == "failed", (
            f"[{server.name}] expected status='failed', got {result.status!r}"
        )


# ---------------------------------------------------------------------------
# Class 4 — Live smoke tests (opt-in: pytest -m live)
# ---------------------------------------------------------------------------


@pytest.mark.live
class TestLiveProvisionSmokeTest:
    """Actually install no-API-key servers end-to-end.

    Run with::

        pytest tests/test_manifest_provision.py -m live -v
    """

    @pytest.fixture(autouse=True)
    def reset_job_manager(self):
        """Ensure a clean JobManager singleton for each test."""
        JobManager._instance = None
        yield
        jm = JobManager._instance
        if jm is not None:
            for job in jm.get_all_jobs():
                if job.process is not None:
                    try:
                        job.process.terminate()
                    except Exception:
                        pass
        JobManager._instance = None

    @pytest.mark.parametrize(
        "server", _no_key_installable_servers, ids=lambda s: s.name
    )
    @pytest.mark.timeout(130)
    async def test_live_install(self, server):
        """Start install and wait up to 120 s for server_ready or complete."""
        from pmcp.manifest.environment import detect_platform
        from pmcp.manifest.installer import get_job_manager

        platform = detect_platform()
        jm = get_job_manager()
        job_id = await jm.start_install(server, platform)

        deadline = asyncio.get_event_loop().time() + 120
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(2)
            job = jm.get_job(job_id)
            assert job is not None
            if job.status in ("server_ready", "complete"):
                break
            if job.status in ("failed", "timeout"):
                pytest.fail(
                    f"[{server.name}] install ended with status={job.status!r}: "
                    f"{job.error or '(no error message)'}"
                )
        else:
            job = jm.get_job(job_id)
            pytest.fail(
                f"[{server.name}] install timed out after 120s "
                f"(last status={job.status if job else 'unknown'})"
            )

        # Cleanup — terminate process
        if job and job.process is not None:
            try:
                job.process.terminate()
            except Exception:
                pass
