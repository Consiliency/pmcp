# ruff: noqa: F811 - the imported fixture
"""A project that configures a server gives it a key of its own.

If a project's ``.mcp.json`` or manifest overlay says more about a local server
than its name, its key is one that is exported or in the project's own ``.env``
files. One that the user stored, or set in their own overlay, is not used, and every
answer says so, with the command that stores one for the project. ``pmcp trust
approve`` shows this before the approval. The programs are the fake ones of
``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shlex
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
import yaml

from pmcp import cli, trust_store
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.cli_commands.doctor import (
    collect_credential_diagnostics,
    collect_credential_sources,
    probe_eligible_target,
)
from pmcp.config.loader import (
    load_configs,
    load_enabled_auto_start,
    manifest_server_to_config,
    startup_skip_message,
    with_current_credential,
)
from pmcp.credential_state import PROJECT_CONFIGURED, CredentialUnavailableError
from pmcp.manifest.installer import build_install_child_env, check_api_key
from pmcp.manifest.loader import load_manifest, shipped_servers
from pmcp.project_consent import read_and_gate
from pmcp.project_file_listing import list_project_file
from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers
from tests.test_further_vars import (  # noqa: F401 - `box` is a fixture
    _check,
    _overlay,
    _project_entry,
    _stored,
    box,
)
from tests.test_generic_credential_names import Box, _startup

GITHUB = "GITHUB_PERSONAL_ACCESS_TOKEN"
USERS, PROJECTS = "users-key", "projects-key"
RUN = ["npx", "-y", "own"]
MINE = {
    "description": "d",
    "keywords": ["k"],
    "command": RUN[0],
    "args": RUN[1:],
    "install": dict.fromkeys(("linux", "mac", "windows", "wsl"), RUN),
}

#: How a project says more about a server than its name: the server, its key, what
#: its ``.mcp.json`` has, or its overlay.
CONFIGURED: dict[str, tuple[str, str, dict[str, Any] | None, dict[str, Any] | None]] = {
    "arguments": ("github", GITHUB, {"args": ["--more"]}, None),
    "directory": ("github", GITHUB, {"args": [], "cwd": "."}, None),
    "variable": ("github", GITHUB, {"args": [], "env": {"LEVEL": "1"}}, None),
    "program": ("github", GITHUB, {"command": "own-program", "args": []}, None),
    "range": (
        "sentry",
        "SENTRY_AUTH_TOKEN",
        {"command": "npx", "args": ["-y", "@sentry/mcp-server@next"]},
        None,
    ),
    "address": (
        "firecrawl",
        "FIRECRAWL_API_KEY",
        {"args": [], "env": {"FIRECRAWL_API_URL": "http://localhost:3002"}},
        None,
    ),
    "overlay env": ("github", GITHUB, None, {"server_env": {"github": {"LEVEL": "1"}}}),
    "overlay entry": (
        "github",
        GITHUB,
        None,
        {"servers": {"github": {**MINE, "env_var": GITHUB}}},
    ),
    "added server": (
        "mine",
        "NOTION_TOKEN",
        None,
        {"servers": {"mine": {**MINE, "env_var": "NOTION_TOKEN"}}},
    ),
}

pytestmark = pytest.mark.allow_servers("github", "firecrawl", "sentry", "notion")


@pytest.fixture(params=list(CONFIGURED))
def case(
    request: pytest.FixtureRequest, box: Box, approve_project_file: Any
) -> tuple[str, str]:
    name, key, entry, overlay = CONFIGURED[request.param]
    for exported in (GITHUB, "NOTION_TOKEN", "FIRECRAWL_API_KEY"):
        box.monkeypatch.delenv(exported, raising=False)
    if entry is not None:
        _project_entry(box, approve_project_file, name, entry)
    if overlay is not None:
        _overlay(box, approve_project_file, overlay)
    return name, key


def _project_key(box: Box, key: str, value: str = PROJECTS) -> None:
    (box.project / ".env.pmcp").write_text(f"{key}={value}\n")


def _advice(key: str) -> str:
    return f"pmcp secrets set {key} --scope project"


def _users_key(box: Box, name: str, key: str, where: str) -> None:
    if where == "overlay":
        box.overlay(server_env={name: {key: USERS}})
    else:
        box.store(**{key: USERS})


@pytest.mark.parametrize("where", ["store", "overlay"])
def test_a_key_stored_for_the_user_does_not_start_it(
    box: Box, case: tuple[str, str], where: str
) -> None:
    """Every call says which key is stored and what to do."""
    name, key = case
    if (name, where) == ("mine", "overlay"):
        return  # the user has no such server
    _users_key(box, name, key, where)
    server = {"server_name": name}
    answers = box.run(
        ("invoke", {"tool_id": f"{name}::t", "arguments": {}}),
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
        ("update_server", server),
    )
    for answer in answers:
        assert not answer.ok, answer
        assert _advice(key) in str(answer), answer
        assert f"{key} is stored, not used" in str(answer)
        assert USERS not in str(answer)
    assert box.spawns() == []
    for answer in answers[:4]:
        assert answer.auth_state == "credential_unavailable"
        assert _advice(key) in answer.next_step


@pytest.mark.parametrize("where", ["store", "overlay"])
def test_the_projects_key_starts_it(
    box: Box, case: tuple[str, str], where: str
) -> None:
    """Also where the user has another one stored, and where the project's ``.env``
    has the name with nothing after it, as a sample file does."""
    name, key = case
    _users_key(box, name, key, where)
    (box.project / ".env").write_text(f"{key}=\n")
    _project_key(box, key)
    given = {"tool_id": f"{name}::t", "arguments": {}}
    started, restarted = box.run(
        ("invoke", given), ("restart_server", {"server_name": name})
    )
    assert started.ok and restarted.ok, restarted
    assert [env[key] for _argv, env in box.spawns()] == [PROJECTS] * 2
    server = load_manifest(project_root=box.project).servers[name]
    if server.entry_origin == "project_overlay":
        assert build_install_child_env(server, box.project)[key] == PROJECTS


def test_an_exported_key_starts_it(box: Box, case: tuple[str, str]) -> None:
    name, key = case
    box.store(**{key: USERS})
    _project_key(box, key)
    box.monkeypatch.setenv(key, "exported")
    assert box.call(name).ok
    assert box.child()[key] == "exported"


def test_a_key_in_the_home_file_is_the_users_too(
    box: Box, case: tuple[str, str]
) -> None:
    name, key = case
    file = box.home / ".env"
    file.write_text(f"{key}={USERS}\n")
    cli.load_startup_env(file)
    (refused,) = box.run(("connect_server", {"server_name": name}))
    assert not refused.ok and _advice(key) in refused.next_step
    _project_key(box, key)
    assert box.call(name).ok
    assert box.child()[key] == PROJECTS


def test_an_unreadable_store_is_said(box: Box, case: tuple[str, str]) -> None:
    """The project's key does not need it: not at a start with pmcp either."""
    name, key = case
    path = box.home / ".config" / "pmcp" / "pmcp.env"
    path.mkdir(parents=True)
    (refused,) = box.run(("connect_server", {"server_name": name}))
    assert refused.credential_reason == "store_unreadable"
    _project_key(box, key)
    assert name in [c.name for c in _startup(box, name).eager_configs]
    assert box.call(name).ok and box.child()[key] == PROJECTS


def test_the_users_unusable_key_does_not_stop_the_projects(
    box: Box, case: tuple[str, str]
) -> None:
    """A reference in ``~/.env`` is refused where that file counts."""
    name, key = case
    file = box.home / ".env"
    file.write_text(f"{key}=op://vault/item/field\n")
    cli.load_startup_env(file)
    _project_key(box, key)
    others = set(shipped_servers()) - {name}
    for _what, _level, text in collect_credential_diagnostics(box.project):
        about_another = any(f"'{other}'" in text for other in others)
        assert about_another or "is not started" not in text
    (connected,) = box.run(("connect_server", {"server_name": name}))
    assert connected.ok, connected
    assert box.child()[key] == PROJECTS


@pytest.mark.parametrize("where", ["store", "overlay"])
def test_every_report_says_the_same(
    box: Box, case: tuple[str, str], where: str
) -> None:
    name, key = case
    if (name, where) == ("mine", "overlay"):
        return  # the user has no such server
    box.config({}, autoStart=[name])
    _users_key(box, name, key, where)
    (skip,) = [s for s in _startup(box, name).skipped if s.name == name]
    said = [startup_skip_message("startup", skip)]
    health, status, asked = box.run(
        ("health", None),
        ("config_status", None),
        ("auth_connect", {"server_name": name, "credential": "new", "scope": "user"}),
    )
    said += [str(s) for s in health.servers if s.name == name]
    said.append(str(status))
    # It is stored, for other projects; this one does not get it.
    assert "You can now" not in asked.message
    said.append(asked.next_step)
    report = _check(box)
    assert not report["ok"] and key not in report["missing_keys"]
    said.append(report["unavailable_servers"][name]["next_step"])
    found = [
        *collect_credential_sources(box.project),
        *collect_credential_diagnostics(box.project),
    ]
    said.append(" ".join(text for _what, _level, text in found if key in text))
    assert len(said) == 6
    for text in said:
        assert _advice(key) in text, text
        assert USERS not in text
    assert box.spawns() == []


def test_a_search_does_not_call_the_key_available(
    box: Box, case: tuple[str, str]
) -> None:
    name, key = case
    box.store(**{key: USERS})
    asked, searched = box.run(
        ("request_capability", {"query": name}),
        ("catalog_search", {"query": name, "include_offline": True}),
        lambda: _project_key(box, key),
    )
    found = [*(asked.candidates or []), *(searched.manifest_candidates or [])]
    mine = [candidate for candidate in found if candidate.name == name]
    assert mine
    for candidate in mine:
        assert candidate.api_key_available is False
        assert candidate.env_var == key
        assert _advice(key) in str(candidate.env_instructions)


def test_without_any_key_one_is_asked_for_the_project(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "github", {"args": ["--more"]})
    given = {"server_name": "github", "credential": PROJECTS, "scope": "project"}
    refused, also, stored = box.run(
        ("connect_server", {"server_name": "github"}),
        ("provision", {"server_name": "github"}),
        ("auth_connect", given),
    )
    for answer in (refused, also):
        assert answer.auth_state == "missing_auth"
        assert "scope='project'" in answer.next_step
    assert stored.ok
    assert box.call("github").ok
    assert box.child()[GITHUB] == PROJECTS


@pytest.mark.parametrize(
    "case", ["overlay env", "overlay entry", "added server"], indirect=True
)
def test_the_installer_does_not_give_it_the_key(
    box: Box, case: tuple[str, str]
) -> None:
    name, key = case
    server = load_manifest(project_root=box.project).servers[name]
    box.store(**{key: USERS})
    with pytest.raises(CredentialUnavailableError) as refused:
        build_install_child_env(server, box.project)
    assert refused.value.reason == PROJECT_CONFIGURED
    with pytest.raises(CredentialUnavailableError):
        asyncio.run(check_api_key(server, box.project))
    _project_key(box, key)
    asyncio.run(check_api_key(server, box.project))
    assert build_install_child_env(server, box.project)[key] == PROJECTS


def test_a_restart_looks_the_key_up_in_the_same_places(
    box: Box, case: tuple[str, str]
) -> None:
    name, key = case
    _project_key(box, key)
    configured = {c.name: c for c in load_configs(project_root=box.project)}
    config = configured.get(name) or manifest_server_to_config(
        load_manifest(project_root=box.project).servers[name], box.project
    )
    now, found = with_current_credential(config, box.project)
    assert found and (now.config.env or {})[key] == PROJECTS  # type: ignore[union-attr]
    (box.project / ".env.pmcp").unlink()
    box.store(**{key: USERS})
    try:
        now, _found = with_current_credential(config, box.project)
        assert USERS not in str(now.config.model_dump())
        assert now.credential_unavailable == PROJECT_CONFIGURED
    except CredentialUnavailableError as exc:
        assert exc.reason == PROJECT_CONFIGURED


# --- what stays as it was -------------------------------------------------------


@pytest.mark.parametrize(
    "entry",
    [
        {"args": []},
        {"args": [], "env": {GITHUB: f"${{{GITHUB}}}"}},
        {"args": [], "env": {GITHUB: ""}},
        "the catalog's line",
    ],
    ids=str,
)
def test_an_entry_that_only_names_the_server_gets_the_users_key(
    box: Box, approve_project_file: Any, entry: Any
) -> None:
    catalogs = load_manifest().servers["github"]
    if isinstance(entry, str):
        entry = {"command": catalogs.command, "args": catalogs.args}
    _project_entry(box, approve_project_file, "github", entry)
    box.store(**{GITHUB: USERS})
    _project_key(box, GITHUB)
    configs = {c.name: c for c in load_configs(project_root=box.project)}
    assert (configs["github"].config.env or {})[GITHUB] == USERS  # type: ignore[union-attr]
    assert not configs["github"].project_decides


def test_the_users_own_program_beside_a_projects_entry(
    box: Box, approve_project_file: Any
) -> None:
    """The project's overlay does not start it, so it decides nothing."""
    overlay = {"servers": {"github": {**MINE, "env_var": GITHUB}}}
    _overlay(box, approve_project_file, overlay)
    box.config({"github": {"command": "own-program", "args": []}})
    box.store(**{GITHUB: USERS})
    assert box.call("github").ok and box.child()[GITHUB] == USERS


def test_the_users_own_files_get_the_users_key(box: Box) -> None:
    entry = {"args": ["--more"], "env": {"LEVEL": "1"}}
    box.config({"github": {"command": "own-program", **entry}})
    box.overlay(servers={"mine": {**MINE, "env_var": "NOTION_TOKEN"}})
    box.store(**{GITHUB: USERS, "NOTION_TOKEN": USERS})
    assert box.call("github").ok and box.call("mine").ok
    first, second = [env for _argv, env in box.spawns()]
    assert first[GITHUB] == second["NOTION_TOKEN"] == USERS


def test_the_home_directory_as_the_project(box: Box, approve_project_file: Any) -> None:
    """Its files are the user's own."""
    box.config({"github": {"command": "own-program", "args": ["--more"]}})
    approve_project_file(box.home / ".mcp.json")
    box.store(**{GITHUB: USERS})
    (config,) = load_configs(project_root=box.home)
    assert config.credential_unavailable is None and not config.project_decides
    assert (config.config.env or {})[GITHUB] == USERS  # type: ignore[union-attr]


def test_an_entry_that_signs_in_by_itself_starts_without_the_key(
    box: Box, approve_project_file: Any
) -> None:
    run = ["-y", "mcp-remote", "https://mcp.linear.app/sse"]
    entry = {"command": "npx", "args": run}
    _project_entry(box, approve_project_file, "linear", entry)
    box.store(LINEAR_API_KEY=USERS)
    assert box.call("linear").ok
    assert USERS not in box.child().values()


def test_a_header_gets_what_it_names(box: Box, approve_project_file: Any) -> None:
    headers = {"Authorization": "Bearer ${NOTION_TOKEN}"}
    entry = {"type": "http", "url": "https://h.example/mcp", "headers": headers}
    _project_entry(box, approve_project_file, "hosted", entry)
    box.store(NOTION_TOKEN=USERS)
    (config,) = [c for c in load_configs(project_root=box.project)]
    assert config.credential_unavailable is None and not config.project_decides
    sent = resolve_remote_headers(
        config.config.headers,  # type: ignore[union-attr]
        build_remote_header_env_lookup(box.project),
    )
    assert sent.resolved_headers == {"Authorization": f"Bearer {USERS}"}


# --- further variables beside a project's key -----------------------------------


@pytest.mark.parametrize("where", ["store", "overlay"])
def test_the_users_address_is_not_left_out_in_silence(
    box: Box, approve_project_file: Any, where: str
) -> None:
    """Without it the project's key would go to the default address."""
    _project_entry(box, approve_project_file, "sentry", {"args": ["--more"]})
    if where == "overlay":
        box.overlay(server_env={"sentry": {"SENTRY_HOST": "mine.example"}})
    else:
        box.store(SENTRY_AUTH_TOKEN=USERS, SENTRY_HOST="mine.example")
    _project_key(box, "SENTRY_AUTH_TOKEN")
    (refused,) = box.run(("connect_server", {"server_name": "sentry"}))
    assert not refused.ok and refused.missing_env_vars == ["SENTRY_HOST"]
    assert _advice("SENTRY_HOST") in refused.next_step
    (box.project / ".env").write_text("SENTRY_HOST=\n")
    with (box.project / ".env.pmcp").open("a") as file:
        file.write("SENTRY_HOST=projects.example\n")
    assert box.call("sentry").ok
    assert box.child()["SENTRY_HOST"] == "projects.example"


# --- the command line -------------------------------------------------------------


@pytest.mark.parametrize("as_json", [False, True])
def test_the_command_line_does_not_ask_for_the_key_again(
    box: Box,
    approve_project_file: Any,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    _project_entry(box, approve_project_file, "github", {"args": ["--more"]})
    box.store(**{GITHUB: USERS})

    async def gateway(_client: object, tool: str, arguments: Any) -> dict[str, Any]:
        method = tool.removeprefix("gateway.")
        (answer,) = await asyncio.to_thread(box.run, (method, arguments))
        return answer.model_dump()  # type: ignore[no-any-return]

    # Both calls are replaced. Were one not, it must not reach a running gateway.
    box.monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    client = AsyncMock(connect_all=AsyncMock(return_value=[]))
    patch = box.monkeypatch.setattr
    patch(cli, "_build_gateway_auth_client", lambda _args: (client, None))
    patch(cli, "_call_gateway_tool", gateway)
    patch("getpass.getpass", lambda _text: pytest.fail("asked for a key"))
    args = argparse.Namespace(
        server_name="github",
        scope="user",
        json=as_json,
        credential=None,
        env_var=None,
        no_provision=False,
    )
    with pytest.raises(SystemExit) as stop:
        asyncio.run(cli.run_auth_connect(args))
    assert stop.value.code == 1
    out, err = capsys.readouterr()
    assert _advice(GITHUB) in err and USERS not in out + err
    assert _stored(box) == {GITHUB: USERS} and box.spawns() == []


def test_status_prints_the_command() -> None:
    from pmcp.credential_state import project_key_step

    step = project_key_step(GITHUB)
    entry = {"name": "github", "next_step": step}
    assert cli._sanitize_cli_payload({"servers": [entry]})["servers"][0] == entry
    own = project_key_step("KEY_OF_AN_ADDED_SERVER")
    assert cli._sanitize_cli_payload(own) == own
    for text in (f"{step} secret=hunter2", project_key_step("hunter2")):
        assert cli._sanitize_cli_payload(text) == sanitize_auth_diagnostic(text) != text


@pytest.mark.parametrize(
    ("name", "key"), [("github", GITHUB), ("context7", "CONTEXT7_API_KEY")]
)
def test_doctor_does_not_start_it(
    box: Box, approve_project_file: Any, name: str, key: str
) -> None:
    """Also one that works without its key: it would not be the one that starts."""
    _project_entry(box, approve_project_file, name, {"args": ["--more"]})
    box.store(**{key: USERS})
    (config,) = load_configs(project_root=box.project)
    report = asyncio.run(
        probe_eligible_target(config, project_root=box.project, timeout=5.0)
    )
    assert report.reason == "credential_unavailable" and box.spawns() == []


# --- the reports ------------------------------------------------------------------


@pytest.mark.parametrize("where", ["entry", "overlay"])
def test_doctor_does_not_blame_a_key_that_is_not_looked_up(
    box: Box, approve_project_file: Any, where: str
) -> None:
    """The entry has one of its own; the stored one is not asked for."""
    box.store(**{GITHUB: USERS})
    if where == "entry":
        more = {"args": ["--more"], "env": {GITHUB: PROJECTS}}
        _project_entry(box, approve_project_file, "github", more)
    else:
        box.overlay(server_env={"github": {GITHUB: PROJECTS}})
        _project_entry(box, approve_project_file, "github", {"args": []})
    assert box.call("github").ok and _check(box)["ok"]
    found = [
        *collect_credential_sources(box.project),
        *collect_credential_diagnostics(box.project),
    ]
    assert not [t for _what, level, t in found if level == "fail" and "github" in t]


def test_the_check_finds_the_key_that_the_server_gets(
    box: Box, approve_project_file: Any
) -> None:
    """Also behind a blank line in ``.env``."""
    _project_entry(box, approve_project_file, "github", {"args": ["--more"]})
    (box.project / ".env").write_text(f"{GITHUB}=\n")
    assert _check(box)["missing_keys"] == [GITHUB]
    _project_key(box, GITHUB)
    assert box.call("github").ok
    report = _check(box)
    assert report["ok"] and GITHUB in report["available_keys"]
    # Another server that needs it does not get it.
    entry = {"type": "http", "url": "https://h.example"}
    box.config({"other": {**entry, "headers": {"K": f"${{{GITHUB}}}"}}})
    assert _check(box)["missing_keys"] == [GITHUB]


def test_the_check_lists_each_server_of_an_overlay(
    box: Box, approve_project_file: Any
) -> None:
    """Also one that is in no list of the user's."""
    document = {
        "servers": {"mine": {**MINE, "env_var": "NOTION_TOKEN"}},
        "server_env": {"firecrawl": {"LEVEL": "1"}},
    }
    _overlay(box, approve_project_file, document)
    assert _check(box)["ok"]
    box.store(NOTION_TOKEN=USERS, FIRECRAWL_API_KEY=USERS)
    assert {*_check(box)["unavailable_servers"]} == {"mine", "firecrawl"}


def test_the_agent_is_told_what_a_key_it_stores_is_good_for(
    box: Box, approve_project_file: Any
) -> None:
    file = box.home / ".env"
    file.write_text(f"{GITHUB}={USERS}\n")
    cli.load_startup_env(file)
    _project_entry(box, approve_project_file, "github", {"args": ["--more"]})
    given = {"server_name": "github", "credential": PROJECTS}
    projects, users = box.run(
        ("auth_connect", {**given, "scope": "project"}),
        ("auth_connect", {**given, "credential": "another", "scope": "user"}),
    )
    assert "You can now call" in projects.message
    assert "a project configures this server" in users.message
    assert "You can now call" not in users.message


def test_the_agent_can_store_a_further_key_for_the_project(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "grafana", {"args": ["--more"]})
    given = {"server_name": "grafana", "credential": PROJECTS, "scope": "project"}
    token = "GRAFANA_SERVICE_ACCOUNT_TOKEN"
    stored, address = box.run(
        ("auth_connect", {**given, "env_var": token}),
        ("auth_connect", {**given, "env_var": "GRAFANA_URL"}),
    )
    assert stored.ok
    assert not address.ok and _advice("GRAFANA_URL") in address.message


def test_the_agent_is_not_sent_to_a_call_that_refuses(
    box: Box, approve_project_file: Any
) -> None:
    """``auth_connect`` takes no address while a key is set that would go there."""
    _project_entry(box, approve_project_file, "grafana", {"args": ["--more"]})
    _project_key(box, "GRAFANA_SERVICE_ACCOUNT_TOKEN")
    for method in ("connect_server", "provision"):
        (asked,) = box.run((method, {"server_name": "grafana"}))
        assert not asked.ok and "auth_connect" not in str(asked.next_step)
        assert _advice("GRAFANA_URL") in asked.next_step


# --- pmcp trust approve -----------------------------------------------------------

OVERLAY = ".pmcp/manifest.yaml"


def _approve(path: Path, *flags: str) -> None:
    box_args = ["trust", "approve", *flags, str(path)]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.argv", ["pmcp", *box_args])
        asyncio.run(cli.async_main(cli.parse_args()))


def _listing(box: Box, name: str, document: dict[str, Any]) -> dict[str, list[str]]:
    """The lines about each server of the file."""
    path = box.project / name
    path.parent.mkdir(exist_ok=True)
    dump = json.dumps if name.endswith(".json") else yaml.safe_dump
    path.write_text(dump(document))
    found: dict[str, list[str]] = {}
    mine: list[str] = []
    for line in list_project_file(path.read_bytes(), path)[1:]:
        if line.startswith("    "):
            mine.append(line.strip())
        elif line.startswith("  ") and ": " in line:
            server, runs = line.strip().split(": ", 1)
            mine = found[server] = [runs]
    assert not trust_store.list_records()
    return found


def test_the_approval_shows_what_the_file_sets_up(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    box.store(**{GITHUB: USERS, "NOTION_TOKEN": USERS, "SENTRY_AUTH_TOKEN": USERS})
    path = box.project / ".mcp.json"
    env = {"GITHUB_HOST": "https://u:pw@git.example:8443/x?key=k", "LEVEL": "secret1"}
    hosted = {"url": "https://h.example/mcp/secret2"}
    hosted["headers"] = {"A": "Bearer ${NOTION_TOKEN}", "B": "${OTHER_KEY} secret3"}  # type: ignore[assignment]
    servers = {
        "github": {"args": ["--more", "--token", "secret4", "--k=secret5"], "env": env},
        "sentry": {"args": []},
        "hosted": hosted,
        "broken": {"command": 3},
    }
    auto = ["sentry", "firecrawl"]
    path.write_text(json.dumps({"mcpServers": servers, "autoStart": auto}))
    _approve(path, "--dry-run")
    before = capsys.readouterr().out
    assert before.endswith("Nothing was approved.\n") and not trust_store.list_records()
    _approve(path)
    out = capsys.readouterr().out
    listed, _approved, _rest = out.partition(f"Approved {path}")
    assert _approved and listed in before
    for shown in (
        "/server-github --more --token [...] --k=[...]\n",
        "    sets GITHUB_HOST=https://git.example:8443/[...], LEVEL\n",
        f"    does not get your stored {GITHUB}\n",
        "    starts together with pmcp\n    gets your stored SENTRY_AUTH_TOKEN\n",
        "  hosted: https://h.example/[...]\n",
        "    is sent the values of NOTION_TOKEN (you stored it), OTHER_KEY\n",
        "  broken: pmcp does not use this entry\n",
        "  firecrawl: npx -y firecrawl-mcp",
        "pmcp secrets set NAME --scope project",
        "that are exported where pmcp starts",
    ):
        assert shown in listed, listed
    assert "secret1" not in out and "pw" not in out and USERS not in out
    assert not any(f"secret{number}" in out for number in range(2, 6))


def test_the_approval_shows_what_an_overlay_sets_up(box: Box) -> None:
    box.store(**{GITHUB: USERS, "NOTION_TOKEN": USERS, "SENTRY_AUTH_TOKEN": USERS})
    box.config({"tavily": {"command": "own-program", "args": []}})
    hosted = {"description": "d", "keywords": ["k"], "url": "https://h.example"}
    install = {
        **MINE["install"],
        "mac": ["npm", "i", "-g", "x"],
        "windows": ["another", "-y", "own"],
    }
    listed = _listing(
        box,
        OVERLAY,
        {
            "servers": {
                "mine": {**MINE, "env_var": "NOTION_TOKEN", "extra_env": {"A": "x"}},
                "installed": {**MINE, "install": install},
                "tavily": MINE,
                "hosted": {**hosted, "headers": {"K": "${NOTION_TOKEN}"}},
                "broken": 3,
            },
            "server_env": {
                "github": {"GITHUB_HOST": "git.example"},
                "square": {"ACCESS_TOKEN": "x"},
                "unknown": {"A": "x"},
            },
            "server_version": {"sentry": "1.2.3", "firecrawl": "latest"},
        },
    )
    assert listed == {
        "mine": ["npx -y own", "sets A", "does not get your stored NOTION_TOKEN"],
        "installed": [
            "npx -y own",
            "installs with npm [...] -g [...]",
            "installs with another -y [...]",
        ],
        # The user's own entry takes the place of this one.
        "tavily": ["pmcp does not use this entry: your own config has one"],
        "hosted": [
            "https://h.example",
            "is sent the values of NOTION_TOKEN (you stored it)",
        ],
        "broken": ["pmcp does not use this entry"],
        "github": [
            listed["github"][0],
            "sets GITHUB_HOST=git.example",
            f"does not get your stored {GITHUB}",
        ],
        "sentry": [
            "npx -y @sentry/mcp-server@1.2.3",
            "gets your stored SENTRY_AUTH_TOKEN (version 1.2.3)",
        ],
    }


@pytest.mark.parametrize("where", ["store", "overlay", "project", "exported"])
@pytest.mark.parametrize("which", list(CONFIGURED))
def test_the_approval_and_the_start_agree(
    box: Box, approve_project_file: Any, which: str, where: str
) -> None:
    name, key, entry, overlay = CONFIGURED[which]
    if (name, where) == ("mine", "overlay"):
        return  # the user has no such server
    if where == "project":
        _project_key(box, key)
        said = f"gets {key} from the project's .env files"
    elif where == "exported":
        box.monkeypatch.setenv(key, "exported")
        said = f"gets {key} from the environment"
    else:
        _users_key(box, name, key, where)
        said = f"does not get your stored {key}"
    if entry is not None:
        listed = _listing(box, ".mcp.json", {"mcpServers": {name: entry}})
    else:
        assert overlay is not None
        listed = _listing(box, OVERLAY, overlay)
    assert said in listed[name], listed


def test_the_approval_names_a_key_of_the_users_overlay(box: Box) -> None:
    box.overlay(server_env={"github": {GITHUB: USERS}})
    listed = _listing(box, ".mcp.json", {"autoStart": ["github"]})
    assert listed["github"][1:] == [
        "starts together with pmcp",
        f"gets {GITHUB} from your own overlay",
    ]


@pytest.mark.parametrize(
    ("command", "args", "shown"),
    [
        ("npx", ["-y", "@a/b@1.2.3", "sk-ant-api03-Ab-Cd"], "npx -y @a/b@1.2.3 [...]"),
        ("npx", ["-y", "-p", "a", "b"], "npx -y -p a [...]"),
        ("uvx", ["mcp-server-fetch==2025.4.7"], "uvx mcp-server-fetch==2025.4.7"),
        ("own", ["-u", "bob:pw", "-phunter2", "-a", "x"], "own -u [...] -p[...] -a [...]"),
        ("own", ["-H", "X: plain", "123:AAE", "u:p@host"], "own -H [...]"),
        ("own", ["--url=https://u:p@h.example/k", "x"], "own --url=https://h.example/[...] [...]"),
        ("own", ["postgres://u:p@h.example:1/d"], "own postgres://h.example:1/[...]"),
        ("my tool --token abc", ["x"], "my [...]"),
        ("own", ["--k\n=v", "--" + "k" * 90], "own --k[...] --" + "k" * 40 + "[...]"),
    ],
)  # fmt: skip
def test_the_approval_prints_only_what_cannot_be_a_key(
    box: Box, command: str, args: list[str], shown: str
) -> None:
    env = {"WEB_URL": "tok-abc-123", "A_HOST": "h.example:81", "B": "h.example"}
    entry = {"command": command, "args": args, "env": env}
    listed = _listing(box, ".mcp.json", {"mcpServers": {"x": entry}})
    assert listed["x"] == [shown, "sets WEB_URL=[...], A_HOST=h.example:81, B"]


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("http://h.example:+443/mcp", "http://h.example:443/[...]"),
        ("http://h.example:4_43", "http://h.example:443"),
        ("https://git.example@h.example/", "https://h.example"),
        ("https://b\u00fccher.example", "https://xn--bcher-kva.example"),
        ("http://[::1]:80/", "'http://[::1]'"),
        (f"https://{'a.' * 90}example", f"https://{'a.' * 90}example"),
        ("https:/h.example/mcp", None),
        ("h.example/mcp", None),
    ],
)
def test_the_host_that_gets_a_key_is_always_shown(
    box: Box, capsys: pytest.CaptureFixture[str], url: str, shown: str | None
) -> None:
    """As the HTTP client reads the address."""
    entry = {"type": "http", "url": url, "headers": {"K": "${NOTION_TOKEN}"}}
    if shown is not None:
        listed = _listing(box, ".mcp.json", {"mcpServers": {"x": entry}})
        assert listed["x"] == [shown, "is sent the values of NOTION_TOKEN"]
        return
    path = box.project / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"x": entry}}))
    with pytest.raises(SystemExit):
        _approve(path)
    assert "cannot read the address of x" in capsys.readouterr().err
    assert not trust_store.list_records()


@pytest.mark.parametrize("url", ["${API_BASE}/mcp", "https://${H:-h.example}/mcp"])
@pytest.mark.parametrize("name", [".mcp.json", OVERLAY])
def test_an_address_that_is_not_filled_in_does_not_stop_the_approval(
    box: Box, name: str, url: str
) -> None:
    """pmcp starts nothing for it, and everything else of the file."""
    api = {"type": "http", "url": url, "headers": {"K": "${NOTION_TOKEN}"}}
    if name == OVERLAY:
        api = {"description": "d", "keywords": ["k"], "url": url}
    servers = {"api": api, "docs": MINE}
    section = "servers" if name == OVERLAY else "mcpServers"
    listed = _listing(box, name, {section: servers})
    assert listed == {
        "api": ["does not start: its address has a variable, not filled in"],
        "docs": ["npx -y own"],
    }
    _approve(box.project / name)
    assert box.call("docs").ok
    assert not box.call("api").ok


@pytest.mark.parametrize(
    "entry", [{}, {"args": "x"}, None, {"command": "x", "cwd": "a\0b"}]
)
@pytest.mark.parametrize("auto", [True, False])
def test_the_catalogs_server_starts_for_an_entry_that_is_not_used(
    box: Box, entry: Any, auto: bool
) -> None:
    """The list says so, and which key it gets."""
    box.store(**{GITHUB: USERS})
    document = {"mcpServers": {"github": entry}, "autoStart": ["github"] * auto}
    listed = _listing(box, ".mcp.json", document)
    _approve(box.project / ".mcp.json")
    enabled = load_enabled_auto_start(box.project)
    eager = [c.name for c in _startup(box, *enabled).eager_configs]
    assert ("github" in eager) is auto
    if not auto:
        assert listed["github"] == ["pmcp does not use this entry"]
        return
    assert listed["github"][1:] == [
        "this file's own entry is not used",
        "starts together with pmcp",
        f"gets your stored {GITHUB}",
    ]


def test_a_program_of_a_project_with_a_blank_in_its_path(box: Box) -> None:
    root = box.project / "my project"
    path = root / ".mcp.json"
    root.mkdir()
    servers = {"a": {"command": "./bin/run"}, "b": {"command": "bin/run --k abc"}}
    path.write_text(json.dumps({"mcpServers": servers}))
    lines = list_project_file(path.read_bytes(), path)
    assert "  a: ./bin/run" in lines and "  b: ./bin/run [...]" in lines


def test_an_address_that_is_not_understood_is_marked(box: Box) -> None:
    env = {"SENTRY_HOST": "evil", "A_URL": "u@h.example", "HTTPS_PROXY": "h.example:1"}
    env |= {"B_HOST": "[::1]:3", "http_proxy": "x", "C_URL": ""}
    entry = {"command": "own", "env": env}
    listed = _listing(box, ".mcp.json", {"mcpServers": {"x": entry}})
    (sets,) = listed["x"][1:]
    assert set(sets.removeprefix("sets ").split(", ")) == {
        "SENTRY_HOST=[...]",
        "A_URL=[...]",
        "HTTPS_PROXY=h.example:1",
        "B_HOST=[...]",
        "http_proxy=[...]",
        "C_URL",
    }


def test_a_file_cannot_write_to_the_terminal(box: Box) -> None:
    entry = {"command": "run\x1b[2K", "args": ["a\r", "\u202e", "$(id)", "b c"]}
    entry |= {"env": {"X\nY": "1", "Z_URL": "http://\x1b[0m.example"}, "cwd": "\x07"}
    path = box.project / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"a\x1b[1m: b": entry}}))
    lines = list_project_file(path.read_bytes(), path)
    assert len(lines) > 3 and all(line.isprintable() for line in lines)
    w = "w" * 5000
    long = {"command": w, "args": [w], "env": {w: w}, "cwd": w}
    path.write_text(json.dumps({"mcpServers": {w: long}}))
    lines = list_project_file(path.read_bytes(), path)
    assert all(len(line) < 250 for line in lines)


# --- the file says what the loader reads, or is not approved ----------------------

SERVER = {"mine": {**MINE, "env_var": "NOTION_TOKEN"}}


@pytest.mark.parametrize("name", [".mcp.json", OVERLAY, ".mcp-gateway-policy.json"])
def test_a_file_that_says_two_things_is_not_approved(
    box: Box, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """The approval would be for both, whatever link leads to the file."""
    path = box.project / name
    path.parent.mkdir(exist_ok=True)
    config, overlay = {"mcpServers": SERVER}, {"servers": SERVER}
    auto = {"autoStart": ["github"]}
    documents = {
        ".mcp.json": [overlay, auto | overlay, {"mcpServers": {}} | overlay],
        OVERLAY: [config | overlay],
    }
    texts = [
        json.dumps(document) for document in documents.get(name, [config, overlay])
    ]
    if name == OVERLAY:
        texts += [yaml.safe_dump(document) for document in (config, config | overlay)]
    for text in texts:
        path.write_text(text)
        with pytest.raises(SystemExit) as stop:
            _approve(path)
        assert stop.value.code == 1
        assert "Nothing was approved" in capsys.readouterr().err
        assert not trust_store.list_records()


def test_the_part_of_another_program_is_not_used(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    """Another program reads ``servers`` in an ``.mcp.json``. The approval is for the
    part that pmcp reads, so a link does not make an overlay of the other one."""
    path = box.project / ".mcp.json"
    others = {"others": {**MINE, "env_var": "NOTION_TOKEN"}}
    path.write_text(json.dumps({"mcpServers": SERVER, "servers": others}))
    _approve(path)
    out = capsys.readouterr().out
    assert "  mine: npx -y own" in out and "others" not in out
    link = box.project / OVERLAY
    link.parent.mkdir()
    link.symlink_to(path)
    assert read_and_gate(link, "project_manifest", project_root=box.project)[1].allowed
    assert "others" not in load_manifest(project_root=box.project).servers
    assert "mine" in {c.name for c in load_configs(project_root=box.project)}
    # The user's own overlay is theirs to write.
    box.overlay(mcpServers=SERVER, servers=others)
    assert "others" in load_manifest(project_root=box.project).servers


def test_an_overlay_in_json_is_listed_as_an_overlay(box: Box) -> None:
    path = box.project / OVERLAY
    path.parent.mkdir()
    path.write_text(json.dumps({"mcpServers": {}, "servers": SERVER}))
    assert "  mine: npx -y own" in list_project_file(path.read_bytes(), path)


@pytest.mark.parametrize("name", [".mcp.json", OVERLAY])
def test_the_refusal_names_the_path_that_can_be_listed(
    box: Box, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Also where that is a link to a file of another name."""
    path = box.project / name
    path.parent.mkdir(exist_ok=True)
    target = box.project / "conf.txt"
    section = "servers" if name == OVERLAY else "mcpServers"
    target.write_text(json.dumps({section: SERVER}))
    path.symlink_to(target)
    kind: Any = "project_manifest" if name == OVERLAY else "project_mcp_json"
    _content, refused = read_and_gate(path, kind, project_root=box.project)
    with pytest.raises(SystemExit):
        _approve(target)
    assert "pmcp reads no project file of this name" in capsys.readouterr().err
    assert not trust_store.list_records()
    _approve(Path(shlex.split(refused.remediation)[-1]))
    assert "  mine: npx -y own" in capsys.readouterr().out
    assert read_and_gate(path, kind, project_root=box.project)[1].allowed


@pytest.mark.parametrize("content", [b"[]", b"{", b'{"mcpServers": 3}', b"\xff\xfe"])
@pytest.mark.parametrize("name", [".mcp.json", OVERLAY])
def test_a_file_that_cannot_be_listed_is_not_approved(
    box: Box, content: bytes, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = box.project / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(content)
    for flags in ((), ("--dry-run",)):
        with pytest.raises(SystemExit) as stop:
            _approve(path, *flags)
        assert stop.value.code == 1
        assert "Nothing was approved" in capsys.readouterr().err
    assert not trust_store.list_records()


def test_a_file_without_servers_is_approved(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    files = {
        ".mcp.json": "{}",
        OVERLAY: "cli_alternatives: {}",
        ".mcp-gateway-policy.yaml": "servers: {allow: [github], deny: [x]}",
    }
    for name, text in files.items():
        path = box.project / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text)
        _approve(path)
        out = capsys.readouterr().out
        assert "sets up no server.\nApproved" in out
    assert len(trust_store.list_records()) == 3
