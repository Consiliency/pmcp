"""Catalog entries that moved to the vendor's own server, or say what replaced it.

Nine entries ran a local package and now connect to the vendor. What matters is
which key goes where: the documented header carries the documented key, and a key
that was stored for the old package or for another site is sent to nobody.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp import cli, server_approvals
from pmcp.client.manager import ClientManager, _remote_headers
from pmcp.config.loader import load_configs, resolve_startup_configs
from pmcp.env_store import sanitized_subprocess_env, set_env_value
from pmcp.manifest import loader
from pmcp.manifest.loader import ServerConfig, load_manifest
from pmcp.manifest.version_checker import detect_package_type
from pmcp.policy.policy import PolicyManager
from pmcp.provision_gate import manifest_refusal, marked_catalog_servers
from pmcp.tools.handlers import GatewayTools, _detect_effective_version_pin
from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig
from tests.test_configured_hosted_names import Vendor, _run
from tests.test_rejection_differential_506 import NPX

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
        "CIRCLECI_CLOUD_TOKEN",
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
    "coinmarketcap": (
        "https://mcp.coinmarketcap.com/mcp",
        ("X-CMC-MCP-API-KEY", ""),
        "COINMARKETCAP_API_KEY",
        "@shinzolabs/coinmarketcap-mcp",
    ),
    "cloudinary": (
        "https://asset-management.mcp.cloudinary.com/mcp",
        ("cloudinary-url", ""),
        "CLOUDINARY_US_URL",
        "cloudinary-mcp-server",
    ),
}
#: Variables of the old packages, or of the vendors' other tools and sites.
OTHER_KEYS = (
    "CIRCLECI_TOKEN",
    "CLOUDINARY_URL",
    "CLOUDINARY_API_SECRET",
    "DATADOG_API_KEY",
    "DATADOG_APP_KEY",
    "DATADOG_ACCESS_TOKEN",
    "DD_API_KEY",
    "LANGFUSE_PUBLIC_KEY",
    "LANGFUSE_SECRET_KEY",
)


#: Which key goes where is the subject here. Most of the entries are off until
#: the user allows them, so they are allowed.
pytestmark = pytest.mark.allow_servers(*MOVED)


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


def _own(servers: dict[str, Any], **more: Any) -> None:
    path = Path(os.environ["HOME"]) / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": servers, **more}))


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


@pytest.mark.parametrize("name", ["circleci", "cloudinary", "datadog", "langfuse"])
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
        ("cloudinary", {"CLOUDINARY_URL": "cloudinary://key:secret@eu-cloud"}),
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


def _stored(key: str, value: str) -> None:
    path = Path(os.environ["HOME"]) / ".config/pmcp/pmcp.env"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.touch(mode=0o600)
    path.write_text(f"{key}={value}\n")


@pytest.mark.parametrize("address_in", ["shell", "server_env"])
@pytest.mark.parametrize("token_in", ["shell", "store"])
@pytest.mark.parametrize(
    ("variable", "sent"),
    [
        ("CIRCLECI_TOKEN", set()),
        # The same setup reaches the server with the variable that is meant for it.
        ("CIRCLECI_CLOUD_TOKEN", {"Bearer a-value"}),
    ],
)
def test_a_self_hosted_circleci_token_never_reaches_the_cloud(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    variable: str,
    sent: set[str],
    token_in: str,
    address_in: str,
) -> None:
    """These setups gave the local server its address and token up to 4.0.1. None
    has an entry of the user's that could hold the hosted server back."""
    from pmcp.server import GatewayServer

    if token_in == "shell":
        monkeypatch.setenv(variable, "a-value")
    else:
        _stored(variable, "a-value")
    if address_in == "shell":
        monkeypatch.setenv("CIRCLECI_BASE_URL", "https://circleci.example")
    else:
        overlay = Path(os.environ["HOME"]) / ".pmcp/manifest.yaml"
        overlay.parent.mkdir(exist_ok=True)
        patch = {"circleci": {"CIRCLECI_BASE_URL": "https://circleci.example"}}
        overlay.write_text(yaml.safe_dump({"server_env": patch}))
    _own({}, autoStart=["circleci"])

    async def scenario() -> Any:
        gateway = GatewayServer(project_root=project, cache_dir=project / "cache")
        try:
            await gateway.initialize()  # starts what is in `autoStart`
            assert gateway._client_manager.is_server_online("circleci") == bool(sent)
            tools = gateway._gateway_tools
            await tools.refresh({})
            await tools.invoke({"tool_id": "circleci::refund", "arguments": {}})
            return await tools.connect_server({"server_name": "circleci"})
        finally:
            await gateway.shutdown()

    answer = asyncio.run(scenario())
    assert answer.ok == bool(sent)
    assert vendor.keys == sent
    assert "a-value" in str(vendor.requests) or not sent


def test_the_guides_local_circleci_entry_gets_its_token_and_address(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under the catalog's name it would get the new variable, not the old one."""
    guide = (Path(__file__).parents[1] / "MIGRATING.md").read_text()
    written = guide[: guide.index('"CIRCLECI_TOKEN": "replace')].rindex("```json\n")
    config = json.loads(guide[written + len("```json\n") :].split("```")[0])
    _own(config["mcpServers"])
    monkeypatch.setenv("CIRCLECI_CLOUD_TOKEN", "cloud")
    (started,) = _resolved(project, "my-circleci").eager_configs
    assert started.config.env == {
        "CIRCLECI_BASE_URL": "https://circleci.example.com",
        "CIRCLECI_TOKEN": "replace-with-your-token",
    }


def test_server_env_reaches_an_own_local_entry_of_the_same_name_only(
    project: Path,
) -> None:
    """Why the guide keeps such a line, and has the address written in `env`."""
    overlay = Path(os.environ["HOME"]) / ".pmcp/manifest.yaml"
    overlay.parent.mkdir(exist_ok=True)
    overlay.write_text("server_env: {jina: {PROXY: here}}\n")
    entry = {"command": "npx", "args": ["-y", "jina-mcp-tools"]}
    _own({"jina": entry, "my-jina": entry})
    (same,) = _resolved(project, "jina", "JINA_API_KEY").eager_configs
    (other,) = _resolved(project, "my-jina").eager_configs
    assert (same.config.env or {})["PROXY"] == "here"
    assert "PROXY" not in (other.config.env or {})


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
            "semgrep",
            "my-semgrep",
            "https://<your-tenant>.semgrep.dev/api/mcp/read-only",
            "Authorization",
            "Bearer ${SEMGREP_TENANT_TOKEN}",
        ),
        (
            "buildkite",
            "buildkite",
            "https://mcp.buildkite.com/direct",
            "Authorization",
            "Bearer ${BUILDKITE_API_TOKEN}",
        ),
        (
            "posthog",
            "posthog",
            "https://mcp.posthog.com/mcp",
            "Authorization",
            "Bearer ${POSTHOG_CLOUD_PERSONAL_API_KEY}",
        ),
        (
            "intercom",
            "intercom-eu",
            "https://mcp.eu.intercom.com/mcp",
            "Authorization",
            "Bearer ${INTERCOM_EU_ACCESS_TOKEN}",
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
    for placeholder in (
        "project-ref",
        "your-kibana",
        "account_url",
        "environment",
        "your-tenant",
    ):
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


def test_the_guides_cloudinary_entry_for_the_eu_names_the_region(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    guide = (Path(__file__).parents[1] / "MIGRATING.md").read_text()
    written = guide[: guide.index('"cloudinary-region": "api-eu"')].rindex("```json\n")
    config = json.loads(guide[written + len("```json\n") :].split("```")[0])
    text = load_manifest().servers["cloudinary"].env_instructions or ""
    for part in ("cloudinary-eu", "cloudinary-region: api-eu", "${CLOUDINARY_EU_URL}"):
        assert part in text
    _own(config["mcpServers"])
    monkeypatch.setenv("CLOUDINARY_EU_URL", "eu")
    monkeypatch.setenv("CLOUDINARY_US_URL", "us")
    (started,) = _resolved(project, "cloudinary-eu", "CLOUDINARY_EU_URL").eager_configs
    assert started.config.url == MOVED["cloudinary"][0]
    assert _remote_headers("cloudinary-eu", started.config) == {
        "cloudinary-region": "api-eu",
        "cloudinary-url": "eu",
    }


@pytest.mark.parametrize(
    ("name", "own_name"),
    [
        ("filesystem", "filesystem"),
        ("sqlite", "sqlite"),
        ("circleci", "my-circleci"),
        ("aws-kb-retrieval", "bedrock-kb"),
        ("railway", "railway-cli"),
        ("obsidian", "my-vault"),
        ("azure-devops", "my-azure-devops"),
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


@pytest.mark.allow_servers("sqlite")
def test_sqlite_runs_with_version_1_of_the_mcp_package(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """And whatever reads the command line still finds the server's own package."""
    sqlite = load_manifest().servers["sqlite"]
    line = ["uvx", "--with", "mcp<2", "mcp-server-sqlite", "--db-path", "./data.db"]
    assert [sqlite.command, *sqlite.args] == line
    assert all(argv == line for argv in sqlite.install.values())
    # The package and its pin, for the version check and an update.
    assert detect_package_type("uvx", line[1:], None, None)[1] == line[3]
    pinned = [*line[1:3], "mcp-server-sqlite==2025.4.25"]
    pin = _detect_effective_version_pin("pypi", "uvx", pinned, None, None)
    assert pin == "2025.4.25"
    probes: list[list[str]] = []

    async def probe(command: list[str], env: Any = None) -> tuple[bool, str]:
        probes.append(command)
        return False, ""

    async def update(tools: GatewayTools, _: ClientManager) -> Any:
        monkeypatch.setattr(tools, "_run_update_probe_command", probe)
        return await tools.update_server({"server_name": "sqlite"})

    assert _run(project, update).package_name == line[3]
    assert probes == [["uvx", "--refresh", *line[1:4], "--help"]]
    # The policy: both packages can be denied; an allowlist stops no catalog server.
    for lists, refused in {
        "denylist: [mcp-server-sqlite]": True,
        "denylist: [mcp]": True,
        "denylist: [other]": False,
        "allowlist: [other]": False,
    }.items():
        policy = tmp_path / "policy.yaml"
        policy.write_text(f"packages:\n  {lists}\n")
        assert bool(manifest_refusal(sqlite, PolicyManager(policy))) == refused, lists
    # The server is known by its own package, not by the one it limits.
    for args, known in ((line[1:], ["sqlite"]), ([*line[1:3], "own-server"], [])):
        own = ServerConfig("own", "", [], {}, "uvx", args)
        assert [server.name for server in marked_catalog_servers(own)] == known
    # An entry with only `args` adds them; the last `--db-path` counts.
    _own({"sqlite": {"args": ["--db-path", "/data/own.db"]}})
    (started,) = _resolved(project, "sqlite").eager_configs
    assert started.config.args == [*line[1:], "--db-path", "/data/own.db"]


@pytest.mark.skipif(os.name != "posix", reason="a script stands in for uvx")
def test_browser_use_needs_an_approval_and_no_key(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Callable[..., None],
) -> None:
    """Nothing asks for the model keys it needed up to 4.0.1, or passes them on."""
    keys = ("OPENAI_API_KEY", "ANTHROPIC_API_KEY")
    store = Path(os.environ["HOME"]) / ".config/pmcp/pmcp.env"
    store.parent.mkdir(parents=True, exist_ok=True)
    started = tmp_path / "started"
    uvx = tmp_path / "bin" / "uvx"
    uvx.parent.mkdir()
    server = NPX.format(python=sys.executable).replace(
        "import json, sys\n",
        "import json, os, sys\n"
        f"open({str(started)!r}, 'a').write(json.dumps(dict(os.environ)) + '\\n')\n",
    )
    uvx.write_text(server)
    uvx.chmod(0o755)
    monkeypatch.setenv("PATH", str(uvx.parent))

    async def scenario(tools: GatewayTools, _: ClientManager) -> list[Any]:
        name = {"server_name": "browser-use"}
        asked = await tools.request_capability({"query": "browser-use mcp server"})
        assert asked.candidates and asked.candidates[0].name == "browser-use"
        assert asked.candidates[0].needs_user_approval is True
        call = {"tool_id": "browser-use::search", "arguments": {}}
        for refused in (await tools.connect_server(name), await tools.provision(name)):
            said = refused.model_dump_json()
            assert not refused.ok and "trust approve-server browser-use" in said
            assert "API_KEY" not in said
        assert not (await tools.invoke(call)).ok
        assert not started.exists()
        allow_servers("browser-use")
        return [await tools.connect_server(name), await tools.invoke(call)]

    for stored in ("", "".join(f"{key}=stored-value\n" for key in keys)):
        for key in keys:
            monkeypatch.delenv(key, raising=False)
        store.write_text(stored)
        cli.load_startup_env(dotenv_path=str(tmp_path / "none"))
        assert all(answer.ok for answer in _run(project, scenario))
        (line,) = started.read_text().splitlines()
        assert not {*keys} & json.loads(line).keys()
        started.unlink()
        server_approvals.revoke_servers(["browser-use"])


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
        ("airtable", "env_instructions", "every scope that ends in :write"),
        ("airtable", "description", "delete whole tables"),
        ("railway", "env_instructions", "to Railway's hosted server"),
        ("jira", "env_instructions", "atlassian-rovo"),
        ("confluence", "env_instructions", "not this personal token"),
        ("asana", "env_instructions", "OAuth sign-in"),
        ("miro", "env_instructions", "OAuth sign-in"),
        ("clickup", "description", "paid license"),
        ("clickup", "env_instructions", "CLICKUP_MCP_LICENSE_KEY"),
        ("figma", "env_instructions", "can post comments"),
        ("dynatrace", "env_instructions", "does not work as listed"),
        ("contentful", "env_instructions", "also takes SPACE_ID"),
        ("webflow", "description", "no longer maintained by Webflow"),
        ("obsidian", "description", "needs an entry of your own"),
        ("snowflake", "env_instructions", "SNOWFLAKE_PASSWORD"),
        ("circleci", "env_instructions", "no longer maintains it"),
        ("elasticsearch", "env_instructions", "Agent Builder privileges"),
        ("cloudinary", "description", "US region as listed"),
        ("cloudinary", "env_instructions", "upload, change, rename and delete"),
        ("coinmarketcap", "env_instructions", "cannot trade or change anything"),
    ],
)
def test_an_entry_says_what_a_user_has_to_know(
    name: str, field: str, text: str
) -> None:
    assert text in getattr(load_manifest().servers[name], field)


#: The variable pmcp passes from its store, and the others the package reads.
MORE_THAN_ONE = {
    "qdrant": ("QDRANT_URL", ["COLLECTION_NAME", "QDRANT_API_KEY"]),
    "xero": ("XERO_CLIENT_ID", ["XERO_CLIENT_SECRET"]),
    "clickhouse": (
        "CLICKHOUSE_HOST",
        ["CLICKHOUSE_PORT", "CLICKHOUSE_USER", "CLICKHOUSE_PASSWORD"],
    ),
    "neo4j": ("NEO4J_URL", ["NEO4J_USERNAME", "NEO4J_PASSWORD"]),
    "argocd": ("ARGOCD_BASE_URL", ["ARGOCD_API_TOKEN"]),
    "plane": ("PLANE_API_KEY", ["PLANE_WORKSPACE_SLUG"]),
    "mux": ("MUX_TOKEN_ID", ["MUX_TOKEN_SECRET"]),
    "grafana": ("GRAFANA_URL", ["GRAFANA_SERVICE_ACCOUNT_TOKEN"]),
    "dbt": ("DBT_HOST", ["DBT_TOKEN", "DBT_PROD_ENV_ID"]),
    "tailscale": ("TAILSCALE_API_KEY", ["TAILSCALE_TAILNET"]),
    "home-assistant": ("HA_TOKEN", ["HA_URL"]),
    "mongodb": (
        "MDB_MCP_CONNECTION_STRING",
        ["MDB_MCP_API_CLIENT_ID", "MDB_MCP_API_CLIENT_SECRET"],
    ),
    "telnyx": (
        "TELNYX_API_KEY",
        ["TELNYX_PUBLIC_KEY", "TELNYX_CLIENT_ID", "TELNYX_CLIENT_SECRET"],
    ),
    "brightdata": ("API_TOKEN", ["BROWSER_ZONE", "SERP_ZONE", "RATE_LIMIT"]),
    "chroma": (
        None,
        ["CHROMA_CLIENT_TYPE", "CHROMA_API_KEY", "CHROMA_TENANT", "CHROMA_DATABASE"],
    ),
}


@pytest.mark.parametrize("name", MORE_THAN_ONE)
def test_the_instructions_say_which_variables_reach_the_server(
    project: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    passed, others = MORE_THAN_ONE[name]
    server = load_manifest().servers[name]
    text = server.env_instructions or ""
    assert server.env_var == passed
    assert all(variable in text for variable in others)
    shown = {None: "none of these", "API_TOKEN": "only the API key"}.get(
        passed, f"only {passed}"
    )
    assert f"pmcp passes {shown} from its store: export " in text
    assert "where the gateway starts, and do not store " in text
    assert re.search(rf"in the env of an? {name} entry in your ~/\.mcp\.json", text)

    # As the text says: the store gives the server one of them, ...
    stored = {variable: "stored" for variable in [passed, *others] if variable}
    for variable in stored:
        monkeypatch.delenv(variable, raising=False)
        set_env_value("user", variable, "stored")
    (started,) = _resolved(project, name, *stored).eager_configs
    assert isinstance(started.config, LocalMcpServerConfig)
    env = sanitized_subprocess_env(started.config.env, project)
    assert {v for v in stored if v in env} == ({passed} if passed else set())
    # ... and an entry with only `env` gives it the rest, with the same command.
    _own({name: {"env": dict.fromkeys(others, "own")}})
    (started,) = _resolved(project, name, *stored).eager_configs
    assert isinstance(started.config, LocalMcpServerConfig)
    assert [started.config.command, *started.config.args] == [
        server.command,
        *server.args,
    ]
    env = sanitized_subprocess_env(started.config.env, project)
    assert {v: env.get(v) for v in others} == dict.fromkeys(others, "own")
    assert passed is None or env[passed] == "stored"
