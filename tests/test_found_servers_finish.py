"""Servers that an agent registered: the end of an installation, and a refresh.

The gateway, its client manager and the installer are the real ones; ``npx`` and
the npm registry are stand-ins.
"""

# ruff: noqa: F811 - the fixture is imported
from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import pytest

from pmcp.manifest import installer
from pmcp.package_keys import storage_name
from pmcp.policy.policy import PolicyManager
from tests.test_found_server_keys import (  # noqa: F401 - box is a fixture
    CONNECT,
    FINISH,
    FOUND,
    OTHER,
    OWN,
    PROVISION,
    REFRESH,
    VERSION,
    Box,
    approve,
    box,
    pmcp,
    register,
    text,
)

GITHUB = "@modelcontextprotocol/server-github"


def status(box: Box, seen: list[bool]) -> Callable[[], None]:
    """Notes whether the server is online."""
    return lambda: seen.append(box.online())


def _policy(box: Box, **lists: dict[str, list[str]]) -> None:
    """The operator's policy says this, and the running gateway has read it."""
    path = box.home / ".claude" / "gateway-policy.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(lists))
    box.tools._policy_manager = PolicyManager()


def _drop_key(box: Box) -> None:
    name = storage_name(FOUND, "ACME_TOKEN")
    lines = box.store_path.read_text().splitlines()
    left = [line for line in lines if not line.startswith(name)]
    assert len(left) == len(lines) - 1
    box.store_path.write_text("\n".join([*left, ""]))


def _own_entry(box: Box, **more: Any) -> None:
    entry = {"command": "npx", "args": ["-y", "own-program"]}
    path = box.home / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"srv": entry}, **more}))


def _catalog_entry(box: Box) -> None:
    path = box.home / ".pmcp" / "manifest.yaml"
    path.parent.mkdir(exist_ok=True)
    entry = {
        "description": "In the user's own catalog file",
        "keywords": ["own"],
        "install": {"linux": ["npx", "-y", "catalog-program"]},
        "command": "npx",
        "args": ["-y", "catalog-program"],
    }
    path.write_text(json.dumps({"servers": {"srv": entry}}))


#: What ends the permission of a server that asks for ACME_TOKEN, and words of
#: the refusal.
ENDS: dict[str, tuple[Callable[[Box], object], str]] = {
    "approval withdrawn": (
        lambda box: pmcp("trust", "revoke-package", FOUND),
        "pmcp trust approve-package",
    ),
    "keys not approved": (lambda box: approve()(), "not for every key"),
    "package denied": (
        lambda box: _policy(box, packages={"denylist": [FOUND]}),
        "packages.denylist",
    ),
    "server denied": (
        lambda box: _policy(box, servers={"denylist": ["srv"]}),
        "blocked by policy",
    ),
    "key deleted": (_drop_key, "pmcp secrets set ACME_TOKEN --package"),
}
#: What gives the name to another program, and that program.
TAKEN: dict[str, tuple[Callable[[Box], object], str]] = {
    "own config": (_own_entry, "own-program"),
    "catalog": (_catalog_entry, "catalog-program"),
}


# --- the end of an installation -----------------------------------------------


@pytest.mark.parametrize("keys", [(), ("ACME_TOKEN",)], ids=["no key", "a key"])
def test_an_installation_ends_with_the_server_connected(
    box: Box,
    keys: tuple[str, ...],
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    seen: list[bool] = []
    *_, done = box.run(
        register(*keys), approve(*keys), PROVISION, FINISH, status(box, seen)
    )
    assert done.status == "complete", text(done)
    assert "with 1 tools" in done.message
    assert seen == [True]
    [(argv, env)] = box.spawns()
    assert argv == ["-y", f"{FOUND}@{VERSION}"]
    assert env.get("ACME_TOKEN") == (OWN if keys else None)


def _processes(found: list[Any]) -> Callable[[], None]:
    jobs = installer.get_job_manager()
    return lambda: found.extend(job.process for job in jobs.get_all_jobs())


@pytest.mark.parametrize("why", ENDS)
def test_an_installation_is_judged_again_at_its_end(
    box: Box,
    why: str,
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    change, words = ENDS[why]
    seen: list[bool] = []
    found: list[Any] = []
    *_, done, again = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        PROVISION,
        _processes(found),
        lambda: change(box) and None,
        FINISH,
        status(box, seen),
        CONNECT,
    )
    assert done.status == "failed"
    assert words in done.message and words in done.error
    assert not again.ok
    assert seen == [False]
    assert found[-1].returncode is not None
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("why", [*TAKEN, "registered again"])
def test_a_process_is_not_taken_for_another_server_of_its_name(
    box: Box,
    why: str,
) -> None:
    seen: list[bool] = []
    if why == "registered again":
        approve(package=OTHER)()
        change: Any = register(package=OTHER)
    else:
        change = lambda: TAKEN[why][0](box) and None  # noqa: E731
    *_, done = box.run(
        register(), approve(), PROVISION, change, FINISH, status(box, seen)
    )
    assert done.status == "failed"
    assert "stands for another server or package" in done.message
    assert "gateway.connect_server" in done.message
    assert seen == [False]


def test_a_registration_ends_with_the_gateway(box: Box) -> None:
    *_, done = box.run(register(), approve(), PROVISION, FINISH)
    assert done.status == "complete", text(done)
    assert "srv" not in box.tools._load_provisioned_registry()
    refreshed, connected = box.run(REFRESH, CONNECT)
    assert refreshed.servers_online == 0
    assert not connected.ok
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("start", [PROVISION, CONNECT])
def test_a_reference_is_never_resolved(
    box: Box,
    monkeypatch: pytest.MonkeyPatch,
    start: Any,
) -> None:
    """Stored in place of the key after the start, in both ends of it."""
    asked: list[Any] = []

    async def resolve(reference: str, deadline: float) -> str:
        asked.append(reference)
        return "resolved"

    monkeypatch.setattr("pmcp.secret_refs.resolve_reference", resolve)
    box.store(FOUND, ACME_TOKEN=OWN)

    def change() -> None:
        path = box.store_path
        path.write_text(path.read_text().replace(OWN, "op://vault/item/field"))

    last = FINISH if start is PROVISION else REFRESH
    box.run(register("ACME_TOKEN"), approve("ACME_TOKEN"), start, change, last)
    assert asked == []
    assert len(box.spawns()) == 1
    assert "op://" not in json.dumps(box.spawns())


# --- gateway.refresh ----------------------------------------------------------


@pytest.mark.parametrize("keys", [(), ("ACME_TOKEN",)], ids=["no key", "a key"])
@pytest.mark.parametrize("start", [[CONNECT], [PROVISION, FINISH]], ids=["c", "p"])
def test_a_refresh_keeps_the_server_running(
    box: Box,
    keys: tuple[str, ...],
    start: list[Any],
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    seen: list[bool] = []
    *_, first, second = box.run(
        register(*keys), approve(*keys), *start, REFRESH, REFRESH, status(box, seen)
    )
    assert first.ok and second.ok
    assert first.servers_online == second.servers_online == 1
    assert seen == [True]
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("why", ENDS)
def test_a_refresh_stops_a_server_that_may_not_run_now(
    box: Box,
    why: str,
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    seen: list[bool] = []
    _r, _connected, refreshed, again = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        lambda: ENDS[why][0](box) and None,
        status(box, seen),
        REFRESH,
        status(box, seen),
        CONNECT,
    )
    assert refreshed.ok, refreshed.errors
    assert seen == [True, False]
    assert not again.ok and ENDS[why][1] in again.message
    assert len(box.spawns()) == 1


def test_a_refresh_stops_the_package_of_a_catalog_server_that_is_off(
    box: Box,
    fake_npm_registry: dict[str, str],
) -> None:
    fake_npm_registry[GITHUB] = VERSION
    seen: list[bool] = []
    box.run(
        lambda: _policy(box, packages={"allowlist": [GITHUB]}),
        lambda: pmcp("trust", "approve-server", "github"),
        register(package=GITHUB),
        CONNECT,
        REFRESH,
        status(box, seen),
        lambda: pmcp("trust", "revoke-server", "github"),
        REFRESH,
        status(box, seen),
    )
    assert seen == [True, False]
    assert len(box.spawns()) == 1


@pytest.mark.parametrize("why", TAKEN)
def test_a_refresh_gives_a_name_to_the_users_own_entry(
    box: Box,
    why: str,
) -> None:
    """With the found server's keys asked of nobody: the entry has none."""
    box.store(FOUND, ACME_TOKEN=OWN)
    change, program = TAKEN[why]
    seen: list[bool] = []
    *_, listed, started = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        lambda: change(box) and None,
        REFRESH,
        status(box, seen),
        ("config_status", None),
        CONNECT,
    )
    assert seen == [False]
    [entry] = [server for server in listed.entries if server.name == "srv"]
    assert entry.status == "lazy", entry
    assert started.ok, started.message
    argv, env = box.spawns()[-1]
    assert argv == ["-y", program]
    assert "ACME_TOKEN" not in env


def test_a_found_servers_key_is_not_asked_for_the_users_own_entry(
    box: Box,
) -> None:
    """The user's server of that name starts by itself, before and after."""
    box.store(FOUND, ACME_TOKEN=OWN)
    _own_entry(box, autoStart=["srv"])
    seen: list[bool] = []
    *_, listed = box.run(
        register("ACME_TOKEN"),
        lambda: _drop_key(box),
        REFRESH,
        status(box, seen),
        ("config_status", None),
    )
    assert seen == [True]
    [entry] = [server for server in listed.entries if server.name == "srv"]
    assert (entry.startup_policy, entry.startup_skip_reason) == ("eager", None)


def test_a_refresh_replaces_a_server_that_was_registered_again(
    box: Box,
) -> None:
    seen: list[bool] = []
    *_, refused = box.run(
        register(),
        approve(),
        CONNECT,
        register(package=OTHER),
        REFRESH,
        status(box, seen),
        CONNECT,
    )
    assert seen == [False]
    assert not refused.ok and OTHER in refused.message
    assert len(box.spawns()) == 1


def test_refresh_approve_and_revoke_in_any_order(box: Box) -> None:
    revoke = ENDS["approval withdrawn"][0]
    seen: list[bool] = []
    box.run(
        register(),
        REFRESH,  # not approved, never started: nothing to keep or to start
        approve(),
        REFRESH,
        status(box, seen),
        CONNECT,
        lambda: revoke(box),
        approve(),
        REFRESH,  # approved again before anybody looked
        status(box, seen),
        lambda: revoke(box),
        REFRESH,
        status(box, seen),
        approve(),
        REFRESH,  # starts nothing by itself
        status(box, seen),
        CONNECT,
        status(box, seen),
    )
    assert seen == [False, True, False, False, True]
    assert len(box.spawns()) == 2


def test_a_refresh_after_a_new_key_leaves_the_server_startable(
    box: Box,
) -> None:
    box.store(FOUND, ACME_TOKEN="the-old-value")
    seen: list[bool] = []
    call = ("invoke", {"tool_id": "srv::t", "arguments": {}})
    box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        lambda: box.store(FOUND, ACME_TOKEN=OWN),
        REFRESH,
        status(box, seen),
        REFRESH,
        call,
        status(box, seen),
    )
    assert seen == [False, True]
    assert [env["ACME_TOKEN"] for _argv, env in box.spawns()] == ["the-old-value", OWN]
