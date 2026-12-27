"""Catalog entries that moved to the vendor's own server, or say what replaced it.

Seven entries ran a local package and now connect to the vendor. What matters is
which key goes where: the documented header carries the documented key, and a key
that was stored for the old package or for another site is sent to nobody.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.client.manager import ClientManager, _remote_headers
from pmcp.config.loader import load_configs, resolve_startup_configs
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.provision_gate import manifest_refusal
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig
from tests.test_configured_hosted_names import Vendor, _run

BEARER = ("Authorization", "Bearer ")
#: name -> (URL, (header, scheme), variable, the package the entry ran)
MOVED: dict[str, tuple[str, tuple[str, str], str, str]] = {
    "supabase": (
        "https://mcp.supabase.com/mcp?read_only=true",
        BEARER,
        "SUPABASE_ACCESS_TOKEN",
        "@supabase/mcp-server-supabase",
    ),
    "google-maps": (
        "https://mapstools.googleapis.com/mcp",
        ("X-Goog-Api-Key", ""),
        "GOOGLE_MAPS_API_KEY",
        "@modelcontextprotocol/server-google-maps",
    ),
    "datadog": (
        "https://mcp.datadoghq.com/v1/mcp",
        BEARER,
        "DATADOG_US1_ACCESS_TOKEN",
        "@winor30/mcp-server-datadog",
    ),
    "circleci": (
        "https://mcp.circleci.com/v1/mcp",
        BEARER,
        "CIRCLECI_TOKEN",
        "@circleci/mcp-server-circleci",
    ),
    "langfuse": (
        "https://cloud.langfuse.com/api/public/mcp",
        BEARER,
        "LANGFUSE_EU_SECRET_KEY",
        "langfuse-mcp",
    ),
    "airtable": (
        "https://mcp.airtable.com/mcp",
        BEARER,
        "AIRTABLE_API_KEY",
        "airtable-mcp-server",
    ),
    "jina": ("https://mcp.jina.ai/v1", BEARER, "JINA_API_KEY", "jina-mcp-tools"),
}
#: Variables of the old packages, or of the vendors' other tools and sites.
OTHER_KEYS = (
    "DATADOG_API_KEY",
    "DATADOG_APP_KEY",
    "DATADOG_ACCESS_TOKEN",
    "DD_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    keys = [env_var for _, _, env_var, _ in MOVED.values()]
    for key in (*keys, *OTHER_KEYS, "PMCP_MANIFEST_PATH", "PMCP_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def vendor(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Vendor]:
    """Every entry in MOVED is this loopback server."""
    served = Vendor()
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    for name in MOVED:
        document["servers"][name]["url"] = served.url
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", shipped)
    monkeypatch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
    threading.Thread(target=served.http.serve_forever, daemon=True).start()
    yield served
    served.http.shutdown()
    served.http.server_close()


def _own(servers: dict[str, Any]) -> None:
    path = Path(os.environ["HOME"]) / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": servers}))


def _resolved(project: Path, name: str, *stored: str) -> Any:
    return resolve_startup_configs(
        load_configs(project_root=project),
        manifest_servers=load_manifest(project_root=project).servers,
        enabled_auto_start=[name],
        is_auth_available=lambda key: key in stored,
        project_root=project,
    )


@pytest.mark.parametrize("name", MOVED)
def test_a_moved_entry_is_the_vendors_server(name: str) -> None:
    url, (header, scheme), env_var, package = MOVED[name]
    server = load_manifest().servers[name]
    assert (server.url, server.env_var) == (url, env_var)
    assert server.headers == {header: f"{scheme}${{{env_var}}}"}
    assert server.transport == "streamable-http" and server.requires_api_key
    # Connected to, never installed or run.
    assert not server.command and not server.args and not server.install
    # Kept, so that a denylist line for it still refuses the entry.
    assert server.package == package
    # Who gets the key is said where the key is asked for.
    host = url.split("/")[2]
    assert f"pmcp sends it to {host}" in (server.env_instructions or "") or (
        f"pmcp sends the key to {host}" in (server.env_instructions or "")
    )


@pytest.mark.parametrize("name", MOVED)
def test_the_vendor_gets_its_own_key_and_no_other(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    for _, _, env_var, _ in MOVED.values():
        monkeypatch.setenv(env_var, f"value-of-{env_var}")
    for key in OTHER_KEYS:
        monkeypatch.setenv(key, f"value-of-{key}")
    _, (header, scheme), env_var, _ = MOVED[name]

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert (await tools.connect_server({"server_name": name})).ok

    _run(project, scenario)
    assert vendor.requests
    for sent in vendor.requests:
        carrying = {key: value for key, value in sent.items() if "value-of-" in value}
        assert carrying == {header.lower(): f"{scheme}value-of-{env_var}"}


@pytest.mark.parametrize("name", ["datadog", "langfuse"])
def test_a_key_stored_for_the_old_package_is_not_sent(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The old key may be another site's, and is another kind of key."""
    for key in OTHER_KEYS:
        monkeypatch.setenv(key, f"value-of-{key}")

    async def scenario(tools: GatewayTools, manager: ClientManager) -> Any:
        await tools.refresh({})
        await tools.invoke({"tool_id": f"{name}::refund", "arguments": {}})
        return await tools.connect_server({"server_name": name})

    answer = _run(project, scenario)
    assert not answer.ok and answer.auth_state == "missing_auth"
    assert MOVED[name][2] in answer.model_dump_json()
    assert vendor.requests == []


@pytest.mark.parametrize(
    ("name", "env"),
    [
        ("circleci", {"CIRCLECI_BASE_URL": "https://circleci.example"}),
        ("datadog", {"DATADOG_SITE": "datadoghq.eu"}),
        ("langfuse", {"LANGFUSE_BASE_URL": "https://langfuse.example"}),
    ],
)
def test_an_entry_for_another_site_does_not_reach_the_vendors_cloud(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    env: dict[str, str],
) -> None:
    """It added the site to the command the catalog had."""
    monkeypatch.setenv(MOVED[name][2], "key-of-the-store")
    _own({name: {"env": env}})

    async def scenario(tools: GatewayTools, manager: ClientManager) -> Any:
        await tools.refresh({})
        await tools.invoke({"tool_id": f"{name}::refund", "arguments": {}})
        return await tools.connect_server({"server_name": name})

    answer = _run(project, scenario)
    assert not answer.ok and "command_required" in answer.model_dump_json()
    assert vendor.requests == []


def test_brave_search_is_braves_own_package(tmp_path: Path) -> None:
    server = load_manifest().servers["brave-search"]
    argv = ["npx", "-y", "@brave/brave-search-mcp-server"]
    assert [server.command, *server.args] == argv
    assert set(map(tuple, server.install.values())) == {tuple(argv)}
    assert server.env_var == "BRAVE_API_KEY" and server.url is None

    policy = tmp_path / "policy.yaml"

    def refusal(package: str) -> str | None:
        policy.write_text(f"packages:\n  denylist: ['{package}']\n")
        return manifest_refusal(server, PolicyManager(policy))

    # MIGRATING.md: a line for the old package has to be written anew.
    assert refusal("@modelcontextprotocol/server-brave-search") is None
    assert "@brave/brave-search-mcp-server" in (refusal(argv[-1]) or "")


@pytest.mark.parametrize(
    ("name", "own_name", "url", "header", "value"),
    [
        (
            "supabase",
            "supabase",
            "https://mcp.supabase.com/mcp?project_ref=<project-ref>&read_only=true",
            "Authorization",
            "Bearer ${SUPABASE_ACCESS_TOKEN}",
        ),
        (
            "datadog",
            "datadog-eu",
            "https://mcp.datadoghq.eu/v1/mcp",
            "Authorization",
            "Bearer ${DATADOG_EU_ACCESS_TOKEN}",
        ),
        (
            "langfuse",
            "langfuse-us",
            "https://us.cloud.langfuse.com/api/public/mcp",
            "Authorization",
            "Bearer ${LANGFUSE_US_SECRET_KEY}",
        ),
        (
            "coinmarketcap",
            "cmc",
            "https://mcp.coinmarketcap.com/mcp",
            "X-CMC-MCP-API-KEY",
            "${COINMARKETCAP_API_KEY}",
        ),
        (
            "cloudinary",
            "cloudinary-assets",
            "https://asset-management.mcp.cloudinary.com/mcp",
            "cloudinary-url",
            "${CLOUDINARY_URL}",
        ),
        (
            "elasticsearch",
            "my-elastic",
            "https://<your-kibana>/api/agent_builder/mcp",
            "Authorization",
            "ApiKey ${ELASTIC_AGENT_API_KEY}",
        ),
        (
            "snowflake",
            "my-snowflake",
            "https://<account_url>/api/v2/databases/<database>/schemas/<schema>"
            "/mcp-servers/<name>",
            "Authorization",
            "Bearer ${SNOWFLAKE_PAT}",
        ),
        (
            "dynatrace",
            "my-dynatrace",
            "https://<environment>.apps.dynatrace.com/platform-reserved/mcp-gateway"
            "/v0.1/servers/dynatrace-mcp/mcp",
            "Authorization",
            "Bearer ${DT_PLATFORM_TOKEN}",
        ),
    ],
)
def test_the_own_hosted_entry_the_instructions_describe_starts(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    own_name: str,
    url: str,
    header: str,
    value: str,
) -> None:
    text = load_manifest().servers[name].env_instructions or ""
    assert url in text and f"{header}: {value}" in text and own_name in text
    for placeholder in ("project-ref", "your-kibana", "account_url", "environment"):
        url = url.replace(f"<{placeholder}>", "x.example")
    url = url.replace("<", "").replace(">", "")
    _own({own_name: {"type": "http", "url": url, "headers": {header: value}}})
    env_var = value.split("${")[1].rstrip("}")
    monkeypatch.setenv(env_var, "not-a-real-key")

    # Only that key is needed, none that the catalog's entry names.
    resolution = _resolved(project, own_name, env_var)
    assert resolution.skipped == []
    (started,) = resolution.eager_configs
    assert isinstance(started.config, RemoteMcpServerConfig)
    assert started.config.url == url
    assert _remote_headers(own_name, started.config) == {
        header: value.replace(f"${{{env_var}}}", "not-a-real-key")
    }


@pytest.mark.parametrize(
    ("name", "own_name"),
    [
        ("filesystem", "filesystem"),
        ("sqlite", "sqlite"),
        ("circleci", "circleci"),
        ("aws-kb-retrieval", "bedrock-kb"),
        ("railway", "railway-cli"),
        ("obsidian", "my-vault"),
        ("wordpress", "my-wordpress"),
    ],
)
def test_the_own_local_entry_the_instructions_describe_starts(
    project: Path, name: str, own_name: str
) -> None:
    text = load_manifest().servers[name].env_instructions or ""
    assert own_name in text
    written = text[text.index('"command": ') :]
    entry, _ = json.JSONDecoder().raw_decode(
        "{"
        + written[: max(written.rfind("}"), written.rfind("]")) + 1]
        # `and` joins the last two fields in the sentence.
        .replace(" and ", ", ")
        + "}"
    )
    _own({own_name: entry})
    catalog_key = load_manifest().servers.get(own_name)
    stored = [catalog_key.env_var] if catalog_key and catalog_key.env_var else []
    resolution = _resolved(project, own_name, *stored)
    assert resolution.skipped == []
    (started,) = resolution.eager_configs
    assert isinstance(started.config, LocalMcpServerConfig)
    assert [started.config.command, *started.config.args] == [
        entry["command"],
        *entry["args"],
    ]
    assert entry.get("env", {}).items() <= (started.config.env or {}).items()


def test_only_the_whole_command_limits_the_filesystem_server(project: Path) -> None:
    """As its instructions say: `args` alone are added after the listed `/`."""
    _own({"filesystem": {"args": ["/data"]}})
    (started,) = _resolved(project, "filesystem").eager_configs
    assert started.config.args[-2:] == ["/", "/data"]


def test_memory_takes_its_file_from_an_entry_with_only_env(project: Path) -> None:
    _own({"memory": {"env": {"MEMORY_FILE_PATH": "/data/memory.jsonl"}}})
    (started,) = _resolved(project, "memory").eager_configs
    assert started.config.args[-1] == "@modelcontextprotocol/server-memory"
    assert started.config.env["MEMORY_FILE_PATH"] == "/data/memory.jsonl"


def test_only_archived_servers_are_labeled_archived() -> None:
    servers = load_manifest().servers
    for name in ("filesystem", "memory", "sequential-thinking", "brave-search"):
        assert servers[name].status != "archived_reference_package", name
        assert "archived" not in servers[name].description, name
    assert servers["sqlite"].status == "archived_reference_package"


@pytest.mark.parametrize(
    ("name", "field", "text"),
    [
        ("filesystem", "description", "can change every file"),
        ("sequential-thinking", "env_instructions", "Node.js 24"),
        ("sqlite", "description", "archived"),
        ("puppeteer", "description", "use the playwright entry"),
        ("everart", "description", "no replacement known"),
        ("github", "description", "use the github-remote entry"),
        ("gitlab", "env_instructions", "GITLAB_TOKEN"),
        ("slack", "env_instructions", "OAuth sign-in"),
        ("google-drive", "env_instructions", "OAuth sign-in"),
        ("supabase", "description", "read-only as listed"),
        ("supabase", "env_instructions", "every project the token reaches"),
        ("google-maps", "env_instructions", "must be enabled in the key's project"),
        ("google-maps", "description", "requests are billed"),
        ("datadog", "description", "Datadog site US1"),
        ("datadog", "env_instructions", "Leave out mcp_write"),
        ("circleci", "description", "CircleCI cloud only"),
        ("circleci", "env_instructions", "Read level"),
        ("langfuse", "description", "Langfuse Cloud EU"),
        ("langfuse", "env_instructions", "restricted permissions"),
        ("airtable", "env_instructions", "leave out data.records:write"),
        ("railway", "env_instructions", "railway login"),
        ("jira", "env_instructions", "atlassian-rovo"),
        ("confluence", "env_instructions", "not this personal token"),
        ("asana", "env_instructions", "OAuth sign-in"),
        ("miro", "env_instructions", "OAuth sign-in"),
        ("clickup", "description", "paid license"),
        ("clickup", "env_instructions", "CLICKUP_MCP_LICENSE_KEY"),
        ("figma", "env_instructions", "can post comments"),
        ("dynatrace", "env_instructions", "does not work as listed"),
        ("contentful", "env_instructions", "needs SPACE_ID"),
        ("webflow", "description", "no longer maintained by Webflow"),
        ("wordpress", "description", "do not use"),
        ("obsidian", "description", "needs an entry of your own"),
        ("snowflake", "env_instructions", "SERVICE_CONFIG_FILE"),
        ("elasticsearch", "env_instructions", "Agent Builder privileges"),
        ("cloudinary", "description", "cannot start as listed"),
    ],
)
def test_an_entry_says_what_a_user_has_to_know(
    name: str, field: str, text: str
) -> None:
    assert text in getattr(load_manifest().servers[name], field)
