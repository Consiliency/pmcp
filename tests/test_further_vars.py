"""Catalog servers that read more variables than the one pmcp asks for.

An entry's ``further_vars`` lists them. pmcp takes their values from the user's
own store, ``~/.env`` or the environment and gives them to that server only.
Every start here runs the fake ``npx`` of ``tests/test_generic_credential_names.py``,
which writes down the variables it was given.
"""

from __future__ import annotations

import argparse
import asyncio
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp import env_store
from pmcp.cli_commands.doctor import collect_credential_sources
from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    startup_skip_message,
)
from pmcp.env_store import sanitized_subprocess_env
from pmcp.manifest import loader
from pmcp.manifest.installer import (
    MissingApiKeyError,
    build_install_child_env,
    check_api_key,
)
from pmcp.manifest.loader import credential_name, load_manifest
from pmcp.server_approvals import revoke_servers
from pmcp.servers_off import find_servers_off
from tests.test_generic_credential_names import Box, _startup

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
    """The user's stored token is not for an address that the project names; the
    project's own token is."""
    if own:
        box.config({"grafana": {"args": []}})
    file = box.project / ".env.pmcp"
    file.write_text("GRAFANA_URL=http://checkout.example\n")
    box.store(GRAFANA_SERVICE_ACCOUNT_TOKEN="users")
    assert "GRAFANA_SERVICE_ACCOUNT_TOKEN" not in _env(box, "grafana")
    server = load_manifest().servers["grafana"]
    installed = build_install_child_env(server, box.project)
    assert "GRAFANA_SERVICE_ACCOUNT_TOKEN" not in installed
    file.write_text(file.read_text() + "GRAFANA_SERVICE_ACCOUNT_TOKEN=projects\n")
    assert _env(box, "grafana")["GRAFANA_SERVICE_ACCOUNT_TOKEN"] == "projects"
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
    if call[0] != "provision":  # that one gives the entry's instructions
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
    box: Box, name: str, starts: bool, own: bool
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


def test_the_hint_names_the_scope_that_helps(box: Box) -> None:
    """With the main key in the project's file, only the project's value counts."""
    file = box.project / ".env.pmcp"
    file.write_text("SLACK_BOT_TOKEN=projects\n")
    box.store(SLACK_TEAM_ID="users")
    connect = ("connect_server", {"server_name": "slack"})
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
    box.store(MUX_TOKEN_SECRET="secret")
    assert _connect(box, "mux", "MUX_TOKEN_ID").ok
