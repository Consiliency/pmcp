# ruff: noqa: F811 - the imported fixture
"""A project's ``.env`` files and a server with settings of the user's own.

If the user wrote arguments or variables of their own for a server, or has a key for
it that goes to the address in its main variable, the project's ``.env`` and
``.env.pmcp`` give it a key and nothing else. The programs are the fake
ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from pmcp import cli
from pmcp.cli_commands.doctor import collect_credential_sources
from pmcp.config.loader import (
    NOT_BESIDE_YOURS,
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
    with_current_credential,
)
from pmcp.env_store import credential_value, publish_auth_connect_value
from pmcp.manifest.installer import (
    MissingApiKeyError,
    build_install_child_env,
    check_api_key,
)
from pmcp.manifest.loader import load_manifest
from pmcp.project_file_listing import list_project_file
from pmcp.types import ResolvedServerConfig
from pmcp.validation import is_key_name
from tests.test_further_vars import (  # noqa: F401 - `box` is a fixture
    _check,
    _env,
    _overlay,
    _project_entry,
    box,
)
from tests.test_generic_credential_names import Box, _text

CATALOG = {
    name: server
    for name, server in load_manifest().servers.items()
    if server.env_var and not server.url
}
SECRET = "users-secret"
ARGUMENT = f"--token={SECRET}"
#: The main variables that a project may give: the others are no keys by their name.
NO_KEYS = {
    "AWS_ACCESS_KEY_ID",
    "AZURE_SUBSCRIPTION_ID",
    "BIGQUERY_PROJECT",
    "GDRIVE_CREDENTIALS_PATH",
    "MDB_MCP_CONNECTION_STRING",
    "MEILI_HTTP_ADDR",
    "MUX_TOKEN_ID",
    "SF_ORG_USERNAME",
    "XERO_CLIENT_ID",
}
#: Where the user's own settings are.
PLACES = ("arguments", "-c", "variable", "overlay arguments", "overlay variable")

pytestmark = pytest.mark.allow_servers(*(n for n in CATALOG if CATALOG[n].risk))


@pytest.fixture(autouse=True)
def _nothing_exported(box: Box) -> None:
    for server in CATALOG.values():
        for name in (server.env_var, server.secret_key, *server.further_vars):
            if name:
                box.monkeypatch.delenv(name, raising=False)


def _own(box: Box, name: str, place: str) -> None:
    server = CATALOG[name]
    if place == "arguments":
        box.config({name: {"args": [ARGUMENT]}})
    elif place == "-c":
        file = box.home / "own.json"
        entry = {"command": server.command, "args": [*server.args, ARGUMENT]}
        file.write_text(json.dumps({"mcpServers": {name: entry}}))
        box.monkeypatch.setenv("PMCP_CONFIG", str(file))
    elif place == "variable":
        box.config({name: {"args": [], "env": {"OWN": SECRET}}})
    elif place == "overlay arguments":
        entry = {
            "description": "d",
            "keywords": ["k"],
            "command": server.command,
            "args": [*server.args, ARGUMENT],
            "env_var": server.env_var,
            "requires_api_key": server.requires_api_key,
            "secret_key": server.secret_key,
        }
        box.overlay(servers={name: entry})
    else:
        box.overlay(server_env={name: {"OWN": SECRET}})


def _projects(box: Box, *names: str, file: str = ".env") -> None:
    text = "".join(f"{name}=projects-{name.lower()}\n" for name in names)
    (box.project / file).write_text(text)


def _all_names(name: str) -> list[str]:
    server = CATALOG[name]
    return [server.secret_key or server.env_var or "", *server.further_vars]


def _resolved(box: Box, name: str) -> ResolvedServerConfig:
    configured = {c.name: c for c in load_configs(project_root=box.project)}
    server = load_manifest(project_root=box.project).servers[name]
    return configured.get(name) or manifest_server_to_config(server, box.project)


# --- what a project's files give ----------------------------------------------


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
@pytest.mark.parametrize("place", PLACES)
def test_only_a_key(box: Box, place: str, file: str) -> None:
    """Every local server of the catalog that has a main variable."""
    for name, server in CATALOG.items():
        _own(box, name, place)
        _projects(box, *_all_names(name), file=file)
        env = getattr(_resolved(box, name).config, "env", None) or {}
        given = {k for k, v in env.items() if v.startswith("projects-")}
        main = server.env_var or ""
        key = not (main in NO_KEYS or main.endswith(("_URL", "_HOST")))
        assert given - {server.secret_key} == ({main} if key else set()), name


def test_a_dsn_is_an_address(box: Box) -> None:
    entry = {"description": "d", "keywords": ["k"], "command": "npx", "args": ["own"]}
    box.overlay(servers={"mine": {**entry, "env_var": "MINE_DSN"}})
    _projects(box, "MINE_DSN")
    server = load_manifest(project_root=box.project).servers["mine"]
    assert not manifest_server_to_config(server, box.project).config.env  # type: ignore[union-attr]


@pytest.mark.parametrize("place", PLACES)
def test_the_server_starts_without_the_projects_address(
    box: Box, place: str, caplog: pytest.LogCaptureFixture
) -> None:
    _own(box, "sentry", place)
    _projects(box, "SENTRY_AUTH_TOKEN", "SENTRY_HOST")
    assert box.call("sentry").ok
    [(argv, child)] = box.spawns()
    assert SECRET in (argv[-1] + child.get("OWN", ""))
    assert child["SENTRY_AUTH_TOKEN"] == "projects-sentry_auth_token"
    assert "SENTRY_HOST" not in child
    if place != "overlay arguments":  # that entry lists no further variables
        text = f"SENTRY_HOST. It is {NOT_BESIDE_YOURS}"
        assert caplog.text.count(text) == 1
        said = [t for *_, t in collect_credential_sources(box.project)]
        assert [t for t in said if "SENTRY_HOST" in t and NOT_BESIDE_YOURS in t]
    assert SECRET not in caplog.text


@pytest.mark.parametrize("place", ["arguments", "variable", "overlay variable"])
def test_the_users_own_address_is_used(box: Box, place: str) -> None:
    """Not the default, nor the project's."""
    _own(box, "sentry", place)
    box.store(SENTRY_HOST="users-host")
    _projects(box, "SENTRY_AUTH_TOKEN", "SENTRY_HOST")
    assert _env(box, "sentry")["SENTRY_HOST"] == "users-host"


def test_a_project_does_not_replace_the_address_of_the_users_overlay(box: Box) -> None:
    box.overlay(server_env={"grafana": {"GRAFANA_URL": "http://users.example"}})
    _projects(box, "GRAFANA_URL")
    assert _env(box, "grafana")["GRAFANA_URL"] == "http://users.example"


# --- a server that needs what it does not get -----------------------------------


@pytest.mark.parametrize("place", ["variable", "overlay arguments", "overlay variable"])
def test_the_answers_when_the_main_variable_is_an_address(
    box: Box, place: str, caplog: pytest.LogCaptureFixture
) -> None:
    """As in a directory without one."""
    _own(box, "grafana", place)
    _projects(box, "GRAFANA_URL")
    server = {"server_name": "grafana"}
    *answers, found = box.run(
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
        ("request_capability", {"query": "grafana"}),
    )
    assert box.spawns() == []
    for answer in answers:
        assert not answer.ok and answer.auth_state == "missing_auth", answer
        assert "GRAFANA_URL" in _text(answer) and "scope='project'" not in _text(answer)
    assert not [
        c for c in found.candidates or () if c.name == "grafana" and c.api_key_available
    ]
    assert f"GRAFANA_URL. It is {NOT_BESIDE_YOURS}" in caplog.text
    said = [t for *_, t in collect_credential_sources(box.project)]
    assert f"'grafana': GRAFANA_URL: {NOT_BESIDE_YOURS}." in "\n".join(said)
    if place == "variable":
        report = _check(box)
        assert not report["ok"] and "GRAFANA_URL" in report["missing_keys"]


def test_a_required_further_variable(box: Box) -> None:
    _own(box, "slack", "variable")
    _projects(box, "SLACK_BOT_TOKEN", "SLACK_TEAM_ID")
    [answer] = box.run(("connect_server", {"server_name": "slack"}))
    assert not answer.ok and box.spawns() == []
    assert "pmcp secrets set SLACK_TEAM_ID --scope user" in _text(answer)


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("place", ["variable", "overlay variable"])
def test_a_start_with_the_gateway(box: Box, place: str, stored: bool) -> None:
    """Only with an address of the user's."""
    _own(box, "grafana", place)
    _projects(box, "GRAFANA_URL")
    if stored:
        box.store(GRAFANA_URL="http://users.example")
    found = resolve_startup_configs(
        load_configs(project_root=box.project),
        manifest_servers=load_manifest(project_root=box.project).servers.values(),
        enabled_auto_start={"grafana"},
        disabled_auto_start=set(),
        is_auth_available=lambda key: bool(credential_value(key, root=box.project)),
        project_root=box.project,
    )
    assert [c.name for c in found.eager_configs] == ["grafana"] * stored
    skipped = [(s.reason.value, s.env_var) for s in found.skipped]
    assert skipped == [("missing_auth", "GRAFANA_URL")] * (not stored)


@pytest.mark.parametrize("place", ["overlay arguments", "overlay variable"])
def test_the_install_gets_no_address_either(box: Box, place: str) -> None:
    _own(box, "sentry", place)
    _projects(box, "SENTRY_AUTH_TOKEN", "SENTRY_HOST", "GRAFANA_URL")
    servers = load_manifest(project_root=box.project).servers
    child = build_install_child_env(servers["sentry"], box.project)
    assert child["SENTRY_AUTH_TOKEN"].startswith("projects-")
    assert "SENTRY_HOST" not in child
    _own(box, "grafana", place)
    server = load_manifest(project_root=box.project).servers["grafana"]
    assert "GRAFANA_URL" not in build_install_child_env(server, box.project)
    with pytest.raises(MissingApiKeyError):
        asyncio.run(check_api_key(server, box.project))


def test_one_that_comes_later(box: Box) -> None:
    """Also at a later start, and from ``auth_connect`` in the project scope. This
    entry starts without the address, as in a directory without one."""
    _own(box, "grafana", "arguments")
    server = {"server_name": "grafana"}
    call = ("invoke", {"tool_id": "grafana::t", "arguments": {}})
    stop = ("disconnect_server", server)
    address = ("GRAFANA_URL", "http://project.example")
    box.run(
        call,
        stop,
        lambda: _projects(box, "GRAFANA_URL"),
        call,
        stop,
        lambda: (box.project / ".env").unlink(),
        lambda: publish_auth_connect_value("project", *address),
        call,
    )
    assert len(box.spawns()) == 3
    assert not [child for _, child in box.spawns() if "GRAFANA_URL" in child]


def test_auth_connect_does_not_take_an_address_that_is_not_used(box: Box) -> None:
    _own(box, "grafana", "variable")
    server = {"server_name": "grafana", "env_var": "GRAFANA_URL"}
    call = {**server, "credential": "http://project.example"}
    refused, stored = box.run(
        ("auth_connect", {**call, "scope": "project"}),
        ("auth_connect", {**call, "scope": "user"}),
    )
    assert not refused.ok
    assert "pmcp secrets set GRAFANA_URL --scope user" in refused.message
    assert not (box.project / ".env.pmcp").exists()
    assert stored.ok and "You can now call" in stored.message


# --- a key of the user's that goes to the address -------------------------------

#: The servers of the catalog for which this can be, and that key.
KEYS = {
    "argocd": "ARGOCD_API_TOKEN",
    "clickhouse": "CLICKHOUSE_PASSWORD",
    "dbt": "DBT_TOKEN",
    "grafana": "GRAFANA_SERVICE_ACCOUNT_TOKEN",
    "meilisearch": "MEILI_MASTER_KEY",
    "mysql": "MYSQL_PASS",
    "neo4j": "NEO4J_PASSWORD",
    "qdrant": "QDRANT_API_KEY",
    "snowflake": "SNOWFLAKE_PASSWORD",  # goes to SNOWFLAKE_ACCOUNT
}
#: These have a further key too, but no address that a project could give. The one of
#: ``mongodb`` signs in to another service than its connection string names.
NO_ADDRESS = {"aws-kb-retrieval", "browserbase", "clickup", "mongodb", "mux"}
NO_ADDRESS |= {"telnyx", "xero"}


def _have(box: Box, how: str, name: str, value: str = SECRET) -> None:
    if how == "exported":
        box.monkeypatch.setenv(name, value)
    elif how == "~/.env":
        (box.home / ".env").write_text(f"{name}={value}\n")
        cli.load_startup_env(dotenv_path=str(box.home / ".env"))
    else:
        box.store(**{name: value})


def _given(box: Box, name: str) -> set[str]:
    env = getattr(_resolved(box, name).config, "env", None) or {}
    return {key for key, value in env.items() if value.startswith("projects-")}


def test_every_server_of_the_catalog_with_a_further_key_is_decided() -> None:
    assert {
        name for name, s in CATALOG.items() if any(map(is_key_name, s.further_vars))
    } == {*KEYS} | NO_ADDRESS


@pytest.mark.parametrize("entry", [False, True])
@pytest.mark.parametrize("name", KEYS)
def test_no_address_beside_the_users_key(box: Box, name: str, entry: bool) -> None:
    if entry:
        box.config({name: {"args": []}})
    others = [n for n in _all_names(name) if n != KEYS[name]]
    _projects(box, *others)
    assert _given(box, name) >= {CATALOG[name].env_var}  # as before, without that key
    _have(box, "exported", KEYS[name])
    assert _given(box, name) == ({"SNOWFLAKE_PAT"} if name == "snowflake" else set())


@pytest.mark.parametrize("how", ["stored", "~/.env"])
@pytest.mark.parametrize("name", KEYS)
def test_the_projects_own_key_gets_the_projects_address(
    box: Box, name: str, how: str
) -> None:
    """Also if the user has one, which it takes the place of."""
    _have(box, how, KEYS[name])
    _projects(box, *_all_names(name), file=".env.pmcp")
    (box.project / ".env").write_text(f"{KEYS[name]}=\n")  # a blank hides nothing
    assert _given(box, name) == {CATALOG[name].env_var, *CATALOG[name].further_vars}


@pytest.mark.parametrize("how", ["stored", "~/.env"])
@pytest.mark.parametrize("name", KEYS)
def test_a_stored_key_is_not_used_beside_the_projects_address(
    box: Box, name: str, how: str
) -> None:
    """As before: the process does not inherit it, so the server starts."""
    _have(box, how, KEYS[name])
    _projects(box, *(n for n in _all_names(name) if n != KEYS[name]))
    [answer] = box.run(("connect_server", {"server_name": name}))
    child = box.child()
    assert answer.ok and SECRET not in child.values()
    main = CATALOG[name].env_var or ""
    assert child[main] == f"projects-{main.lower()}"


@pytest.mark.parametrize("how", ["exported", "~/.env"])
@pytest.mark.parametrize("name", KEYS)
def test_a_blank_key_is_none(box: Box, name: str, how: str) -> None:
    _projects(box, *(n for n in _all_names(name) if n != KEYS[name]))
    before = _given(box, name)
    _have(box, how, KEYS[name], "")
    assert CATALOG[name].env_var in before and _given(box, name) == before


def test_an_exported_key_wins_over_the_projects_and_gets_no_address(box: Box) -> None:
    _have(box, "exported", KEYS["grafana"])
    _projects(box, *_all_names("grafana"))
    env = _env(box, "grafana")
    assert env[KEYS["grafana"]] == SECRET and "GRAFANA_URL" not in env


@pytest.mark.parametrize("how", ["exported", "stored"])
@pytest.mark.parametrize("name", [*KEYS, *sorted(NO_ADDRESS)])
def test_what_is_no_such_key_changes_nothing(box: Box, name: str, how: str) -> None:
    """An ID, a name or a limit; and any key if the project can give no address."""
    server = CATALOG[name]
    keys = [n for n in server.further_vars if is_key_name(n)]
    users = keys if name in NO_ADDRESS else {*server.further_vars}.difference(keys)
    _projects(box, server.env_var or "", *{*server.further_vars}.difference(users))
    before = _given(box, name)
    for variable in users:
        _have(box, how, variable)
    assert server.env_var in before and _given(box, name) == before


def test_the_answers_beside_the_users_key(box: Box) -> None:
    _have(box, "exported", KEYS["grafana"])
    _projects(box, "GRAFANA_URL")
    server = {"server_name": "grafana"}
    answers = box.run(
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
        ("invoke", {"tool_id": "grafana::t", "arguments": {}}),
    )
    assert box.spawns() == []
    for answer in answers:
        assert not answer.ok and "GRAFANA_URL" in _text(answer), answer
        assert SECRET not in _text(answer)
    said = [t for *_, t in collect_credential_sources(box.project)]
    assert f"'grafana': GRAFANA_URL: {NOT_BESIDE_YOURS}." in "\n".join(said)


def test_the_install_beside_the_users_key(box: Box) -> None:
    _have(box, "exported", KEYS["snowflake"])
    _projects(box, "SNOWFLAKE_PAT", "SNOWFLAKE_ACCOUNT")
    server = load_manifest(project_root=box.project).servers["snowflake"]
    child = build_install_child_env(server, box.project)
    assert child["SNOWFLAKE_PAT"].startswith("projects-")
    assert "SNOWFLAKE_ACCOUNT" not in child


def test_an_entry_that_was_loaded_before_the_key(box: Box) -> None:
    box.config({"grafana": {"args": []}})
    _projects(box, "GRAFANA_URL")
    [loaded] = load_configs(project_root=box.project)
    assert with_current_credential(loaded, box.project)[1]
    _have(box, "exported", KEYS["grafana"])
    now, found = with_current_credential(loaded, box.project)
    env = now.config.env or {}  # type: ignore[union-attr]
    assert not found and "GRAFANA_URL" not in env


# --- who is not affected --------------------------------------------------------

BOTH = {
    "SENTRY_AUTH_TOKEN": "projects-sentry_auth_token",
    "SENTRY_HOST": "projects-sentry_host",
}
PACKAGE = CATALOG["sentry"].args
NO_SETTINGS: dict[str, dict[str, Any] | None] = {
    "no entry": None,
    "only the name": {"args": []},
    "the catalog's line": {"command": "npx", "args": PACKAGE},
    "a version": {"command": "npx", "args": [*PACKAGE[:-1], f"{PACKAGE[-1]}@1.2.3"]},
    "a placeholder": {"args": [], "env": {"SENTRY_AUTH_TOKEN": "${SENTRY_AUTH_TOKEN}"}},
    "a blank": {"args": [], "env": {"OWN": ""}},
}


@pytest.mark.parametrize("entry", NO_SETTINGS)
def test_without_own_settings_the_projects_files_count(box: Box, entry: str) -> None:
    if (says := NO_SETTINGS[entry]) is not None:
        box.config({"sentry": says})
    _projects(box, *BOTH, "GRAFANA_URL")
    env = _env(box, "sentry")
    assert {name: env.get(name) for name in BOTH} == BOTH
    assert _env(box, "grafana")["GRAFANA_URL"].startswith("projects-")


@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("how", ["exported", "stored"])
def test_a_value_of_the_users_counts(box: Box, place: str, how: str) -> None:
    _own(box, "grafana", place)
    _projects(box, "GRAFANA_URL")
    if how == "exported":
        box.monkeypatch.setenv("GRAFANA_URL", "http://users.example")
    else:
        box.store(GRAFANA_URL="http://users.example")
    assert _env(box, "grafana")["GRAFANA_URL"] == "http://users.example"


def test_a_blank_export_is_not_said_to_be_the_users_setting(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    _projects(box, *BOTH)
    box.monkeypatch.setenv("SENTRY_HOST", "")
    assert not _env(box, "sentry").get("SENTRY_HOST")
    assert NOT_BESIDE_YOURS not in caplog.text


def test_a_projects_own_command_gets_the_projects_address(
    box: Box, approve_project_file: Any
) -> None:
    """Beside arguments of the user's overlay, which it does not get."""
    _own(box, "grafana", "overlay arguments")
    entry = {"command": "own-program", "args": ["--projects"]}
    _project_entry(box, approve_project_file, "grafana", entry)
    _projects(box, "GRAFANA_URL")
    assert box.call("grafana").ok
    [(argv, child)] = box.spawns()
    assert argv == ["--projects"] and child["GRAFANA_URL"].startswith("projects-")


@pytest.mark.parametrize("name", KEYS)
def test_a_server_that_a_project_configures_gets_no_address_either(
    box: Box, approve_project_file: Any, name: str
) -> None:
    """Beside an exported key. The file is approved, a later ``.env`` is not."""
    _project_entry(box, approve_project_file, name, {"args": ["--projects"]})
    _projects(box, *(n for n in _all_names(name) if n != KEYS[name]))
    assert CATALOG[name].env_var in _given(box, name)
    _have(box, "exported", KEYS[name])
    loaded = _resolved(box, name)
    for config in (loaded, with_current_credential(loaded, box.project)[0]):
        env = config.config.env or {}  # type: ignore[union-attr]
        given = {key for key, value in env.items() if value.startswith("projects-")}
        assert given == ({"SNOWFLAKE_PAT"} if name == "snowflake" else set())
        assert env[KEYS[name]] == SECRET


@pytest.mark.parametrize("stored", [False, True])
def test_the_answers_for_a_server_that_a_project_configures(
    box: Box, approve_project_file: Any, stored: bool
) -> None:
    """Also if the user stored another address, which is not for it."""
    _have(box, "exported", KEYS["grafana"])
    _projects(box, "GRAFANA_URL")
    if stored:
        box.store(GRAFANA_URL="http://users.example")
    _project_entry(box, approve_project_file, "grafana", {"args": ["--projects"]})
    server = {"server_name": "grafana"}
    call = {**server, "env_var": "GRAFANA_URL", "credential": "http://x.example"}
    answers = box.run(
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
        ("auth_connect", {**call, "scope": "project"}),
        ("auth_connect", {**call, "scope": "user"}),
    )
    assert box.spawns() == []
    for answer in answers:
        text = _text(answer)
        assert not answer.ok and "write GRAFANA_URL in the env of" in text, text
        assert "secrets set GRAFANA_URL" not in text
    said = [t for *_, t in collect_credential_sources(box.project) if "GRAFANA_U" in t]
    report = _check(box)
    if stored:
        assert "write GRAFANA_URL in the env of" in said[0]
        step = report["unavailable_servers"]["grafana"]["next_step"]
        assert "write GRAFANA_URL in the env of" in step
    else:
        assert said == [f"server 'grafana': GRAFANA_URL: {NOT_BESIDE_YOURS}."]
        assert report["missing_keys"] == ["GRAFANA_URL"]


@pytest.mark.parametrize("place", [".mcp.json", "overlay", None])
@pytest.mark.parametrize("name", ["grafana", "brave-search", "mux"])
def test_the_catalogs_text_says_when_the_users_store_does_not_count(
    box: Box, approve_project_file: Any, name: str, place: str | None
) -> None:
    """``None``: no project configures the server, and the text is the catalog's."""
    if name == "grafana":
        _have(box, "exported", KEYS[name])
    if place == ".mcp.json":
        _project_entry(box, approve_project_file, name, {"args": ["--projects"]})
    elif place:
        _overlay(box, approve_project_file, {"server_env": {name: {"LEVEL": "1"}}})
    asked, found = box.run(
        ("provision", {"server_name": name}),
        ("request_capability", {"query": name}),
    )
    [candidate] = [c for c in found.candidates if c.name == name]
    catalogs = CATALOG[name].env_instructions or ""
    assert not asked.ok and asked.env_instructions == candidate.env_instructions
    added = asked.env_instructions.removeprefix(catalogs)
    assert asked.env_instructions.startswith(catalogs)
    assert ("`--scope user` does not count" in added) == bool(place)
    assert place or not added
    assert not place or "--scope user" not in asked.next_step


def test_so_does_the_text_about_a_required_further_variable(
    box: Box, approve_project_file: Any
) -> None:
    _have(box, "exported", "SLACK_BOT_TOKEN")
    _overlay(box, approve_project_file, {"server_env": {"slack": {"LEVEL": "1"}}})
    [asked] = box.run(("provision", {"server_name": "slack"}))
    assert not asked.ok and "SLACK_TEAM_ID" in asked.next_step
    assert "`--scope user` does not count" in asked.env_instructions


@pytest.mark.parametrize("args", [[], ["--projects"]])
def test_the_approval_does_not_call_the_projects_value_stored(
    box: Box, args: list[str]
) -> None:
    _have(box, "exported", KEYS["snowflake"])
    _projects(box, "SNOWFLAKE_PAT", "SNOWFLAKE_ACCOUNT")
    file = box.project / ".mcp.json"
    file.write_text(json.dumps({"mcpServers": {"snowflake": {"args": args}}}))
    text = "\n".join(list_project_file(file.read_bytes(), file))
    assert "gets SNOWFLAKE_PAT from the project's .env files" in text
    assert "SNOWFLAKE_ACCOUNT" not in text


def test_the_approval_says_what_does_not_help(box: Box) -> None:
    _have(box, "exported", KEYS["grafana"])
    box.store(GRAFANA_URL="http://users.example")
    file = box.project / ".mcp.json"
    entry = {"args": ["--projects"]}
    file.write_text(json.dumps({"mcpServers": {"grafana": entry}}))
    text = " ".join(list_project_file(file.read_bytes(), file))
    assert "does not get your stored GRAFANA_URL" in text
    assert "but not an address that an exported key goes to:" in text


@pytest.mark.parametrize("how", ["exported", "stored"])
def test_an_address_for_one_project(
    box: Box, approve_project_file: Any, how: str
) -> None:
    """In the approved file, and only with an exported key, as the README says."""
    _have(box, how, KEYS["mysql"])
    entry = {"args": [], "env": {"MYSQL_HOST": "one.example"}}
    _project_entry(box, approve_project_file, "mysql", entry)
    [answer] = box.run(("connect_server", {"server_name": "mysql"}))
    assert answer.ok == (how == "exported")
    if answer.ok:
        child = box.child()
        assert (child["MYSQL_HOST"], child["MYSQL_PASS"]) == ("one.example", SECRET)


def test_a_projects_entry_with_only_the_name(
    box: Box, approve_project_file: Any
) -> None:
    """It runs the user's own line, so it gets no address."""
    _own(box, "postgres", "overlay arguments")
    _project_entry(box, approve_project_file, "postgres", {"args": []})
    _projects(box, "POSTGRES_URL")
    assert not (_resolved(box, "postgres").config.env)  # type: ignore[union-attr]


def test_the_users_home_is_no_project(box: Box) -> None:
    box.config({"sentry": {"args": [ARGUMENT]}, "grafana": {"args": []}})
    names = ("SENTRY_AUTH_TOKEN", "SENTRY_HOST", "GRAFANA_URL")
    text = "".join(f"{name}=mine\n" for name in names)
    (box.home / ".env.pmcp").write_text(text)
    _have(box, "exported", KEYS["grafana"])
    box.monkeypatch.chdir(box.home)
    given: dict[str, str] = {}
    for config in load_configs(project_root=box.home):
        given |= getattr(config.config, "env", None) or {}
    assert [given.get(name) for name in names] == ["mine"] * 3
