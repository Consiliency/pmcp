"""What ``gateway.update_server`` hands to a new version before the restart.

It tries out the newest version of a package with made-up keys. The ``npx`` and
``uvx`` here are stand-ins, which write down their arguments and variables.
"""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli
from pmcp.config.loader import manifest_server_to_config
from pmcp.env_store import MADE_UP_KEY, update_check_env
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from tests.test_generic_credential_names import FAKE_NPX, Box
from tests.test_tools import MockClientManager

REAL = "fake-stored-key-of-this-server"
KEY = "SQUARE_ACCESS_TOKEN"  # where pmcp stores what the server reads as:
READ = "ACCESS_TOKEN"
CHECK = ["-y", "square-mcp-server@latest", "--help"]
FETCH = ["-y", "-p", "square-mcp-server@latest", "node", "--version"]

#: Before it serves: stops as a program does that dislikes its key, or as npx does
#: without a network.
_STOPS = """
if os.path.exists({here!r} + "/offline") and "@latest" in " ".join(sys.argv):
    sys.exit("npm error code ENOTFOUND")
if os.path.exists({here!r} + "/picky") and "--help" in sys.argv:
    sys.exit("this key has the wrong form")
if os.path.exists({here!r} + "/broken") and "node" not in sys.argv:
    sys.exit("SyntaxError")
if "--version" in sys.argv:
    sys.exit(0)
for line in sys.stdin:"""


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Any) -> Box:
    allow_servers("square")
    box = Box(tmp_path, monkeypatch)
    stands_in = _STOPS.format(here=str(tmp_path)).join(
        FAKE_NPX.split("\nfor line in sys.stdin:")
    )
    npx = tmp_path / "bin" / "npx"
    npx.write_text(stands_in.format(python=sys.executable, log=str(box.log)))
    npx.chmod(npx.stat().st_mode | stat.S_IXUSR)

    async def version(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return "9.9.9", "npm"

    # The stand-in cannot say what npm would run.
    monkeypatch.setattr(
        handlers, "detect_package_type", lambda *_: ("npm", "square-mcp-server")
    )
    monkeypatch.setattr(
        handlers, "_detect_effective_version_pin", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(handlers, "get_package_version", version)
    return box


def _update(box: Box) -> tuple[Any, list[tuple[list[str], dict[str, str]]]]:
    [answer] = box.run(("update_server", {"server_name": "square"}))
    return answer, box.spawns()


@pytest.mark.parametrize("where", ["store", "exported", "entry", "overlay"])
def test_only_the_restart_gets_the_real_key(box: Box, where: str) -> None:
    if where == "store":
        box.store(**{KEY: REAL})
    elif where == "exported":
        box.monkeypatch.setenv(KEY, REAL)
    elif where == "entry":
        box.config({"square": {"env": {READ: REAL}}})
    else:
        box.overlay(server_env={"square": {READ: REAL}})
    answer, [(check, tried), (_start, started)] = _update(box)
    assert answer.ok and answer.restarted, answer.message
    assert check == CHECK
    assert tried[READ] == MADE_UP_KEY
    assert not any(REAL in value for value in tried.values())
    assert started[READ] == REAL


def test_a_program_that_dislikes_the_made_up_key_is_updated(box: Box) -> None:
    box.store(**{KEY: REAL})
    (box.log.parent / "picky").touch()
    answer, spawns = _update(box)
    assert answer.ok and answer.restarted, answer.message
    assert [argv for argv, _env in spawns][:2] == [CHECK, FETCH]
    assert not any(REAL in value for value in spawns[1][1].values())
    assert spawns[2][1][READ] == REAL and len(spawns) == 3


def test_a_download_that_fails_ends_the_update(box: Box) -> None:
    box.store(**{KEY: REAL})
    (box.log.parent / "offline").touch()
    answer, spawns = _update(box)
    assert not answer.ok and not answer.restarted
    assert answer.message.startswith("Update command failed: npm error code")
    assert [argv for argv, _env in spawns] == [CHECK, FETCH]


def test_a_new_version_that_does_not_start_says_what_the_check_could_not_tell(
    box: Box,
) -> None:
    box.store(**{KEY: REAL})
    (box.log.parent / "broken").touch()
    answer, _spawns = _update(box)
    assert not answer.ok and not answer.restarted
    assert "without the server's real key" in answer.message
    assert REAL not in answer.message


def test_without_a_key_a_program_that_stops_ends_the_update(box: Box) -> None:
    """Nothing was made up, so the version is the reason."""
    entry = {"command": "npx", "args": ["-y", "square-mcp-server"]}
    box.config({"mine": entry})
    (box.log.parent / "picky").touch()
    [answer] = box.run(("update_server", {"server_name": "mine"}))
    assert answer.message == "Update command failed: this key has the wrong form"
    assert [argv for argv, _env in box.spawns()] == [CHECK]


def _env(env: dict[str, str], *secrets: str, **more: Any) -> dict[str, str]:
    config = ResolvedServerConfig(
        name="own",
        source="user",
        config=LocalMcpServerConfig(command="npx", args=["own"], env=env),
        **more,
    )
    return update_check_env(config, dict.fromkeys(secrets, REAL))[0]


def test_what_is_made_up_and_what_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COPY_OF_IT", f"Bearer {REAL}")
    monkeypatch.setenv("NODE_AUTH_TOKEN", REAL)
    monkeypatch.setenv("REGISTRY_LOGIN_TOKEN", "for-a-private-registry")
    env = _env(
        {
            "FROM_OP": "op://vault/item/field",
            "MY_API_KEY": "written-in-the-entry",
            "DATABASE": "postgres://me:password@db.example/x",
            "BASE_URL": "https://self-hosted.example",
            "MODE": "read-only",
            "EMPTY_TOKEN": "",
            "UV_INDEX_OWN_PASSWORD": "for-the-download",
        },
        "FROM_OP",
    )
    assert env["FROM_OP"] == env["MY_API_KEY"] == env["COPY_OF_IT"] == MADE_UP_KEY
    assert env["DATABASE"] == f"postgres://{MADE_UP_KEY}.invalid"
    assert env["BASE_URL"] == "https://self-hosted.example"
    assert (env["MODE"], env["EMPTY_TOKEN"]) == ("read-only", "")
    # The download may need these, and no server of its own is known for them.
    assert env["UV_INDEX_OWN_PASSWORD"] == "for-the-download"
    assert env["NODE_AUTH_TOKEN"] == REAL
    assert env["REGISTRY_LOGIN_TOKEN"] == "for-a-private-registry"


@pytest.mark.parametrize("kind", ["home_dotenv", "project_files", "environment"])
def test_a_key_that_was_looked_up_is_made_up_under_any_name(kind: str) -> None:
    assert _env({"PLAIN": REAL}, credential_sources={"PLAIN": kind})["PLAIN"] == (
        MADE_UP_KEY
    )


def test_a_key_from_the_users_env_file_is_made_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    Path(os.environ["HOME"], ".env").write_text(f"BRIGHTDATA_API_TOKEN={REAL}\n")
    cli.load_startup_env(dotenv_path=os.path.join(os.environ["HOME"], ".env"))
    config = manifest_server_to_config(load_manifest().servers["brightdata"])
    assert isinstance(config.config, LocalMcpServerConfig)
    assert config.config.env == {"API_TOKEN": REAL}
    env, made_up = update_check_env(config, {})
    assert made_up and env["API_TOKEN"] == MADE_UP_KEY
    assert not any(REAL in value for value in env.values())


@pytest.mark.parametrize(
    ("args", "fetch"),
    [
        (["name"], ["--from", "name"]),
        (["--from", "name", "--", "run", "--own"], ["--from", "name"]),
        (["--from", "name", "run"], ["--from", "name"]),
        (["--from=name", "run"], ["--from=name"]),
        (["--with", "x", "name"], ["--with", "x", "--from", "name"]),
    ],
)
async def test_the_download_of_a_python_package_is_asked_for_alone(
    monkeypatch: pytest.MonkeyPatch, args: list[str], fetch: list[str]
) -> None:
    ran = await _commands(monkeypatch, PolicyManager(), args)
    assert ran[1:] == [["uvx", "--refresh", *fetch, "python", "--version"]]


async def test_the_policy_is_asked_again_before_the_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = PolicyManager()

    async def resolve(_config: Any) -> dict[str, str]:
        monkeypatch.setattr(policy, "is_server_allowed", lambda _name: False)
        return {}

    monkeypatch.setattr(handlers, "resolve_spawn_env", resolve)
    assert await _commands(monkeypatch, policy, ["name"], "blocked by policy") == []


async def _commands(
    monkeypatch: pytest.MonkeyPatch,
    policy: PolicyManager,
    args: list[str],
    says: str = "Update command failed",
) -> list[list[str]]:
    """The commands of an update whose every command fails."""
    entry = LocalMcpServerConfig(command="uvx", args=args, env={"API_KEY": REAL})
    own = ResolvedServerConfig(name="own", source="user", config=entry)
    gateway = GatewayTools(
        client_manager=MockClientManager(),  # type: ignore[arg-type]
        policy_manager=policy,
    )
    ran: list[list[str]] = []

    async def probe(command: list[str], env: Any = None) -> tuple[bool, str]:
        ran.append(command)
        return False, "no"

    monkeypatch.setattr(gateway, "_load_all_configured_servers", lambda: {"own": own})
    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)
    answer = await gateway.update_server({"server_name": "own"})
    assert not answer.ok and says in answer.message
    return ran
