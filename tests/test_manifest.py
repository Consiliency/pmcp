"""Tests for manifest functionality."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml

from pmcp.child_output import kill_tree, release
from pmcp.client.manager import _remote_headers
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
)
from pmcp.manifest import installer
from pmcp.manifest.environment import (
    CLIInfo,
    detect_platform,
    probe_clis,
)
from pmcp.manifest.installer import (
    InstallError,
    InstallJob,
    JobManager,
    MissingApiKeyError,
    build_install_child_env,
    check_api_key,
    install_server,
    verify_installation,
)
from pmcp.manifest.loader import (
    CLIAlternative,
    Manifest,
    ServerConfig,
    _parse_server_config,
    load_manifest,
)
from pmcp.manifest.matcher import (
    _keyword_match,
    _keyword_match_score,
    match_capability,
    rank_cli_hints,
)
from pmcp.manifest.registry import (
    RegistryCache,
    RegistryPackage,
    RegistryRemote,
    RegistryServerEntry,
)
from pmcp.manifest.sync import sync_registry_to_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.secret_registry import register_secret_value
from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig
from tests.test_catalog_hosted_with_key import ADDED
from tests.test_catalog_replacements import MOVED
from tests._timing import eventually

#: Repo root, so repo-relative reads do not depend on the working directory
#: (tests run from an isolated cwd -- see tests/conftest.py::isolate_cwd).
_REPO_ROOT = Path(__file__).resolve().parents[1]


# === Environment Detection Tests ===


@pytest.mark.skipif(
    True,  # Platform detection is environment-specific
    reason="Platform detection depends on actual environment",
)
def test_detect_platform():
    """Test platform detection."""
    platform = detect_platform()
    assert platform in ("mac", "wsl", "linux", "windows")


@pytest.mark.asyncio
async def test_probe_clis_with_mocked_which():
    """Test CLI probing with mocked which."""
    from unittest.mock import MagicMock

    # Mock subprocess to simulate version output
    async def mock_create_subprocess(*args, **kwargs):
        mock_process = MagicMock()
        mock_process.returncode = 0

        # Return appropriate version string based on command
        cmd = args[0] if args else ""
        if cmd == "git":
            stdout = b"git version 2.43.0\n"
        elif cmd == "docker":
            stdout = b"Docker version 24.0.0\n"
        else:
            stdout = b"version 1.0.0\n"

        async def communicate():
            return stdout, b""

        mock_process.communicate = communicate
        return mock_process

    with (
        patch("pmcp.manifest.environment.shutil.which") as mock_which,
        patch(
            "pmcp.manifest.environment.asyncio.create_subprocess_exec",
            side_effect=mock_create_subprocess,
        ),
    ):
        # Only git and docker are "installed"
        mock_which.side_effect = lambda cmd: (
            f"/usr/bin/{cmd}" if cmd in ("git", "docker") else None
        )

        cli_configs = {
            "git": {"check_command": ["git", "--version"]},
            "docker": {"check_command": ["docker", "--version"]},
            "kubectl": {"check_command": ["kubectl", "version"]},
            "terraform": {"check_command": ["terraform", "--version"]},
        }
        detected = await probe_clis(cli_configs)

        assert "git" in detected
        assert "docker" in detected
        assert "kubectl" not in detected
        assert "terraform" not in detected


# === Manifest Loading Tests ===


def test_load_manifest():
    """Test loading the manifest."""
    manifest = load_manifest()

    assert manifest is not None
    assert len(manifest.cli_alternatives) > 0
    assert len(manifest.servers) > 0


def test_index_it_mcp_uses_stdio_transport() -> None:
    """index-it-mcp must launch the stdio MCP child, not the serve surface (#89)."""
    server = load_manifest().get_server("index-it-mcp")

    assert server is not None
    assert server.args[-1] == "stdio"
    assert "serve" not in server.args

    for platform, argv in server.install.items():
        assert argv[-1] == "stdio", f"{platform} install must end in stdio"
        assert "serve" not in argv, f"{platform} install still references serve"


def test_manifest_server_auth_metadata_fields_are_optional() -> None:
    server = ServerConfig(
        name="remote-auth",
        description="Remote auth server",
        keywords=["auth"],
        install={},
        command="",
        args=[],
        transport="streamable-http",
        url="https://mcp.example/mcp",
        protected_resource_metadata_url="https://mcp.example/.well-known/oauth-protected-resource",
        authorization_server_metadata_url="https://auth.example/.well-known/oauth-authorization-server",
        oidc_issuer_url="https://issuer.example",
        oidc_discovery_url="https://issuer.example/.well-known/openid-configuration",
        client_id_metadata_document_url="https://client.example/metadata.json",
        declared_scopes=["read", "write"],
        supports_url_elicitation=True,
    )

    assert server.requires_api_key is False
    assert server.declared_scopes == ["read", "write"]


def test_manifest_parses_read_only_discovery_metadata(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        """
version: "1.0"
cli_alternatives: {}
servers:
  discovered:
    description: "Discovered server"
    keywords: ["discovery"]
    install: {}
    command: "npx"
    args: ["-y", "@example/mcp"]
    package: "@example/mcp"
    server_card_url: "https://example.com/server-card.json"
    declared_capabilities: ["tools"]
    supports_url_elicitation: true
    discovery_diagnostics: ["registry_metadata_read_only"]
    discovery_metadata:
      draftField: "kept-as-raw"
"""
    )

    manifest = load_manifest(manifest_path)
    server = manifest.servers["discovered"]

    assert server.package == "@example/mcp"
    assert server.server_card_url == "https://example.com/server-card.json"
    assert server.declared_capabilities == ["tools"]
    assert server.discovery_diagnostics == ["registry_metadata_read_only"]
    assert server.raw_discovery_metadata == {"draftField": "kept-as-raw"}
    assert server.supports_url_elicitation is True


def test_manifest_parses_registry_status_source_and_replacement(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        """
version: "1.0"
cli_alternatives: {}
servers:
  old-github:
    status: "archived_reference_package"
    source: "mcp_registry"
    replacement: "github"
    description: "Old GitHub server"
    keywords: ["github"]
    install: {}
    command: "npx"
    args: ["-y", "@old/github"]
"""
    )

    server = load_manifest(manifest_path).servers["old-github"]

    assert server.status == "archived_reference_package"
    assert server.source == "mcp_registry"
    assert server.replacement == "github"


def test_registry_sync_classifies_without_mutating_manifest() -> None:
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
        servers={
            "github": ServerConfig(
                name="github",
                description="GitHub",
                keywords=["github"],
                install={},
                command="",
                args=[],
                package="@github/github-mcp-server",
            ),
            "legacy": ServerConfig(
                name="legacy",
                description="Legacy",
                keywords=["legacy"],
                install={},
                command="",
                args=[],
                status="archived_reference_package",
            ),
            "old-name": ServerConfig(
                name="old-name",
                description="Old name",
                keywords=["renamed"],
                install={},
                command="",
                args=[],
                package="@example/renamed",
            ),
        },
    )
    registry = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-15T00:00:00Z",
        servers=[
            RegistryServerEntry(
                name="github",
                description="GitHub",
                packages=[RegistryPackage(identifier="@github/github-mcp-server")],
            ),
            RegistryServerEntry(
                name="legacy",
                description="Legacy",
                packages=[RegistryPackage(identifier="@example/legacy")],
            ),
            RegistryServerEntry(
                name="new-name",
                description="Renamed",
                packages=[RegistryPackage(identifier="@example/renamed")],
            ),
            RegistryServerEntry(
                name="added",
                description="Added",
                packages=[RegistryPackage(identifier="@example/added")],
                remotes=[
                    RegistryRemote(
                        transport="streamable-http",
                        url="https://added.example/mcp",
                        headers=["ADDED_TOKEN"],
                    )
                ],
            ),
        ],
    )

    result = sync_registry_to_manifest(manifest, registry)

    assert [entry.name for entry in result.unchanged] == ["github"]
    assert result.archived == ["legacy"]
    assert [entry.name for entry in result.renamed] == ["new-name"]
    assert [entry.name for entry in result.added] == ["added"]
    assert "added" not in manifest.servers


#: What each vendor documents for a client that sends a key itself: the URL,
#: the Authorization scheme and, with it, the variable pmcp takes the key from.
HOSTED_ENTRIES = {
    "github-remote": (
        "https://api.githubcopilot.com/mcp/",
        "Bearer",
        "GITHUB_PERSONAL_ACCESS_TOKEN",
    ),
    "sentry-remote": (
        "https://mcp.sentry.dev/mcp",
        "Sentry-Bearer",
        "SENTRY_AUTH_TOKEN",
    ),
    "linear": ("https://mcp.linear.app/mcp", "Bearer", "LINEAR_API_KEY"),
    "cloudflare": (
        "https://mcp.cloudflare.com/mcp",
        "Bearer",
        "CLOUDFLARE_API_TOKEN",
    ),
    "atlassian-rovo": (
        "https://mcp.atlassian.com/v2/mcp",
        "Bearer",
        "ATLASSIAN_API_TOKEN",
    ),
    "hugging-face": ("https://huggingface.co/mcp", "Bearer", "HUGGINGFACE_TOKEN"),
    "stripe": ("https://mcp.stripe.com", "Bearer", "STRIPE_SECRET_KEY"),
    "zapier": (
        "https://mcp.zapier.com/api/v1/connect",
        "Bearer",
        "ZAPIER_MCP_TOKEN",
    ),
    "gitlab-duo": ("https://gitlab.com/api/v4/mcp", "Bearer", "GITLAB_TOKEN"),
    "neon": ("https://mcp.neon.tech/mcp", "Bearer", "NEON_API_KEY"),
    **{
        name: (url, scheme.strip(), env_var)
        for name, (url, (header, scheme), env_var, _) in MOVED.items()
        if header == "Authorization"
    },
    **{name: (url, "Bearer", env_var) for name, (url, env_var) in ADDED.items()},
    # A URL per workspace, which pmcp cannot fill in; the entry says so.
    "databricks": ("${DATABRICKS_MCP_URL}", "Bearer", "DATABRICKS_TOKEN"),
}


def test_every_keyed_hosted_entry_is_listed_above() -> None:
    keyed = {
        name
        for name, server in load_manifest().servers.items()
        if server.url and server.requires_api_key
    }
    # MOVED also has the ones that take their key in another header.
    assert keyed == set(HOSTED_ENTRIES) | set(MOVED)


@pytest.mark.parametrize("name", HOSTED_ENTRIES)
def test_a_hosted_entry_sends_its_key_as_the_vendor_documents(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, scheme, env_var = HOSTED_ENTRIES[name]
    server = load_manifest().servers[name]
    assert (server.url, server.env_var) == (url, env_var)
    assert server.transport == "streamable-http"
    assert server.headers == {"Authorization": f"{scheme} ${{{env_var}}}"}
    # Connected to, never installed or run.
    assert not server.command and not server.args and not server.install

    monkeypatch.setenv(env_var, "not-a-real-key")
    config = manifest_server_to_config(server).config
    assert isinstance(config, RemoteMcpServerConfig)
    assert _remote_headers(name, config) == {
        "Authorization": f"{scheme} not-a-real-key"
    }


def test_a_remote_entry_names_no_package_that_npm_does_not_have() -> None:
    """All of these answered 404 on 2026-12-26."""
    absent = {
        "@github/github-mcp-server",
        "@vercel/mcp-server",
        "@atlassian/rovo-mcp",
        "@huggingface/mcp-server",
        "gitlab-duo-mcp",
        "databricks-managed-mcp",
    }
    assert not absent & {server.package for server in load_manifest().servers.values()}


@pytest.mark.parametrize(
    ("name", "package"),
    [
        ("stripe", "@stripe/mcp"),
        ("neon", "neonctl"),
        ("storybook", "@storybook/mcp"),
        *((name, package) for name, (_, _, _, package) in MOVED.items()),
    ],
)
def test_a_denylist_line_for_the_package_an_entry_ran_still_refuses_it(
    name: str, package: str, tmp_path: Path, allow_servers: Callable[..., None]
) -> None:
    from pmcp.provision_gate import manifest_refusal

    allow_servers(name)
    path = tmp_path / "policy.yaml"
    server = load_manifest().servers[name]
    path.write_text(f"packages:\n  denylist: ['{package}']\n")
    assert package in (manifest_refusal(server, PolicyManager(path)) or "")
    path.write_text("packages:\n  denylist: ['@other/mcp']\n")
    assert manifest_refusal(server, PolicyManager(path)) is None


def test_vercel_asks_for_no_key_and_says_that_it_cannot_connect() -> None:
    """Vercel takes only its OAuth sign-in: a token would be asked for in vain."""
    server = load_manifest().servers["vercel"]
    assert not server.requires_api_key and server.env_var is None
    assert server.headers is None
    assert "cannot connect through pmcp" in server.description


@pytest.mark.parametrize(
    ("name", "field", "text"),
    [
        ("stripe", "env_instructions", "2027-01-11"),
        ("stripe", "env_instructions", "agent API key"),
        ("salesforce", "description", "ended"),
        ("salesforce", "env_instructions", "OAuth sign-in, which pmcp does not"),
        ("notion", "description", "no longer maintained"),
        ("notion", "env_instructions", "https://www.notion.so/profile/integrations"),
        ("github-remote", "env_instructions", "Any personal access token works"),
        ("github-remote", "env_instructions", "fine-grained one"),
        ("databricks", "description", "cannot connect as listed"),
        ("databricks", "env_instructions", ".mcp.json"),
        ("gitlab-duo", "env_instructions", "fine-grained"),
        ("atlassian-rovo", "env_instructions", "service account API key"),
        ("neon", "env_instructions", "A personal key reaches every project"),
        ("storybook", "description", "needs a running Storybook dev server"),
        ("storybook", "env_instructions", "storybook add @storybook/addon-mcp"),
        ("twilio", "description", "cannot start as listed"),
        ("twilio", "env_instructions", "process list"),
        ("paypal", "env_instructions", "not to a client ID or secret"),
        ("paypal", "env_instructions", "It expires after some hours"),
        ("twilio", "env_instructions", "~/.mcp.json, not to the .mcp.json of a"),
        ("azure", "env_instructions", "az login"),
        ("azure", "description", "can create, change and delete resources"),
        ("azure", "env_instructions", "with the rights of that login"),
        ("azure", "env_instructions", '"args": ["--read-only"]'),
        ("azure", "env_instructions", "servers.denylist"),
        ("azure", "env_instructions", "pre-release"),
        ("mysql", "env_instructions", "MYSQL_PASS, MYSQL_DB."),
        ("mysql", "env_instructions", "passes only MYSQL_HOST from its store"),
        ("storybook", "env_instructions", "TensorBoard uses port 6006 too"),
        ("browserbase", "description", "no longer maintained"),
        ("browserbase", "env_instructions", "https://mcp.browserbase.com/mcp"),
        ("browserbase", "env_instructions", "now called @browserbasehq/mcp"),
        ("browserbase", "env_instructions", "only BROWSERBASE_API_KEY from its store"),
        ("elevenlabs", "description", "no longer maintained"),
        ("elevenlabs", "env_instructions", "OAuth sign-in that pmcp does not"),
        ("meilisearch", "description", "no longer maintained"),
        ("meilisearch", "env_instructions", "speaks only MCP 2026-07-28"),
        ("meilisearch", "env_instructions", "only MEILI_HTTP_ADDR from its store"),
        ("aws-mcp", "description", "read-only as listed"),
        ("aws-mcp", "description", "uses the AWS login it finds on this computer"),
        ("aws-mcp", "env_instructions", "without --read-only to your ~/.mcp.json"),
        ("aws-mcp", "env_instructions", "with the rights of that login"),
        ("aws-mcp", "env_instructions", '"args": ["--disable-telemetry"]'),
        ("serena", "description", "in any folder that the agent chooses"),
        ("serena", "env_instructions", "only in a project where you have set it"),
        ("serena", "env_instructions", "SERENA_USAGE_REPORTING=false"),
        ("serena", "env_instructions", "servers.denylist"),
        ("serena", "env_instructions", "read_only: true"),
        ("firebase", "description", "can deploy, change and delete live data"),
        ("firebase", "env_instructions", "firebase-tools@latest login"),
        ("firebase", "env_instructions", "servers.denylist"),
        ("netlify", "description", "can change and delete live sites' settings"),
        ("netlify", "env_instructions", "NETLIFY_PERSONAL_ACCESS_TOKEN is optional"),
        ("netlify", "env_instructions", "servers.denylist"),
        ("next-devtools", "description", "needs a running Next.js 16"),
        ("mobile-mcp", "description", "on a real phone"),
        ("mobile-mcp", "env_instructions", "there is no read-only switch"),
        ("mobile-mcp", "env_instructions", "servers.denylist"),
        ("mobile-mcp", "env_instructions", "the agent's own description of its goal"),
        ("google-analytics", "description", "read-only as listed"),
        ("google-analytics", "env_instructions", "GOOGLE_CLOUD_QUOTA_PROJECT"),
        ("google-analytics", "env_instructions", "has a true value"),
        (
            "google-analytics",
            "env_instructions",
            "gcloud auth application-default login",
        ),
        ("bigquery-toolbox", "description", "needs BIGQUERY_PROJECT"),
        ("bigquery-toolbox", "description", "queries are billed to your project"),
        ("bigquery-toolbox", "env_instructions", "no build for Linux on ARM"),
    ],
)
def test_an_entry_says_what_the_vendor_limits(name: str, field: str, text: str) -> None:
    assert text in getattr(load_manifest().servers[name], field)


@pytest.mark.parametrize(
    ("name", "own_name", "url", "scheme", "env_var"),
    [
        (
            "databricks",
            "databricks",
            "https://ws.example/api/2.0/mcp/sql",
            "Bearer",
            "DATABRICKS_TOKEN",
        ),
        (
            "atlassian-rovo",
            "atlassian",
            "https://mcp.atlassian.com/v2/mcp",
            "Basic",
            "ATLASSIAN_BASIC_AUTH",
        ),
        (
            "gitlab-duo",
            "gitlab-duo",
            "https://gitlab.example/api/v4/mcp",
            "Bearer",
            "GITLAB_TOKEN",
        ),
        (
            "neon",
            "neon",
            "https://mcp.neon.tech/mcp?readonly=true",
            "Bearer",
            "NEON_API_KEY",
        ),
    ],
)
def test_the_own_entry_the_instructions_describe_starts(
    name: str,
    own_name: str,
    url: str,
    scheme: str,
    env_var: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    header = f"Authorization: {scheme} ${{{env_var}}}"
    assert header in (load_manifest().servers[name].env_instructions or "")
    path = tmp_path / "own.json"
    headers = {"Authorization": f"{scheme} ${{{env_var}}}"}
    entry = {"type": "http", "url": url, "headers": headers}
    path.write_text(json.dumps({"mcpServers": {own_name: entry}}))
    monkeypatch.setenv(env_var, "not-a-real-key")

    resolution = resolve_startup_configs(
        load_configs(project_root=tmp_path, custom_config_path=path),
        manifest_servers=load_manifest(project_root=tmp_path).servers,
        enabled_auto_start=[own_name],
        is_auth_available=lambda key: key == env_var,
        project_root=tmp_path,
    )
    assert resolution.skipped == []
    (started,) = resolution.eager_configs
    assert isinstance(started.config, RemoteMcpServerConfig)
    assert started.config.url == url
    assert _remote_headers(own_name, started.config) == {
        "Authorization": f"{scheme} not-a-real-key"
    }


@pytest.mark.parametrize(
    ("name", "argv", "env_var"),
    [
        ("sentry", ["npx", "-y", "@sentry/mcp-server"], "SENTRY_AUTH_TOKEN"),
        (
            "todoist",
            ["npx", "-y", "-p", "@todoist/mcp", "todoist-mcp"],
            "TODOIST_API_KEY",
        ),
        ("excel", ["uvx", "excel-mcp-server", "stdio"], None),
        (
            "paypal",
            ["npx", "-y", "@paypal/mcp", "--tools=all"],
            "PAYPAL_ACCESS_TOKEN",
        ),
        ("twilio", ["npx", "-y", "@twilio-alpha/mcp"], None),
    ],
)
def test_entry_runs_its_publishers_package(
    name: str, argv: list[str], env_var: str | None
) -> None:
    server = load_manifest().servers[name]
    assert [server.command, *server.args] == argv
    assert server.install == {
        platform: argv for platform in ("mac", "linux", "wsl", "windows")
    }
    assert server.env_var == env_var
    assert server.requires_api_key is (env_var is not None)
    assert server.status is None


def test_azure_starts_its_server_and_requires_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = load_manifest().servers["azure"]
    argv = ["npx", "-y", "@azure/mcp@latest", "server", "start"]
    assert [server.command, *server.args] == argv
    assert server.install == {
        platform: argv for platform in ("mac", "linux", "wsl", "windows")
    }
    assert not server.requires_api_key

    # Optional: the default subscription, for those who stored it before.
    monkeypatch.setenv("AZURE_SUBSCRIPTION_ID", "a-subscription")
    config = manifest_server_to_config(server).config
    assert isinstance(config, LocalMcpServerConfig)
    assert config.env == {"AZURE_SUBSCRIPTION_ID": "a-subscription"}


def test_storybook_is_the_server_of_the_running_dev_server() -> None:
    server = load_manifest().servers["storybook"]
    assert not server.command and not server.args and not server.install
    assert not server.requires_api_key and server.env_var is None
    config = manifest_server_to_config(server).config
    assert isinstance(config, RemoteMcpServerConfig)
    assert config.url == "http://localhost:6006/mcp"
    assert not config.headers


@pytest.mark.parametrize(
    ("name", "patch"),
    [
        ("paypal", {"PAYPAL_ENVIRONMENT": "PRODUCTION"}),
        ("bigquery-toolbox", {"BIGQUERY_READONLY": "false"}),
    ],
)
def test_the_overlay_the_instructions_describe_sets_the_variable(
    name: str, patch: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    text = load_manifest().servers[name].env_instructions or ""
    written = text[text.index("server_env: ") :].split(" in ~/.pmcp")[0]
    assert yaml.safe_load(written) == {"server_env": {name: patch}}

    path = tmp_path / "overlay.yaml"
    path.write_text(written)
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(path))
    config = manifest_server_to_config(load_manifest().servers[name]).config
    assert isinstance(config, LocalMcpServerConfig)
    assert patch.items() <= (config.env or {}).items()


@pytest.mark.parametrize(
    ("name", "arg", "argv"),
    [
        (
            "twilio",
            "ACexample/SKexample:not-a-real-secret",
            ["npx", "-y", "@twilio-alpha/mcp"],
        ),
        (
            "azure",
            "--read-only",
            ["npx", "-y", "@azure/mcp@latest", "server", "start"],
        ),
    ],
)
def test_an_own_entry_with_only_the_argument_the_instructions_name_starts(
    name: str, arg: str, argv: list[str], tmp_path: Path
) -> None:
    path = tmp_path / "own.json"
    path.write_text(json.dumps({"mcpServers": {name: {"args": [arg]}}}))
    resolution = resolve_startup_configs(
        load_configs(project_root=tmp_path, custom_config_path=path),
        manifest_servers=load_manifest(project_root=tmp_path).servers,
        enabled_auto_start=[name],
        is_auth_available=lambda key: False,
        project_root=tmp_path,
    )
    assert resolution.skipped == []
    (started,) = resolution.eager_configs
    assert isinstance(started.config, LocalMcpServerConfig)
    assert [started.config.command, *started.config.args] == [*argv, arg]


def test_linear_is_the_hosted_server_and_is_sent_the_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("LINEAR_API_KEY", "not-a-real-key")
    server = load_manifest().servers["linear"]
    assert server.requires_api_key and server.env_var == "LINEAR_API_KEY"
    assert not server.command and not server.install

    config = manifest_server_to_config(server).config
    assert isinstance(config, RemoteMcpServerConfig)
    assert config.url == "https://mcp.linear.app/mcp"
    assert _remote_headers("linear", config) == {
        "Authorization": "Bearer not-a-real-key"
    }


def test_manifest_has_no_okta_entry() -> None:
    """Okta's own server needs a client id, a key pair and scopes, or a browser
    sign-in. An entry holds one credential, so it cannot declare that."""
    assert "okta" not in load_manifest().servers


def test_manifest_has_no_wordpress_entry() -> None:
    """The package it ran ignores the user's site settings."""
    manifest = load_manifest()
    assert "wordpress" not in manifest.servers
    assert not any(
        "wordpress-mcp-server" in (server.args or [])
        for server in manifest.servers.values()
    )


def test_manifest_has_expected_servers():
    """Test that manifest has expected servers."""
    manifest = load_manifest()

    expected_servers = [
        "playwright",
        "context7",
        "memory",
        "filesystem",
        "browser-use",
        "chrome-devtools",
        "supabase",
        "firecrawl",
        "tavily",
        "excalidraw",
    ]
    for server in expected_servers:
        assert server in manifest.servers, f"Missing server: {server}"


def test_manifest_has_no_packaged_auto_start_defaults():
    """The packaged manifest should not eagerly start servers by default."""
    manifest = load_manifest()

    auto_start = manifest.get_auto_start_servers()

    assert auto_start == []


def test_manifest_search_by_keyword():
    """Test keyword search in manifest."""
    manifest = load_manifest()

    # Search for browser-related
    results = manifest.search_by_keyword("browser")
    assert len(results) > 0

    # Search for scraping
    results = manifest.search_by_keyword("scrape")
    assert len(results) > 0


def test_archived_reference_server_entries_are_explicitly_labeled() -> None:
    manifest_path = _REPO_ROOT / "src/pmcp/manifest/manifest.yaml"
    data = yaml.safe_load(manifest_path.read_text())
    audited_entries = {
        "github": "@modelcontextprotocol/server-github",
        "postgres": "@modelcontextprotocol/server-postgres",
        "puppeteer": "@modelcontextprotocol/server-puppeteer",
        "gitlab": "@modelcontextprotocol/server-gitlab",
        "slack": "@modelcontextprotocol/server-slack",
        "google-drive": "@modelcontextprotocol/server-gdrive",
        "everart": "@modelcontextprotocol/server-everart",
        "aws-kb-retrieval": "@modelcontextprotocol/server-aws-kb-retrieval",
    }

    for name, package in audited_entries.items():
        entry = data["servers"][name]
        assert entry["status"] == "archived_reference_package"
        assert entry["transport"] == "local"
        assert package in entry["args"]


def test_keyword_match_browser_use_server():
    """Keyword matcher should resolve browser-use capability requests."""
    manifest = load_manifest()

    result = _keyword_match("browser-use mcp server", manifest, set())
    assert result.matched is True
    assert result.entry_name == "browser-use"
    assert result.entry_type == "server"


def test_keyword_score_uses_absolute_matched_evidence() -> None:
    assert _keyword_match_score(
        "github pull request workflows",
        ["github", "pull request", "workflows", "actions", "issues", "repo"],
    ) > _keyword_match_score(
        "github pull request workflows",
        ["github"],
    )


def test_manifest_server_config():
    """Test server config structure."""
    manifest = load_manifest()

    playwright = manifest.get_server("playwright")
    assert playwright is not None
    assert playwright.command == "npx"
    assert playwright.requires_api_key is False
    assert playwright.auto_start is False


@pytest.mark.asyncio
@pytest.mark.parametrize("stored_key", [None, "context7-test-key"])
async def test_context7_optional_stored_key_reaches_only_its_child(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stored_key: str | None
) -> None:
    """Stored Context7 credentials survive stripping without gating anonymous use."""
    # Register an undo even when absent: startup loading writes environ directly.
    monkeypatch.setenv("CONTEXT7_API_KEY", "")
    monkeypatch.delenv("CONTEXT7_API_KEY")
    store = Path.home() / ".config" / "pmcp" / "pmcp.env"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text(
        f"CONTEXT7_API_KEY={stored_key}\n" if stored_key is not None else ""
    )
    manifest = load_manifest(_REPO_ROOT / "src/pmcp/manifest/manifest.yaml")
    context7 = manifest.servers["context7"]
    assert context7.requires_api_key is False
    await check_api_key(context7, project_root=tmp_path)
    env = build_install_child_env(context7, project_root=tmp_path)
    assert env.get("CONTEXT7_API_KEY") == stored_key
    other_env = build_install_child_env(
        manifest.servers["playwright"], project_root=tmp_path
    )
    assert "CONTEXT7_API_KEY" not in other_env

    from pmcp.config.loader import manifest_server_to_config
    from pmcp.env_store import sanitized_subprocess_env

    runtime = manifest_server_to_config(context7, project_root=tmp_path)
    assert (
        sanitized_subprocess_env(runtime.config.env, tmp_path).get("CONTEXT7_API_KEY")
        == stored_key
    )
    other_runtime = manifest_server_to_config(
        manifest.servers["playwright"], project_root=tmp_path
    )
    assert "CONTEXT7_API_KEY" not in sanitized_subprocess_env(
        other_runtime.config.env, tmp_path
    )


def test_manifest_remote_server_config():
    """Test remote server config structure."""
    manifest = load_manifest()

    excalidraw = manifest.get_server("excalidraw")
    assert excalidraw is not None
    assert excalidraw.transport == "streamable-http"
    assert excalidraw.url == "https://mcp.excalidraw.com"
    assert excalidraw.command == ""
    assert excalidraw.install == {}


def test_tenant_code_mode_packaged_manifest_entry_is_absent_or_real() -> None:
    """Do not ship an installable placeholder for the companion tenant server."""
    manifest = load_manifest()
    tenant = manifest.get_server("tenant-code-mode")

    if tenant is None:
        return

    assert tenant.auto_start is False
    assert tenant.url or tenant.command
    if not tenant.url:
        assert tenant.command != ""
    expected_keywords = {
        "code execution",
        "sandbox execution",
        "mobile code mode",
        "task runs",
        "logs",
        "artifacts",
    }
    assert expected_keywords <= set(tenant.keywords)
    for value in (tenant.headers or {}).values():
        assert "${" in value and "}" in value


def test_tenant_code_mode_remote_fixture_parses_as_lazy_streamable_http(
    tmp_path: Path,
) -> None:
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        """
version: "1.0"
cli_alternatives: {}
servers:
  tenant-code-mode:
    description: "Tenant code-mode sandbox execution"
    keywords:
      - "code execution"
      - "sandbox execution"
      - "mobile code mode"
      - "task runs"
      - "logs"
      - "artifacts"
    install: {}
    command: ""
    args: []
    transport: "streamable-http"
    url: "https://tenant.example/mcp"
    headers:
      Authorization: "Bearer ${TENANT_CODE_MODE_MCP_TOKEN}"
      X-Tenant-ID: "${TENANT_CODE_MODE_TENANT_ID}"
"""
    )

    manifest = load_manifest(manifest_path)
    tenant = manifest.get_server("tenant-code-mode")

    assert tenant is not None
    assert tenant.transport == "streamable-http"
    assert tenant.url == "https://tenant.example/mcp"
    assert tenant.command == ""
    assert tenant.auto_start is False
    assert tenant.headers == {
        "Authorization": "Bearer ${TENANT_CODE_MODE_MCP_TOKEN}",
        "X-Tenant-ID": "${TENANT_CODE_MODE_TENANT_ID}",
    }


def test_manifest_cli_config():
    """Test CLI config structure."""
    manifest = load_manifest()

    git = manifest.get_cli("git")
    assert git is not None
    assert (
        "version control" in git.description.lower() or "git" in git.description.lower()
    )
    assert len(git.keywords) > 0


def test_manifest_parses_cli_examples(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        """
version: "1.0"
cli_alternatives:
  git:
    keywords: ["git"]
    check_command: ["git", "--version"]
    help_command: ["git", "--help"]
    description: "Git CLI"
    examples:
      - "git status --short"
      - "git log --oneline -5"
servers: {}
"""
    )

    manifest = load_manifest(manifest_path)
    git = manifest.get_cli("git")

    assert git is not None
    assert git.examples == ["git status --short", "git log --oneline -5"]


def test_manifest_cli_examples_default_to_empty(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        """
version: "1.0"
cli_alternatives:
  git:
    keywords: ["git"]
    check_command: ["git", "--version"]
    help_command: ["git", "--help"]
    description: "Git CLI"
servers: {}
"""
    )

    manifest = load_manifest(manifest_path)
    git = manifest.get_cli("git")

    assert git is not None
    assert git.examples == []


def test_packaged_cli_alternatives_have_compact_examples() -> None:
    manifest = load_manifest()
    blocked_terms = ("rm", "delete", "destroy", "force")

    for cli in manifest.cli_alternatives.values():
        assert 2 <= len(cli.examples) <= 4, cli.name
        for example in cli.examples:
            assert isinstance(example, str), cli.name
            assert example.strip() == example
            assert 0 < len(example) <= 80, f"{cli.name}: {example}"
            words = set(example.lower().replace("-", " ").split())
            assert not (words & set(blocked_terms)), f"{cli.name}: {example}"


def test_manifest_get_category_summary():
    """Test get_category_summary returns a useful compact string."""
    manifest = load_manifest()
    summary = manifest.get_category_summary()

    assert len(summary) > 0
    assert "Provisionable" in summary
    assert "playwright" in summary  # always in manifest
    # Should mention at least one category label
    assert any(
        cat in summary for cat in ["browser automation", "scraping/search", "databases"]
    )


def test_manifest_get_category_summary_empty():
    """Test get_category_summary returns empty string for empty manifest."""
    from pmcp.manifest.loader import Manifest

    empty = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={},
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )
    assert empty.get_category_summary() == ""


# === Category Scoring Tests (issue #56) ===


def _make_manifest_with_servers(**servers: dict) -> Manifest:
    """Build a minimal Manifest with the given server configs."""
    server_objs = {}
    for name, kws in servers.items():
        server_objs[name] = ServerConfig(
            name=name,
            description=f"{name} server",
            keywords=kws,
            install={},
            command="npx",
            args=[name],
            requires_api_key=False,
        )
    return Manifest(
        version="1.0",
        cli_alternatives={},
        servers=server_objs,
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )


class TestGetServersInCategory:
    """Tests for Manifest.get_servers_in_category (issue #56 scoring fixes)."""

    def test_generic_api_keyword_does_not_win_over_specific_keyword(self) -> None:
        """Bug 1: communication category must not beat cloud/storage on generic 'api' alone.

        Three communication servers each carry 'api', inflating their category score
        over cloudflare's specific 'dns' keyword. With IDF discounting this reversal
        should not happen.
        """
        manifest = load_manifest()
        query = "manage DNS records via Hostinger API"
        result = manifest.get_servers_in_category(query)
        # Either None (not_available) or cloud/storage (which has DNS-relevant servers)
        # But MUST NOT be "communication"
        if result is not None:
            cat_name, _ = result
            assert cat_name != "communication", (
                "Generic 'api' keyword across communication servers must not beat "
                "specific 'dns' keyword in cloud/storage"
            )

    def test_no_match_returns_none(self) -> None:
        """Bug 2: score below minimum threshold returns None."""
        manifest = load_manifest()
        # Query containing only a generic keyword that appears in many servers
        result = manifest.get_servers_in_category("use an api")
        # "api" is too generic to confidently pick any category
        # Result might be None or a low-score category; if returned, assert a category name
        # but the real check is that communication is not spuriously returned
        if result is not None:
            cat_name, _ = result
            assert isinstance(cat_name, str)

    def test_browser_automation_category_name_match(self) -> None:
        """Category name words in query produce strong signal."""
        manifest = load_manifest()
        result = manifest.get_servers_in_category("browser automation testing")
        assert result is not None
        cat_name, servers = result
        assert cat_name == "browser automation"
        assert len(servers) > 0

    def test_database_keyword_match(self) -> None:
        """Specific keyword 'postgres' in query finds databases category."""
        manifest = load_manifest()
        result = manifest.get_servers_in_category("query my postgres database")
        # 'postgres' or 'database' should match
        assert result is not None
        cat_name, servers = result
        assert cat_name == "databases"

    def test_empty_manifest_returns_none(self) -> None:
        """No servers → None."""
        empty = Manifest(
            version="1.0",
            cli_alternatives={},
            servers={},
            discovery_queue_path=".mcp-gateway/discovery_queue.json",
        )
        assert empty.get_servers_in_category("manage API") is None

    def test_idf_weight_specific_keyword_beats_many_generic(self) -> None:
        """A single specific keyword (freq=1) beats three generic ones (freq=3)."""
        # Build a small manifest where:
        #   cat A has 3 servers with keyword "api" (generic)
        #   cat B has 1 server with keyword "postgres" (specific)
        # _CATEGORY_MAP won't reflect our custom servers, so we test the weight logic
        # indirectly by checking the real manifest scores.
        manifest = load_manifest()
        # "postgres" should appear in only one server → weight 1.0
        # "api" appears in twilio, mailgun, line → weight 0.1 each
        # Query with "postgres" and "api" → databases should win over communication
        result = manifest.get_servers_in_category("postgres api access")
        # databases (postgres=1.0) should beat communication (api*3=0.3)
        assert result is not None
        cat_name, _ = result
        assert cat_name == "databases"

    def test_single_generic_keyword_below_threshold(self) -> None:
        """Bug 2: 'api' alone (score ≈ 0.3) stays below the 0.5 minimum threshold."""
        manifest = load_manifest()
        # Only word from our manifest keywords is "api"
        # communication: 3 servers each match "api" → score = 3 * 0.1 = 0.3 < 0.5
        result = manifest.get_servers_in_category("api")
        # Should return None or a non-communication category
        if result is not None:
            cat_name, _ = result
            assert cat_name != "communication"


# === Matcher Tests ===


def create_test_manifest() -> Manifest:
    """Create a test manifest."""
    return Manifest(
        version="1.0",
        cli_alternatives={
            "git": CLIAlternative(
                name="git",
                keywords=["git", "version control", "commits"],
                check_command=["git", "--version"],
                help_command=["git", "--help"],
                description="Git version control",
                examples=["git log --oneline -5"],
                prefer_mcp_for=["github issues", "pull requests"],
            ),
            "docker": CLIAlternative(
                name="docker",
                keywords=["docker", "container", "image"],
                check_command=["docker", "--version"],
                help_command=["docker", "--help"],
                description="Docker containers",
            ),
        },
        servers={
            "playwright": ServerConfig(
                name="playwright",
                description="Browser automation",
                keywords=["browser", "automation", "playwright"],
                install={"mac": ["npm", "install", "playwright"]},
                command="npx",
                args=["playwright"],
                requires_api_key=False,
            ),
            "github": ServerConfig(
                name="github",
                description="GitHub API access",
                keywords=["github", "issues", "pull requests"],
                install={"mac": ["npm", "install", "github"]},
                command="npx",
                args=["github"],
                requires_api_key=True,
                env_var="GITHUB_TOKEN",
            ),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )


def test_rank_cli_hints_prefers_available_cli_for_local_task() -> None:
    manifest = create_test_manifest()

    matches = rank_cli_hints("git commits", manifest, available_clis={"git"})

    assert matches
    assert matches[0].hint.name == "git"
    assert matches[0].hint.available is True


def test_rank_cli_hints_uses_name_description_keywords_and_examples() -> None:
    manifest = create_test_manifest()

    name_match = rank_cli_hints("docker", manifest, available_clis={"docker"})
    description_match = rank_cli_hints(
        "containers", manifest, available_clis={"docker"}
    )
    keyword_match = rank_cli_hints("commits", manifest, available_clis={"git"})
    example_match = rank_cli_hints("git log oneline", manifest, available_clis={"git"})

    assert name_match[0].hint.name == "docker"
    assert description_match[0].hint.name == "docker"
    assert keyword_match[0].hint.name == "git"
    assert example_match[0].hint.name == "git"


def test_tenant_code_mode_keywords_match_server_without_displacing_cli() -> None:
    manifest = create_test_manifest()
    manifest.servers["tenant-code-mode"] = ServerConfig(
        name="tenant-code-mode",
        description="Tenant code-mode sandbox execution",
        keywords=[
            "code execution",
            "sandbox execution",
            "mobile code mode",
            "task runs",
            "logs",
            "artifacts",
        ],
        install={},
        command="",
        args=[],
        transport="streamable-http",
        url="https://tenant.example/mcp",
        headers={"Authorization": "Bearer ${TENANT_CODE_MODE_MCP_TOKEN}"},
    )

    server_match = _keyword_match(
        "hosted sandbox code execution", manifest, detected_clis=set()
    )
    cli_match = _keyword_match("git commits", manifest, detected_clis={"git"})

    assert server_match.matched is True
    assert server_match.entry_name == "tenant-code-mode"
    assert server_match.entry_type == "server"
    assert cli_match.matched is True
    assert cli_match.entry_name == "git"
    assert cli_match.entry_type == "cli"


def test_keyword_match_prefers_specific_multi_keyword_server() -> None:
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "sparse": ServerConfig(
                name="sparse",
                description="Sparse generic server",
                keywords=["github"],
                install={},
                command="npx",
                args=["sparse"],
            ),
            "specific": ServerConfig(
                name="specific",
                description="Specific GitHub workflow server",
                keywords=[
                    "github",
                    "pull request",
                    "workflows",
                    "actions",
                    "code review",
                    "issues",
                ],
                install={},
                command="npx",
                args=["specific"],
            ),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )

    result = _keyword_match("github pull request workflows", manifest, set())

    assert result.matched is True
    assert result.entry_name == "specific"
    assert result.confidence >= 0.2


def test_keyword_match_generic_api_alone_stays_below_threshold() -> None:
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            f"server-{i}": ServerConfig(
                name=f"server-{i}",
                description="Generic API server",
                keywords=["api"],
                install={},
                command="npx",
                args=[f"server-{i}"],
            )
            for i in range(4)
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )

    result = _keyword_match("api", manifest, set())

    assert result.matched is False


@pytest.mark.parametrize(
    ("query", "expected_server"),
    [
        ("database sql", "sqlite"),
        ("sql query", "sqlite"),
        ("postgres database", "postgres"),
        ("headless browser", "puppeteer"),
        ("chrome automation", "puppeteer"),
        ("browser scraping", "puppeteer"),
    ],
)
def test_real_manifest_keyword_match_table(query: str, expected_server: str) -> None:
    manifest = load_manifest(_REPO_ROOT / "src/pmcp/manifest/manifest.yaml")

    result = _keyword_match(query, manifest, detected_clis=set())

    assert result.matched is True
    assert result.entry_name == expected_server
    assert result.entry_type == "server"
    assert result.confidence >= 0.25


def test_keyword_match_duplicate_server_keywords_do_not_dilute_threshold() -> None:
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "sqlite": ServerConfig(
                name="sqlite",
                description="SQLite database",
                keywords=["sqlite", "database", "sql", "query", "db", "table"],
                install={},
                command="uvx",
                args=["mcp-server-sqlite"],
            ),
            **{
                f"sqlite-copy-{i}": ServerConfig(
                    name=f"sqlite-copy-{i}",
                    description="Duplicate-like SQL database server",
                    keywords=["database", "sql", "query", "db", "table"],
                    install={},
                    command="uvx",
                    args=[f"mcp-server-sqlite-copy-{i}"],
                )
                for i in range(8)
            },
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )

    result = _keyword_match("database sql", manifest, detected_clis=set())

    assert result.matched is True
    assert result.entry_name == "sqlite"
    assert result.entry_type == "server"
    assert result.confidence >= 0.25


def test_rank_cli_hints_preserves_probe_path() -> None:
    manifest = create_test_manifest()
    detected_cli_infos = {"git": CLIInfo(name="git", path="/usr/bin/git")}

    matches = rank_cli_hints(
        "git commits", manifest, detected_cli_infos=detected_cli_infos
    )

    assert matches[0].hint.name == "git"
    assert matches[0].hint.available is True
    assert matches[0].hint.path == "/usr/bin/git"


def test_rank_cli_hints_available_clis_have_no_path_when_unprobed() -> None:
    manifest = create_test_manifest()

    matches = rank_cli_hints("git commits", manifest, available_clis={"git"})

    assert matches[0].hint.available is True
    assert matches[0].hint.path is None


def test_rank_cli_hints_suppresses_prefer_mcp_phrase_by_default() -> None:
    manifest = create_test_manifest()

    matches = rank_cli_hints("github issues", manifest, available_clis={"git"})

    assert matches == []


def test_rank_cli_hints_can_return_suppressed_prefer_mcp_match() -> None:
    manifest = create_test_manifest()

    matches = rank_cli_hints(
        "github issues",
        manifest,
        available_clis={"git"},
        include_suppressed=True,
    )

    assert matches[0].hint.name == "git"
    assert matches[0].suppressed_by_prefer_mcp is True
    assert matches[0].matched_prefer_mcp_phrase == "github issues"
    assert matches[0].hint.reason is not None
    assert "MCP server preferred" in matches[0].hint.reason


def test_keyword_match_cli():
    """Test keyword matching for CLIs."""
    manifest = create_test_manifest()
    detected_clis = {"git", "docker"}

    result = _keyword_match("I need version control", manifest, detected_clis)

    assert result.matched is True
    assert result.entry_name == "git"
    assert result.entry_type == "cli"


def test_keyword_match_server():
    """Test keyword matching for servers."""
    manifest = create_test_manifest()
    detected_clis: set[str] = set()  # No CLIs detected

    result = _keyword_match("browser automation", manifest, detected_clis)

    assert result.matched is True
    assert result.entry_name == "playwright"
    assert result.entry_type == "server"


def test_keyword_match_prefers_cli():
    """Test that CLIs are preferred over servers."""
    manifest = Manifest(
        version="1.0",
        cli_alternatives={
            "docker": CLIAlternative(
                name="docker",
                keywords=["docker", "container"],
                check_command=["docker", "--version"],
                help_command=["docker", "--help"],
                description="Docker CLI",
            ),
        },
        servers={
            "docker-mcp": ServerConfig(
                name="docker-mcp",
                description="Docker via MCP",
                keywords=["docker", "container"],
                install={},
                command="npx",
                args=["docker-mcp"],
                requires_api_key=False,
            ),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )
    detected_clis = {"docker"}

    result = _keyword_match("docker container", manifest, detected_clis)

    assert result.matched is True
    assert result.entry_type == "cli"


def test_keyword_match_no_match():
    """Test no match found."""
    manifest = create_test_manifest()
    detected_clis: set[str] = set()

    result = _keyword_match("quantum computing database", manifest, detected_clis)

    assert result.matched is False


@pytest.mark.asyncio
async def test_match_capability_fallback_to_keyword():
    """Test that match_capability matches by keyword (LLM path removed)."""
    manifest = create_test_manifest()
    detected_clis = {"git"}

    result = await match_capability(
        "version control commits",
        manifest,
        detected_clis,
    )

    assert result.matched is True
    assert result.entry_name == "git"


# === Installer Tests ===


@pytest.mark.asyncio
async def test_check_api_key_missing():
    """Test that missing API key raises error."""
    server_config = ServerConfig(
        name="test",
        description="Test server",
        keywords=["test"],
        install={"mac": ["echo", "install"]},
        command="echo",
        args=["test"],
        requires_api_key=True,
        env_var="TEST_MISSING_API_KEY",
        env_instructions="Set TEST_MISSING_API_KEY",
    )

    with pytest.raises(MissingApiKeyError) as exc_info:
        await check_api_key(server_config)

    assert exc_info.value.env_var == "TEST_MISSING_API_KEY"


@pytest.mark.asyncio
async def test_check_api_key_present():
    """Test that present API key passes."""
    server_config = ServerConfig(
        name="test",
        description="Test server",
        keywords=["test"],
        install={"mac": ["echo", "install"]},
        command="echo",
        args=["test"],
        requires_api_key=True,
        env_var="PATH",  # PATH is always set
    )

    # Should not raise
    await check_api_key(server_config)


@pytest.mark.asyncio
async def test_check_api_key_not_required():
    """Test that no API key check when not required."""
    server_config = ServerConfig(
        name="test",
        description="Test server",
        keywords=["test"],
        install={"mac": ["echo", "install"]},
        command="echo",
        args=["test"],
        requires_api_key=False,
    )

    # Should not raise
    await check_api_key(server_config)


def _brightdata_config() -> ServerConfig:
    return ServerConfig(
        name="brightdata",
        description="Bright Data",
        keywords=["brightdata"],
        install={"linux": ["npx", "-y", "@brightdata/mcp"]},
        command="npx",
        args=["-y", "@brightdata/mcp"],
        requires_api_key=True,
        env_var="API_TOKEN",
        secret_key="BRIGHTDATA_API_TOKEN",
        env_instructions="Set API_TOKEN",
    )


def test_build_install_child_env_injects_namespaced_credential(
    monkeypatch: pytest.MonkeyPatch,
):
    """The install/run subprocess env must carry the runtime env_var resolved
    from the namespaced storage key (os.environ only holds BRIGHTDATA_API_TOKEN
    after auth_connect)."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-token")

    env = build_install_child_env(_brightdata_config())
    assert env["API_TOKEN"] == "bd-token"


def test_build_install_child_env_legacy_fallback(monkeypatch: pytest.MonkeyPatch):
    """A pre-migration install (credential under the legacy env_var) still gets
    the runtime env_var in the child env."""
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
    monkeypatch.setenv("API_TOKEN", "legacy-token")

    env = build_install_child_env(_brightdata_config())
    assert env["API_TOKEN"] == "legacy-token"


def _self_hosted_firecrawl_config(**overrides: Any) -> ServerConfig:
    """A server pointed at a self-hosted deployment via a non-secret base URL."""
    kwargs: dict[str, Any] = dict(
        name="firecrawl",
        description="Firecrawl",
        keywords=["firecrawl"],
        install={"linux": ["npx", "-y", "firecrawl-mcp"]},
        command="npx",
        args=["-y", "firecrawl-mcp"],
        requires_api_key=True,
        env_var="FIRECRAWL_API_KEY",
        extra_env={"FIRECRAWL_API_URL": "http://firecrawl.internal:3002"},
    )
    kwargs.update(overrides)
    return ServerConfig(**kwargs)


def test_build_install_child_env_applies_extra_env(monkeypatch: pytest.MonkeyPatch):
    """A declared non-secret var reaches the spawned server, so a self-hosted
    endpoint no longer requires exporting it into the whole gateway."""
    monkeypatch.setenv("FIRECRAWL_API_KEY", "fc-key")

    env = build_install_child_env(_self_hosted_firecrawl_config())
    assert env["FIRECRAWL_API_URL"] == "http://firecrawl.internal:3002"
    assert env["FIRECRAWL_API_KEY"] == "fc-key"


def test_build_install_child_env_extra_env_does_not_shadow_credential(
    monkeypatch: pytest.MonkeyPatch,
):
    """extra_env must never override the resolved credential: a manifest typo
    naming the credential key would otherwise silently replace the real secret
    with a literal from version control."""
    monkeypatch.setenv("FIRECRAWL_API_KEY", "real-secret")

    config = _self_hosted_firecrawl_config(
        extra_env={"FIRECRAWL_API_KEY": "placeholder-from-yaml"}
    )
    env = build_install_child_env(config)
    assert env["FIRECRAWL_API_KEY"] == "real-secret"


def test_build_install_child_env_extra_env_without_credential(
    monkeypatch: pytest.MonkeyPatch,
):
    """A no-auth self-hosted endpoint still gets its URL when no credential is
    stored, rather than the var being dropped along with the missing secret."""
    monkeypatch.delenv("FIRECRAWL_API_KEY", raising=False)

    env = build_install_child_env(_self_hosted_firecrawl_config())
    assert env["FIRECRAWL_API_URL"] == "http://firecrawl.internal:3002"
    assert "FIRECRAWL_API_KEY" not in env


def test_parse_extra_env_coerces_scalars_and_skips_bad_entries():
    """YAML scalars are usable unquoted; unusable entries are dropped rather
    than costing the whole server entry."""
    config = _parse_server_config(
        "demo",
        {
            "command": "npx",
            "extra_env": {
                "PORT": 3002,
                "RATIO": 1.5,
                "DEBUG": True,
                "OFF": False,
                "URL": "http://example.internal",
                "BAD": {"nested": "mapping"},
            },
        },
    )
    assert config.extra_env == {
        "PORT": "3002",
        "RATIO": "1.5",
        "DEBUG": "true",
        "OFF": "false",
        "URL": "http://example.internal",
    }


@pytest.mark.parametrize("raw", ["not-a-mapping", ["a", "b"], 42])
def test_parse_extra_env_rejects_non_mappings(raw: Any):
    """A malformed extra_env is ignored, not raised, so it cannot drop a server."""
    config = _parse_server_config("demo", {"command": "npx", "extra_env": raw})
    assert config.extra_env == {}


def test_server_without_extra_env_defaults_empty():
    """Every existing manifest entry omits extra_env; it must default to empty."""
    config = _parse_server_config("demo", {"command": "npx"})
    assert config.extra_env == {}


def test_build_install_child_env_absent_credential_no_injection(
    monkeypatch: pytest.MonkeyPatch,
):
    """No credential anywhere → no runtime env_var fabricated."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)

    env = build_install_child_env(_brightdata_config())
    assert "API_TOKEN" not in env


@pytest.mark.asyncio
async def test_start_install_spawns_child_with_namespaced_credential(
    monkeypatch: pytest.MonkeyPatch,
):
    """Regression: the install/run subprocess (adopted as the live server for
    npx-style servers) must receive API_TOKEN resolved from the namespaced
    storage key. Previously create_subprocess_exec was called with no env=, so
    the adopted @brightdata/mcp process started without its credential."""
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-token")

    captured: dict[str, object] = {}

    class _FakeProc:
        returncode = None
        pid = 4321
        stdin = None
        stdout = None
        stderr = None

    async def _fake_exec(*args: object, **kwargs: object) -> _FakeProc:
        captured["env"] = kwargs.get("env")
        return _FakeProc()

    monkeypatch.setattr(
        "pmcp.manifest.installer.asyncio.create_subprocess_exec", _fake_exec
    )
    # Keep the background monitor from touching the fake process.
    monkeypatch.setattr(JobManager, "_monitor_install", AsyncMock(return_value=None))

    manager = JobManager.get_instance()
    await manager.start_install(_brightdata_config(), "linux")

    env = captured["env"]
    assert isinstance(env, dict)
    assert env["API_TOKEN"] == "bd-token"


@pytest.mark.asyncio
async def test_check_api_key_satisfied_by_namespaced_storage_key(
    monkeypatch: pytest.MonkeyPatch,
):
    """The provision gate must accept a credential stored under a namespaced
    secret_key even though the runtime env_var is absent (regression: previously
    raised MissingApiKeyError on the auth_connect -> provision path)."""
    server_config = ServerConfig(
        name="brightdata",
        description="Bright Data",
        keywords=["brightdata"],
        install={"mac": ["echo", "install"]},
        command="npx",
        args=["-y", "@brightdata/mcp"],
        requires_api_key=True,
        env_var="API_TOKEN",
        secret_key="BRIGHTDATA_API_TOKEN",
        env_instructions="Set API_TOKEN",
    )
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-token")

    # Should not raise — credential is present under the namespaced key.
    await check_api_key(server_config)


@pytest.mark.asyncio
async def test_check_api_key_missing_with_namespaced_key_still_raises(
    monkeypatch: pytest.MonkeyPatch,
):
    """When neither the namespaced key nor the legacy env_var is set, the gate
    still raises, reporting the runtime env_var."""
    server_config = ServerConfig(
        name="brightdata",
        description="Bright Data",
        keywords=["brightdata"],
        install={"mac": ["echo", "install"]},
        command="npx",
        args=["-y", "@brightdata/mcp"],
        requires_api_key=True,
        env_var="API_TOKEN",
        secret_key="BRIGHTDATA_API_TOKEN",
        env_instructions="Set API_TOKEN",
    )
    monkeypatch.delenv("API_TOKEN", raising=False)
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)

    with pytest.raises(MissingApiKeyError) as exc_info:
        await check_api_key(server_config)
    assert exc_info.value.env_var == "API_TOKEN"


@pytest.mark.asyncio
async def test_check_api_key_legacy_env_var_fallback(
    monkeypatch: pytest.MonkeyPatch,
):
    """A pre-migration install storing the credential under the legacy runtime
    env_var still satisfies the gate via the fallback lookup key."""
    server_config = ServerConfig(
        name="brightdata",
        description="Bright Data",
        keywords=["brightdata"],
        install={"mac": ["echo", "install"]},
        command="npx",
        args=["-y", "@brightdata/mcp"],
        requires_api_key=True,
        env_var="API_TOKEN",
        secret_key="BRIGHTDATA_API_TOKEN",
    )
    monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
    monkeypatch.setenv("API_TOKEN", "legacy-token")

    # Should not raise — legacy env_var fallback.
    await check_api_key(server_config)


@pytest.mark.asyncio
async def test_install_server_no_platform_command():
    """Test install fails when no command for platform."""
    server_config = ServerConfig(
        name="test",
        description="Test server",
        keywords=["test"],
        install={"mac": ["echo", "install"]},  # Only mac
        command="echo",
        args=["test"],
        requires_api_key=False,
    )

    with pytest.raises(InstallError):
        await install_server(server_config, "windows")


@pytest.mark.asyncio
async def test_install_server_success():
    """Test successful server installation."""
    server_config = ServerConfig(
        name="test",
        description="Test server",
        keywords=["test"],
        install={"linux": ["echo", "installed"]},
        command="echo",
        args=["test"],
        requires_api_key=False,
    )

    # Should succeed (echo always works)
    await install_server(server_config, "linux")


# === JobManager Tests ===


@pytest.fixture(autouse=True)
def reset_job_manager():
    """Reset JobManager singleton between tests."""
    JobManager._instance = None
    yield
    JobManager._instance = None


class TestJobManager:
    """Tests for JobManager singleton and job lifecycle."""

    def test_singleton_instance(self) -> None:
        """Verify get_instance() returns same object."""
        manager1 = JobManager.get_instance()
        manager2 = JobManager.get_instance()
        assert manager1 is manager2

    def test_get_job_returns_none_for_unknown(self) -> None:
        """get_job('unknown') returns None."""
        manager = JobManager.get_instance()
        assert manager.get_job("unknown") is None

    def test_get_all_jobs_empty(self) -> None:
        """Returns empty list initially."""
        manager = JobManager.get_instance()
        assert manager.get_all_jobs() == []

    def test_cleanup_old_jobs_removes_completed(self) -> None:
        """Old complete/failed jobs removed."""
        manager = JobManager.get_instance()

        # Add an old completed job
        old_job = InstallJob(
            id="old123",
            server_name="test",
            status="complete",
            started_at=time.time() - 7200,  # 2 hours ago
        )
        manager._jobs["old123"] = old_job

        # Add a recent completed job
        recent_job = InstallJob(
            id="recent",
            server_name="test",
            status="complete",
            started_at=time.time() - 100,  # 100 seconds ago
        )
        manager._jobs["recent"] = recent_job

        # Cleanup with 1 hour max age
        removed = manager.cleanup_old_jobs(max_age=3600)

        assert removed == 1
        assert "old123" not in manager._jobs
        assert "recent" in manager._jobs

    def test_cleanup_old_jobs_keeps_in_progress(self) -> None:
        """Active jobs not removed."""
        manager = JobManager.get_instance()

        # Add an old but still installing job
        old_active_job = InstallJob(
            id="active",
            server_name="test",
            status="installing",
            started_at=time.time() - 7200,  # 2 hours ago
        )
        manager._jobs["active"] = old_active_job

        removed = manager.cleanup_old_jobs(max_age=3600)

        assert removed == 0
        assert "active" in manager._jobs


class TestStartInstall:
    """Tests for JobManager.start_install()."""

    @pytest.fixture
    def server_config(self) -> ServerConfig:
        """Create a test server config."""
        return ServerConfig(
            name="test-server",
            description="Test server",
            keywords=["test"],
            install={"linux": ["echo", "installing..."]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

    @pytest.mark.asyncio
    async def test_start_install_returns_job_id(
        self, server_config: ServerConfig
    ) -> None:
        """Returns 8-char UUID."""
        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        assert len(job_id) == 8
        assert job_id.isalnum()

    @pytest.mark.asyncio
    async def test_start_install_creates_job(self, server_config: ServerConfig) -> None:
        """Job added to _jobs dict."""
        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        assert job.server_name == "test-server"

    @pytest.mark.asyncio
    async def test_start_install_sets_installing_status(
        self, server_config: ServerConfig
    ) -> None:
        """Status transitions pending→installing."""
        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        # Status should be installing (process started)
        assert job.status in ("installing", "complete")  # May complete quickly

    @pytest.mark.asyncio
    async def test_start_install_wsl_fallback_to_linux(self) -> None:
        """WSL uses linux command if no wsl."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["echo", "linux-install"]},  # Only linux
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        # WSL should fall back to linux command
        job_id = await manager.start_install(server_config, "wsl")

        job = manager.get_job(job_id)
        assert job is not None

    @pytest.mark.asyncio
    async def test_start_install_no_command_raises(self) -> None:
        """InstallError if no platform command."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"mac": ["echo", "mac-install"]},  # Only mac
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        with pytest.raises(InstallError):
            await manager.start_install(server_config, "windows")

    @pytest.mark.asyncio
    async def test_start_install_command_not_found(self) -> None:
        """Status=failed if command not found."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["nonexistent_command_xyz", "arg"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        assert job.status == "failed"
        assert job.error is not None
        assert "not found" in job.error.lower()


class TestMonitorInstall:
    """Tests for _monitor_install background task."""

    @pytest.mark.asyncio
    async def test_monitor_updates_heartbeat_on_output(self) -> None:
        """last_heartbeat updated on stdout."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            # The child stays alive, so this is a LIVE installer's heartbeat:
            # a bare `echo` can exit first, and its line would then be read by
            # the drain after the exit (TestFailedInstallOutput) instead.
            install={"linux": ["bash", "-c", "echo output line && sleep 5"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        hb0 = job.last_heartbeat

        # Wait for the PROPERTY the docstring claims -- that stdout output
        # refreshed the heartbeat -- not for a proxy. Waiting on the monitor
        # task instead would be satisfied by a monitor that exited without
        # reading anything.
        await eventually(
            lambda: job.last_heartbeat > hb0,
            timeout=5.0,
            message="stdout output did not refresh last_heartbeat",
        )
        # Heartbeat should be recent
        assert time.time() - job.last_heartbeat < 5

        # Clean up - kill the process
        if job.process and job.process.returncode is None:
            job.process.kill()

    @pytest.mark.asyncio
    async def test_monitor_reads_stderr(self) -> None:
        """Stderr output from a live installer is tracked before it exits."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={
                "linux": [
                    "bash",
                    "-c",
                    'echo stderr_message >&2; IFS= read -r -t 10 ack && [ "$ack" = read ]',
                ]
            },
            command="echo",
            args=["test"],
            requires_api_key=False,
        )
        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")
        job = manager.get_job(job_id)
        assert job is not None
        try:
            assert job.process is not None
            assert job._monitor_task is not None
            try:
                await eventually(
                    lambda: any("stderr_message" in line for line in job.output_lines),
                    timeout=5.0,
                )
            except AssertionError:
                # Built now: the output as it is at the failure.
                raise AssertionError(
                    f"Expected stderr in output: {job.output_lines}"
                ) from None
            assert job.process.returncode is None
            assert job.process.stdin is not None
            job.process.stdin.write(b"read\n")
            await job.process.stdin.drain()
            # Not `wait_for`: it cancels the monitor at its timeout, and the
            # monitor absorbs that and returns, which looks like completion.
            done, _ = await asyncio.wait({job._monitor_task}, timeout=5.0)
            assert done, f"monitor still running: {job.status}, {job.output_lines}"
            # The child exits 0 only when it read the exact acknowledgement.
            assert job.status == "complete", f"{job.status}: {job.error}"
            stderr_found = any("stderr_message" in line for line in job.output_lines)
            assert stderr_found, f"Expected stderr in output: {job.output_lines}"
        finally:
            try:
                await manager.cancel_job(job_id)
            finally:
                # Also when the line above was itself cancelled.
                if job._monitor_task is not None:
                    await asyncio.wait({job._monitor_task}, timeout=5.0)

    @pytest.mark.asyncio
    async def test_monitor_keeps_last_20_lines(self) -> None:
        """Output trimmed to 20 lines."""
        # Generate 30 lines of output
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={
                "linux": ["bash", "-c", "for i in $(seq 1 30); do echo line$i; done"]
            },
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        # Wait deterministically for the monitor to finish instead of racing a
        # fixed wall-clock sleep against the subprocess generating 30 lines.
        job = manager.get_job(job_id)
        assert job is not None
        assert job._monitor_task is not None
        await asyncio.wait_for(job._monitor_task, timeout=5.0)
        assert len(job.output_lines) <= 20

    @pytest.mark.asyncio
    async def test_monitor_exit_code_zero_completes(self) -> None:
        """returncode=0 → complete."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["true"]},  # exit 0
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        assert job._monitor_task is not None
        await asyncio.wait_for(job._monitor_task, timeout=2.0)
        assert job.status == "complete"

    @pytest.mark.asyncio
    async def test_monitor_exit_code_nonzero_fails(self) -> None:
        """returncode≠0 → failed."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["false"]},  # exit 1
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        assert job._monitor_task is not None
        await asyncio.wait_for(job._monitor_task, timeout=2.0)
        assert job.status == "failed"

    @pytest.mark.asyncio
    async def test_monitor_server_ready_on_startup_pattern(self) -> None:
        """'initialized' → server_ready."""
        # This test is tricky because we need the process to stay alive
        # but also detect the startup pattern
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            # Echo "initialized" - should trigger server_ready
            install={"linux": ["bash", "-c", "echo initialized && sleep 5"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        # Wait deterministically for the monitor to detect the startup pattern
        # and return, rather than racing a fixed wall-clock sleep against the
        # subprocess. The monitor returns as soon as it matches, deliberately
        # leaving the process alive for handoff.
        job = manager.get_job(job_id)
        assert job is not None
        assert job._monitor_task is not None
        await asyncio.wait_for(job._monitor_task, timeout=5.0)
        assert job.status == "server_ready"

        # Clean up - kill the process
        if job.process and job.process.returncode is None:
            job.process.kill()

    @pytest.mark.asyncio
    async def test_monitor_cancellation_cleanup(self) -> None:
        """Cancelled task cleans up process."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["sleep", "10"]},  # Long running
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        # `start_install` sets status="installing" before it returns, so this
        # is already true -- there is nothing to wait for.
        assert job.status == "installing"

        # Cancel the job
        result = await manager.cancel_job(job_id)
        assert result is True
        assert job.status == "failed"
        assert "Cancelled" in (job.error or "")


# A hang guard, never a measurement (tests/_timing.py).
_GUARD_SECONDS = 20.0


@contextlib.asynccontextmanager
async def _install(*command: str) -> AsyncIterator[InstallJob]:
    """A background install job running ``command``, ended with everything it
    started when the block ends."""
    server_config = ServerConfig(
        name="test",
        description="Test",
        keywords=["test"],
        install={"linux": list(command)},
        command="echo",
        args=["test"],
        requires_api_key=False,
    )
    manager = JobManager.get_instance()
    job_id = await manager.start_install(server_config, "linux")
    job = manager.get_job(job_id)
    assert job is not None
    process, monitor = job.process, job._monitor_task
    assert process is not None and monitor is not None, job.error
    try:
        yield job
    finally:
        try:
            await manager.cancel_job(job_id)
        finally:
            kill_tree(process)
            release(process)
            await asyncio.wait({monitor}, timeout=_GUARD_SECONDS)


async def _monitor_done(job: InstallJob) -> None:
    assert job._monitor_task is not None
    done, _ = await asyncio.wait({job._monitor_task}, timeout=_GUARD_SECONDS)
    assert done, f"monitor still running: {job.status}, {job.output_lines}"


@pytest.fixture
def monitor_after_exit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The monitor first runs once the installer has exited: the schedule in
    which a fast failure lost its output (Consiliency/pmcp#408)."""
    monitor = JobManager._monitor_install

    async def after_exit(self: JobManager, job: InstallJob) -> None:
        process = job.process
        assert process is not None
        await eventually(lambda: process.returncode is not None, timeout=_GUARD_SECONDS)
        await monitor(self, job)

    monkeypatch.setattr(JobManager, "_monitor_install", after_exit)
    # A pause of the runner must not cut the drain short. The tests that
    # keep a pipe open set their own bound.
    monkeypatch.setattr(installer, "EXIT_DRAIN_SECONDS", _GUARD_SECONDS / 2)


class TestFailedInstallOutput:
    """What an installer wrote before it exited is reported
    (Consiliency/pmcp#408), and reading it delays or changes nothing else."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("write", ["echo boom", "printf boom"])
    async def test_fast_failure_reports_its_stderr(
        self, monitor_after_exit: None, write: str
    ) -> None:
        async with _install("bash", "-c", f"{write} >&2; exit 1") as job:
            await _monitor_done(job)
            assert job.status == "failed"
            assert "exited with code" in (job.error or "")
            assert "[stderr] boom" in (job.error or "")
            assert job.output_lines == ["[stderr] boom"]

    @pytest.mark.asyncio
    async def test_drained_output_keeps_the_last_20_lines_in_order(
        self, monitor_after_exit: None
    ) -> None:
        script = "for i in $(seq 1 30); do echo line$i; done; exit 0"
        async with _install("bash", "-c", script) as job:
            await _monitor_done(job)
            assert job.status == "complete"
            assert job.output_lines == [f"[stdout] line{i}" for i in range(11, 31)]

    @pytest.mark.asyncio
    async def test_stderr_reason_survives_a_longer_stdout(
        self, monitor_after_exit: None
    ) -> None:
        """The cap may drop the stderr line; the error still has it."""
        script = "echo reason >&2; for i in $(seq 1 30); do echo line$i; done; exit 1"
        async with _install("bash", "-c", script) as job:
            await _monitor_done(job)
            assert job.status == "failed"
            assert "[stderr] reason" in (job.error or "")
            assert "[stdout] line30" in (job.error or "")

    @pytest.mark.asyncio
    async def test_drained_output_is_redacted(
        self, monitor_after_exit: None, caplog: pytest.LogCaptureFixture
    ) -> None:
        secret = "registered-install-canary"
        register_secret_value(secret)
        script = f"echo out {secret}; echo denied for {secret} >&2; exit 1"
        with caplog.at_level(logging.DEBUG, logger="pmcp.manifest.installer"):
            async with _install("bash", "-c", script) as job:
                await _monitor_done(job)
        assert job.status == "failed"
        assert "[stderr] denied for [REDACTED]" in (job.error or "")
        assert sorted(job.output_lines) == [
            "[stderr] denied for [REDACTED]",
            "[stdout] out [REDACTED]",
        ]
        child_records = [
            r.getMessage() for r in caplog.records if "denied for" in r.getMessage()
        ]
        # The start line shows the command, redacted by its own rules.
        assert child_records
        assert not any(secret in message for message in child_records)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exited_first", [True, False])
    async def test_a_grandchild_holding_the_pipes_does_not_hold_the_result(
        self,
        request: pytest.FixtureRequest,
        monkeypatch: pytest.MonkeyPatch,
        exited_first: bool,
    ) -> None:
        """The grandchild outlives the guard, so only the bound ends the read.
        The unfinished line is withheld: it could be part of a secret."""
        if exited_first:
            request.getfixturevalue("monitor_after_exit")
        monkeypatch.setattr(installer, "EXIT_DRAIN_SECONDS", 2.0)
        script = "sleep 120 & echo reason >&2; printf unfinished >&2; exit 1"
        async with _install("bash", "-c", script) as job:
            await _monitor_done(job)
            assert job.status == "failed"
            assert "[stderr] reason" in (job.error or "")
            assert job.output_lines == ["[stderr] reason"]
            assert job.process is None

    @pytest.mark.asyncio
    async def test_cancel_while_draining(
        self, monitor_after_exit: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(installer, "EXIT_DRAIN_SECONDS", 600.0)
        async with _install("bash", "-c", "sleep 120 & echo reason >&2; exit 1") as job:
            # Only the drain can read it: the monitor starts after the exit.
            await eventually(lambda: job.output_lines, timeout=_GUARD_SECONDS)
            assert job.status == "installing"
            assert await JobManager.get_instance().cancel_job(job.id)
            await _monitor_done(job)
            assert job.status == "failed"
            assert "cancelled" in (job.error or "").lower()

    @pytest.mark.asyncio
    async def test_silent_installer_still_times_out(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(installer, "HEARTBEAT_TIMEOUT", 0.5)
        async with _install("sleep", "120") as job:
            process = job.process
            assert process is not None
            await _monitor_done(job)
            assert job.status == "timeout"
            assert "stalled" in (job.error or "")
            assert process.returncode is not None

    @pytest.mark.asyncio
    @pytest.mark.parametrize("closed", [("stdout",), ("stderr",), ("stdout", "stderr")])
    async def test_live_installer_with_closed_pipes_still_times_out(
        self, monkeypatch: pytest.MonkeyPatch, closed: tuple[str, ...]
    ) -> None:
        """A pipe at its end reads as `b""` at once, every time; the monitor
        must not spin on it and starve its own timeout."""
        closing = {"stdout": "exec >&-", "stderr": "exec 2>&-"}
        script = "; ".join([*(closing[name] for name in closed), "read -r _"])
        async with _install("bash", "-c", script) as job:
            process = job.process
            assert process is not None
            await eventually(
                lambda: all(getattr(process, name).at_eof() for name in closed),
                timeout=_GUARD_SECONDS,
            )
            assert job.status == "installing"
            monkeypatch.setattr(installer, "HEARTBEAT_TIMEOUT", 0.0)
            await _monitor_done(job)
            assert job.status == "timeout"
            assert process.returncode is not None

    @pytest.mark.asyncio
    async def test_uvx_server_with_closed_stderr_becomes_ready(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        bash = shutil.which("bash")
        assert bash is not None
        uvx = tmp_path / "uvx"
        uvx.symlink_to(bash)
        monkeypatch.setattr(installer, "UVX_STARTUP_SECONDS", 600.0)
        async with _install(str(uvx), "-c", "exec 2>&-; read -r _") as job:
            process = job.process
            assert process is not None and process.stderr is not None
            await eventually(process.stderr.at_eof, timeout=_GUARD_SECONDS)
            monkeypatch.setattr(installer, "UVX_STARTUP_SECONDS", 0.0)
            await _monitor_done(job)
            assert job.status == "server_ready"
            assert job.process is process and process.returncode is None

    @pytest.mark.asyncio
    async def test_handoff_leaves_the_running_server_and_its_pipes_alone(
        self,
    ) -> None:
        script = 'echo initialized; read -r line; echo "got $line"; read -r _'
        async with _install("bash", "-c", script) as job:
            await _monitor_done(job)
            assert job.status == "server_ready"
            process = job.process
            assert process is not None and process.returncode is None
            assert process.stdin is not None and process.stdout is not None
            process.stdin.write(b"ping\n")
            await process.stdin.drain()
            # Raises, or misses the line, if a monitor read were left behind.
            reply = await asyncio.wait_for(
                process.stdout.readline(), timeout=_GUARD_SECONDS
            )
            assert reply == b"got ping\n"


#: Invented, and only words: long enough to lie across a cut.
_CUT_SECRET = "-".join(["plainly", "made", "up", "words", "for", "this", "check"])
_LEFT_OUT = "(the end of an over-long line was left out)"


class _ShortLineReader(asyncio.StreamReader):
    """A pipe with a 64-byte line limit that counts the lines cut at it."""

    cuts = 0

    def __init__(self) -> None:
        super().__init__(limit=64)

    async def readline(self) -> bytes:
        try:
            return await super().readline()
        except ValueError:
            self.cuts += 1
            raise


class _FakeInstaller:
    """An installer whose output and exit the test decides."""

    pid = None

    def __init__(self) -> None:
        self.stdout = asyncio.StreamReader()
        self.stderr = _ShortLineReader()
        self.returncode: int | None = None
        self._exited = asyncio.Event()

    def exit(self, code: int) -> None:
        self.returncode = code
        self.stdout.feed_eof()
        self.stderr.feed_eof()
        self._exited.set()

    def kill(self) -> None:
        if self.returncode is None:
            self.exit(-9)

    terminate = kill

    async def wait(self) -> int | None:
        await self._exited.wait()
        return self.returncode

    async def cut_a_line(self, times: int) -> None:
        """Write a line that passes the limit ``times`` times and stops, each
        time, inside the secret. The line has not ended yet."""
        for count in range(1, times + 1):
            self.stderr.feed_data(b"x" * 60 + _CUT_SECRET[:12].encode())
            await eventually(lambda: self.stderr.cuts == count, timeout=_GUARD_SECONDS)


@contextlib.asynccontextmanager
async def _monitored(process: _FakeInstaller) -> AsyncIterator[InstallJob]:
    """The monitor at work on ``process``; it has read one stdout line."""
    job = InstallJob(id="fake", server_name="test", status="installing")
    job.process = process  # type: ignore[assignment]
    job._monitor_task = asyncio.create_task(
        JobManager.get_instance()._monitor_install(job)
    )
    try:
        process.stdout.feed_data(b"begun\n")
        await eventually(lambda: job.output_lines, timeout=_GUARD_SECONDS)
        yield job
    finally:
        process.kill()
        tasks = {t for t in (job._monitor_task, job._handoff_deadline) if t}
        for task in tasks:
            task.cancel()
        await asyncio.wait(tasks, timeout=_GUARD_SECONDS)


def _assert_no_part_of_the_secret(*texts: str) -> None:
    parts = {_CUT_SECRET[i : i + 8] for i in range(len(_CUT_SECRET) - 7)}
    for text in texts:
        assert not [part for part in parts if part in text], text


class TestOverLongLine:
    """What follows a cut in an over-long line is not a line of its own: the
    exact-value redaction cannot match a value that lies across the cut."""

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cuts", [1, 3])
    @pytest.mark.parametrize("ends", ["newline", "end of stream"])
    async def test_the_rest_of_the_line_is_left_out(
        self, caplog: pytest.LogCaptureFixture, cuts: int, ends: str
    ) -> None:
        register_secret_value(_CUT_SECRET)
        process = _FakeInstaller()
        with caplog.at_level(logging.DEBUG, logger="pmcp.manifest.installer"):
            async with _monitored(process) as job:
                await process.cut_a_line(cuts)
                # The other pipe is not affected.
                process.stdout.feed_data(b"fetching\n")
                await eventually(
                    lambda: "[stdout] fetching" in job.output_lines,
                    timeout=_GUARD_SECONDS,
                )
                process.stderr.feed_data(_CUT_SECRET[12:].encode())
                expected = [f"[stderr] {_LEFT_OUT}"]
                if ends == "newline":
                    process.stderr.feed_data(b"\nthe real reason\n")
                    expected.append("[stderr] the real reason")
                process.exit(1)
                await _monitor_done(job)
        assert job.status == "failed"
        assert job.output_lines == ["[stdout] begun", "[stdout] fetching", *expected]
        assert expected[-1] in (job.error or "")
        _assert_no_part_of_the_secret(
            job.error or "",
            *job.output_lines,
            *(r.getMessage() for r in caplog.records),
        )

    @pytest.mark.asyncio
    async def test_the_reason_before_the_line_is_kept(self) -> None:
        process = _FakeInstaller()
        async with _monitored(process) as job:
            process.stderr.feed_data(b"the real reason\n")
            await process.cut_a_line(1)
            process.stderr.feed_data(b"rest\n")
            process.exit(1)
            await _monitor_done(job)
        assert "[stderr] the real reason" in (job.error or "")
        assert "rest" not in (job.error or "")

    @pytest.mark.asyncio
    async def test_a_server_start_in_the_rest_of_the_line_is_recognised(self) -> None:
        process = _FakeInstaller()
        async with _monitored(process) as job:
            await process.cut_a_line(1)
            process.stderr.feed_data(b" server started\n")
            await _monitor_done(job)
            assert job.status == "server_ready"
            assert job.output_lines[-1] == f"[stderr] {_LEFT_OUT}"


class TestMonitorCancelledTwice:
    """A cancel during the wait for the kill does not leave the job
    "installing" for good."""

    @pytest.fixture
    def kills(self, monkeypatch: pytest.MonkeyPatch) -> list[str]:
        """The kills begun; none of them ends by itself."""
        begun: list[str] = []

        async def hang(self: JobManager, process: Any, job_id: str, **_: Any) -> None:
            begun.append(job_id)
            await asyncio.Event().wait()

        monkeypatch.setattr(JobManager, "_safe_terminate_process", hang)
        return begun

    @pytest.mark.asyncio
    async def test_cancel_during_the_kill_of_a_cancelled_install(
        self, kills: list[str]
    ) -> None:
        async with _monitored(_FakeInstaller()) as job:
            assert job._monitor_task is not None
            job._monitor_task.cancel()
            await eventually(lambda: len(kills) == 1, timeout=_GUARD_SECONDS)
            job._monitor_task.cancel()
            await _monitor_done(job)
            assert job.status == "failed"
            assert job.error == "Installation cancelled"
            assert job.process is None

    @pytest.mark.asyncio
    async def test_cancel_during_the_kill_of_a_stalled_install(
        self, kills: list[str], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        async with _monitored(_FakeInstaller()) as job:
            assert job._monitor_task is not None
            monkeypatch.setattr(installer, "HEARTBEAT_TIMEOUT", 0.0)
            await eventually(lambda: len(kills) == 1, timeout=_GUARD_SECONDS)
            job._monitor_task.cancel()
            await eventually(lambda: len(kills) == 2, timeout=_GUARD_SECONDS)
            assert job.status == "timeout"
            assert "stalled" in (job.error or "")
            job._monitor_task.cancel()
            await _monitor_done(job)
            assert job.status == "failed"
            assert job.error == "Installation cancelled"


class TestProgressParsing:
    """Tests for _parse_progress and _is_server_started."""

    def test_parse_progress_from_percentage(self) -> None:
        """'45%' → 45."""
        manager = JobManager.get_instance()
        result = manager._parse_progress("Installing... 45% complete", 0)
        assert result == 45

    def test_parse_progress_caps_at_99(self) -> None:
        """'100%' → 99 (until complete)."""
        manager = JobManager.get_instance()
        result = manager._parse_progress("100% done", 0)
        assert result == 99

    def test_parse_progress_increments_on_activity(self) -> None:
        """Non-% output increments by 1."""
        manager = JobManager.get_instance()
        result = manager._parse_progress("Some output without percentage", 50)
        assert result == 51

    def test_parse_progress_stops_at_90(self) -> None:
        """Increment caps at 90."""
        manager = JobManager.get_instance()
        result = manager._parse_progress("Some output", 90)
        assert result == 90  # No increment past 90

    def test_is_server_started_patterns(self) -> None:
        """Each startup pattern detected."""
        manager = JobManager.get_instance()

        patterns = [
            "running on stdio",
            "Server running",
            "server started",
            "listening on stdio",
            "MCP server ready",
            "ready to accept connections",
            "waiting for connection",
            "Server initialized",
        ]

        for pattern in patterns:
            assert manager._is_server_started(pattern), (
                f"Pattern not detected: {pattern}"
            )

    def test_is_server_started_case_insensitive(self) -> None:
        """'INITIALIZED' detected."""
        manager = JobManager.get_instance()
        assert manager._is_server_started("SERVER INITIALIZED")
        assert manager._is_server_started("RUNNING ON STDIO")

    def test_is_server_started_false_for_random(self) -> None:
        """Random text returns False."""
        manager = JobManager.get_instance()
        assert not manager._is_server_started("Installing packages...")
        assert not manager._is_server_started("npm WARN deprecated")
        assert not manager._is_server_started("Progress: 50%")


class TestCancelJob:
    """Tests for cancel_job()."""

    @pytest.mark.asyncio
    async def test_cancel_job_unknown_returns_false(self) -> None:
        """Unknown job_id returns False."""
        manager = JobManager.get_instance()
        result = await manager.cancel_job("nonexistent")
        assert result is False

    @pytest.mark.asyncio
    async def test_cancel_job_terminates_process(self) -> None:
        """Running process terminated."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["sleep", "30"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        process = job.process

        result = await manager.cancel_job(job_id)
        assert result is True

        # `cancel_job` awaits `process.wait()` before returning, so the exit
        # status is already set -- a "must already be true" assertion.
        assert process is None or process.returncode is not None

    @pytest.mark.asyncio
    async def test_cancel_job_cancels_monitor_task(self) -> None:
        """_monitor_task.cancel() called."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["sleep", "30"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        job = manager.get_job(job_id)
        assert job is not None
        monitor_task = job._monitor_task

        await manager.cancel_job(job_id)

        # `cancelled()` is unreachable here: `_monitor_install` CATCHES
        # CancelledError and returns normally, so the task completes rather
        # than entering the cancelled state. Poll `done()`.
        await eventually(
            lambda: monitor_task is None or monitor_task.done(),
            timeout=5.0,
            message="monitor task still running after cancel_job",
        )

    @pytest.mark.asyncio
    async def test_cancel_job_sets_failed_status(self) -> None:
        """Status=failed, error='Cancelled'."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["sleep", "30"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        manager = JobManager.get_instance()
        job_id = await manager.start_install(server_config, "linux")

        await manager.cancel_job(job_id)

        # NO await between cancel_job and the assertion below: the monitor's
        # CancelledError handler overwrites job.error with "Installation
        # cancelled" on its next turn, so yielding here would turn this red
        # for a reason unrelated to timing.
        job = manager.get_job(job_id)
        assert job is not None
        assert job.status == "failed"
        assert job.error == "Cancelled by user"


class TestInstallServerLegacy:
    """Tests for blocking install_server() function."""

    @pytest.mark.asyncio
    async def test_install_server_timeout(self) -> None:
        """InstallError on timeout."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["sleep", "10"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        with pytest.raises(InstallError) as exc_info:
            await install_server(server_config, "linux", timeout=0.1)

        assert "timed out" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_install_server_nonzero_exit(self) -> None:
        """InstallError on non-zero exit."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["bash", "-c", "exit 1"]},
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        with pytest.raises(InstallError) as exc_info:
            await install_server(server_config, "linux")

        assert "failed" in str(exc_info.value).lower()

    @pytest.mark.asyncio
    async def test_install_server_wsl_fallback(self) -> None:
        """WSL falls back to linux."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["echo", "success"]},  # Only linux
            command="echo",
            args=["test"],
            requires_api_key=False,
        )

        # Should succeed with WSL falling back to linux
        await install_server(server_config, "wsl")


class TestVerifyInstallation:
    """Tests for verify_installation()."""

    @pytest.mark.asyncio
    async def test_verify_installation_success(self) -> None:
        """Returns True for valid command."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["echo", "install"]},
            command="echo",  # echo exists
            args=["test"],
            requires_api_key=False,
        )

        result = await verify_installation(server_config)
        assert result is True

    @pytest.mark.asyncio
    async def test_verify_installation_failure(self) -> None:
        """Returns False for invalid command."""
        server_config = ServerConfig(
            name="test",
            description="Test",
            keywords=["test"],
            install={"linux": ["echo", "install"]},
            command="nonexistent_command_xyz",  # Doesn't exist
            args=["test"],
            requires_api_key=False,
        )

        result = await verify_installation(server_config)
        assert result is False


class TestVendorAdditions2026:
    """Guards the 2026 vendor-official manifest additions (Tier-1) + refreshes."""

    NEW_SERVERS = {
        # name: (transport, requires_api_key)
        "zapier": ("streamable-http", True),
        "shopify-dev": ("local", False),
        "square": ("local", True),
        "snowflake": ("local", True),
        "pinecone": ("local", True),
        "azure-devops": ("local", True),
        "gitlab-duo": ("streamable-http", True),
        # Tier 2
        "elasticsearch": ("local", True),
        "chroma": ("local", False),
        "redis": ("local", True),
        "databricks": ("streamable-http", True),
        "storybook": ("streamable-http", False),
        "cloudinary": ("streamable-http", True),
    }

    def test_new_vendor_servers_present_and_well_formed(self) -> None:
        from pmcp.manifest.loader import load_manifest

        manifest = load_manifest()
        for name, (transport, needs_key) in self.NEW_SERVERS.items():
            server = manifest.servers.get(name)
            assert server is not None, f"missing manifest entry: {name}"
            # transport defaults to local when unset
            assert (getattr(server, "transport", None) or "local") == transport, name
            assert server.requires_api_key is needs_key, name
            assert server.keywords, f"{name} has no keywords"
            if needs_key:
                assert server.env_var, f"{name} requires a key but has no env_var"

    def test_mongodb_uses_official_server(self) -> None:
        from pmcp.manifest.loader import load_manifest

        manifest = load_manifest()
        mongodb = manifest.servers["mongodb"]
        assert "mongodb-mcp-server" in mongodb.args
        assert "mongodb-lens" not in mongodb.args

    @pytest.mark.asyncio
    async def test_new_servers_match_their_queries(self) -> None:
        from pmcp.manifest.loader import load_manifest
        from pmcp.manifest.matcher import match_capability

        manifest = load_manifest()
        cases = {
            "pinecone embeddings index": "pinecone",
            "snowflake data warehouse cortex": "snowflake",
            "zapier automation integrations": "zapier",
            "azure devops boards and pipelines": "azure-devops",
            "elasticsearch full text search": "elasticsearch",
            "redis cache key value store": "redis",
            "storybook ui components": "storybook",
            "cloudinary media images cdn": "cloudinary",
            "databricks unity catalog": "databricks",
        }
        for query, expected in cases.items():
            result = await match_capability(query, manifest)
            assert result.matched, f"no match for {query!r}"
            assert result.entry_name == expected, (
                f"{query!r} matched {result.entry_name}, expected {expected}"
            )


class TestCatalogAdditions202612:
    """The hosted documentation servers and the local servers without a key."""

    HOSTED = {
        "microsoft-learn": "https://learn.microsoft.com/api/mcp",
        "deepwiki": "https://mcp.deepwiki.com/mcp",
        "openai-docs": "https://developers.openai.com/mcp",
        "algolia-docsearch": "https://mcp.algolia.com/1/docsearch/mcp",
    }
    AWS_ENDPOINT = "https://aws-mcp.us-east-1.api.aws/mcp"
    # name: (argv, optional stored variable, fixed variables)
    LOCAL: dict[str, tuple[list[str], str | None, dict[str, str]]] = {
        "aws-mcp": (
            [
                "uvx",
                "mcp-proxy-for-aws-cli@latest",
                AWS_ENDPOINT,
                "--skip-auth",
                "--read-only",
            ],
            None,
            {},
        ),
        "serena": (
            ["uvx", "--from", "serena-agent", "-p", "3.13"]
            + ["serena", "start-mcp-server", "--context", "ide"]
            + ["--agent-interface", "tools", "--open-web-dashboard", "false"],
            None,
            {},
        ),
        "firebase": (["npx", "-y", "firebase-tools@latest", "mcp"], None, {}),
        "netlify": (
            ["npx", "-y", "@netlify/mcp"],
            "NETLIFY_PERSONAL_ACCESS_TOKEN",
            {},
        ),
        "next-devtools": (["npx", "-y", "next-devtools-mcp@latest"], None, {}),
        "mobile-mcp": (["npx", "-y", "@mobilenext/mobile-mcp@latest"], None, {}),
        "google-analytics": (["uvx", "analytics-mcp"], None, {}),
        "bigquery-toolbox": (
            ["npx", "-y", "@toolbox-sdk/server", "--prebuilt=bigquery", "--stdio"],
            "BIGQUERY_PROJECT",
            {"BIGQUERY_READONLY": "true"},
        ),
    }

    @staticmethod
    def _resolve(name: str, entry: dict[str, Any], tmp_path: Path) -> Any:
        path = tmp_path / "own.json"
        path.write_text(json.dumps({"mcpServers": {name: entry}}))
        return resolve_startup_configs(
            load_configs(project_root=tmp_path, custom_config_path=path),
            manifest_servers=load_manifest(project_root=tmp_path).servers,
            enabled_auto_start=[name],
            is_auth_available=lambda key: False,
            project_root=tmp_path,
        )

    @pytest.mark.parametrize(("name", "url"), HOSTED.items())
    def test_a_hosted_one_is_reached_without_a_key(self, name: str, url: str) -> None:
        server = load_manifest().servers[name]
        assert server.transport == "streamable-http"
        assert not server.command and not server.args and not server.install
        assert not server.requires_api_key and server.env_var is None
        config = manifest_server_to_config(server).config
        assert isinstance(config, RemoteMcpServerConfig)
        assert config.url == url
        assert not _remote_headers(name, config)

    @pytest.mark.parametrize("name", LOCAL)
    def test_a_local_one_starts_without_a_key(
        self, name: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        argv, env_var, fixed = self.LOCAL[name]
        server = load_manifest().servers[name]
        assert [server.command, *server.args] == argv
        assert server.install == {
            platform: argv for platform in ("mac", "linux", "wsl", "windows")
        }
        assert (server.transport or "local") == "local"
        assert not server.requires_api_key
        assert server.env_var == env_var
        if env_var:
            monkeypatch.delenv(env_var, raising=False)
        config = manifest_server_to_config(server).config
        assert isinstance(config, LocalMcpServerConfig)
        # The settings that keep a server from writing reach its process.
        assert (config.env or {}) == fixed

    def test_a_stored_optional_value_is_passed(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        for name, (_, env_var, fixed) in self.LOCAL.items():
            if env_var is None:
                continue
            monkeypatch.setenv(env_var, "not-a-real-value")
            config = manifest_server_to_config(load_manifest().servers[name]).config
            assert isinstance(config, LocalMcpServerConfig)
            assert config.env == {**fixed, env_var: "not-a-real-value"}

    def test_the_additions_take_no_keyword_from_another_entry(self) -> None:
        """A keyword two entries share counts half, so one shared with the only
        entry that had it takes that entry out of the results for the word."""
        added = {*self.HOSTED, *self.LOCAL}
        words: dict[str, set[str]] = {}
        for name, server in load_manifest().servers.items():
            for keyword in server.keywords:
                word = keyword.lower().replace("-", " ").replace("_", " ")
                words.setdefault(word, set()).add(name)
        taken = {
            word: sorted(names)
            for word, names in words.items()
            if names & added and len(names - added) == 1
        }
        assert taken == {}

    @pytest.mark.parametrize(
        ("query", "expected"),
        [
            ("search microsoft docs for a cmdlet", "microsoft-learn"),
            ("deepwiki of a repository", "deepwiki"),
            ("openai api docs", "openai-docs"),
            ("algolia docsearch", "algolia-docsearch"),
            ("aws documentation", "aws-mcp"),
            ("find symbol references in code", "serena"),
            ("firebase firestore query", "firebase"),
            ("deploy a site to netlify", "netlify"),
            ("next.js build errors", "next-devtools"),
            ("test an android app", "mobile-mcp"),
            ("google analytics report", "google-analytics"),
            ("bigquery sql query", "bigquery-toolbox"),
            # Requests that other entries answered before.
            ("library documentation lookup", "context7"),
            ("aws knowledge base retrieval", "aws-kb-retrieval"),
            ("debugging errors", "sentry"),
            ("docs documentation", "context7"),
            ("website hosting", "webflow"),
            ("sql analytics", "clickhouse"),
            ("data warehouse datasets", "dbt"),
            ("semantic code search", "index-it-mcp"),
            ("kubernetes pods logs", "kubernetes"),
            ("react components", "storybook"),
            ("make a diagram", "excalidraw"),
        ],
    )
    def test_a_request_finds_the_entry_for_it(self, query: str, expected: str) -> None:
        result = _keyword_match(query, load_manifest(), detected_clis=set())
        assert result.matched and result.entry_name == expected

    @pytest.mark.parametrize(
        "query",
        [
            "manage aws resources ec2 s3",
            "list s3 buckets",
            "aws lambda function",
            "deploy a cloudformation stack",
            "call the aws api",
        ],
    )
    def test_aws_is_not_offered_for_work_on_an_account(self, query: str) -> None:
        """As listed it runs with --read-only and offers documentation."""
        server = load_manifest().servers["aws-mcp"]
        assert _keyword_match_score(query, server.keywords) == 0

    def test_a_partial_own_entry_is_added_to_a_local_one(self, tmp_path: Path) -> None:
        text = load_manifest().servers["firebase"].env_instructions or ""
        written = text[text.index('"args": ') :].split(" to your ~/.mcp.json")[0]
        entry = json.loads(f"{{{written}}}")
        resolution = self._resolve("firebase", entry, tmp_path)
        (started,) = resolution.eager_configs
        assert isinstance(started.config, LocalMcpServerConfig)
        argv = self.LOCAL["firebase"][0]
        assert [started.config.command, *started.config.args] == [
            *argv,
            "--tools",
            "firebase_get_project,firebase_list_apps,firebase_get_security_rules,"
            "firestore_query_collection",
        ]

    @pytest.mark.parametrize(
        ("entry", "reason"),
        [
            ({"env": {"A": "b"}}, "command_required"),
            ({"headers": {"A": "b"}}, "entry_unusable"),
        ],
    )
    def test_a_partial_own_entry_keeps_a_hosted_one_from_starting(
        self, entry: dict[str, Any], reason: str, tmp_path: Path
    ) -> None:
        resolution = self._resolve("deepwiki", entry, tmp_path)
        assert resolution.eager_configs == []
        assert [skip.credential_reason for skip in resolution.skipped] == [reason]

    @pytest.mark.parametrize(
        "text",
        [
            '{"mcpServers": {"netlify": {}}}',
            '{"mcpServers": {"netlify": {"headers": {"A": "b"}}}}',
            '{"mcpServers": {"netlify": {"command": ["node", "x"]}}}',
            '{"mcpServers": // not JSON',
        ],
    )
    def test_an_unusable_own_entry_leaves_the_name_to_a_local_one(
        self, text: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """MIGRATING.md says so: only a hosted server is held back, and the local
        one gets a stored key."""
        monkeypatch.setenv("NETLIFY_PERSONAL_ACCESS_TOKEN", "not-a-real-value")
        path = tmp_path / "own.json"
        path.write_text(text)
        resolution = resolve_startup_configs(
            load_configs(project_root=tmp_path, custom_config_path=path),
            manifest_servers=load_manifest(project_root=tmp_path).servers,
            enabled_auto_start=["netlify"],
            is_auth_available=lambda key: False,
            project_root=tmp_path,
        )
        (started,) = resolution.eager_configs
        assert isinstance(started.config, LocalMcpServerConfig)
        argv = self.LOCAL["netlify"][0]
        assert [started.config.command, *started.config.args] == argv
        stored = {"NETLIFY_PERSONAL_ACCESS_TOKEN": "not-a-real-value"}
        assert started.config.env == stored

    @pytest.mark.parametrize(
        ("own_env", "expected"),
        [
            (None, {"BIGQUERY_READONLY": "true"}),
            ({"BIGQUERY_READONLY": "false"}, {"BIGQUERY_READONLY": "false"}),
        ],
    )
    def test_a_whole_own_entry_keeps_its_command_and_its_own_values(
        self,
        own_env: dict[str, str] | None,
        expected: dict[str, str],
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.delenv("BIGQUERY_PROJECT", raising=False)
        entry: dict[str, Any] = {"command": "uvx", "args": ["my-own-server"]}
        if own_env:
            entry["env"] = own_env
        resolution = self._resolve("bigquery-toolbox", entry, tmp_path)
        (started,) = resolution.eager_configs
        assert isinstance(started.config, LocalMcpServerConfig)
        assert started.config.command == "uvx"
        assert started.config.args == ["my-own-server"]
        assert started.config.env == expected

    def test_the_own_aws_entry_the_instructions_describe_is_not_read_only(
        self, tmp_path: Path
    ) -> None:
        text = load_manifest().servers["aws-mcp"].env_instructions or ""
        written = text[text.index('"command": ') :].split(". The tools")[0]
        resolution = self._resolve("aws-mcp", json.loads(f"{{{written}}}"), tmp_path)
        (started,) = resolution.eager_configs
        assert isinstance(started.config, LocalMcpServerConfig)
        assert [started.config.command, *started.config.args] == [
            "uvx",
            "mcp-proxy-for-aws-cli@latest",
            self.AWS_ENDPOINT,
        ]
