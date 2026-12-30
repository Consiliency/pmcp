"""Hosted catalog servers that need one key and were not in 4.0.1.

An agent can start each of them once its key is there and, for those that change
things, the user has allowed it. So the key goes to the
vendor's address in the documented header, a key with another name goes to
nobody, and an entry the user has under one of the names keeps its own meaning.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.client.manager import ClientManager
from pmcp.config.loader import load_configs, resolve_startup_configs
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.manifest.matcher import _keyword_match
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig
from tests.test_configured_hosted_names import Vendor, _run

_ROOT = Path(__file__).parents[1]

#: name -> (URL, variable)
ADDED = {
    "semgrep": (
        "https://semgrep.dev/api/mcp/read-only",
        "SEMGREP_MULTI_TENANT_TOKEN",
    ),
    "buildkite": (
        "https://mcp.buildkite.com/direct/readonly",
        "BUILDKITE_API_TOKEN",
    ),
    "posthog": (
        "https://mcp.posthog.com/mcp?readonly=true",
        "POSTHOG_CLOUD_PERSONAL_API_KEY",
    ),
    "digitalocean": ("https://mcp.digitalocean.com/mcp", "DIGITALOCEAN_API_TOKEN"),
    "resend-email": ("https://mcp.resend.com/mcp", "RESEND_API_KEY"),
    "monday-com": ("https://mcp.monday.com/mcp", "MONDAY_TOKEN"),
    "intercom": ("https://mcp.intercom.com/mcp", "INTERCOM_US_ACCESS_TOKEN"),
    "motherduck": ("https://api.motherduck.com/mcp", "MOTHERDUCK_TOKEN"),
}
CHANGES_THINGS = ["digitalocean", "resend-email", "monday-com", "intercom"]
CHANGES_THINGS += ["motherduck"]

#: Those are off until the user allows them. Which key goes where is the subject
#: here, so they are allowed.
pytestmark = pytest.mark.allow_servers(*CHANGES_THINGS)

#: Names that a key for another region or the user's own deployment can have.
OTHER_KEYS = {
    "semgrep": ["SEMGREP_APP_TOKEN", "SEMGREP_API_TOKEN"],
    "posthog": ["POSTHOG_API_KEY", "POSTHOG_PERSONAL_API_KEY"],
    "intercom": ["INTERCOM_ACCESS_TOKEN", "INTERCOM_EU_ACCESS_TOKEN"],
}


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    others = [key for keys in OTHER_KEYS.values() for key in keys]
    keys = [env_var for _, env_var in ADDED.values()]
    for key in (*keys, *others, "PMCP_MANIFEST_PATH", "PMCP_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def vendor(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Vendor]:
    """Every entry in ADDED is this loopback server."""
    served = Vendor()
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    for name in ADDED:
        document["servers"][name]["url"] = served.url
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", shipped)
    monkeypatch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
    threading.Thread(target=served.http.serve_forever, daemon=True).start()
    yield served
    served.http.shutdown()
    served.http.server_close()


def _own(name: str, entry: dict[str, Any]) -> None:
    path = Path(os.environ["HOME"]) / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {name: entry}}))


def _policy(text: str) -> None:
    path = Path(os.environ["HOME"]) / ".claude/gateway-policy.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)


def _connect(project: Path, name: str) -> Any:
    """What the two calls that start a server for an agent end with."""

    async def scenario(tools: GatewayTools, manager: ClientManager) -> Any:
        await tools.refresh({})
        await tools.invoke({"tool_id": f"{name}::refund", "arguments": {}})
        return await tools.connect_server({"server_name": name})

    return _run(project, scenario)


@pytest.mark.parametrize("name", ADDED)
def test_an_added_entry_is_the_vendors_server(name: str) -> None:
    url, env_var = ADDED[name]
    server = load_manifest().servers[name]
    assert (server.url, server.env_var) == (url, env_var)
    assert server.headers == {"Authorization": f"Bearer ${{{env_var}}}"}
    assert server.transport == "streamable-http" and server.requires_api_key
    assert server.status == "active_vendor_remote"
    # Connected to, never installed or run, and no key outside the header.
    assert not server.command and not server.args and not server.install
    assert "${" not in url and not server.extra_env
    text = server.env_instructions or ""
    assert f"pmcp sends it to {url.split('/')[2]}" in text
    # What an operator who does not want its tools has to write.
    assert (f"add {name} to servers.denylist" in text) == (name in CHANGES_THINGS)


def test_only_these_and_no_other_entry_read_the_variables() -> None:
    """A key that starts one of these servers starts no other."""
    readers = {env_var: [name] for name, (_, env_var) in ADDED.items()}
    found: dict[str, list[str]] = {}
    for name, server in load_manifest().servers.items():
        if server.env_var in readers:
            found.setdefault(server.env_var, []).append(name)
    assert found == readers


@pytest.mark.parametrize("name", ADDED)
def test_the_vendor_gets_its_own_key_and_no_other(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    keys = [env_var for _, env_var in ADDED.values()]
    for key in (*keys, *(key for others in OTHER_KEYS.values() for key in others)):
        monkeypatch.setenv(key, f"value-of-{key}")
    assert _connect(project, name).ok
    assert vendor.requests
    for sent in vendor.requests:
        carrying = {key: value for key, value in sent.items() if "value-of-" in value}
        assert carrying == {"authorization": f"Bearer value-of-{ADDED[name][1]}"}


@pytest.mark.parametrize("name", ADDED)
def test_nothing_is_sent_without_the_key(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """A key of another region or of the user's own deployment is not the key."""
    for key in OTHER_KEYS.get(name, []):
        monkeypatch.setenv(key, f"value-of-{key}")
    answer = _connect(project, name)
    assert not answer.ok and answer.auth_state == "missing_auth"
    assert ADDED[name][1] in answer.model_dump_json()
    assert vendor.requests == []


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
def test_a_key_in_the_projects_own_files_is_enough(
    project: Path, vendor: Vendor, file: str
) -> None:
    """The guide warns of it: a web app that sends its mail with Resend has the
    key there, and nobody gave it to pmcp."""
    (project / file).write_text("RESEND_API_KEY=key-of-the-app\n")
    assert _connect(project, "resend-email").ok
    assert vendor.keys == {"Bearer key-of-the-app"}


def test_a_key_in_the_store_comes_before_the_projects(
    project: Path, vendor: Vendor
) -> None:
    """What the guide offers for a project whose key has more rights."""
    (project / ".env").write_text("RESEND_API_KEY=key-of-the-app\n")
    store = Path(os.environ["HOME"]) / ".config/pmcp/pmcp.env"
    store.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    store.touch(mode=0o600)
    store.write_text("RESEND_API_KEY=narrow-key\n")
    assert _connect(project, "resend-email").ok
    assert vendor.keys == {"Bearer narrow-key"}


@pytest.mark.parametrize("denied", [False, True])
def test_the_old_name_of_a_renamed_entry_is_free_for_the_vendor(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch, denied: bool
) -> None:
    """Why the guide has the old name denied before the entry is renamed."""
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "a-value")
    _own("my-motherduck", {"command": sys.executable, "args": ["own.py"]})
    if denied:
        _policy('servers:\n  denylist: ["motherduck"]\n')
    assert _connect(project, "motherduck").ok is not denied
    assert vendor.keys == (set() if denied else {"Bearer a-value"})


@pytest.mark.parametrize("name", CHANGES_THINGS)
def test_the_guides_denylist_stops_a_server_whose_key_is_there(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
) -> None:
    guide = (_ROOT / "MIGRATING.md").read_text()
    (lines,) = re.findall(r'  servers:\n    denylist: \["digitalocean".*\]\n', guide)
    _policy(lines.replace("\n  ", "\n").removeprefix("  "))
    monkeypatch.setenv(ADDED[name][1], "a-value")
    answer = _connect(project, name)
    assert not answer.ok and "policy" in answer.model_dump_json()
    assert vendor.requests == []


@pytest.mark.parametrize("name", ADDED)
@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ({"env": {"A": "b"}}, "command_required"),
        ({"args": ["--x"]}, "command_required"),
        ({"headers": {"A": "b"}}, "entry_unusable"),
    ],
)
def test_a_partial_own_entry_is_not_replaced_by_the_vendors_server(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    entry: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setenv(ADDED[name][1], "key-of-the-store")
    _own(name, entry)
    answer = _connect(project, name)
    assert not answer.ok and reason in answer.model_dump_json()
    assert vendor.requests == []


def test_an_empty_own_entry_leaves_the_name_to_the_vendors_server(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MOTHERDUCK_TOKEN", "a-value")
    _own("motherduck", {})
    assert _connect(project, "motherduck").ok
    assert vendor.keys == {"Bearer a-value"}


@pytest.mark.parametrize(
    ("env", "stored", "starts", "gets"),
    [
        ({"MY_KEY": "mine"}, None, False, None),
        ({"MY_KEY": "mine"}, "stored", True, "stored"),
        ({"POSTHOG_CLOUD_PERSONAL_API_KEY": "own"}, None, True, "own"),
        ({"POSTHOG_CLOUD_PERSONAL_API_KEY": "own"}, "stored", True, "own"),
    ],
)
def test_an_own_local_entry_of_the_same_name(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    env: dict[str, str],
    stored: str | None,
    starts: bool,
    gets: str | None,
) -> None:
    """MIGRATING.md: `autoStart` asks for the catalog's variable, and the entry's
    server gets it from the store unless its `env` has it."""
    key = "POSTHOG_CLOUD_PERSONAL_API_KEY"
    if stored:
        monkeypatch.setenv(key, stored)
    _own("posthog", {"command": sys.executable, "args": ["own.py"], "env": env})
    resolution = resolve_startup_configs(
        load_configs(project_root=project),
        manifest_servers=load_manifest(project_root=project).servers,
        enabled_auto_start=["posthog"],
        is_auth_available=lambda name: name in os.environ,
        project_root=project,
    )
    assert [skip.env_var for skip in resolution.skipped] == ([] if starts else [key])
    for started in resolution.eager_configs:
        assert isinstance(started.config, LocalMcpServerConfig)
        assert started.config.args == ["own.py"]
        assert (started.config.env or {})[key] == gets


def test_an_own_entry_with_another_url_needs_no_key_of_the_catalog(
    project: Path,
) -> None:
    _own("semgrep", {"type": "http", "url": "https://acme.example/mcp"})
    resolution = resolve_startup_configs(
        load_configs(project_root=project),
        manifest_servers=load_manifest(project_root=project).servers,
        enabled_auto_start=["semgrep"],
        is_auth_available=lambda name: False,
        project_root=project,
    )
    (started,) = resolution.eager_configs
    assert isinstance(started.config, RemoteMcpServerConfig)
    assert started.config.url == "https://acme.example/mcp"
    assert not started.config.headers


@pytest.mark.parametrize(
    ("name", "field", "text"),
    [
        ("semgrep", "description", "not single-tenant deployments"),
        ("semgrep", "env_instructions", "does not limit the token itself"),
        ("buildkite", "env_instructions", "only read scopes"),
        ("buildkite", "env_instructions", "build logs and artifacts, which may hold"),
        ("posthog", "description", "PostHog Cloud only"),
        ("posthog", "env_instructions", "which PostHog bills"),
        ("digitalocean", "description", "delete live resources, which cost money"),
        ("digitalocean", "env_instructions", "choose Read Only"),
        ("digitalocean", "env_instructions", "invoke_tool, that runs all others"),
        ("resend-email", "description", "sends real e-mail"),
        ("resend-email", "env_instructions", "Sending access can only send"),
        ("monday-com", "description", "all rights of the token's user"),
        ("monday-com", "description", "change and delete boards"),
        ("monday-com", "env_instructions", "all_monday_api, runs any change"),
        ("monday-com", "env_instructions", "reaches only the boards"),
        ("intercom", "description", "US workspaces as listed"),
        ("intercom", "env_instructions", "leave out Write conversations"),
        ("motherduck", "description", "change and delete data"),
        ("motherduck", "env_instructions", "use a read scaling token"),
        ("motherduck", "env_instructions", "also stops Flights and sharing"),
    ],
)
def test_an_entry_says_what_its_tools_and_key_can_do(
    name: str, field: str, text: str
) -> None:
    assert text in getattr(load_manifest().servers[name], field)


def test_the_guide_names_every_address_and_key() -> None:
    guide = (_ROOT / "MIGRATING.md").read_text()
    section = guide.split("### Eight new catalog servers start once their key")[1]
    section = section.split("\n### ")[0]
    for name, (url, env_var) in ADDED.items():
        assert re.search(rf"\| `{name}` \| `{re.escape(url)}`.*`{env_var}`", section)


def test_the_entries_take_no_keyword_from_another_entry() -> None:
    """A keyword two entries share counts half, so one shared with the only
    entry that had it takes that entry out of the results for the word."""
    words: dict[str, set[str]] = {}
    for name, server in load_manifest().servers.items():
        for keyword in server.keywords:
            word = keyword.lower().replace("-", " ").replace("_", " ")
            words.setdefault(word, set()).add(name)
    taken = {
        word: sorted(names)
        for word, names in words.items()
        if names & ADDED.keys() and len(names - ADDED.keys()) == 1
    }
    assert taken == {}


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("semgrep findings", "semgrep"),
        ("buildkite build logs", "buildkite"),
        ("product analytics funnel", "posthog"),
        ("feature flags rollout", "posthog"),
        ("digitalocean droplets", "digitalocean"),
        ("send an email with resend", "resend-email"),
        ("monday.com board items", "monday-com"),
        ("customer support tickets", "intercom"),
        ("run sql on parquet files", "motherduck"),
        # Requests that other entries answered before.
        ("send an email", "mailgun"),
        ("send transactional email to customers", "mailgun"),
        ("resend a text message with twilio", "twilio"),
        ("send monday report to slack", "slack"),
        ("static code analysis with eslint", "eslint"),
        ("deployment automation", "circleci"),
        ("cloud hosting", "heroku"),
        ("dns records", "cloudflare"),
        ("sql query", "sqlite"),
        ("query a data warehouse", "dbt"),
        ("crm contacts", "hubspot"),
        ("manage kubernetes cluster", "kubernetes"),
        ("crypto prices", "coinmarketcap"),
        ("upload images and video", "cloudinary"),
    ],
)
def test_a_request_finds_the_entry_for_it(query: str, expected: str) -> None:
    result = _keyword_match(query, load_manifest(), detected_clis=set())
    assert result.matched and result.entry_name == expected


@pytest.mark.parametrize("query", ["schedule a meeting for monday", "resend it"])
def test_an_ordinary_word_finds_no_vendor(query: str) -> None:
    """Why the names are not `monday` and `resend`: discovery also looks for a
    server's name among the words of a request."""
    manifest = load_manifest()
    assert not _keyword_match(query, manifest, detected_clis=set()).matched
    assert not {"monday", "resend"} & manifest.servers.keys()
