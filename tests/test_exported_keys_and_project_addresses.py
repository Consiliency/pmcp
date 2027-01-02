# ruff: noqa: F811 - the imported fixture
"""Exported keys beside an address from a project's ``.env`` files.

If a project's ``.env`` or ``.env.pmcp`` gives a local server a value that may be an
address, its process inherits no exported variable that looks like a key, except those
that pmcp's catalog names for it. pmcp's own two tokens go to no process at all. The
programs are the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import asyncio
import logging
import re
from typing import Any

import pytest

from pmcp import cli
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.cli_commands.doctor import collect_credential_sources
from pmcp.client.probe import probe_server
from pmcp.config.loader import (
    WITHHELD_NOTE,
    manifest_server_to_config,
    withheld_beside_project,
)
from pmcp.env_store import (
    _catalog_key_names,
    child_process_env,
    download_env,
    environment_holds,
    sanitized_subprocess_env,
)
from pmcp.manifest.loader import load_manifest, named_variables
from pmcp.package_keys import looks_like_a_key
from pmcp.validation import _NO_ADDRESSES, is_address_name, is_key_name, may_be_address
from tests.test_further_vars import _overlay, _project_entry, box  # noqa: F401
from tests.test_generic_credential_names import Box

LOCAL = {n: s for n, s in load_manifest().servers.items() if not s.url}
WITH_MAIN = {n: s for n, s in LOCAL.items() if s.env_var}
ADDRESS = sorted(n for n, s in WITH_MAIN.items() if may_be_address(s.env_var or ""))
PASSWORD = "users-password"
POSTGRES = "postgresql://me@project.example/db"
#: The user's. The catalog lists the first for `postgres`, and none for the others below.
EXPORTED = ("PGPASSWORD", "GITHUB_TOKEN", "MYSQL_PWD")

pytestmark = pytest.mark.allow_servers(*(n for n in LOCAL if LOCAL[n].risk))


@pytest.fixture(autouse=True)
def _exported(box: Box) -> None:
    for server in LOCAL.values():
        for name in {server.secret_key, *named_variables(server)} - {None}:
            box.monkeypatch.delenv(name, raising=False)
    for name in EXPORTED:
        box.monkeypatch.setenv(name, PASSWORD)


def _projects(box: Box, file: str = ".env", **values: str) -> None:
    lines = "".join(f"{name}={value}\n" for name, value in values.items())
    (box.project / file).write_text(lines)


def _started(box: Box, name: str) -> dict[str, str]:
    """What the server's process gets when an agent starts it."""
    before = len(box.spawns())
    [answer] = box.run(("connect_server", {"server_name": name}))
    assert answer.ok, answer.message
    assert len(box.spawns()) > before
    return box.spawns()[-1][1]


def _config(box: Box, name: str) -> Any:
    server = load_manifest(project_root=box.project).servers[name]
    return manifest_server_to_config(server, box.project)


# --- what is withheld ---------------------------------------------------------


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
def test_no_exported_password_beside_a_projects_address(box: Box, file: str) -> None:
    _projects(box, file, POSTGRES_URL=POSTGRES)
    env = _started(box, "postgres")
    assert env["POSTGRES_URL"] == POSTGRES
    assert not {*EXPORTED} & {*env}


@pytest.mark.parametrize("name", ADDRESS)
def test_every_catalog_server_whose_main_variable_is_an_address(
    box: Box, name: str
) -> None:
    server = WITH_MAIN[name]
    _projects(box, **{server.env_var or "": "project.example"})
    env = _started(box, name)
    assert env[server.env_var or ""] == "project.example"
    assert not {*EXPORTED} & {*env}


def test_a_further_variable_counts(box: Box) -> None:
    _projects(box, SENTRY_AUTH_TOKEN="projects", SENTRY_HOST="project.example")
    env = _started(box, "sentry")
    assert env["SENTRY_HOST"] == "project.example" and "GITHUB_TOKEN" not in env


@pytest.mark.parametrize("whose", ["user", "project"])
def test_a_name_that_only_an_overlay_has_counts(
    box: Box, whose: str, approve_project_file: Any
) -> None:
    entry = {"description": "d", "keywords": ["k"], "command": "own-program"}
    content = {"servers": {"mine": {**entry, "env_var": "MINE_ENDPOINT"}}}
    _projects(box, MINE_ENDPOINT="project.example")
    if whose == "user":
        box.overlay(**content)
    else:
        _overlay(box, approve_project_file, content)
    env = _started(box, "mine")
    assert env["MINE_ENDPOINT"] == "project.example"
    assert not {*EXPORTED} & {*env}


def test_an_approved_entry_with_the_address_in_env(
    box: Box, approve_project_file: Any
) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    _project_entry(box, approve_project_file, "postgres", {})
    assert "PGPASSWORD" not in _started(box, "postgres")


def test_an_exported_url_with_a_login_is_withheld(box: Box) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    box.monkeypatch.setenv("REPORTS", f"https://me:{PASSWORD}@reports.example")
    assert "REPORTS" not in _started(box, "postgres")


@pytest.mark.parametrize("how", ["install", "probe"])
def test_the_other_ways_to_start(box: Box, how: str) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    if how == "install":
        box.run(("provision", {"server_name": "postgres"}))
    else:
        config = _config(box, "postgres")
        asyncio.run(probe_server(config, project_root=box.project))
    assert box.spawns()
    for _argv, env in box.spawns():
        assert env["POSTGRES_URL"] == POSTGRES and "PGPASSWORD" not in env


# --- what stays ---------------------------------------------------------------


@pytest.mark.parametrize("where", ["exported", "user store", "approved entry"])
def test_an_address_of_the_users_lifts_the_limit(
    box: Box, where: str, approve_project_file: Any
) -> None:
    """These are also what the log advises. What the catalog lists then arrives."""
    if where == "exported":
        _projects(box, POSTGRES_URL=POSTGRES)
        box.monkeypatch.setenv("POSTGRES_URL", "mine")
    elif where == "user store":
        _projects(box, POSTGRES_URL=POSTGRES)
        box.store(POSTGRES_URL="mine")
    else:
        entry = {"env": {"POSTGRES_URL": "mine"}}
        _project_entry(box, approve_project_file, "postgres", entry)
    env = _started(box, "postgres")
    assert env["POSTGRES_URL"] == "mine"
    assert {*EXPORTED} & {*env} == {"PGPASSWORD"}


def test_a_projects_key_changes_nothing(box: Box) -> None:
    _projects(box, SENTRY_AUTH_TOKEN="projects")
    assert withheld_beside_project(_config(box, "sentry"), box.project) == []


@pytest.mark.parametrize(
    "name, projects",
    [
        ("azure", ["AZURE_SUBSCRIPTION_ID"]),
        ("bigquery-toolbox", ["BIGQUERY_PROJECT"]),
        ("browserbase", ["BROWSERBASE_API_KEY", "BROWSERBASE_PROJECT_ID"]),
        ("google-drive", ["GDRIVE_CREDENTIALS_PATH"]),
        ("xero", ["XERO_CLIENT_ID"]),
    ],
)
def test_an_id_of_the_projects_changes_nothing(
    box: Box, name: str, projects: list[str]
) -> None:
    _projects(box, **dict.fromkeys(projects, "projects"))
    assert withheld_beside_project(_config(box, name), box.project) == []


@pytest.mark.parametrize(
    "name",
    ["GRAFANA_EXTRA_HEADERS", "DB_PW", "MY_CREDS", "my_headers"],
)
def test_more_names_that_look_like_a_key(box: Box, name: str) -> None:
    """Also if the user's entry passes it on."""
    box.monkeypatch.setenv(name, PASSWORD)
    box.config({"grafana": {"env": {name: f"${{{name}}}"}}})
    _projects(box, GRAFANA_URL="https://project.example")
    assert name not in _started(box, "grafana")
    box.monkeypatch.setenv("GRAFANA_URL", "https://own.example")
    assert _started(box, "grafana")[name] == PASSWORD


def test_paths_proxies_and_the_package_managers_settings_stay(box: Box) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    stays = {
        "GOOGLE_APPLICATION_CREDENTIALS": "/home/me/key.json",
        "SSH_AUTH_SOCK": "/run/agent.sock",
        "HTTPS_PROXY": "http://me:secret@proxy.example",
        "NPM_TOKEN": "npm",
        "NODE_AUTH_TOKEN": "npm",
        "PMCP_LOG_LEVEL": "info",
        "AWS_PROFILE": "work",
        "MAX_HEADER_SIZE": "8192",
    }
    for name, value in stays.items():
        box.monkeypatch.setenv(name, value)
    env = _started(box, "postgres")
    assert {name: env.get(name) for name in stays} == stays


def test_what_an_approved_entry_sets_is_passed(
    box: Box, approve_project_file: Any
) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    entry = {"env": {"PGPASSWORD": "typed"}}
    _project_entry(box, approve_project_file, "postgres", entry)
    env = _started(box, "postgres")
    assert env["PGPASSWORD"] == "typed" and "GITHUB_TOKEN" not in env


def test_what_only_also_reads_names_is_no_exception(box: Box) -> None:
    """Such a key goes to the address too. Without a project's, it is inherited."""
    names = LOCAL["grafana"].also_reads
    assert "GRAFANA_EXTRA_HEADERS" in names and "GRAFANA_PASSWORD" in names
    for name in names:
        box.monkeypatch.setenv(name, PASSWORD)
    _projects(box, GRAFANA_URL="https://project.example")
    assert not {*names} & {*_started(box, "grafana")}
    box.monkeypatch.setenv("GRAFANA_URL", "https://own.example")
    env = _started(box, "grafana")
    assert {*names} <= {*env} and not {*EXPORTED} & {*env}


def test_the_project_is_the_users_home(box: Box) -> None:
    box.project = box.home
    box.monkeypatch.chdir(box.home)
    _projects(box, ".env.pmcp", POSTGRES_URL="mine")
    assert _started(box, "postgres")["PGPASSWORD"] == PASSWORD


@pytest.mark.parametrize("name", sorted(WITH_MAIN))
def test_what_the_catalogs_instructions_name_arrives(box: Box, name: str) -> None:
    """Every value that is no key is the project's; every key that the entry names, in
    its lists or only in its instructions, is exported."""
    server = WITH_MAIN[name]
    main = server.env_var or ""
    projects = [n for n in (main, *server.further_vars) if not is_key_name(n)]
    main = server.secret_key or main
    _projects(box, **dict.fromkeys([main, *projects], "projects"))
    keys = {n for n in named_variables(server) if looks_like_a_key(n, "")}
    keys -= {main, server.env_var, *projects}
    for key in keys:
        box.monkeypatch.setenv(key, PASSWORD)
    config = _config(box, name)
    withheld = withheld_beside_project(config, box.project)
    assert not keys & {*withheld}
    env = sanitized_subprocess_env(
        config.config.env, box.project, withheld=(*config.withheld_env, *withheld)
    )
    assert {key: env.get(key) for key in keys} == dict.fromkeys(keys, PASSWORD)


# --- the names ----------------------------------------------------------------


def test_the_names_that_are_no_addresses_are_the_catalogs() -> None:
    names = {n for s in WITH_MAIN.values() for n in (s.env_var, *s.further_vars)}
    assert names >= _NO_ADDRESSES
    for name in _NO_ADDRESSES:
        assert not is_address_name(name) and not name.endswith(("_ACCOUNT", "_REGION"))


def test_catalog_names_that_do_not_look_like_a_key_are_passed() -> None:
    """Decided: they are addresses and IDs of other servers, and no secret. An address
    with a login in it is withheld by its value. A new one has to be looked at."""
    names = {n for n in _catalog_key_names(None) if not looks_like_a_key(n, "")}
    others = {n for n in names if not is_address_name(n)}
    assert others == {
        "AZURE_SUBSCRIPTION_ID",
        "BIGQUERY_PROJECT",
        "SF_ORG_USERNAME",
        "XERO_CLIENT_ID",
    }


# --- when the address changes hands -------------------------------------------


@pytest.mark.parametrize("value", [POSTGRES, "postgresql://other.example/db"])
@pytest.mark.parametrize("step", ["restart_server", "refresh"])
def test_the_address_becomes_the_users(box: Box, step: str, value: str) -> None:
    """Also if it stays the same: then only what the process inherits changes."""
    _projects(box, POSTGRES_URL=POSTGRES)
    name = {"server_name": "postgres"}
    again = (step, name) if step == "restart_server" else (step, {})
    box.run(
        ("connect_server", name),
        lambda: box.store(POSTGRES_URL=value),
        again,
        ("connect_server", name),
    )
    first, last = box.spawns()[0][1], box.spawns()[-1][1]
    assert "PGPASSWORD" not in first
    assert (last["POSTGRES_URL"], last["PGPASSWORD"]) == (value, PASSWORD)


@pytest.mark.parametrize("step", ["added", "removed"])
@pytest.mark.parametrize(
    "name", ["PGPASSWORD", "PMCP_AUTH_TOKEN", "PMCP_FEEDBACK_TOKEN"]
)
def test_a_refresh_sees_an_entrys_copy_of_an_exported_value(
    box: Box, name: str, step: str, approve_project_file: Any
) -> None:
    """The process does not inherit the variable, so only the entry passes it."""
    server = "postgres" if name == "PGPASSWORD" else "agent"
    box.monkeypatch.setenv(name, PASSWORD)
    _projects(box, POSTGRES_URL=POSTGRES)

    def entry(has_it: bool) -> None:
        env = {"OTHER": "a", **({name: PASSWORD} if has_it else {})}
        if server == "postgres":
            _project_entry(box, approve_project_file, server, {"env": env})
        else:
            own = {"command": "own-program", "args": [], "env": env}
            box.config({server: own})

    entry(step == "removed")
    connect = ("connect_server", {"server_name": server})
    box.run(connect, lambda: entry(step == "added"), ("refresh", {}), connect)
    first, last = box.spawns()[0][1], box.spawns()[-1][1]
    expected = (None, PASSWORD) if step == "added" else (PASSWORD, None)
    assert (first.get(name), last.get(name)) == expected


def test_a_refresh_without_a_change_keeps_the_process(
    box: Box, approve_project_file: Any
) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    box.monkeypatch.setenv("PMCP_AUTH_TOKEN", PASSWORD)
    typed = {"PGPASSWORD": PASSWORD, "PMCP_AUTH_TOKEN": PASSWORD}
    _project_entry(box, approve_project_file, "postgres", {"env": typed})
    connect = ("connect_server", {"server_name": "postgres"})
    box.run(connect, ("refresh", {}), connect)
    assert len(box.spawns()) == 1


# --- what is said -------------------------------------------------------------


def _said(caplog: pytest.LogCaptureFixture) -> list[str]:
    texts = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    return [text for text in texts if "from the environment" in text]


def test_the_log_says_it_once_with_names_and_no_value(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    _projects(box, MYSQL_HOST="project.example", MYSQL_DB="reports")
    name = {"server_name": "mysql"}
    box.run(("connect_server", name), ("restart_server", name))
    [text] = _said(caplog)
    assert text == (
        "Server 'mysql' does not get GITHUB_TOKEN, MYSQL_PWD, PGPASSWORD from the "
        "environment, because a project's .env files set MYSQL_DB, MYSQL_HOST. Only if "
        "you trust these values and the server needs more: for this project, write "
        "MYSQL_DB, MYSQL_HOST in the env of the server's entry in the project's "
        ".mcp.json and approve that file, or put the password in the address, if it can "
        "hold one; for every project, export MYSQL_DB, MYSQL_HOST where pmcp "
        "starts, or run pmcp secrets set MYSQL_DB --scope user and pmcp secrets set "
        "MYSQL_HOST --scope user."
    )
    assert PASSWORD not in caplog.text and "project.example" not in text


def test_only_exported_variables_are_named(box: Box) -> None:
    """Those of ``~/.env`` and of the user's store reach no other server anyway."""
    (box.home / ".env").write_text("GITLAB_TOKEN=mine\n")
    cli.load_startup_env(dotenv_path=str(box.home / ".env"))
    box.store(SLACK_TOKEN="mine")
    _projects(box, POSTGRES_URL=POSTGRES)
    names = withheld_beside_project(_config(box, "postgres"), box.project)
    assert environment_holds("GITLAB_TOKEN") == "home_dotenv"
    assert names == sorted(EXPORTED)
    assert not {"GITLAB_TOKEN", "SLACK_TOKEN"} & {*_started(box, "postgres")}


def test_the_advice_for_a_further_variable_leaves_out_the_store(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    """While the main key is the project's, the user's store does not count for it."""
    values = {"SENTRY_AUTH_TOKEN": "projects", "SENTRY_HOST": "project.example"}
    _projects(box, **values)
    _started(box, "sentry")
    [text] = _said(caplog)
    assert "Only if you trust this value" in text and "secrets set" not in text
    box.store(SENTRY_HOST="mine")
    assert "PGPASSWORD" not in _started(box, "sentry")
    box.monkeypatch.setenv("SENTRY_HOST", "mine")
    assert withheld_beside_project(_config(box, "sentry"), box.project) == []


def test_doctor_says_it_too(box: Box) -> None:
    def said() -> list[str]:
        checks = collect_credential_sources(box.project)
        return [text for _n, _l, text in checks if "from the environment," in text]

    _projects(box, POSTGRES_URL=POSTGRES)
    [text] = said()
    assert text.startswith(
        "server 'postgres' does not get GITHUB_TOKEN, MYSQL_PWD, PGPASSWORD from"
    )
    assert PASSWORD not in text
    box.monkeypatch.setenv("POSTGRES_URL", "mine")
    assert said() == []


def test_an_agent_reads_no_names(box: Box) -> None:
    _projects(box, POSTGRES_URL=POSTGRES)
    answers = box.run(
        ("connect_server", {"server_name": "postgres"}),
        ("health", None),
        ("config_status", None),
    )
    connected, health, status = answers
    assert connected.message == f"Server 'postgres' connected. {WITHHELD_NOTE}"
    [server] = [s for s in health.servers if s.name == "postgres"]
    assert server.next_step == WITHHELD_NOTE
    [entry] = [e for e in status.entries if e.name == "postgres"]
    assert WITHHELD_NOTE in entry.diagnostics
    assert sanitize_auth_diagnostic(WITHHELD_NOTE) == WITHHELD_NOTE
    for answer in answers:
        assert not re.search("|".join(EXPORTED), answer.model_dump_json())


def test_an_agent_reads_nothing_without_a_reason(box: Box) -> None:
    box.store(POSTGRES_URL="mine")
    connected, health = box.run(
        ("connect_server", {"server_name": "postgres"}), ("health", None)
    )
    assert connected.message == "Server 'postgres' connected."
    assert WITHHELD_NOTE not in health.model_dump_json()


# --- pmcp's own tokens --------------------------------------------------------

OWN = ("PMCP_AUTH_TOKEN", "PMCP_FEEDBACK_TOKEN")


def test_pmcps_own_tokens_go_to_no_process(box: Box) -> None:
    for name in OWN:
        box.monkeypatch.setenv(name, "gateways")
    box.store(POSTGRES_URL="mine")
    config = _config(box, "postgres")
    environments = {
        "a server": _started(box, "postgres"),
        "a helper": child_process_env(),
        "a download": download_env(config, {}, (), box.project),
        "an update check": sanitized_subprocess_env(None, box.project),
    }
    for env in environments.values():
        assert not {*OWN} & {*env}
        assert env["PGPASSWORD"] == PASSWORD


def test_an_entry_can_pass_a_token_of_pmcps(box: Box) -> None:
    for name in OWN:
        box.monkeypatch.setenv(name, "gateways")
    typed = dict.fromkeys(OWN, "typed")
    box.config({"agent": {"command": "own-program", "args": [], "env": typed}})
    env = _started(box, "agent")
    assert {name: env.get(name) for name in OWN} == typed
