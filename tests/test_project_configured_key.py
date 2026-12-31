# ruff: noqa: F811 - the imported fixture
"""A project that configures a server gives it a key of its own.

If a project's ``.mcp.json`` or manifest overlay says more about a local server
than its name, its key is one that is exported or in the project's own ``.env``
files. One that the user stored is not used, and every answer says so, with the
command that stores one for the project. ``pmcp trust approve`` shows this before
the approval. The programs are the fake ones of
``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import json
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
    manifest_server_to_config,
    startup_skip_message,
    with_current_credential,
)
from pmcp.credential_state import PROJECT_CONFIGURED, CredentialUnavailableError
from pmcp.manifest.installer import build_install_child_env, check_api_key
from pmcp.manifest.loader import load_manifest, shipped_servers
from pmcp.project_file_listing import list_project_file
from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers
from pmcp.tools.handlers import GatewayTools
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


def test_a_key_stored_for_the_user_does_not_start_it(
    box: Box, case: tuple[str, str]
) -> None:
    """Every call says which key is stored and what to do."""
    name, key = case
    box.store(**{key: USERS})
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


def test_the_projects_key_starts_it(box: Box, case: tuple[str, str]) -> None:
    """Also where the user has another one stored."""
    name, key = case
    box.store(**{key: USERS})
    _project_key(box, key)
    assert box.call(name).ok
    assert box.child()[key] == PROJECTS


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


def test_every_report_says_the_same(box: Box, case: tuple[str, str]) -> None:
    name, key = case
    box.config({}, autoStart=[name])
    box.store(**{key: USERS})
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


def test_the_users_address_is_not_left_out_in_silence(
    box: Box, approve_project_file: Any
) -> None:
    """Without it the project's key would go to the default address."""
    _project_entry(box, approve_project_file, "sentry", {"args": ["--more"]})
    box.store(SENTRY_AUTH_TOKEN=USERS, SENTRY_HOST="mine.example")
    _project_key(box, "SENTRY_AUTH_TOKEN")
    (refused,) = box.run(("connect_server", {"server_name": "sentry"}))
    assert not refused.ok and refused.missing_env_vars == ["SENTRY_HOST"]
    assert _advice("SENTRY_HOST") in refused.next_step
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
    for text in (f"{step} secret=hunter2", project_key_step("NOT_IN_THE_CATALOG")):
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


# --- pmcp trust approve -----------------------------------------------------------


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
    }
    path.write_text(json.dumps({"mcpServers": servers}))
    _approve(path, "--dry-run")
    before = capsys.readouterr().out
    assert before.endswith("Nothing was approved.\n") and not trust_store.list_records()
    _approve(path)
    out = capsys.readouterr().out
    listed, _approved, _rest = out.partition(f"Approved {path}")
    assert _approved and listed in before
    for shown in (
        "  github: npx --more --token [...] --k=[...]\n",
        "    sets GITHUB_HOST=https://git.example:8443/[...], LEVEL\n",
        f"    does not get your stored {GITHUB}\n",
        "    gets your stored SENTRY_AUTH_TOKEN\n",
        "  hosted: https://h.example/[...]\n",
        "    is sent the values of NOTION_TOKEN (you stored it), OTHER_KEY\n",
        "pmcp secrets set NAME --scope project",
    ):
        assert shown in listed, listed
    assert "secret1" not in out and "pw" not in out and USERS not in out
    assert not any(f"secret{number}" in out for number in range(2, 6))


def test_the_approval_shows_what_an_overlay_sets_up(box: Box) -> None:
    box.store(**{GITHUB: USERS, "NOTION_TOKEN": USERS, "SENTRY_AUTH_TOKEN": USERS})
    hosted = {"description": "d", "keywords": ["k"], "url": "https://h.example"}
    listed = _listing(
        box,
        ".pmcp/manifest.yaml",
        {
            "servers": {
                "mine": {**MINE, "env_var": "NOTION_TOKEN", "extra_env": {"A": "x"}},
                "hosted": {**hosted, "headers": {"K": "${NOTION_TOKEN}"}},
            },
            "server_env": {"github": {"GITHUB_HOST": "git.example"}},
            "server_version": {"sentry": "1.2.3"},
        },
    )
    assert listed == {
        "mine": ["npx -y own", "sets A", "does not get your stored NOTION_TOKEN"],
        "hosted": [
            "https://h.example",
            "is sent the values of NOTION_TOKEN (you stored it)",
        ],
        "github": [
            listed["github"][0],
            "sets GITHUB_HOST=git.example",
            f"does not get your stored {GITHUB}",
        ],
        "sentry": [
            "npx -y @sentry/mcp-server",
            "runs version 1.2.3",
            "gets your stored SENTRY_AUTH_TOKEN",
        ],
    }


@pytest.mark.parametrize("which", list(CONFIGURED))
def test_the_approval_and_the_start_agree(
    box: Box, approve_project_file: Any, which: str
) -> None:
    name, key, entry, overlay = CONFIGURED[which]
    box.store(**{key: USERS})
    if entry is not None:
        listed = _listing(box, ".mcp.json", {"mcpServers": {name: entry}})
    else:
        assert overlay is not None
        listed = _listing(box, ".pmcp/manifest.yaml", overlay)
    assert f"does not get your stored {key}" in listed[name]


def test_a_file_cannot_write_to_the_terminal(box: Box) -> None:
    entry = {"command": "run\x1b[2K", "args": ["a\r", "\u202e", "$(id)", "b c"]}
    entry |= {"env": {"X\nY": "1", "Z_URL": "http://\x1b[0m.example"}, "cwd": "\x07"}
    path = box.project / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"a\x1b[1m: b": entry}}))
    lines = list_project_file(path.read_bytes(), path)
    assert lines and all(line.isprintable() for line in lines)
    assert "'$(id)' 'b c'" in lines[1]
    long = {"mcpServers": {"x": {"command": "run", "args": ["w" * 5000]}}}
    path.write_text(json.dumps(long))
    assert all(len(line) < 200 for line in list_project_file(path.read_bytes(), path))


@pytest.mark.parametrize(
    "content", [b"", b"[]", b"{", b"limits: 1", b'{"mcpServers": 3}', b"\xff\xfe"]
)
@pytest.mark.parametrize("name", [".mcp.json", "manifest.yaml", "policy.yaml", "f"])
def test_any_other_file_is_approved_as_before(
    box: Box, content: bytes, name: str, capsys: pytest.CaptureFixture[str]
) -> None:
    path = box.project / name
    path.write_bytes(content)
    _approve(path)
    out = capsys.readouterr().out
    assert out.startswith(f"Approved {path}") and trust_store.list_records()


def test_the_gateway_tools_have_the_rule_in_one_place() -> None:
    assert GatewayTools._ask_for_key("github", True).endswith("scope='project')")
