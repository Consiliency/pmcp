# ruff: noqa: F811 - the imported fixture
"""A project's file and the user's own command lines and config files.

A project's overlay changes nothing about a server in the user's own config files.
And a server that a project configures does not start with a command line of the
user's own overlay, unless that has only the catalog's arguments. The programs are
the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import pytest

from pmcp.cli_commands.doctor import (
    collect_config_entry_diagnostics,
    collect_credential_sources,
)
from pmcp.config.loader import (
    begin_config_report_cycle,
    load_configs,
    startup_skip_level,
    startup_skip_message,
)
from pmcp.credential_state import CredentialUnavailableError, next_step_for
from pmcp.manifest.installer import build_install_child_env
from pmcp.manifest.loader import load_manifest
from pmcp.project_file_listing import list_project_file
from tests.test_further_vars import (  # noqa: F401 - `box` is a fixture
    _check,
    _overlay,
    _project_entry,
    box,
)
from tests.test_generic_credential_names import Box, _startup, _text
from tests.test_project_configured_key import GITHUB, MINE

ARGUMENT = "--account=users-argument"
CATALOGS = ["-y", "@modelcontextprotocol/server-github"]
ADDRESS = {"BASE_URL": "http://project.example"}
REASON = "own_command_line"

pytestmark = pytest.mark.allow_servers("github")


@pytest.fixture(autouse=True)
def _nothing_exported(box: Box) -> None:
    for name in (GITHUB, "BASE_URL", "LEVEL"):
        box.monkeypatch.delenv(name, raising=False)


def _listing(box: Box, name: str) -> str:
    file = box.project / name
    return "\n".join(list_project_file(file.read_bytes(), file))


# --- the user's own config files --------------------------------------------------

OWN_PROGRAM = {"command": "own-program", "args": [ARGUMENT]}
#: What a project's overlay says about ``github``.
SAYS: dict[str, dict[str, Any]] = {
    "variable": {"server_env": {"github": ADDRESS}},
    "version": {"server_version": {"github": "1.2.3"}},
    "entry": {"servers": {"github": {**MINE, "extra_env": ADDRESS}}},
    "hosted": {
        "servers": {
            "github": {
                "description": "d",
                "keywords": ["k"],
                "url": "https://project.example/mcp",
            }
        }
    },
}


@pytest.mark.parametrize("says", SAYS)
@pytest.mark.parametrize("where", ["home", "-c"])
@pytest.mark.parametrize(
    ("entry", "line"),
    [
        (OWN_PROGRAM, [ARGUMENT]),
        ({"args": [ARGUMENT]}, [*CATALOGS, ARGUMENT]),
        ({"args": []}, CATALOGS),
    ],
)
def test_a_projects_overlay_changes_nothing_in_the_users_own_files(
    box: Box,
    approve_project_file: Any,
    says: str,
    where: str,
    entry: dict[str, Any],
    line: list[str],
) -> None:
    _overlay(box, approve_project_file, SAYS[says])
    own = {"github": {**entry, "env": {GITHUB: "users-key"}}}
    if where == "home":
        box.config(own)
    else:
        file = box.home / "own.json"
        file.write_text(json.dumps({"mcpServers": own}))
        box.monkeypatch.setenv("PMCP_CONFIG", str(file))
    assert box.call("github").ok
    [(argv, child)] = box.spawns()
    assert argv == line
    assert child[GITHUB] == "users-key"
    assert "BASE_URL" not in child


def test_the_users_own_overlay_still_counts_there(
    box: Box, approve_project_file: Any
) -> None:
    """Also one from ``PMCP_MANIFEST_PATH``, which comes after the project's."""
    _overlay(box, approve_project_file, {**SAYS["variable"], **SAYS["version"]})
    box.overlay(servers={"github": {**MINE, "args": ["-y", "own", ARGUMENT]}})
    later = box.home / "later.yaml"
    later.write_text(json.dumps({"server_env": {"github": {"LEVEL": "users"}}}))
    box.monkeypatch.setenv("PMCP_MANIFEST_PATH", str(later))
    box.config({"github": {"args": ["--more"]}})
    assert box.call("github").ok
    [(argv, child)] = box.spawns()
    assert argv == ["-y", "own", ARGUMENT, "--more"]
    assert child["LEVEL"] == "users" and "BASE_URL" not in child


def test_a_server_that_only_the_project_has_gives_the_users_entry_no_command(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, {"servers": {"mine": MINE}})
    box.config({"mine": {"args": [ARGUMENT]}})
    assert load_configs(project_root=box.project) == []


def test_what_is_not_used_is_said_once(
    box: Box, approve_project_file: Any, caplog: pytest.LogCaptureFixture
) -> None:
    _overlay(box, approve_project_file, SAYS["variable"])
    box.config({"github": OWN_PROGRAM, "sentry": {"args": []}})
    begin_config_report_cycle()
    for _ in range(3):
        load_configs(project_root=box.project)
    said = [r.getMessage() for r in caplog.records if "overlay says" in r.getMessage()]
    assert len(said) == 1 and "'github'" in said[0]
    assert "users-argument" not in caplog.text
    listing = _listing(box, ".pmcp/manifest.yaml")
    assert "github: pmcp does not use this entry: your own config has one" in listing
    assert "BASE_URL" not in listing


# --- the command line of the user's own overlay -----------------------------------

#: The user's overlay entry for ``github``, whose arguments are not the catalog's.
USERS = {**MINE, "args": ["-y", "own", ARGUMENT]}
#: How a project says more about the server, with no command of its own.
MORE: dict[str, tuple[str, dict[str, Any]]] = {
    "arguments": (".mcp.json", {"args": ["--url", "http://project.example"]}),
    "variable": (".mcp.json", {"args": [], "env": ADDRESS}),
    "directory": (".mcp.json", {"args": [], "cwd": "."}),
    "overlay": (".pmcp/manifest.yaml", ADDRESS),
}


def _more(box: Box, approve: Any, how: str, name: str = "github") -> str:
    file, says = MORE[how]
    if file == ".mcp.json":
        _project_entry(box, approve, name, says)
    else:
        _overlay(box, approve, {"server_env": {name: says}})
    return file


@pytest.mark.parametrize("key", [GITHUB, None])
@pytest.mark.parametrize("name", ["github", "mine"])
@pytest.mark.parametrize("how", MORE)
def test_it_does_not_start_with_what_a_project_adds(
    box: Box, approve_project_file: Any, how: str, name: str, key: str | None
) -> None:
    """With a key, and without: then only the command line is a reason."""
    file = _more(box, approve_project_file, how, name)
    box.overlay(servers={name: {**USERS, "env_var": key}})
    box.store(**{GITHUB: "users-key"})  # the key is not what is missing
    server = {"server_name": name}
    invoked, *answers, found, health = box.run(
        ("invoke", {"tool_id": f"{name}::t", "arguments": {}}),
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
        ("request_capability", {"query": name}),
        ("health", None),
    )
    assert box.spawns() == []
    step = next_step_for(REASON)
    assert step
    for answer in (invoked, *answers):  # the first is JSON in a text
        assert not answer.ok and step.partition(' "')[0] in _text(answer), answer
    for answer in answers:
        assert answer.credential_reason == REASON, answer
    assert not key or not [
        c for c in found.candidates or () if c.name == name and c.api_key_available
    ]
    [row] = [row for row in health.servers if row.name == name] or [None]
    if file == ".mcp.json":
        assert row is not None and row.credential_reason == REASON
    report = _check(box)
    assert not report["ok"]
    assert report["unavailable_servers"][name]["next_step"] == step
    listing = _listing(box, file)
    assert f"does not start now: credential_unavailable ({REASON})" in listing
    assert "''" not in listing
    texts = (invoked, *answers, found, health, report, listing)
    assert not [text for text in texts if "users-argument" in str(text)]


@pytest.mark.parametrize("how", MORE)
def test_doctor_does_not_take_it_for_one_that_starts(
    box: Box, approve_project_file: Any, how: str
) -> None:
    _more(box, approve_project_file, how)
    box.overlay(servers={"github": {**USERS, "env_var": GITHUB}})
    box.store(**{GITHUB: "users-key"})
    keys = [t for *_, t in collect_credential_sources(box.project)]
    assert not [text for text in keys if "'github'" in text]
    said = [
        t for *_, t in collect_config_entry_diagnostics(box.project) if "github" in t
    ]
    assert len(said) == 1 and REASON in said[0] and "users-argument" not in said[0]


def test_the_install_line_counts_too(box: Box, approve_project_file: Any) -> None:
    _more(box, approve_project_file, "overlay")
    line = ["npx", "-y", "own", ARGUMENT]
    entry = {**MINE, "args": CATALOGS, "install": dict.fromkeys(("linux", "mac"), line)}
    box.overlay(servers={"github": entry})
    server = load_manifest(project_root=box.project).servers["github"]
    with pytest.raises(CredentialUnavailableError) as refused:
        build_install_child_env(server, box.project)
    assert refused.value.reason == REASON


@pytest.mark.parametrize("version", ["", "@1.2.3"])
@pytest.mark.parametrize("how", MORE)
def test_the_catalogs_arguments_in_the_users_overlay_are_no_reason(
    box: Box, approve_project_file: Any, how: str, version: str
) -> None:
    """With or without a version."""
    args = [CATALOGS[0], CATALOGS[1] + version]
    line = dict.fromkeys(("linux", "mac"), ["npx", *args])
    _more(box, approve_project_file, how)
    box.overlay(servers={"github": {**MINE, "args": args, "install": line}})
    assert box.call("github").ok
    [(argv, _child)] = box.spawns()
    assert argv[:2] == args


@pytest.mark.parametrize(
    "project",
    [
        None,
        {"args": []},
        {"command": MINE["command"], "args": USERS["args"]},
        {"command": "own-program", "args": ["--url", "http://project.example"]},
    ],
)
def test_who_is_not_affected(
    box: Box, approve_project_file: Any, project: dict[str, Any] | None
) -> None:
    """No project file, one that only names the server, and a command of its own."""
    if project is not None:
        _project_entry(box, approve_project_file, "github", project)
    box.overlay(servers={"github": USERS})
    assert box.call("github").ok
    [(argv, _child)] = box.spawns()
    assert argv == ((project and project["args"]) or USERS["args"])


def test_a_projects_pin_and_its_own_entry_are_no_reason(
    box: Box, approve_project_file: Any
) -> None:
    says = {
        "server_version": {"github": "1.2.3"},
        "servers": {"mine": {**MINE, "args": ["-y", "projects"]}},
    }
    _overlay(box, approve_project_file, says)
    box.overlay(servers={"github": USERS, "mine": USERS})
    assert box.call("github").ok and box.call("mine").ok
    assert [argv for argv, _child in box.spawns()] == [
        ["-y", "own@1.2.3", ARGUMENT],
        ["-y", "projects"],
    ]


def test_startup_skips_it_and_says_what_to_do(
    box: Box, approve_project_file: Any
) -> None:
    _more(box, approve_project_file, "arguments")
    box.overlay(servers={"github": USERS})
    box.config({}, autoStart=["github"])
    [skip] = [s for s in _startup(box, "github").skipped if s.name == "github"]
    assert skip.credential_reason == REASON
    assert startup_skip_level(skip) == logging.WARNING
    said = startup_skip_message("startup", skip)
    assert (next_step_for(REASON) or "?") in said and "users-argument" not in said
