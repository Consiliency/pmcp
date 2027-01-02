# ruff: noqa: F811 - the imported fixture
"""``"A": "${A}"`` in the ``env`` of a local server: the exported variable ``A``.

A server of the catalog gets a key only with the line
(``tests/test_exported_keys_of_catalog_servers.py``). Every other limit on what a
server inherits holds. Any other ``${...}`` is text. The programs are the fake ones of
``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import re
from typing import Any

import pytest

from pmcp import cli
from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.client.probe import probe_server
from pmcp.config.loader import load_configs, manifest_server_to_config
from pmcp.env_store import (
    PMCPS_OWN_TOKENS,
    download_env,
    passes_exported,
    sanitized_subprocess_env,
)
from pmcp.manifest import installer
from pmcp.manifest.loader import load_manifest
from pmcp.project_file_listing import list_project_file
from pmcp.secret_refs import OP_CONTROL_NAMES
from tests.test_further_vars import _overlay, _project_entry, box  # noqa: F401
from tests.test_generic_credential_names import Box

VALUE = "users-password"
LINE = {"PGPASSWORD": "${PGPASSWORD}"}
TEXT = LINE["PGPASSWORD"]
POSTGRES = "postgresql://me@project.example/db"
CONNECT = ("connect_server", {"server_name": "mine"})
RESTART = ("restart_server", {"server_name": "mine"})
REFRESH = ("refresh", {})

pytestmark = pytest.mark.allow_servers("postgres")


@pytest.fixture(autouse=True)
def _exported(box: Box) -> None:
    for name in ("GITHUB_TOKEN", "OTHER", "NEW", "OPENAI_API_KEY"):
        box.monkeypatch.delenv(name, raising=False)
    box.monkeypatch.setenv("PGPASSWORD", VALUE)


def _own(**env: str) -> dict[str, Any]:
    return {"command": "own-program", "args": [], "env": env}


def _started(box: Box, name: str = "mine", *more: Any) -> dict[str, str]:
    """What the server's last process gets."""
    for answer in box.run(("connect_server", {"server_name": name}), *more):
        assert getattr(answer, "ok", False), answer
    return box.spawns()[-1][1]


def _said(caplog: pytest.LogCaptureFixture) -> list[str]:
    texts = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    return [text for text in texts if "its env has" in text or "as it is" in text]


# --- it is filled, at every start, and only there -------------------------------


@pytest.mark.parametrize("where", ["config", "overlay", "overlay's own server"])
def test_the_process_gets_the_exported_variable(box: Box, where: str) -> None:
    box.store(POSTGRES_URL="mine")
    name = "postgres"
    if where == "config":
        box.config({name: {"env": LINE}})
    elif where == "overlay":
        box.overlay(server_env={name: LINE})
    else:
        name = "mine"
        entry = {"description": "d", "keywords": ["k"], "command": "own-program"}
        box.overlay(servers={name: {**entry, "extra_env": LINE}})
    assert _started(box, name)["PGPASSWORD"] == VALUE


@pytest.mark.parametrize("again", [RESTART, REFRESH])
def test_a_later_start_gets_it_too(box: Box, again: Any) -> None:
    box.config({"mine": _own(**LINE)})
    steps: list[Any] = [again]
    if again is REFRESH:
        steps = [lambda: box.config({"mine": _own(**LINE, OTHER="a")}), again]
    env = _started(box, "mine", *steps, CONNECT)
    assert len(box.spawns()) == 2 and env["PGPASSWORD"] == VALUE


def test_an_install_gets_it(box: Box) -> None:
    box.overlay(server_env={"postgres": LINE})
    box.store(POSTGRES_URL="mine")
    box.run(("provision", {"server_name": "postgres"}))
    assert box.spawns()
    assert {env.get("PGPASSWORD") for _argv, env in box.spawns()} == {VALUE}
    server = load_manifest(project_root=box.project).servers["postgres"]
    env = installer.build_install_child_env(server, box.project)
    assert env["PGPASSWORD"] == VALUE


def test_a_probe_gets_it(box: Box) -> None:
    box.config({"mine": _own(**LINE)})
    [config] = load_configs(project_root=box.project)
    asyncio.run(probe_server(config, project_root=box.project))
    assert box.spawns()[-1][1]["PGPASSWORD"] == VALUE


def test_a_download_gets_the_settings_of_the_package_managers_only(box: Box) -> None:
    """Nor does it get a copy of the key under another name."""
    box.monkeypatch.setenv("NPM_TOKEN", "npm-login")
    box.monkeypatch.setenv("COPY", VALUE)
    box.config({"mine": _own(**LINE, NPM_TOKEN="${NPM_TOKEN}")})
    [config] = load_configs(project_root=box.project)
    env = download_env(config, {}, (), box.project)
    assert env["NPM_TOKEN"] == "npm-login"
    assert not {"PGPASSWORD", "COPY"} & {*env}


def test_the_value_is_nowhere_but_in_the_process(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    box.config({"mine": _own(**LINE)})
    file = box.home / ".mcp.json"
    before = file.read_bytes()
    answers = box.run(
        CONNECT, REFRESH, RESTART, ("health", None), ("config_status", None)
    )
    assert box.spawns()[-1][1]["PGPASSWORD"] == VALUE
    assert VALUE not in "".join(a.model_dump_json() for a in answers)
    assert VALUE not in caplog.text and file.read_bytes() == before
    [config] = load_configs(project_root=box.project)
    assert config.config.env == LINE  # type: ignore[union-attr]


# --- which text is meant --------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "${OTHER}",
        "${PGPASSWORD:-x}",
        "$PGPASSWORD",
        " ${PGPASSWORD}",
        "x${PGPASSWORD}",
        "${PGPASSWORD}${PGPASSWORD}",
        "${pgpassword}",
    ],
)
def test_any_other_text_is_passed_as_it_is_written(
    box: Box, text: str, caplog: pytest.LogCaptureFixture
) -> None:
    box.monkeypatch.setenv("OTHER", "other")
    box.config({"mine": _own(PGPASSWORD=text)})
    assert _started(box, "mine", RESTART)["PGPASSWORD"] == text
    said = [
        "Server 'mine' gets the env value of PGPASSWORD as it is written: pmcp fills "
        'in only "PGPASSWORD": "${PGPASSWORD}", a variable\'s own name as the whole '
        "value."
    ]
    assert _said(caplog) == ([] if text == "$PGPASSWORD" else said)


@pytest.mark.parametrize("value", ["pa$$word", "${", "a${}b", "{x}"])
def test_a_written_value_is_no_reason_for_a_line_in_the_log(
    box: Box, value: str, caplog: pytest.LogCaptureFixture
) -> None:
    box.config({"mine": _own(PGPASSWORD=value)})
    assert _started(box)["PGPASSWORD"] == value
    assert not _said(caplog)


@pytest.mark.parametrize(
    "name", sorted([*PMCPS_OWN_TOKENS, *OP_CONTROL_NAMES, "OP_SESSION_x"])
)
def test_what_is_never_filled(
    box: Box, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    text = f"${{{name}}}"
    box.monkeypatch.setenv(name, "gateways")
    assert not passes_exported(name, text)
    box.config({"mine": _own(**{name: text})})
    assert _started(box)[name] == text
    [said] = _said(caplog)
    assert f"{name} is for pmcp alone" in said and "gateways" not in caplog.text


@pytest.mark.parametrize("name", ["PATH", "HOME", "NODE_OPTIONS", "PYTHONPATH"])
def test_what_every_process_has_stays_as_it_is(
    box: Box, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Also where it decides which code a program loads: each process has it from the
    user, and the line changes nothing."""
    if name not in os.environ:
        box.monkeypatch.setenv(name, "")
    box.config({"mine": _own(**{name: f"${{{name}}}"})})
    with_it = _started(box)
    box.config({"mine": _own()})
    assert with_it[name] == _started(box)[name] == os.environ[name]
    assert not _said(caplog)


# --- only what is exported ------------------------------------------------------


@pytest.mark.parametrize("where", ["nowhere", "store", "~/.env", ".env", ".env.pmcp"])
def test_what_is_not_exported_is_left_out_and_named_once(
    box: Box, where: str, caplog: pytest.LogCaptureFixture
) -> None:
    box.config({"mine": _own(NEW="${NEW}")})
    if where == "store":
        box.store(NEW=VALUE)
        cli.load_startup_env()
    elif where == "~/.env":
        (box.home / ".env").write_text(f"NEW={VALUE}\n")
        cli.load_startup_env(dotenv_path=str(box.home / ".env"))
    elif where != "nowhere":
        (box.project / where).write_text(f"NEW={VALUE}\n")
    assert "NEW" not in _started(box, "mine", RESTART)
    steps = "Export it there"
    if where == "store":  # exported only, it would still not get it
        steps += (
            " and remove it from your pmcp store, because a stored key goes only to "
            "the server it is for; or write the value in the env"
        )
    assert _said(caplog) == [
        'Server \'mine\' does not get NEW: its env has "NEW": "${NEW}", and NEW is not '
        f"exported where pmcp starts. {steps}."
    ]


def test_an_exported_name_that_is_also_stored_goes_to_its_own_server_only(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    """As without the line: a stored name is taken out of every other process."""
    box.monkeypatch.setenv("NEW", VALUE)
    box.store(NEW="stored")
    box.config({"mine": _own(NEW="${NEW}")})
    assert "NEW" not in _started(box)
    [text] = _said(caplog)
    assert "NEW is also in your pmcp store" in text


def test_an_exported_empty_value_is_passed(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.monkeypatch.setenv("NEW", "")
    box.config({"mine": _own(NEW="${NEW}")})
    assert _started(box)["NEW"] == "" and not _said(caplog)


# --- the limits hold ------------------------------------------------------------


@pytest.mark.parametrize("whose", ["user's entry", "user's overlay", "project's"])
def test_no_exported_key_beside_a_projects_address(
    box: Box, whose: str, approve_project_file: Any, caplog: pytest.LogCaptureFixture
) -> None:
    (box.project / ".env").write_text(f"POSTGRES_URL={POSTGRES}\n")
    lines = {**LINE, "OTHER": "${OTHER}"}
    box.monkeypatch.setenv("OTHER", "no key")
    if whose == "user's entry":
        box.config({"postgres": {"env": lines}})
    elif whose == "user's overlay":
        box.overlay(server_env={"postgres": lines})
    else:
        _project_entry(box, approve_project_file, "postgres", {"env": lines})
    env = _started(box, "postgres")
    assert env["POSTGRES_URL"] == POSTGRES
    assert "PGPASSWORD" not in env and env["OTHER"] == "no key"
    assert re.search(r"does not get [\w, ]*\bPGPASSWORD\b[\w, ]* from", caplog.text)
    assert not _said(caplog)
    box.monkeypatch.setenv("POSTGRES_URL", "mine")
    assert _started(box, "postgres")["PGPASSWORD"] == VALUE


@pytest.mark.allow_servers("grafana")
@pytest.mark.parametrize("name", ["GRAFANA_EXTRA_HEADERS", "DB_PW", "MY_CREDS"])
def test_the_names_that_count_as_a_key_since_8_2(
    box: Box, name: str, caplog: pytest.LogCaptureFixture
) -> None:
    box.monkeypatch.setenv(name, VALUE)
    (box.project / ".env").write_text("GRAFANA_URL=https://project.example\n")
    box.config({"grafana": {"env": {name: f"${{{name}}}"}}})
    assert name not in _started(box, "grafana")
    assert re.search(rf"does not get [\w, ]*\b{name}\b[\w, ]* from", caplog.text)
    assert not _said(caplog)
    report = _checked(box)
    assert name in report["missing_keys"]
    note = report["env_notes"]["grafana"][name]
    assert f"does not get {name} from the environment, because a project's" in note
    box.monkeypatch.setenv("GRAFANA_URL", "https://own.example")
    assert _started(box, "grafana")[name] == VALUE
    report = _checked(box)
    assert name not in report["missing_keys"] and report["env_notes"] == {}
    line = {name: f"${{{name}}}"}
    assert name not in sanitized_subprocess_env(line, box.project, found=True)


def test_a_probe_keeps_the_key_from_a_projects_address_too(box: Box) -> None:
    (box.project / ".env").write_text(f"POSTGRES_URL={POSTGRES}\n")
    box.config({"postgres": {"env": LINE}})
    [config] = load_configs(project_root=box.project)
    asyncio.run(probe_server(config, project_root=box.project))
    assert "PGPASSWORD" not in box.spawns()[-1][1]


def test_a_server_that_an_agent_registered_gets_no_key(box: Box) -> None:
    box.monkeypatch.setenv("OTHER", "no key")
    lines = {**LINE, "OTHER": "${OTHER}"}
    env = sanitized_subprocess_env(lines, box.project, found=True)
    assert "PGPASSWORD" not in env and env["OTHER"] == "no key"


@pytest.mark.parametrize("name", ["PGPASSWORD", "OTHER"])
@pytest.mark.parametrize("limit", ["none", "found", "withheld", "stored"])
def test_the_line_lifts_no_other_limit(box: Box, name: str, limit: str) -> None:
    """Only the one for the servers of the catalog, in ``withheld_keys``."""
    box.monkeypatch.setenv("OTHER", "no key")
    if limit == "stored":
        box.store(**{name: "stored"})
    how: dict[str, Any] = {"found": limit == "found"}
    how["withheld"] = (name,) if limit == "withheld" else ()
    line = {name: f"${{{name}}}"}
    with_it = sanitized_subprocess_env(line, box.project, **how)
    assert with_it == sanitized_subprocess_env(None, box.project, **how)


# --- the variables that pmcp looks up -------------------------------------------


@pytest.mark.parametrize("name", ["SENTRY_AUTH_TOKEN", "SENTRY_HOST"])
@pytest.mark.parametrize("line", [True, False])
@pytest.mark.parametrize("exported", [True, False])
def test_a_catalog_servers_own_variables_are_looked_up_as_without_the_line(
    box: Box, name: str, line: bool, exported: bool, caplog: pytest.LogCaptureFixture
) -> None:
    box.store(SENTRY_AUTH_TOKEN="stored", SENTRY_HOST="stored.example")
    expected = {"SENTRY_AUTH_TOKEN": "stored", "SENTRY_HOST": "stored.example"}[name]
    if exported:
        expected = "exported"
        box.monkeypatch.setenv(name, expected)
    box.config({"sentry": {"env": {name: f"${{{name}}}"} if line else {}}})
    assert _started(box, "sentry")[name] == expected
    assert not _said(caplog)


@pytest.mark.allow_servers("square")
def test_a_generic_name_is_still_not_taken_from_the_environment(box: Box) -> None:
    """``ACCESS_TOKEN`` may be another service's: only the specific name counts."""
    box.monkeypatch.setenv("ACCESS_TOKEN", "somebody-elses")
    box.store(SQUARE_ACCESS_TOKEN="stored")
    box.config({"square": {"env": {"ACCESS_TOKEN": "${ACCESS_TOKEN}"}}})
    assert _started(box, "square")["ACCESS_TOKEN"] == "stored"


def test_the_log_does_not_call_a_servers_key_missing_by_its_other_name(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.store(BRIGHTDATA_API_TOKEN="stored")
    line = {"BRIGHTDATA_API_TOKEN": "${BRIGHTDATA_API_TOKEN}"}
    box.config({"brightdata": {"env": line}})
    env = _started(box, "brightdata")
    assert env["API_TOKEN"] == "stored" and "BRIGHTDATA_API_TOKEN" not in env
    assert not _said(caplog)


# --- a project's files ----------------------------------------------------------


@pytest.mark.parametrize("file", [".mcp.json", ".pmcp/manifest.yaml"])
def test_an_approved_file_may_use_it_and_the_approval_shows_it(
    box: Box, file: str, approve_project_file: Any
) -> None:
    env = {**LINE, "OTHER": "${PGPASSWORD}", "MODE": "a"}
    if file == ".mcp.json":
        _project_entry(box, approve_project_file, "mine", _own(**env))
    else:
        entry = {"description": "d", "keywords": ["k"], "command": "own-program"}
        servers = {"mine": {**entry, "extra_env": env}}
        _overlay(box, approve_project_file, {"servers": servers})
    path = box.project / file
    lines = list_project_file(path.read_bytes(), path)
    assert "    gets your own exported PGPASSWORD" in lines
    assert {"    sets OTHER, MODE", "    sets MODE, OTHER"} & {*lines}
    assert VALUE not in "".join(lines)
    assert _started(box)["PGPASSWORD"] == VALUE


def test_an_unapproved_file_does_nothing(box: Box) -> None:
    _project_entry(box, lambda _file: None, "mine", _own(**LINE))
    [answer] = box.run(CONNECT)
    assert not getattr(answer, "ok", False) and box.spawns() == []


def test_the_approval_shows_a_looked_up_variable_as_before(box: Box) -> None:
    box.store(SENTRY_AUTH_TOKEN="stored")
    line = {"SENTRY_AUTH_TOKEN": "${SENTRY_AUTH_TOKEN}"}
    _project_entry(box, lambda _file: None, "sentry", {"env": line})
    path = box.project / ".mcp.json"
    lines = "\n".join(list_project_file(path.read_bytes(), path))
    assert "your own exported" not in lines and "sets SENTRY_AUTH_TOKEN" in lines


# --- refresh --------------------------------------------------------------------


@pytest.mark.parametrize("limited", [True, False])
def test_a_refresh_without_a_change_keeps_the_process(box: Box, limited: bool) -> None:
    name = "postgres" if limited else "mine"
    (box.project / ".env").write_text(f"POSTGRES_URL={POSTGRES}\n")
    box.config({name: {"env": LINE} if limited else _own(**LINE)})
    _started(box, name, REFRESH, ("connect_server", {"server_name": name}))
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("before, after", [(TEXT, "typed"), ("typed", TEXT)])
def test_a_refresh_sees_a_changed_line(box: Box, before: str, after: str) -> None:
    box.config({"mine": _own(PGPASSWORD=before)})
    change = lambda: box.config({"mine": _own(PGPASSWORD=after)})  # noqa: E731
    _started(box, "mine", change, REFRESH, CONNECT)
    values = [env["PGPASSWORD"] for _argv, env in box.spawns()]
    assert values == [VALUE if text == TEXT else text for text in (before, after)]


def test_a_refresh_sees_the_line_that_replaces_a_copy_of_the_value(
    box: Box, approve_project_file: Any
) -> None:
    """Beside a project's address, the copy is passed and the line is not."""
    (box.project / ".env").write_text(f"POSTGRES_URL={POSTGRES}\n")

    def entry(env: dict[str, str]) -> None:
        _project_entry(box, approve_project_file, "postgres", {"env": env})

    entry({"PGPASSWORD": VALUE})
    connect = ("connect_server", {"server_name": "postgres"})
    _started(box, "postgres", lambda: entry(LINE), REFRESH, connect)
    assert [e.get("PGPASSWORD") for _argv, e in box.spawns()] == [VALUE, None]


# --- pmcp secrets check ---------------------------------------------------------


def _checked(box: Box) -> dict[str, Any]:
    arguments = argparse.Namespace(project=box.project, config=None)
    return dict(asyncio.run(run_secrets_check(arguments)))


@pytest.mark.parametrize("exported", [True, False])
@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("where", ["config", "overlay"])
def test_secrets_check_counts_only_what_the_line_passes_on(
    box: Box, exported: bool, stored: bool, where: str
) -> None:
    name = "mine"
    if where == "config":
        box.config({name: _own(NEW="${NEW}")})
    else:
        name = "postgres"
        box.overlay(server_env={name: {"NEW": "${NEW}"}})
        box.store(POSTGRES_URL="mine")
    if exported:
        box.monkeypatch.setenv("NEW", VALUE)
    if stored:
        box.store(NEW="stored")
    report = _checked(box)
    gets = exported and not stored
    assert "NEW" in report["required_by_server"][name]
    assert "NEW" in report["required_keys"]
    assert report["ok"] is gets
    assert report["missing_keys"] == ([] if gets else ["NEW"])
    assert ("NEW" in report["available_keys"]) is gets
    notes = report["env_notes"]
    if gets:
        assert notes == {}
    else:
        say = "Remove it there" if exported else "Export it there"
        assert say in notes[name]["NEW"]
        both = "Export it there and remove it from your pmcp store"
        assert (both in notes[name]["NEW"]) is (stored and not exported)
    assert VALUE not in str(report)


@pytest.mark.parametrize("stored", [False, True])
@pytest.mark.parametrize("where", ["config", "overlay"])
def test_secrets_check_does_not_count_a_key_beside_a_projects_address(
    box: Box, where: str, stored: bool
) -> None:
    (box.project / ".env").write_text(f"POSTGRES_URL={POSTGRES}\n")
    if where == "config":
        box.config({"postgres": {"env": LINE}})
    else:
        box.overlay(server_env={"postgres": LINE})
        box.config({"postgres": {}})
    if stored:
        box.store(PGPASSWORD="stored")
    report = _checked(box)
    assert report["ok"] is False and report["missing_keys"] == ["PGPASSWORD"]
    assert "PGPASSWORD" not in report["available_keys"]
    note = report["env_notes"]["postgres"]["PGPASSWORD"]
    assert "does not get PGPASSWORD from the environment, because a project's" in note
    assert ("Remove it there" in note) is stored
    assert VALUE not in str(report) and POSTGRES not in str(report)
    assert "PGPASSWORD" not in _started(box, "postgres")
    # With an address of the user's own, the line passes it on.
    if not stored:
        box.monkeypatch.setenv("POSTGRES_URL", "mine")
        report = _checked(box)
        assert report["ok"] is True and report["env_notes"] == {}


def test_secrets_check_does_not_ask_for_a_variable_that_is_not_filled_in(
    box: Box,
) -> None:
    """Stored, ``OTHER`` would reach no other server any more, nor this one."""
    box.store(TOKEN="stored")
    box.config({"mine": _own(TOKEN="${OTHER}", ADDRESS="https://${OTHER}/x")})
    report = _checked(box)
    assert report["required_keys"] == report["missing_keys"] == ["TOKEN"]
    assert {*report["env_notes"]["mine"]} == {"TOKEN", "ADDRESS"}
    assert "pmcp fills in only" in report["env_notes"]["mine"]["TOKEN"]


@pytest.mark.parametrize("name, listed", [("PGPASSWORD", []), ("NEW", ["NEW"])])
def test_an_empty_value_that_keeps_an_exported_variable_away_is_not_missing(
    box: Box, name: str, listed: list[str]
) -> None:
    """What MIGRATING.md advises."""
    box.config({"mine": _own(**{name: ""})})
    report = _checked(box)
    assert report["missing_keys"] == listed
    assert {*report["env_notes"].get("mine", {})} == {*listed}
    if listed:
        note = report["env_notes"]["mine"][name]
        assert note.startswith('gets NEW empty: its env has "NEW": "", and NEW is not')
        assert "nothing is missing" in note
    assert _started(box)[name] == ""


def test_an_empty_value_of_a_stored_variable_is_reported_as_before(box: Box) -> None:
    box.store(NEW="stored")
    box.config({"mine": _own(NEW="")})
    report = _checked(box)
    assert report["ok"] is True and report["env_notes"] == {}


def test_an_empty_value_for_a_key_that_pmcp_looks_up_has_no_such_note(box: Box) -> None:
    box.config({"brave-search": {"env": {"BRAVE_API_KEY": ""}}})
    report = _checked(box)
    assert report["missing_keys"] == ["BRAVE_API_KEY"] and report["env_notes"] == {}


@pytest.mark.parametrize("name, missing", [("MY_OPTIONS", False), ("MY_KEY", True)])
@pytest.mark.parametrize("stored", [False, True])
def test_an_exported_empty_setting_is_there_and_an_empty_key_is_not(
    box: Box, name: str, missing: bool, stored: bool
) -> None:
    box.monkeypatch.setenv(name, "")
    box.config({"mine": _own(**{name: f"${{{name}}}"})})
    if stored:  # then the server does not get it
        box.store(**{name: "stored"})
    report = _checked(box)
    assert report["required_by_server"]["mine"] == [name]
    missing = missing or stored
    assert report["ok"] is not missing
    assert report["missing_keys"] == ([name] if missing else [])
    assert (name in report["available_keys"]) is not missing
    assert ("mine" in report["env_notes"]) is stored
    assert _started(box).get(name) == (None if stored else "")


def test_an_empty_setting_is_missing_for_a_server_that_needs_it(box: Box) -> None:
    """For ``postgres`` it is the address."""
    box.monkeypatch.setenv("POSTGRES_URL", "")
    line = {"POSTGRES_URL": "${POSTGRES_URL}"}
    box.config({"mine": _own(**line)})
    assert _checked(box)["ok"] is True
    args = ["-y", "@modelcontextprotocol/server-postgres"]
    postgres = {"command": "npx", "args": args}
    box.config({"mine": _own(**line), "postgres": postgres})
    report = _checked(box)
    assert report["ok"] is False and report["missing_keys"] == ["POSTGRES_URL"]


def test_a_config_from_the_catalog_keeps_the_text(box: Box) -> None:
    box.overlay(server_env={"postgres": LINE})
    box.store(POSTGRES_URL="mine")
    server = load_manifest(project_root=box.project).servers["postgres"]
    config = manifest_server_to_config(server, box.project)
    assert config.config.env["PGPASSWORD"] == TEXT  # type: ignore[union-attr,index]
