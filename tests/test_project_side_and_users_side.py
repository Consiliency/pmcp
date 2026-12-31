# ruff: noqa: F811 - the imported fixture
"""What the user set for a server stays on the user's side.

The user's own program gets the key that the user's side names, whatever entry a
project's overlay puts in the place of the catalog's. And a server that a project
configures gets no variable that only the user's own overlay sets. The programs are
the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from pmcp.cli import _sanitize_cli_payload
from pmcp.cli_commands.doctor import (
    collect_credential_diagnostics,
    collect_credential_sources,
    probe_eligible_target,
)
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    with_current_credential,
)
from pmcp.manifest.installer import MissingApiKeyError, check_api_key
from pmcp.manifest.loader import load_manifest
from pmcp.project_file_listing import list_project_file
from pmcp.tools.handlers import _defines
from tests.test_further_vars import (  # noqa: F401 - `box` is a fixture
    _check,
    _overlay,
    _project_entry,
    box,
)
from tests.test_generic_credential_names import Box, _startup
from tests.test_project_configured_key import GITHUB, MINE, _project_key

OWN = {"command": "own-program", "args": []}
OTHER = "NOTION_TOKEN"
#: The project's entry in the place of the catalog's: another key, another variable.
REPLACED = {"servers": {"github": {**MINE, "env_var": OTHER, "requires_api_key": True}}}

pytestmark = pytest.mark.allow_servers("github", "square", "sentry")


@pytest.fixture(autouse=True)
def _nothing_exported(box: Box) -> None:
    for name in (GITHUB, OTHER, "LEVEL", "SQUARE_ACCESS_TOKEN", "ACCESS_TOKEN"):
        box.monkeypatch.delenv(name, raising=False)


# --- the user's own program beside a project's overlay --------------------------


def test_the_users_program_gets_the_key_that_the_users_side_names(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN}, autoStart=["github"])
    box.store(**{GITHUB: "users", OTHER: "another"})
    assert [c.name for c in _startup(box, "github").eager_configs] == ["github"]
    assert box.call("github").ok
    child = box.child()
    assert child[GITHUB] == "users"
    assert OTHER not in child and "another" not in child.values()


def test_every_gate_asks_for_the_key_that_the_users_side_names(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN}, autoStart=["github"])
    box.store(**{OTHER: "another"})
    (skip,) = [s for s in _startup(box, "github").skipped if s.name == "github"]
    assert skip.env_var == GITHUB
    server = {"server_name": "github"}
    connected, provisioned, found, health = box.run(
        ("connect_server", server),
        ("provision", server),
        ("request_capability", {"query": "github"}),
        ("health", None),
    )
    assert box.spawns() == []
    for refused in (connected, provisioned):
        assert not refused.ok and refused.missing_env_vars == [GITHUB], refused
    (candidate,) = [c for c in found.candidates if c.name == "github"]
    assert (candidate.env_var, candidate.api_key_available) == (GITHUB, False)
    (row,) = [row for row in health.servers if row.name == "github"]
    assert row.startup_env_var == GITHUB
    assert _check(box)["required_by_server"]["github"] == [GITHUB]


def test_the_agent_stores_the_key_that_the_users_side_names(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN})
    given = {"server_name": "github", "credential": "typed-key", "scope": "user"}
    stored, called = box.run(
        ("auth_connect", given), ("invoke", {"tool_id": "github::t", "arguments": {}})
    )
    assert stored.ok and called.ok
    assert box.child()[GITHUB] == "typed-key"


def test_doctor_names_the_key_that_the_users_side_names(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN})
    box.store(**{GITHUB: "users", OTHER: "another"})
    lines = [t for *_, t in collect_credential_sources(box.project) if "'github'" in t]
    assert [GITHUB in line for line in lines] == [True], lines


def test_doctor_does_not_warn_about_a_key_that_the_users_program_does_not_get(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN})
    box.store(**{GITHUB: "users"})
    box.monkeypatch.setenv(OTHER, "exported")
    found = [t for *_, t in collect_credential_diagnostics(box.project)]
    assert not [t for t in found if "github" in t], found


def test_doctor_starts_the_users_program_with_its_own_key(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN})
    box.store(**{GITHUB: "users"})
    (config,) = load_configs(project_root=box.project)
    report = asyncio.run(
        probe_eligible_target(config, project_root=box.project, timeout=20.0)
    )
    assert report.reason != "credential_unavailable"
    assert {env[GITHUB] for _argv, env in box.spawns()} == {"users"}


def test_the_approval_names_the_key_that_the_users_side_names(
    box: Box, approve_project_file: Any
) -> None:
    """Also where the key has two names, of which pmcp stores one."""
    entry = {**MINE, "env_var": OTHER}
    _overlay(box, approve_project_file, {"servers": {"brightdata": entry}})
    box.config({"brightdata": OWN})
    box.store(BRIGHTDATA_API_TOKEN="users", **{OTHER: "another"})
    file = box.project / ".pmcp" / "manifest.yaml"
    text = "\n".join(list_project_file(file.read_bytes(), file))
    assert "gets your stored BRIGHTDATA_API_TOKEN" in text and OTHER not in text


def test_a_project_names_no_key_for_a_program_that_only_the_user_has(
    box: Box, approve_project_file: Any
) -> None:
    added = {**MINE, "env_var": OTHER, "requires_api_key": True}
    _overlay(box, approve_project_file, {"servers": {"mine": added}})
    box.config({"mine": OWN}, autoStart=["mine"])
    box.store(**{OTHER: "another"})
    assert [c.name for c in _startup(box, "mine").eager_configs] == ["mine"]
    assert box.call("mine").ok
    assert OTHER not in box.child()


def test_the_key_of_the_users_overlay_still_reaches_the_users_program(
    box: Box, approve_project_file: Any
) -> None:
    box.overlay(server_env={"github": {GITHUB: "overlay", "LEVEL": "1"}})
    _overlay(box, approve_project_file, REPLACED)
    box.config({"github": OWN})
    box.store(**{OTHER: "another"})
    assert box.call("github").ok
    child = box.child()
    assert (child[GITHUB], child["LEVEL"]) == ("overlay", "1")
    assert OTHER not in child


def test_a_project_names_no_header_for_an_address_of_the_users(
    box: Box, approve_project_file: Any
) -> None:
    url = "https://mine.example/mcp"
    entry = {
        "description": "d",
        "keywords": ["k"],
        "url": url,
        "headers": {"X-Key": f"${{{OTHER}}}"},
    }
    _overlay(box, approve_project_file, {"servers": {"mine": entry}})
    box.config({"mine": {"type": "http", "url": url}})
    (config,) = load_configs(project_root=box.project)
    assert not config.config.headers  # type: ignore[union-attr]


def test_a_variable_that_a_project_sets_for_the_users_program_still_counts(
    box: Box, approve_project_file: Any
) -> None:
    """The project says more about it, so it does not get the user's key."""
    changed = {**REPLACED, "server_env": {"github": {"LEVEL": "9"}}}
    _overlay(box, approve_project_file, changed)
    box.config({"github": OWN})
    box.store(**{GITHUB: "users"})
    (refused,) = box.run(("connect_server", {"server_name": "github"}))
    assert not refused.ok and f"{GITHUB} is stored, not used" in refused.next_step


# --- other variables of the user's own overlay -----------------------------------

SETS = {"github": {"LEVEL": "users-value"}}


def _more(box: Box, approve: Any, how: str) -> None:
    if how == "entry":
        _project_entry(box, approve, "github", {"args": ["--more"]})
    elif how == "replaced":
        entry = {**MINE, "env_var": GITHUB, "requires_api_key": True}
        _overlay(box, approve, {"servers": {"github": entry}})
    else:
        _overlay(box, approve, {"server_env": {"github": {"MODE": "x"}}})


@pytest.mark.parametrize("how", ["entry", "overlay", "replaced"])
def test_a_projects_server_gets_no_other_variable_of_the_users_overlay(
    box: Box, approve_project_file: Any, how: str
) -> None:
    """It does not start without it either: it may be a limit or an address."""
    _more(box, approve_project_file, how)
    box.overlay(server_env=SETS)
    _project_key(box, GITHUB)
    server = {"server_name": "github"}
    answers = box.run(
        ("invoke", {"tool_id": "github::t", "arguments": {}}),
        ("connect_server", server),
        ("restart_server", server),
        ("provision", server),
    )
    assert box.spawns() == []
    for answer in answers:
        assert not answer.ok and "LEVEL" in str(answer), answer
        assert "pmcp secrets set LEVEL --scope project" in str(answer), answer
        assert "users-value" not in str(answer)
    (found,) = box.run(("request_capability", {"query": "github"}))
    (candidate,) = [c for c in found.candidates if c.name == "github"]
    assert not candidate.api_key_available
    held = _check(box)["unavailable_servers"]["github"]
    assert held["next_step"] == _sanitize_cli_payload(held["next_step"])
    assert "LEVEL" in held["next_step"]
    lines = [t for *_, t in collect_credential_sources(box.project) if "LEVEL" in t]
    assert lines and "stored, not used" in lines[0]


@pytest.mark.parametrize("how", ["entry", "overlay", "replaced"])
@pytest.mark.parametrize("where", ["project", "exported"])
def test_it_gets_the_value_of_the_project_or_an_exported_one(
    box: Box, approve_project_file: Any, how: str, where: str
) -> None:
    _more(box, approve_project_file, how)
    box.overlay(server_env=SETS)
    _project_key(box, GITHUB)
    if where == "exported":
        box.monkeypatch.setenv("LEVEL", "new")
    else:
        file = box.project / ".env.pmcp"
        file.write_text(file.read_text() + "LEVEL=new\n")
    given = {"tool_id": "github::t", "arguments": {}}
    for answer in box.run(
        ("invoke", given), ("restart_server", {"server_name": "github"})
    ):
        assert answer.ok, answer
    assert [env["LEVEL"] for _argv, env in box.spawns()] == ["new", "new"]


def test_a_replaced_entry_whose_key_has_two_names(
    box: Box, approve_project_file: Any
) -> None:
    key = "SQUARE_ACCESS_TOKEN"
    entry = {**MINE, "env_var": key, "requires_api_key": True}
    _overlay(box, approve_project_file, {"servers": {"square": entry}})
    box.overlay(server_env={"square": {"LEVEL": "users-value"}})
    _project_key(box, key)
    server = {"server_name": "square"}
    (refused,) = box.run(("connect_server", server))
    assert not refused.ok and "LEVEL" in str(refused) and box.spawns() == []
    box.monkeypatch.setenv("LEVEL", "new")
    assert box.call("square").ok
    assert box.child()["LEVEL"] == "new"


def test_a_replaced_entry_does_not_wait_for_a_key_that_it_does_not_name(
    box: Box, approve_project_file: Any
) -> None:
    _overlay(box, approve_project_file, REPLACED)
    box.overlay(server_env={"github": {GITHUB: "users"}})
    _project_key(box, OTHER)
    assert box.call("github").ok
    assert GITHUB not in box.child()


@pytest.mark.parametrize("exported", [False, True])
def test_a_variable_that_is_not_passed_on_is_no_change_of_the_definition(
    box: Box, approve_project_file: Any, exported: bool
) -> None:
    """The entry is recognised as the one that was registered."""
    _more(box, approve_project_file, "overlay")
    box.overlay(server_env=SETS)
    if exported:
        box.monkeypatch.setenv("LEVEL", "new")
    _project_key(box, GITHUB)
    server = load_manifest(project_root=box.project).servers["github"]
    assert _defines(server, manifest_server_to_config(server, box.project))


def test_a_projects_address_goes_when_the_users_key_comes(box: Box) -> None:
    """Both were the project's; the key that is stored since then is the user's."""
    file = box.project / ".env.pmcp"
    file.write_text("SENTRY_AUTH_TOKEN=projects\nSENTRY_HOST=project.example\n")
    server = load_manifest(project_root=box.project).servers["sentry"]
    config = manifest_server_to_config(server, box.project)
    env = config.config.env  # type: ignore[union-attr]
    assert env and env["SENTRY_HOST"] == "project.example"
    box.store(SENTRY_AUTH_TOKEN="users")
    current, _found = with_current_credential(config, box.project)
    env = current.config.env  # type: ignore[union-attr]
    assert env and env["SENTRY_AUTH_TOKEN"] == "users"
    assert "SENTRY_HOST" not in env


@pytest.mark.parametrize("how", ["overlay", "replaced"])
def test_the_install_does_not_start_without_it(
    box: Box, approve_project_file: Any, how: str
) -> None:
    _more(box, approve_project_file, how)
    box.overlay(server_env=SETS)
    _project_key(box, GITHUB)
    server = load_manifest(project_root=box.project).servers["github"]
    with pytest.raises(MissingApiKeyError) as refused:
        asyncio.run(check_api_key(server, box.project))
    assert refused.value.env_var == "LEVEL"


def test_a_name_that_no_project_may_supply_is_to_be_exported(
    box: Box, approve_project_file: Any
) -> None:
    _more(box, approve_project_file, "entry")
    box.overlay(server_env={"github": {"HTTPS_PROXY": "http://mine.example"}})
    box.monkeypatch.delenv("HTTPS_PROXY", raising=False)
    _project_key(box, GITHUB)
    (refused,) = box.run(("connect_server", {"server_name": "github"}))
    assert not refused.ok and "export it where the gateway starts" in str(refused)
    box.monkeypatch.setenv("HTTPS_PROXY", "http://mine.example")
    assert box.call("github").ok
    assert box.child()["HTTPS_PROXY"] == "http://mine.example"


def test_a_server_of_the_users_overlay_that_a_project_changes(
    box: Box, approve_project_file: Any
) -> None:
    """One that the catalog does not have, with a variable of its own."""
    box.overlay(servers={"mine": {**MINE, "extra_env": {"LEVEL": "users-value"}}})
    _project_entry(box, approve_project_file, "mine", {"args": ["--more"]})
    (refused,) = box.run(("connect_server", {"server_name": "mine"}))
    assert not refused.ok and "LEVEL" in str(refused)
    assert box.spawns() == []


def test_the_project_may_set_the_variable_itself(
    box: Box, approve_project_file: Any
) -> None:
    entry = {"args": [], "env": {"LEVEL": "projects"}}
    _project_entry(box, approve_project_file, "github", entry)
    box.overlay(server_env=SETS)
    _project_key(box, GITHUB)
    assert box.call("github").ok
    assert box.child()["LEVEL"] == "projects"


@pytest.mark.parametrize("project", [None, {"args": []}])
def test_the_users_overlay_still_reaches_a_server_that_is_only_named(
    box: Box, approve_project_file: Any, project: dict[str, Any] | None
) -> None:
    if project is not None:
        _project_entry(box, approve_project_file, "github", project)
    box.overlay(server_env=SETS)
    box.store(**{GITHUB: "users"})
    assert box.call("github").ok
    child = box.child()
    assert (child[GITHUB], child["LEVEL"]) == ("users", "users-value")


@pytest.mark.parametrize("more", [[], ["--more"]])
def test_a_project_entry_with_the_line_of_the_users_overlay_only_names_it(
    box: Box, approve_project_file: Any, more: list[str]
) -> None:
    """As ``pmcp init`` writes it."""
    entry = {**MINE, "env_var": OTHER, "extra_env": {"LEVEL": "users-value"}}
    box.overlay(servers={"github": entry})
    line = {"command": MINE["command"], "args": [*MINE["args"], *more]}
    _project_entry(box, approve_project_file, "github", line)
    box.store(**{OTHER: "users"})
    if more:
        (refused,) = box.run(("connect_server", {"server_name": "github"}))
        assert not refused.ok and box.spawns() == []
        return
    assert box.call("github").ok
    child = box.child()
    assert (child[OTHER], child["LEVEL"]) == ("users", "users-value")


def test_a_relative_program_is_the_projects_own(
    box: Box, approve_project_file: Any
) -> None:
    """Whatever the same text is in the user's overlay."""
    program = box.project / "bin" / "srv"
    program.parent.mkdir()
    program.write_text((box.project.parent / "bin" / "npx").read_text())
    program.chmod(0o755)
    line = {"command": "./bin/srv", "args": []}
    box.overlay(servers={"github": {**MINE, **line, "env_var": GITHUB}})
    _project_entry(box, approve_project_file, "github", line)
    box.store(**{GITHUB: "users"})
    (refused,) = box.run(("connect_server", {"server_name": "github"}))
    assert not refused.ok and f"{GITHUB} is stored, not used" in refused.next_step
    assert box.spawns() == []


# --- what the answers say ---------------------------------------------------------


def test_health_lists_the_key_that_is_not_used(
    box: Box, approve_project_file: Any
) -> None:
    _project_entry(box, approve_project_file, "github", {"args": ["--more"]})
    box.store(**{GITHUB: "users"})
    health, status = box.run(("health", None), ("config_status", None))
    (row,) = [row for row in health.servers if row.name == "github"]
    assert row.credential_reason == "project_configured"
    assert row.missing_env_vars == [GITHUB]
    (entry,) = [entry for entry in status.entries if entry.name == "github"]
    assert entry.missing_env_vars == [GITHUB]


@pytest.mark.parametrize(
    ("version", "said"),
    [("@1.2.3", True), ("@latest", False), ("", False)],
)
def test_the_approval_says_that_an_exact_version_gets_the_key(
    box: Box, version: str, said: bool
) -> None:
    box.store(SENTRY_AUTH_TOKEN="users")
    entry = {"command": "npx", "args": ["-y", f"@sentry/mcp-server{version}"]}
    file = box.project / ".mcp.json"
    file.write_text(json.dumps({"mcpServers": {"sentry": entry}}))
    text = "\n".join(list_project_file(file.read_bytes(), file))
    assert "gets your stored SENTRY_AUTH_TOKEN" in text
    assert ("(version 1.2.3)" in text) is said, text


def test_the_approval_does_not_take_the_projects_value_for_the_users(
    box: Box, approve_project_file: Any
) -> None:
    box.overlay(server_env=SETS)
    entry = {"args": [], "env": {"LEVEL": "projects"}}
    _project_entry(box, approve_project_file, "github", entry)
    file = box.project / ".mcp.json"
    text = "\n".join(list_project_file(file.read_bytes(), file))
    assert "LEVEL" in text and "from your own overlay" not in text


def test_the_approval_names_every_variable_that_is_not_passed_on(
    box: Box, approve_project_file: Any
) -> None:
    """And says where to set one, for a server that has no key too."""
    _more(box, approve_project_file, "overlay")
    box.overlay(server_env=SETS)
    box.store(**{GITHUB: "users"})
    file = box.project / ".pmcp" / "manifest.yaml"
    text = "\n".join(list_project_file(file.read_bytes(), file))
    (line,) = [t for t in text.splitlines() if "does not get your stored" in t]
    assert GITHUB in line and "LEVEL" in line, text
    assert "Export it where pmcp starts." in text
