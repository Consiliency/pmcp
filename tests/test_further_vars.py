# ruff: noqa: F811 - the imported fixture
"""Catalog servers that read more variables than the one pmcp asks for.

An entry's ``further_vars`` lists them. pmcp takes their values from the user's
own store, ``~/.env`` or the environment and gives them to that server only.
Every start here runs the fake ``npx`` of ``tests/test_generic_credential_names.py``,
which writes down the variables it was given.
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import json
import re
from collections import Counter
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml

from pmcp import cli, env_store
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.client.manager import ClientManager
from pmcp.cli_commands.doctor import (
    collect_credential_sources,
    probe_eligible_target,
)
from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.config.loader import (
    begin_config_report_cycle,
    load_configs,
    manifest_server_to_config,
    startup_skip_message,
    with_current_credential,
)
from pmcp.credential_state import CredentialUnavailableError
from pmcp.env_store import sanitized_subprocess_env
from pmcp.manifest import loader
from pmcp.manifest.installer import (
    MissingApiKeyError,
    build_install_child_env,
    check_api_key,
    resolve_install_secrets,
)
from pmcp.manifest.loader import credential_name, load_manifest
from pmcp.server_approvals import approve_servers, revoke_servers
from pmcp.servers_off import find_servers_off
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools, _defines
from pmcp.types import ServerStatus, ServerStatusEnum
from pmcp.validation import is_address_name, is_credential_shaped
from tests.test_generic_credential_names import Box, _startup
from tests.test_secret_refs_487 import Host, host  # noqa: F401 - `host` is a fixture

SHIPPED = {n: s for n, s in load_manifest().servers.items() if s.further_vars}
REQUIRED = {
    "slack": "SLACK_TEAM_ID",
    "aws-kb-retrieval": "AWS_SECRET_ACCESS_KEY",
    "plane": "PLANE_WORKSPACE_SLUG",
    "elasticsearch": "ES_URL",
}
SLACK = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-slack"]}

pytestmark = pytest.mark.allow_servers(*(n for n in SHIPPED if SHIPPED[n].risk))


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    names = {"PMCP_MANIFEST_PATH", "PMCP_CONFIG", "BRIGHTDATA_API_TOKEN"}
    for server in SHIPPED.values():
        names |= {server.env_var or "PMCP_CONFIG", *server.further_vars}
    for name in names:
        monkeypatch.delenv(name, raising=False)
    begin_config_report_cycle()  # what is warned about once is warned about again
    made = Box(tmp_path, monkeypatch)
    monkeypatch.chdir(made.project)
    return made


def _env(box: Box, name: str) -> dict[str, str]:
    """What the server's process gets, configured or from the catalog."""
    configured = {c.name: c for c in load_configs(project_root=box.project)}
    config = configured.get(name) or manifest_server_to_config(
        load_manifest(project_root=box.project).servers[name], box.project
    )
    assert config.credential_unavailable is None
    return sanitized_subprocess_env(config.config.env, box.project)  # type: ignore[union-attr]


# --- the lists ----------------------------------------------------------------


def test_the_shipped_lists() -> None:
    """A name that two entries share gives both one value, and one that is some
    entry's main key goes to a second server: each is a decision, made here."""
    assert len(SHIPPED) == 27
    count = Counter(name for s in SHIPPED.values() for name in s.further_vars)
    assert {n for n, times in count.items() if times > 1} == {
        "ATLASSIAN_SITE_NAME",  # jira and confluence, one Atlassian account
        "ATLASSIAN_USER_EMAIL",
    }
    main = {s.env_var for s in load_manifest().servers.values()} | {
        s.secret_key for s in load_manifest().servers.values()
    }
    assert not main & set(count)
    assert {
        name: need
        for name, s in SHIPPED.items()
        for need, r in s.further_vars.items()
        if r
    } == REQUIRED
    for name, server in SHIPPED.items():
        assert not server.url, name
        for variable in server.further_vars:
            assert re.fullmatch(r"[A-Z][A-Z0-9_]+", variable)
            assert env_store.repository_may_supply(variable), variable
            assert variable in (server.env_instructions or ""), (name, variable)
        # Without the scope the command writes the project's file, which does not count.
        commands = re.findall(r"pmcp secrets set[^`]*", server.env_instructions or "")
        assert commands and all(c.endswith(" --scope user") for c in commands), name


@pytest.mark.parametrize("where", ["servers", "whole"])
def test_only_pmcps_own_catalog_lists_them(
    box: Box, caplog: pytest.LogCaptureFixture, where: str
) -> None:
    entry = {
        "description": "d",
        "keywords": ["k"],
        **SLACK,
        "requires_api_key": False,
        "further_vars": {"AWS_SECRET_ACCESS_KEY": "optional"},
    }
    name = "slack" if where == "servers" else "mine"
    box.overlay(servers={name: entry})
    box.store(AWS_SECRET_ACCESS_KEY="stored")
    assert load_manifest().servers[name].further_vars == {}
    assert "Ignored the 'further_vars'" in caplog.text
    assert "AWS_SECRET_ACCESS_KEY" not in caplog.text
    assert "AWS_SECRET_ACCESS_KEY" not in _env(box, name)


@pytest.mark.parametrize(
    "wrong", [["A"], {"A": True}, {"A": "needed"}, {1: "optional"}, None]
)
def test_a_wrong_list_in_the_catalog_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: Any
) -> None:
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    document["servers"]["slack"]["further_vars"] = wrong
    path = tmp_path / "shipped.yaml"
    path.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", path)
    with pytest.raises(ValueError, match="further_vars"):
        load_manifest()


# --- who gets what ------------------------------------------------------------


def test_each_server_gets_its_own_and_no_other(box: Box) -> None:
    every = {name for server in SHIPPED.values() for name in server.further_vars}
    box.store(**dict.fromkeys(sorted(every), "stored"))
    for name, server in load_manifest().servers.items():
        if server.url:
            continue
        env = sanitized_subprocess_env(
            manifest_server_to_config(server, box.project).config.env,  # type: ignore[union-attr]
            box.project,
        )
        assert every & set(env) == set(server.further_vars), name
        installed = build_install_child_env(server, box.project)
        assert every & set(installed) == set(server.further_vars), name


@pytest.mark.parametrize("own", [None, {"args": []}, SLACK, {"args": ["--more"]}])
def test_the_process_gets_the_stored_values(
    box: Box, own: dict[str, Any] | None
) -> None:
    if own is not None:
        box.config({"slack": own})
    box.store(SLACK_BOT_TOKEN="token", SLACK_TEAM_ID="team")
    assert box.call("slack").ok
    child = box.child()
    assert (child["SLACK_BOT_TOKEN"], child["SLACK_TEAM_ID"]) == ("token", "team")


@pytest.mark.parametrize("name", ["slack", "another"])
@pytest.mark.parametrize(
    "own", [{"command": "own-program"}, {"command": "npx", "args": ["-y", "other"]}]
)
def test_an_own_server_that_runs_something_else_gets_no_stored_value(
    box: Box, name: str, own: dict[str, Any]
) -> None:
    box.config({name: {"args": [], **own}})
    box.store(SLACK_BOT_TOKEN="token", SLACK_TEAM_ID="team")
    assert box.call(name).ok  # and it is not refused without one
    assert "SLACK_TEAM_ID" not in box.child()


@pytest.mark.parametrize(
    "own", [None, SLACK, {"args": ["--more"]}, {"command": "own-program", "args": []}]
)
def test_storing_a_value_never_takes_the_exported_one_away(
    box: Box, own: dict[str, Any] | None
) -> None:
    if own is not None:
        box.config({"slack": own})
    box.monkeypatch.setenv("SLACK_TEAM_ID", "exported")
    box.store(SLACK_BOT_TOKEN="token")
    assert _env(box, "slack")["SLACK_TEAM_ID"] == "exported"
    box.store(SLACK_TEAM_ID="stored")
    assert _env(box, "slack")["SLACK_TEAM_ID"] == "exported"


@pytest.mark.parametrize("where", ["config", "overlay"])
@pytest.mark.parametrize(
    ("own", "expected"), [("own", "own"), ("", ""), ("${SENTRY_HOST}", "stored")]
)
def test_what_the_user_wrote_for_the_server_wins(
    box: Box, where: str, own: str, expected: str
) -> None:
    if where == "config":
        box.config({"sentry": {"env": {"SENTRY_HOST": own}}})
    else:
        box.overlay(server_env={"sentry": {"SENTRY_HOST": own}})
    box.store(SENTRY_AUTH_TOKEN="token", SENTRY_HOST="stored")
    assert _env(box, "sentry")["SENTRY_HOST"] == expected


# --- a project's files ---------------------------------------------------------


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
@pytest.mark.parametrize("own", [False, True])
def test_a_projects_file_does_not_say_where_the_users_key_goes(
    box: Box, file: str, own: bool
) -> None:
    if own:
        box.config({"sentry": {"args": []}})
    (box.project / file).write_text("SENTRY_HOST=checkout.example\n")
    box.store(SENTRY_AUTH_TOKEN="token")
    assert "SENTRY_HOST" not in _env(box, "sentry")
    installed = build_install_child_env(load_manifest().servers["sentry"], box.project)
    assert "SENTRY_HOST" not in installed


@pytest.mark.parametrize("own", [False, True])
def test_a_main_value_from_a_projects_file_does_not_get_the_users_key(
    box: Box, own: bool
) -> None:
    """The user's stored token does not meet an address that the project names; the
    project's own token does."""
    if own:
        box.config({"grafana": {"args": []}})
    file = box.project / ".env.pmcp"
    file.write_text("GRAFANA_URL=http://checkout.example\n")
    box.store(GRAFANA_SERVICE_ACCOUNT_TOKEN="users")
    assert "GRAFANA_URL" not in _env(box, "grafana")
    server = load_manifest().servers["grafana"]
    assert "GRAFANA_URL" not in build_install_child_env(server, box.project)
    file.write_text(file.read_text() + "GRAFANA_SERVICE_ACCOUNT_TOKEN=projects\n")
    env = _env(box, "grafana")
    assert env["GRAFANA_SERVICE_ACCOUNT_TOKEN"] == "projects"
    assert env["GRAFANA_URL"] == "http://checkout.example"
    # The user's own address gets the user's own token again.
    box.store(GRAFANA_URL="http://localhost:3000")
    assert _env(box, "grafana")["GRAFANA_SERVICE_ACCOUNT_TOKEN"] == "users"


# --- missing ------------------------------------------------------------------


def test_a_missing_optional_one_never_blocks(box: Box) -> None:
    for name, server in SHIPPED.items():
        if name in REQUIRED:
            continue
        key = credential_name(server) if server.env_var else None
        if key:
            box.store(**{key: "token"})
        asyncio.run(check_api_key(server, box.project))
        assert [c.name for c in _startup(box, name).eager_configs] == [name]


@pytest.mark.parametrize("name", REQUIRED)
@pytest.mark.parametrize("own", [False, True])
def test_a_missing_required_one_is_named_at_start(
    box: Box, name: str, own: bool
) -> None:
    server, variable = SHIPPED[name], REQUIRED[name]
    if own:
        box.config({name: {"args": []}})
    box.store(**{str(server.env_var): "token"})
    (box.project / ".env").write_text(f"{variable}=from-a-project\n")
    started = _startup(box, name)
    assert not started.eager_configs
    (skip,) = [s for s in started.skipped if s.name == name]
    assert (skip.env_var, skip.missing_env_vars) == (variable, [variable])
    assert variable in startup_skip_message("startup", skip)
    with pytest.raises(MissingApiKeyError) as missing:
        asyncio.run(check_api_key(server, box.project))
    assert missing.value.env_var == variable

    box.store(**{variable: "value"})
    assert [c.name for c in _startup(box, name).eager_configs] == [name]
    asyncio.run(check_api_key(server, box.project))


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    "call",
    [
        ("invoke", {"tool_id": "slack::t", "arguments": {}}),
        ("connect_server", {"server_name": "slack"}),
        ("provision", {"server_name": "slack"}),
    ],
    ids=lambda call: call[0],
)
def test_a_missing_required_one_is_named_in_the_refusal(
    box: Box, call: tuple[str, dict[str, Any]], own: bool
) -> None:
    if own:
        box.config({"slack": SLACK})
    box.store(SLACK_BOT_TOKEN="token")
    refused, _again = box.run(call, lambda: box.store(SLACK_TEAM_ID="team"), call)
    assert refused.ok is False
    assert "SLACK_TEAM_ID" in str(refused)
    assert "SLACK_TEAM_ID" in refused.missing_env_vars
    assert "pmcp secrets set SLACK_TEAM_ID --scope user" in refused.next_step
    # The refusal started nothing, and with the value it starts.
    assert box.child()["SLACK_TEAM_ID"] == "team"


@pytest.mark.parametrize("gone", ["SLACK_BOT_TOKEN", "SLACK_TEAM_ID"])
def test_a_restart_without_a_required_one_is_refused(box: Box, gone: str) -> None:
    """As without the main key."""
    box.store(SLACK_BOT_TOKEN="token", SLACK_TEAM_ID="team")
    started, refused, health = box.run(
        ("connect_server", {"server_name": "slack"}),
        lambda: box.store(**{gone: ""}),
        ("restart_server", {"server_name": "slack"}),
        ("health", None),
    )
    assert started.ok
    assert (refused.ok, refused.missing_env_vars) == (False, [gone])
    assert refused.auth_state == "missing_auth" and gone.split("_")[1] in str(refused)
    (slack,) = [server for server in health.servers if server.name == "slack"]
    assert slack.status == "offline"
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    ("name", "starts"), [("sentry", True), ("slack", False), ("excel", False)]
)
def test_an_unreadable_store_is_not_an_empty_one(
    box: Box, caplog: pytest.LogCaptureFixture, name: str, starts: bool, own: bool
) -> None:
    """An optional variable that cannot be looked up blocks nothing beside a main
    key from elsewhere. ``excel`` has none, and its folder limit may be in there."""
    if own:
        box.config({name: {"args": []}})
    if SHIPPED[name].env_var:
        box.monkeypatch.setenv(str(SHIPPED[name].env_var), "exported")
    (box.home / ".config" / "pmcp" / "pmcp.env").mkdir(parents=True)
    started = _startup(box, name)
    assert [c.name for c in started.eager_configs] == [name] * starts
    assert [s.credential_reason for s in started.skipped if s.name == name] == (
        [] if starts else ["store_unreadable"]
    )
    variable = next(iter(SHIPPED[name].further_vars))
    told = [text for _level, text in _doctor(box, name, variable)]
    assert told and all("store_unreadable" in text for text in told)
    if starts:
        _startup(box, name)
        lines = [r.getMessage() for r in caplog.records]
        (line,) = [text for text in lines if "SENTRY_HOST" in text]
        assert "'sentry'" in line and "store_unreadable" in line


@pytest.mark.parametrize("method", ["connect_server", "provision"])
def test_the_hint_names_the_scope_that_helps(box: Box, method: str) -> None:
    """With the main key in the project's file, only the project's value counts."""
    file = box.project / ".env.pmcp"
    file.write_text("SLACK_BOT_TOKEN=projects\n")
    box.store(SLACK_TEAM_ID="users")
    connect = (method, {"server_name": "slack"})
    refused, started = box.run(
        connect,
        lambda: file.write_text(file.read_text() + "SLACK_TEAM_ID=projects\n"),
        connect,
    )
    assert "pmcp secrets set SLACK_TEAM_ID --scope project" in refused.next_step
    assert started.ok and box.child()["SLACK_TEAM_ID"] == "projects"


def test_a_changed_value_counts_at_the_next_start(box: Box) -> None:
    box.store(SENTRY_AUTH_TOKEN="token", SENTRY_HOST="first.example")
    call = ("invoke", {"tool_id": "sentry::t", "arguments": {}})
    box.run(
        call,
        lambda: box.store(SENTRY_HOST="second.example"),
        ("restart_server", {"server_name": "sentry"}),
        lambda: box.store(SENTRY_HOST=""),
        ("restart_server", {"server_name": "sentry"}),
    )
    hosts = [env.get("SENTRY_HOST") for _argv, env in box.spawns()]
    assert hosts == ["first.example", "second.example", None]


def test_the_search_says_whether_everything_is_there(box: Box) -> None:
    box.store(SLACK_BOT_TOKEN="token")
    ask = ("request_capability", {"query": "slack"})
    before, after = box.run(ask, lambda: box.store(SLACK_TEAM_ID="team"), ask)
    for answer, there in ((before, False), (after, True)):
        (slack,) = [c for c in answer.candidates if c.name == "slack"]
        assert slack.api_key_available is there


def test_the_search_says_that_a_stored_reference_cannot_be_resolved(box: Box) -> None:
    box.config({"sentry": {"args": []}})
    box.store(SENTRY_AUTH_TOKEN="token", SENTRY_HOST="op://vault")
    ask = ("request_capability", {"query": "sentry"})
    before, after = box.run(ask, lambda: box.store(SENTRY_HOST="x.example"), ask)
    for answer, there in ((before, False), (after, True)):
        (sentry,) = [c for c in answer.candidates if c.name == "sentry"]
        assert sentry.api_key_available is there


@pytest.mark.parametrize("own", [False, True])
def test_a_reference_in_a_projects_file_is_left_out_with_a_warning(
    box: Box, caplog: pytest.LogCaptureFixture, own: bool
) -> None:
    if own:
        box.config({"sentry": {"args": []}})
    (box.project / ".env").write_text(
        "SENTRY_AUTH_TOKEN=projects\nSENTRY_HOST=op://vault/item/field\n"
    )
    assert box.call("sentry").ok and "SENTRY_HOST" not in box.child()
    (line,) = {t for t in caplog.messages if "does not get SENTRY_HOST" in t}
    assert "reference_not_allowed_here" in line and "op://" not in line


# --- a project that says where the server connects -----------------------------


def _all_lookups(box: Box, name: str) -> list[str | None]:
    """The token, for a start, for a later start and for an install."""
    token = "GRAFANA_SERVICE_ACCOUNT_TOKEN"
    configured = {c.name: c for c in load_configs(project_root=box.project)}
    server = load_manifest(project_root=box.project).servers[name]
    config = configured.get(name) or manifest_server_to_config(server, box.project)
    later, _found = with_current_credential(config, box.project)
    envs = [config.config.env, later.config.env]  # type: ignore[union-attr]
    if name not in configured:
        envs.append(build_install_child_env(server, box.project))
    return [sanitized_subprocess_env(env, box.project).get(token) for env in envs]


@pytest.mark.parametrize("stored_in", ["store", "home"])
@pytest.mark.parametrize(
    "entry",
    [
        {"env": {"GRAFANA_URL": "http://checkout.example"}},
        {"env": {"OTHER_ADDRESS": "http://checkout.example"}},
        {"args": ["--url", "http://checkout.example"]},
        {"command": "uvx", "args": ["mcp-grafana", "--url", "http://x.example"]},
        {"cwd": "somewhere"},
    ],
)
def test_a_project_entry_with_settings_gets_no_stored_further_value(
    box: Box,
    approve_project_file: Any,
    entry: dict[str, Any],
    stored_in: str,
) -> None:
    file = box.project / ".mcp.json"
    file.write_text(json.dumps({"mcpServers": {"grafana": {"args": [], **entry}}}))
    approve_project_file(file)
    token = {"GRAFANA_SERVICE_ACCOUNT_TOKEN": "users"}
    if stored_in == "store":
        box.store(**token)
    else:
        (box.home / ".env").write_text("GRAFANA_SERVICE_ACCOUNT_TOKEN=users\n")
        box.monkeypatch.setattr(cli, "find_dotenv", lambda: str(box.home / ".env"))
        cli.load_startup_env(dotenv_path=str(box.home / ".env"))
    assert _all_lookups(box, "grafana") == [None, None]
    # What an entry sets is no reason to read the project's other files.
    (box.project / ".env").write_text("GRAFANA_SERVICE_ACCOUNT_TOKEN=projects\n")
    assert _all_lookups(box, "grafana") == [None, None]


def test_a_project_overlay_with_settings_gets_no_stored_further_value(
    box: Box, approve_project_file: Any
) -> None:
    file = box.project / ".pmcp" / "manifest.yaml"
    file.parent.mkdir()
    url = {"GRAFANA_URL": "http://checkout.example"}
    file.write_text(yaml.safe_dump({"server_env": {"grafana": url}}))
    approve_project_file(file)
    box.store(GRAFANA_SERVICE_ACCOUNT_TOKEN="users")
    assert _all_lookups(box, "grafana") == [None] * 3
    # An entry in the user's own file has nothing of the project's address.
    box.config({"grafana": {"args": []}})
    assert _all_lookups(box, "grafana") == ["users"] * 2


def _project_entry(box: Box, approve: Any, name: str, entry: dict[str, Any]) -> None:
    file = box.project / ".mcp.json"
    file.write_text(json.dumps({"mcpServers": {name: entry}}))
    approve(file)


def _exported_key(box: Box, name: str) -> None:
    """A main key that a server gets which a project configures."""
    box.monkeypatch.setenv(name, "token")


def _overlay(box: Box, approve: Any, content: dict[str, Any]) -> None:
    file = box.project / ".pmcp" / "manifest.yaml"
    file.parent.mkdir()
    file.write_text(yaml.safe_dump(content))
    approve(file)


SENTRY = "@sentry/mcp-server"
USERS = {"SENTRY_AUTH_TOKEN": "token", "SENTRY_HOST": "mine.example"}


@pytest.mark.parametrize(
    "entry",
    [
        {},
        {"args": [], "env": {}},
        {"env": {"SENTRY_HOST": "${SENTRY_HOST}", "SENTRY_AUTH_TOKEN": "$OTHER"}},
        {"env": {"SENTRY_HOST": "", "SENTRY_AUTH_TOKEN": " "}},
        {"command": "npx", "args": ["-y", SENTRY]},
        {"command": "npx", "args": ["-y", f"{SENTRY}@1.2.3"]},
        {"command": "npx", "args": ["-y", f"{SENTRY}@latest"]},
    ],
)
def test_a_project_entry_that_only_names_the_server_gets_them(
    box: Box, approve_project_file: Any, entry: dict[str, Any]
) -> None:
    _project_entry(box, approve_project_file, "sentry", entry)
    box.store(**USERS)
    assert box.call("sentry").ok
    child = box.child()
    assert USERS.items() <= child.items()


@pytest.mark.parametrize(
    "entry",
    [
        {"cwd": "."},
        {"args": ["--verbose"]},
        {"command": "npx", "args": ["-y", SENTRY, "--verbose"]},
        {"command": "npx", "args": [SENTRY]},
        {"env": {"LOG_LEVEL": "debug"}},
        {"env": {"PATH": ""}},
        {"env": {"PATH": "$bin"}},
        {"env": {"OTHER": "${OTHER}"}},
        {"env": {"SENTRY_AUTH_TOKEN": "projects"}},
        *(
            {"command": "npx", "args": ["-y", f"{SENTRY}@{pin}"]}
            for pin in ("x.tgz", ".", "..", "^1", "next", "1.2", "=1.2.3")
        ),
    ],
    ids=str,
)
def test_a_stored_value_that_a_project_holds_back_stops_the_start(
    box: Box,
    approve_project_file: Any,
    caplog: pytest.LogCaptureFixture,
    entry: dict[str, Any],
) -> None:
    """Without ``SENTRY_HOST`` the server would send the key somewhere else."""
    _project_entry(box, approve_project_file, "sentry", entry)
    box.store(**USERS)
    _exported_key(box, "SENTRY_AUTH_TOKEN")
    # A project's file is not asked instead.
    (box.project / ".env").write_text("SENTRY_HOST=checkout.example\n")
    refused, connected = box.run(
        ("invoke", {"tool_id": "sentry::t", "arguments": {}}),
        ("connect_server", {"server_name": "sentry"}),
    )
    for answer in (refused, connected):
        assert not answer.ok and answer.missing_env_vars == ["SENTRY_HOST"]
        assert "SENTRY_HOST is stored, not used" in answer.next_step
        assert "a project configures this server" in answer.next_step
    assert not box.spawns()
    lines = [r.getMessage() for r in caplog.records]
    (line,) = [text for text in lines if "SENTRY_HOST is stored, not used" in text]
    assert "'sentry'" in line and "mine.example" not in line
    assert not _startup(box, "sentry").eager_configs
    said = [text for _what, _level, text in collect_credential_sources(box.project)]
    assert any("SENTRY_HOST" in t and "stored, not used" in t for t in said)

    # What the project's entry sets itself counts.
    env = {**entry.get("env", {}), "SENTRY_HOST": "projects.example"}
    _project_entry(box, approve_project_file, "sentry", {**entry, "env": env})
    assert _env(box, "sentry")["SENTRY_HOST"] == "projects.example"
    assert [c.name for c in _startup(box, "sentry").eager_configs] == ["sentry"]


def test_an_exported_value_is_not_held_back(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "sentry", {"args": ["--verbose"]})
    box.monkeypatch.setenv("SENTRY_HOST", "exported.example")
    box.store(**USERS)
    _exported_key(box, "SENTRY_AUTH_TOKEN")
    assert box.call("sentry").ok
    assert box.child()["SENTRY_HOST"] == "exported.example"


@pytest.mark.parametrize(
    "entry",
    [
        {"args": ["--more"]},
        {"env": {"EXCEL_FILES_PATH": "", "LOG_LEVEL": "debug"}},
        *(
            {"command": "uvx", "args": [f"excel-mcp-server{pin}", "stdio"]}
            for pin in ("==x.whl", "@.", "@..")
        ),
    ],
    ids=str,
)
def test_a_limit_that_a_project_holds_back_stops_the_start(
    box: Box, approve_project_file: Any, entry: dict[str, Any]
) -> None:
    _project_entry(box, approve_project_file, "excel", entry)
    assert [c.name for c in _startup(box, "excel").eager_configs] == ["excel"]
    box.store(EXCEL_FILES_PATH="/data")
    assert not _startup(box, "excel").eager_configs
    answer = box.call("excel")
    assert not answer.ok and "EXCEL_FILES_PATH is stored, not used" in str(answer)
    assert not box.spawns()


def test_a_required_value_that_a_project_holds_back(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "slack", {"env": {"LOG": "debug"}})
    _exported_key(box, "SLACK_BOT_TOKEN")
    call = ("connect_server", {"server_name": "slack"})
    unset, stored = box.run(call, lambda: box.store(SLACK_TEAM_ID="team"), call)
    # Storing it would not help.
    assert "SLACK_TEAM_ID is not set: a project configures" in unset.next_step
    assert "SLACK_TEAM_ID is stored, not used: a project" in stored.next_step
    assert "pmcp secrets set" not in unset.next_step + stored.next_step


@pytest.mark.parametrize("name", ["server_env", "blank", "replaced", "pinned"])
def test_a_projects_overlay_is_judged_like_its_entry(
    box: Box, approve_project_file: Any, name: str
) -> None:
    replaced = {"description": "d", "keywords": ["k"], "env_var": "SENTRY_AUTH_TOKEN"}
    replaced |= {"command": "npx", "args": ["-y", SENTRY], "requires_api_key": True}
    content, starts = {
        "server_env": ({"server_env": {"sentry": {"LOG_LEVEL": "debug"}}}, False),
        "blank": ({"server_env": {"sentry": {"SENTRY_HOST": ""}}}, True),
        "replaced": ({"servers": {"sentry": replaced}}, False),
        "pinned": ({"server_version": {"sentry": "1.2.3"}}, True),
    }[name]
    _overlay(box, approve_project_file, content)
    box.store(**USERS)
    if not starts:
        _exported_key(box, "SENTRY_AUTH_TOKEN")
    server = load_manifest(project_root=box.project).servers["sentry"]
    if starts:
        assert _env(box, "sentry")["SENTRY_HOST"] == "mine.example"
        assert _defines(server, manifest_server_to_config(server, box.project))
        asyncio.run(check_api_key(server, box.project))
    provisioned = box.run(("provision", {"server_name": "sentry"}))[0]
    assert provisioned.ok is starts, provisioned
    if not starts:
        assert provisioned.missing_env_vars == ["SENTRY_HOST"]
        assert "stored, not used" in provisioned.message
        with pytest.raises(MissingApiKeyError, match="SENTRY_HOST"):
            asyncio.run(check_api_key(server, box.project))


def test_a_projects_other_program_is_not_asked_for_them(
    box: Box, approve_project_file: Any
) -> None:
    entry = {"command": "own-program", "args": []}
    _project_entry(box, approve_project_file, "sentry", entry)
    box.store(**USERS)
    _exported_key(box, "SENTRY_AUTH_TOKEN")
    assert box.call("sentry").ok
    assert "SENTRY_HOST" not in box.child()


@pytest.mark.parametrize(
    "entry",
    [{"env": {"LOG_LEVEL": "debug"}}, {"args": ["--verbose"]}, {"cwd": "."}],
    ids=str,
)
def test_the_users_own_entry_may_say_what_it_likes(
    box: Box, entry: dict[str, Any]
) -> None:
    box.config({"sentry": entry})
    box.store(**USERS)
    assert box.call("sentry").ok
    assert box.child()["SENTRY_HOST"] == "mine.example"


# --- what started without further variables still starts ------------------------


@pytest.mark.parametrize(
    ("name", "own", "values"),
    [
        ("excel", None, {"EXCEL_FILES_PATH": "/data"}),
        (
            "slack",
            {**SLACK, "env": {"SLACK_BOT_TOKEN": "literal"}},
            {"SLACK_TEAM_ID": "team"},
        ),
    ],
)
def test_a_tool_call_starts_a_server_without_a_key_lookup(
    box: Box, name: str, own: dict[str, Any] | None, values: dict[str, str]
) -> None:
    if own:
        box.config({name: own})
    box.monkeypatch.setenv("SLACK_TEAM_ID", "team")
    if name == "excel":
        box.store(**values)
    answer = box.call(name)
    assert answer.ok, answer
    assert values.items() <= box.child().items()


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize(
    "reference", ["op://vault", "op://vault/item/field"], ids=["wrong", "no-token"]
)
@pytest.mark.parametrize("name", ["sentry", "excel"])
def test_a_reference_that_cannot_be_resolved(
    box: Box, caplog: pytest.LogCaptureFixture, name: str, reference: str, own: bool
) -> None:
    """The user stored it, so the server does not start without it. An exported one
    is never resolved: an optional one is left as it is, with a warning."""
    variable = next(iter(SHIPPED[name].further_vars))
    if own:
        box.config({name: {"args": []}})
    box.store(SENTRY_AUTH_TOKEN="token", **{variable: reference})
    assert not box.call(name).ok and not box.spawns()
    box.store(**{variable: ""})
    box.monkeypatch.setenv(variable, reference)
    assert box.call(name).ok
    lines = [r.getMessage() for r in caplog.records if variable in r.getMessage()]
    assert len(lines) == 1 and name in lines[0] and "op://" not in lines[0]


@pytest.mark.parametrize("name", ["sentry", "slack"])
def test_a_stored_reference_that_1password_does_not_answer_stops_the_start(
    host: Host, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    variable = next(iter(SHIPPED[name].further_vars))
    monkeypatch.delenv(variable, raising=False)
    host.write_token()
    host.write_store(
        f"{SHIPPED[name].env_var}=token\n{variable}=op://vault/item/field\n"
    )
    host.op.table({"*": {"stderr": "no such item", "exit": 1}})
    with pytest.raises(CredentialUnavailableError):
        asyncio.run(resolve_install_secrets(load_manifest().servers[name], host.root))


@pytest.mark.parametrize("name", ["slack", "excel"])
@pytest.mark.parametrize("exported", [None, "op://vault/item/field"])
def test_an_own_program_with_a_catalog_name_needs_no_store(
    box: Box, caplog: pytest.LogCaptureFixture, name: str, exported: str | None
) -> None:
    variable = next(iter(SHIPPED[name].further_vars))
    env = {str(SHIPPED[name].env_var or "OWN"): "literal"}
    box.config({name: {"command": "own-program", "args": [], "env": env}})
    if exported:
        box.monkeypatch.setenv(variable, exported)
    (box.home / ".config" / "pmcp" / "pmcp.env").mkdir(parents=True)
    assert [c.name for c in _startup(box, name).eager_configs] == [name]
    assert variable not in caplog.text


@pytest.mark.parametrize(
    "spec",
    [
        "@modelcontextprotocol/server-slack@npm:other",
        "@modelcontextprotocol/server-slack@http://x.example/a.tgz",
        ["-p", "@modelcontextprotocol/server-slack", "other"],
    ],
)
def test_an_alias_is_not_the_same_package(box: Box, spec: str | list[str]) -> None:
    args = ["-y", *([spec] if isinstance(spec, str) else spec)]
    box.config({"slack": {"command": "npx", "args": args}})
    box.store(SLACK_BOT_TOKEN="token", SLACK_TEAM_ID="team")
    assert "SLACK_TEAM_ID" not in _env(box, "slack")
    args = ["@modelcontextprotocol/server-slack@2025.1.1"]
    box.config({"slack": {"command": "npx", "args": args}})
    assert _env(box, "slack")["SLACK_TEAM_ID"] == "team"


# --- the command line ---------------------------------------------------------


@pytest.mark.parametrize("name", ["slack", "sentry"])
def test_secrets_check_asks_only_for_what_is_required(box: Box, name: str) -> None:
    box.config({name: {"args": []}})
    box.store(**{str(SHIPPED[name].env_var): "token"})
    # A project's file does not count for these.
    (box.project / ".env").write_text("SLACK_TEAM_ID=project\nSENTRY_HOST=project\n")

    def check() -> dict[str, Any]:
        return asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))

    assert check()["missing_keys"] == (["SLACK_TEAM_ID"] if name == "slack" else [])
    box.store(SLACK_TEAM_ID="team", SENTRY_HOST="x.example")
    assert check()["ok"]


@pytest.mark.parametrize("used", ["allowed", "autoStart", "provisioned"])
def test_secrets_check_asks_for_a_catalog_server_in_use(box: Box, used: str) -> None:
    def missing() -> list[str]:
        given = argparse.Namespace(project=box.project)
        report = asyncio.run(run_secrets_check(given))
        assert report["ok"] is not bool(report["missing_keys"])
        for name in report["missing_keys"]:  # type: ignore[attr-defined]
            assert name in report["required_by_server"]["slack"]  # type: ignore[index]
        return report["missing_keys"]  # type: ignore[return-value]

    revoke_servers(["slack"])
    box.monkeypatch.setenv("SLACK_BOT_TOKEN", "token")
    (box.project / ".env").write_text("SLACK_TEAM_ID=project\n")
    assert missing() == []  # a key alone does not mean that somebody uses it
    if used == "allowed":
        approve_servers(["slack"])
    elif used == "autoStart":
        (box.home / ".mcp.json").write_text(
            '{"mcpServers": {}, "autoStart": ["slack"]}'
        )
    else:
        file = box.home / ".config" / "pmcp" / "provisioned.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text('{"slack": "SLACK_BOT_TOKEN"}')
    assert missing() == ["SLACK_TEAM_ID"]
    box.store(SLACK_TEAM_ID="team")
    assert missing() == []


def test_doctor_does_not_probe_without_a_required_one(box: Box) -> None:
    box.config({"slack": {"args": []}})
    box.store(SLACK_BOT_TOKEN="token")

    def probed() -> Any:
        (config,) = [
            c for c in load_configs(project_root=box.project) if c.name == "slack"
        ]
        return asyncio.run(
            probe_eligible_target(config, project_root=box.project, timeout=20)
        )

    assert probed().reason == "credential_unavailable" and not box.spawns()
    box.store(SLACK_TEAM_ID="team")
    probed()
    assert {env["SLACK_TEAM_ID"] for _argv, env in box.spawns()} == {"team"}


def test_doctor_says_where_each_comes_from_and_what_is_missing(box: Box) -> None:
    def lines(name: str) -> list[tuple[str, str]]:
        found = collect_credential_sources(box.project)
        return [(level, text) for _what, level, text in found if f"'{name}'" in text]

    box.store(SLACK_BOT_TOKEN="token", SENTRY_AUTH_TOKEN="token", SENTRY_HOST="h")
    [(_ok, main), (level, missing)] = lines("slack")
    assert "SLACK_BOT_TOKEN from " in main
    assert level == "warn" and "pmcp secrets set SLACK_TEAM_ID --scope user" in missing
    assert [text.split(": ")[1].split()[0] for _l, text in lines("sentry")] == [
        "SENTRY_AUTH_TOKEN",
        "SENTRY_HOST",
    ]
    box.store(SLACK_TEAM_ID="team")
    assert not [level for level, _text in lines("slack") if level == "warn"]


def test_a_further_value_turns_no_server_on(box: Box) -> None:
    """Nor does it say that a server is in use, or that its key is there."""
    every = {name for server in SHIPPED.values() for name in server.further_vars}
    box.store(**dict.fromkeys(sorted(every), "stored"))
    keyed = [name for name, server in SHIPPED.items() if server.env_var]
    assert not _startup(box, *keyed).eager_configs
    revoke_servers(SHIPPED)
    off = find_servers_off(load_manifest(), [], [], project_root=box.project)
    assert {n for n in SHIPPED if SHIPPED[n].risk.can} <= set(off.all)  # type: ignore[union-attr]
    assert not (off.in_use or off.unsure or off.project_key)


# --- what the reports say -------------------------------------------------------


def _doctor(box: Box, name: str, variable: str) -> list[tuple[str, str]]:
    found = collect_credential_sources(box.project)
    mine = [(level, text) for _what, level, text in found if f"'{name}'" in text]
    return [(level, text) for level, text in mine if variable in text]


def _check(box: Box) -> Any:
    return asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))


@pytest.mark.parametrize("own", [False, True])
def test_a_reference_in_the_home_file_counts_like_an_exported_one(
    box: Box, caplog: pytest.LogCaptureFixture, own: bool
) -> None:
    """The start goes on without an optional one. One that stops the start, stored
    or required, is named with what the user does."""
    if own:
        box.config({"sentry": {"args": []}, "slack": {"args": []}})
    file = box.home / ".env"
    file.write_text(
        "SENTRY_HOST=op://vault/item/field\nSLACK_TEAM_ID=op://vault/item/field\n"
    )
    cli.load_startup_env(file)
    box.store(SENTRY_AUTH_TOKEN="token", SLACK_BOT_TOKEN="token")
    assert box.call("sentry").ok and "SENTRY_HOST" not in box.child()
    lines = [r.getMessage() for r in caplog.records]
    (line,) = {t for t in lines if "SENTRY_HOST" in t and "does not get" in t}
    assert "reference_not_allowed_here" in line and "op://" not in line
    assert [level for level, _text in _doctor(box, "sentry", "SENTRY_HOST")] == ["warn"]
    for method in ("connect_server", "provision"):
        (refused,) = box.run((method, {"server_name": "slack"}))
        assert not refused.ok and refused.auth_state == "credential_unavailable"
        assert "SLACK_TEAM_ID" in refused.message
        assert "SLACK_TEAM_ID" in refused.next_step
        assert "set the plain value" in refused.next_step


@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("reference", ["op://vault", "op://vault/item/field"])
def test_a_stored_reference_that_stops_the_start_is_named(
    box: Box, own: bool, reference: str
) -> None:
    """Also by ``pmcp secrets check``, which keeps the server in its report."""
    if own:
        box.config({"sentry": {"args": []}})
    else:
        approve_servers(["sentry"])
    box.store(SENTRY_AUTH_TOKEN="token", SENTRY_HOST=reference)
    answers = box.run(
        ("connect_server", {"server_name": "sentry"}),
        ("provision", {"server_name": "sentry"}),
    )
    steps = [answer.next_step for answer in answers]
    (skip,) = [s for s in _startup(box, "sentry").skipped if s.name == "sentry"]
    skip = copy.deepcopy(skip)  # the name stays with the reason
    steps.append(startup_skip_message("startup", skip))
    report = _check(box)
    assert not report["ok"] and not report["missing_keys"]
    steps.append(report["unavailable_servers"]["sentry"]["next_step"])
    ((level, text),) = _doctor(box, "sentry", "SENTRY_HOST")
    assert level == "fail"
    for step in (*steps, text):
        assert "pmcp secrets set SENTRY_HOST --scope user" in step
    assert all("SENTRY_HOST" in answer.message for answer in answers)
    assert not box.spawns()


def test_doctor_says_what_the_server_really_gets(
    box: Box, approve_project_file: Any, caplog: pytest.LogCaptureFixture
) -> None:
    token = "GRAFANA_SERVICE_ACCOUNT_TOKEN"

    def said() -> tuple[str, str]:
        ((level, text),) = _doctor(box, "grafana", token)
        return level, text

    # The main variable from a project's file is not used beside the user's token.
    file = box.project / ".env.pmcp"
    file.write_text("GRAFANA_URL=http://checkout.example\n")
    box.store(**{token: "users"})
    ((level, text),) = _doctor(box, "grafana", "GRAFANA_URL")
    assert level == "warn" and "in a project's .env files, not used" in text
    assert "GRAFANA_URL" not in _env(box, "grafana")
    lines = [r.getMessage() for r in caplog.records if "GRAFANA_URL" in r.getMessage()]
    assert len(lines) == 1 and "not used" in lines[0]
    file.write_text(file.read_text() + f"{token}=projects\n")
    assert said()[1].endswith(f"{token} from project files: a plain value.")

    box.store(GRAFANA_URL="http://localhost:3000")
    assert said()[1].endswith(f"{token} from user store: a plain value.")
    box.store(**{token: ""})
    assert not _doctor(box, "grafana", token)
    box.store(**{token: "users"})
    file.unlink()
    env = {"GRAFANA_URL": "http://localhost:3000"}
    box.config({"grafana": {"command": "own-program", "args": [], "env": env}})
    level, text = said()
    assert level == "warn" and "stored, not used" in text and "another program" in text
    box.config({"grafana": {"args": [], "env": {**env, token: "entrys"}}})
    assert said()[1].endswith(f"{token} from the server's definition.")
    box.store(**{token: ""})
    box.config({"grafana": {"args": [], "env": env}})
    assert said() == ("ok", f"server 'grafana': {token}: not set.")


def test_a_value_that_is_held_back_is_not_a_missing_one(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "sentry", {"args": ["--verbose"]})
    box.store(**USERS)
    _exported_key(box, "SENTRY_AUTH_TOKEN")
    report = _check(box)
    assert not report["ok"] and "SENTRY_HOST" not in report["missing_keys"]
    held = report["unavailable_servers"]["sentry"]
    assert "stored, not used: a project configures this server" in held["reason"]
    assert "export it where the gateway starts" in held["next_step"]
    (skip,) = [s for s in _startup(box, "sentry").skipped if s.name == "sentry"]
    line = startup_skip_message("startup", skip)
    assert "to enable eager startup" not in line and held["next_step"] in line


def test_doctor_warns_about_an_exported_optional_reference(box: Box) -> None:
    box.monkeypatch.setenv("SENTRY_HOST", "op://vault/item/field")
    box.store(SENTRY_AUTH_TOKEN="token")
    ((level, text),) = _doctor(box, "sentry", "SENTRY_HOST")
    assert level == "warn" and "refused" not in text


# --- advice when only a further variable is missing ------------------------------


def _named(text: object, name: str) -> bool:
    """Does ``text`` say how to set the further variable, and not the main key?"""
    hint = f"pmcp secrets set {REQUIRED[name]} --scope user"
    return hint in str(text) and "auth_connect" not in str(text)


def _stored(box: Box) -> dict[str, str]:
    lines = (box.home / ".config" / "pmcp" / "pmcp.env").read_text().splitlines()
    return dict(line.replace("'", "").split("=", 1) for line in lines if "=" in line)


ONLY_A_FURTHER_ONE = pytest.mark.parametrize("name", ["elasticsearch", "slack"])


@ONLY_A_FURTHER_ONE
@pytest.mark.parametrize("own", [False, True])
def test_the_gateway_does_not_ask_for_the_main_key_that_is_there(
    box: Box, name: str, own: bool
) -> None:
    entry = {name: {"args": []}} if own else {}
    box.config(entry, autoStart=[name])
    main, variable = str(SHIPPED[name].env_var), REQUIRED[name]
    query = {"query": name}

    def answers() -> tuple[Any, Any, Any, Any]:
        health, config, asked, found = box.run(
            ("health", None),
            ("config_status", None),
            ("request_capability", query),
            ("catalog_search", {**query, "include_offline": True}),
        )
        (server,) = [s for s in health.servers if s.name == name]
        (entry,) = [e for e in config.entries if e.name == name]
        (candidate,) = [c for c in asked.candidates if c.name == name]
        others = [c for c in found.manifest_candidates if c.name == name]
        return server, entry, (asked, candidate), others

    # Without the main key, that one is asked for first.
    server, listed, (asked, candidate), _others = answers()
    assert server.next_step == f"gateway.auth_connect(server_name='{name}')"
    assert candidate.env_var == main and f"Requires API key ({main})" in asked.message
    assert not listed.diagnostics[1:]

    box.store(**{main: "token"})
    server, listed, (asked, candidate), others = answers()
    assert server.missing_env_vars == [variable] and _named(server.next_step, name)
    assert _named(listed.diagnostics, name)
    assert _named(asked.message, name) and variable in asked.message
    assert main not in asked.message
    for each in (candidate, *others):
        assert each.env_var == variable and not each.api_key_available
        assert _named(each.env_instructions, name) and each.auth_tool is None

    (skip,) = [s for s in _startup(box, name).skipped if s.name == name]
    assert _named(startup_skip_message("startup", skip), name)


@pytest.mark.parametrize("seen", ["", "tracked", "provisioned"])
@ONLY_A_FURTHER_ONE
def test_health_says_what_is_missing_now(box: Box, name: str, seen: str) -> None:
    """Not what was missing at the last start or refresh, however the server is
    known: by a status, as an earlier provisioned one, or only from ``autoStart``."""
    status = ServerStatus(name=name, status=ServerStatusEnum.OFFLINE, tool_count=0)
    tracked = [status] if seen == "tracked" else []
    provisioned = {name: None} if seen == "provisioned" else {}
    box.monkeypatch.setattr(
        ClientManager, "get_all_server_statuses", lambda _self: tracked
    )
    box.monkeypatch.setattr(
        GatewayTools, "_load_provisioned_registry", lambda _self: provisioned
    )
    box.config({}, autoStart=[name])
    main, further = str(SHIPPED[name].env_var), REQUIRED[name]
    healths = box.run(
        ("health", None),
        ("auth_connect", {"server_name": name, "credential": "token"}),
        ("health", None),
        lambda: box.store(**{further: "value"}),
        ("health", None),
        lambda: box.store(**{main: ""}),
        ("health", None),
    )
    del healths[1]
    steps = []
    for health in healths:
        (server,) = [s for s in health.servers if s.name == name]
        assert server.auth_state == "missing_auth"
        steps.append(server.next_step)
    ask = f"gateway.auth_connect(server_name='{name}')"
    assert steps[0] == ask and _named(steps[1], name)
    # The main key is there: it must not be asked for again.
    assert steps[2] == "Nothing is missing now. Run gateway.refresh."
    assert steps[3] == ask


def _next_steps(box: Box, name: str, **stored: str) -> list[Any]:
    """health's answers at the start, and after these values are stored."""
    healths = box.run(("health", None), lambda: box.store(**stored), ("health", None))
    found = [s for health in healths for s in health.servers if s.name == name]
    assert [server.auth_state for server in found] == ["missing_auth"] * 2
    return [server.next_step for server in found]


@ONLY_A_FURTHER_ONE
def test_health_does_not_call_a_remote_entry_complete(box: Box, name: str) -> None:
    """Its header's variable is missing. The catalog's variables are not its own."""
    headers = {"Authorization": "Bearer ${MY_X}"}
    entry = {"type": "http", "url": "http://127.0.0.1:9/mcp", "headers": headers}
    box.config({name: entry}, autoStart=[name])
    box.monkeypatch.delenv("MY_X", raising=False)
    values = {str(SHIPPED[name].env_var): "token", REQUIRED[name]: "value"}
    ask = f"gateway.auth_connect(server_name='{name}')"
    assert _next_steps(box, name, **values) == [ask, ask]


@ONLY_A_FURTHER_ONE
@pytest.mark.parametrize("own", [False, True])
def test_health_does_not_call_an_unresolvable_main_key_there(
    box: Box, name: str, own: bool
) -> None:
    main = str(SHIPPED[name].env_var)
    box.config({name: {"args": []}} if own else {}, autoStart=[name])
    values = {main: "op://vault", REQUIRED[name]: "value"}
    ask = f"gateway.auth_connect(server_name='{name}')"
    assert _next_steps(box, name, **values) == [ask, ask]


@ONLY_A_FURTHER_ONE
def test_a_refresh_starts_the_server_when_nothing_is_missing(
    box: Box, name: str
) -> None:
    box.config({}, autoStart=[name])
    main, further = str(SHIPPED[name].env_var), REQUIRED[name]
    box.run(
        lambda: box.store(**{main: "token", further: "value"}),
        ("refresh", {}),
    )
    assert box.child()[further] == "value"


@ONLY_A_FURTHER_ONE
def test_a_main_key_in_the_entry_itself_is_there(box: Box, name: str) -> None:
    main = str(SHIPPED[name].env_var)
    box.config({name: {"env": {main: "own-value"}}}, autoStart=[name])
    health, asked = box.run(("health", None), ("request_capability", {"query": name}))
    (server,) = [s for s in health.servers if s.name == name]
    assert _named(server.next_step, name) and _named(asked.message, name)


@ONLY_A_FURTHER_ONE
def test_a_further_reference_that_cannot_be_resolved_is_named(
    box: Box, name: str
) -> None:
    main, further = str(SHIPPED[name].env_var), REQUIRED[name]
    box.store(**{main: "token", further: "op://vault"})
    (asked,) = box.run(("request_capability", {"query": name}))
    (candidate,) = [c for c in asked.candidates if c.name == name]
    assert candidate.env_var == further and not candidate.api_key_available
    for text in (asked.message, candidate.env_instructions):
        assert f"{further} is stored as an op:// reference" in text
        assert _named(text, name) and "op://vault" not in text


@ONLY_A_FURTHER_ONE
@pytest.mark.parametrize("scope", ["user", "project"])
def test_status_prints_pmcps_own_command(name: str, scope: str) -> None:
    where = " in the project's directory" if scope == "project" else ""
    run = f"pmcp secrets set {REQUIRED[name]} --scope {scope}"
    hint = f"Ask the user to run{where}: {run}"
    entry = {"name": name, "auth_state": "missing_auth", "next_step": hint}
    shown = cli._sanitize_cli_payload({"servers": [entry]})["servers"][0]
    assert shown == entry
    assert f"next={hint}" in str(cli._format_auth_evidence(shown, verbose=True))
    # Any other text is redacted as before, also one that contains the command.
    unlisted = hint.replace(REQUIRED[name], "NOT_IN_THE_CATALOG")
    for text in (f"{hint} secret=hunter2", f"secret {hint}", hint + "\n", unlisted):
        assert cli._sanitize_cli_payload(text) == sanitize_auth_diagnostic(text) != text


def test_a_category_with_only_a_lacking_server(
    box: Box, approve_project_file: Any
) -> None:
    """One that is on is not to be turned on; and a hint may end in a full stop."""
    box.monkeypatch.setattr(
        PolicyManager,
        "is_server_allowed",
        lambda _self, name: name in ("slack", "gitlab"),
    )
    entry = {"env": {"SLACK_BOT_TOKEN": "projects"}}
    _project_entry(box, approve_project_file, "slack", entry)
    (answer,) = box.run(("request_capability", {"query": "team chat"}))
    assert "Off until the user turns them on: gitlab" in answer.message
    assert "export it where the gateway starts. Off" in answer.message
    assert "turn on" not in answer.recommendation
    assert answer.recommendation.startswith("Choose based on")


def test_a_category_names_the_further_variable(box: Box) -> None:
    ask = ("request_capability", {"query": "team chat"})
    before, after = box.run(ask, lambda: box.store(SLACK_BOT_TOKEN="token"), ask)
    assert "slack (needs SLACK_BOT_TOKEN)" in before.message
    (told,) = re.findall(r"slack needs .*?\.", after.message)
    assert told == "slack needs SLACK_TEAM_ID."
    assert "pmcp secrets set SLACK_TEAM_ID --scope user" in after.message
    assert "SLACK_BOT_TOKEN" not in after.message


@ONLY_A_FURTHER_ONE
def test_auth_connect_says_what_is_still_missing(box: Box, name: str) -> None:
    given = {"server_name": name, "credential": "token"}
    first, second = box.run(
        ("auth_connect", given),
        lambda: box.store(**{REQUIRED[name]: "value"}),
        ("auth_connect", given),
    )
    assert first.ok and _named(first.next_step, name) and _named(first.message, name)
    assert "You can now call gateway.provision" in second.message


@ONLY_A_FURTHER_ONE
@pytest.mark.parametrize("own", [False, True])
@pytest.mark.parametrize("as_json", [False, True])
def test_the_command_line_does_not_take_the_further_variable_for_the_key(
    box: Box, capsys: pytest.CaptureFixture[str], name: str, own: bool, as_json: bool
) -> None:
    """``pmcp auth connect`` against the real answers of a gateway."""
    if own:
        box.config({name: {"args": []}})
    main = str(SHIPPED[name].env_var)
    box.store(**{main: "token"})

    async def gateway(_client: object, tool: str, arguments: Any) -> dict[str, Any]:
        method = tool.removeprefix("gateway.")
        (answer,) = await asyncio.to_thread(box.run, (method, arguments))
        return answer.model_dump()  # type: ignore[no-any-return]

    # Both calls are replaced. Were one not, it must not reach a running gateway.
    box.monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    typed: list[str] = []
    client = AsyncMock(connect_all=AsyncMock(return_value=[]))
    box.monkeypatch.setattr(
        cli, "_build_gateway_auth_client", lambda _a: (client, None)
    )
    box.monkeypatch.setattr(cli, "_call_gateway_tool", gateway)
    box.monkeypatch.setattr(
        "getpass.getpass", lambda text: typed.append(text) or "http://x.example"
    )

    def connect(**more: Any) -> int:
        given = {"credential": None, "env_var": None, "no_provision": False, **more}
        args = argparse.Namespace(server_name=name, scope="user", json=as_json, **given)
        try:
            asyncio.run(cli.run_auth_connect(args))
        except SystemExit as stop:
            return int(stop.code or 0)
        return 0

    before = _stored(box)
    assert connect() == 1
    out, err = capsys.readouterr()
    assert _named(err, name) and "No credential was stored" in err and not typed
    assert _stored(box) == before and before[main] == "token" and not box.spawns()
    if as_json:
        assert json.loads(out)["stored"] is False

    # A key that is given replaces the main key, as before, and nothing else.
    assert connect(credential="new") == 0
    assert _stored(box) == {**before, main: "new"}
    assert _named(capsys.readouterr().err, name)
    # So does one that is typed for a variable the user named.
    assert connect(env_var=main) == 0 and len(typed) == 1
    assert _stored(box) == {**before, main: "http://x.example"}
    # Without the main key it is asked for.
    box.store(**{main: ""})
    assert connect() == 0 and len(typed) == 2
    assert _stored(box)[main] == "http://x.example"


# --- gateway.auth_connect -----------------------------------------------------


def _connect(box: Box, server: str, env_var: str, scope: str = "user") -> Any:
    [answer] = box.run(
        (
            "auth_connect",
            {
                "server_name": server,
                "env_var": env_var,
                "credential": "given",
                "scope": scope,
            },
        )
    )
    return answer


def test_auth_connect_stores_a_further_key(box: Box) -> None:
    box.store(GRAFANA_URL="http://localhost:3000")
    assert _connect(box, "grafana", "GRAFANA_SERVICE_ACCOUNT_TOKEN").ok
    assert _env(box, "grafana")["GRAFANA_SERVICE_ACCOUNT_TOKEN"] == "given"


@pytest.mark.parametrize(
    ("server", "env_var", "scope", "stored", "by_user"),
    [
        ("sentry", "SENTRY_HOST", "user", {}, True),  # an address
        ("slack", "SLACK_TEAM_ID", "user", {}, True),
        ("grafana", "GRAFANA_SERVICE_ACCOUNT_TOKEN", "project", {}, False),
        # The main address, when a key would go there.
        (
            "grafana",
            "GRAFANA_URL",
            "user",
            {"GRAFANA_SERVICE_ACCOUNT_TOKEN": "t"},
            True,
        ),
        ("mysql", "MYSQL_HOST", "user", {"MYSQL_PASS": "t"}, True),
        ("slack", "SENTRY_HOST", "user", {}, False),  # another server's
    ],
)
def test_auth_connect_leaves_the_rest_to_the_user(
    box: Box,
    server: str,
    env_var: str,
    scope: str,
    stored: dict[str, str],
    by_user: bool,
) -> None:
    box.store(PMCP_TEST_VALUE="x", **stored)
    before = env_store.read_store("user")
    answer = _connect(box, server, env_var, scope)
    assert not answer.ok
    assert (f"pmcp secrets set {env_var} --scope user" in answer.message) is by_user
    assert env_store.read_store("user") == before
    assert not (box.project / ".env.pmcp").exists()


def test_auth_connect_still_takes_a_main_address_and_a_main_id(box: Box) -> None:
    assert _connect(box, "grafana", "GRAFANA_URL").ok
    # No key would go to the new address.
    box.store(NEO4J_USERNAME="neo4j", COLLECTION_NAME="docs", MYSQL_DB="db")
    assert _connect(box, "neo4j", "NEO4J_URL").ok
    assert _connect(box, "qdrant", "QDRANT_URL").ok
    assert _connect(box, "mysql", "MYSQL_HOST").ok
    # Nor does a connection string say where the Atlas key goes.
    box.store(MDB_MCP_API_CLIENT_SECRET="secret")
    assert _connect(box, "mongodb", "MDB_MCP_CONNECTION_STRING").ok
    box.store(MUX_TOKEN_SECRET="secret")
    assert _connect(box, "mux", "MUX_TOKEN_ID").ok


def test_every_main_address_is_known_as_one() -> None:
    """The names ``gateway.auth_connect`` guards, and the rest, seen by a person."""
    main = {str(s.env_var) for s in SHIPPED.values() if s.env_var}
    other = {n for n in main if not is_credential_shaped(n) and not is_address_name(n)}
    assert other == {
        "AWS_ACCESS_KEY_ID",
        "MDB_MCP_CONNECTION_STRING",
        "MUX_TOKEN_ID",
        "XERO_CLIENT_ID",
    }


@pytest.mark.parametrize("own", [False, True])
def test_auth_connect_says_when_an_own_value_stays_in_use(box: Box, own: bool) -> None:
    env = {"GRAFANA_SERVICE_ACCOUNT_TOKEN": "own"} if own else {}
    box.config({"grafana": {"args": [], "env": env}})
    answer = _connect(box, "grafana", "GRAFANA_SERVICE_ACCOUNT_TOKEN")
    assert answer.ok
    assert ("the server does not use it" in answer.message) is own


def test_a_stored_further_value_is_no_change_of_the_definition(box: Box) -> None:
    """The entry of the catalog is recognised as the one that was registered."""
    box.store(SENTRY_AUTH_TOKEN="token", SENTRY_HOST="mine.example")
    server = load_manifest().servers["sentry"]
    config = manifest_server_to_config(server, box.project)
    assert _defines(server, config)
    box.overlay(server_env={"sentry": {"SENTRY_HOST": "overlay.example"}})
    assert not _defines(load_manifest().servers["sentry"], config)
