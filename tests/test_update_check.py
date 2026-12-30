"""What ``gateway.update_server`` runs and hands over before the restart.

A server with variables of its own is not tried out: its new version is only
downloaded, without them. The ``npx`` here is a stand-in, which writes down its
arguments and variables.
"""

from __future__ import annotations

import os
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli, secret_refs
from pmcp.config.loader import manifest_server_to_config
from pmcp.credential_state import CredentialUnavailableError
from pmcp.env_store import download_env
from pmcp.manifest.loader import load_manifest, named_variables
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from pmcp.uv_command import uvx_download_args
from tests.test_generic_credential_names import FAKE_NPX, Box
from tests.test_tools import MockClientManager

REAL = "fake-stored-key-of-this-server"
KEY = "SQUARE_ACCESS_TOKEN"  # where pmcp stores what the server reads as:
READ = "ACCESS_TOKEN"
TRY = ["-y", "square-mcp-server@latest", "--help"]
DOWNLOAD = ["-y", "-p", "square-mcp-server@latest", "node", "--version"]

#: Before it serves: a program that waits without its key, and npx without a network.
_FIRST = """
if os.path.exists({here!r} + "/offline"):
    sys.exit("npm error: no network")
if "--version" in sys.argv:
    sys.exit(0)
if os.path.exists({here!r} + "/broken"):
    sys.exit("SyntaxError")
if {read!r} not in os.environ and os.path.exists({here!r} + "/waits"):
    import time
    time.sleep(600)
for line in sys.stdin:"""


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Any) -> Box:
    allow_servers("square")
    box = Box(tmp_path, monkeypatch)
    first = _FIRST.format(here=str(tmp_path), read=READ)
    program = first.join(FAKE_NPX.split("\nfor line in sys.stdin:"))
    npx = tmp_path / "bin" / "npx"
    npx.write_text(program.format(python=sys.executable, log=str(box.log)))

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


def _update(box: Box, name: str = "square") -> tuple[Any, list[Any]]:
    [answer] = box.run(("update_server", {"server_name": name}))
    return answer, box.spawns()


@pytest.mark.parametrize("where", ["store", "exported", "entry", "overlay"])
def test_only_the_restart_gets_the_key(box: Box, where: str) -> None:
    (box.log.parent / "waits").touch()  # so it must not run before the restart
    if where == "store":
        box.store(**{KEY: REAL})
    elif where == "exported":
        box.monkeypatch.setenv(KEY, REAL)
    elif where == "entry":
        box.config({"square": {"env": {READ: REAL}}})
    else:
        box.overlay(server_env={"square": {READ: REAL}})
    box.monkeypatch.setenv("COPY_OF_IT", REAL)
    answer, [(download, given), (_start, started)] = _update(box)
    assert answer.ok and answer.restarted, answer.message
    assert download == DOWNLOAD
    assert READ not in given and REAL not in given.values()
    assert started[READ] == REAL


def test_only_the_restart_gets_the_further_variables(
    box: Box, allow_servers: Any
) -> None:
    allow_servers("aws-kb-retrieval")
    stored = {"AWS_ACCESS_KEY_ID": "fake-id", "AWS_SECRET_ACCESS_KEY": REAL}
    box.store(**stored)
    box.monkeypatch.setenv("AWS_REGION", "eu-central-1")
    box.monkeypatch.setenv("COPY_OF_IT", REAL)
    answer, [(download, given), (_start, started)] = _update(box, "aws-kb-retrieval")
    assert answer.ok and answer.restarted, answer.message
    assert download == DOWNLOAD
    further = {**stored, "AWS_REGION": "eu-central-1"}
    assert not {*further, "COPY_OF_IT"} & set(given)
    assert further == {name: started[name] for name in further}


@pytest.mark.parametrize("token", [False, True])
def test_a_further_reference_that_cannot_be_read_is_named(
    box: Box, allow_servers: Any, token: bool
) -> None:
    """Without a 1Password token, or if 1Password does not answer."""
    allow_servers("sentry")
    if token:

        async def answer_of_op(*_args: Any) -> str:
            raise CredentialUnavailableError("not_found")

        box.monkeypatch.setattr(secret_refs, "read_service_account_token", str)
        box.monkeypatch.setattr(secret_refs, "resolve_reference", answer_of_op)
    box.store(SENTRY_AUTH_TOKEN=REAL, SENTRY_HOST="op://vault/item/host")
    answer, spawns = _update(box, "sentry")
    assert not answer.ok and spawns == []
    assert ("Update probe not started" in answer.message) is token
    assert "credential_unavailable" in answer.message
    assert "SENTRY_HOST" in answer.message


def test_the_list_of_further_variables_is_enough() -> None:
    """The instructions need not name them."""
    for server in load_manifest().servers.values():
        silent = replace(server, env_instructions=None)
        assert set(server.further_vars) <= named_variables(silent)


async def test_the_further_variables_of_the_entry_that_runs_count(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OWN_REGION", "eu-central-1")
    [(command, given)] = await _ran(
        monkeypatch, PolicyManager(), ["name"], None, further_vars={"OWN_REGION": False}
    )
    assert command[-2:] == ["python", "--version"]
    assert "OWN_REGION" not in given


def test_a_download_that_fails_ends_the_update(box: Box) -> None:
    box.store(**{KEY: REAL})
    (box.log.parent / "offline").touch()
    answer, spawns = _update(box)
    assert not answer.ok and not answer.restarted
    assert answer.message == "Update command failed: npm error: no network"
    assert [argv for argv, _env in spawns] == [DOWNLOAD]


def test_the_restart_notices_a_version_that_does_not_start(box: Box) -> None:
    box.store(**{KEY: REAL})
    (box.log.parent / "broken").touch()
    answer, spawns = _update(box)
    assert spawns[0][0] == DOWNLOAD and len(spawns) > 1
    assert not answer.ok and not answer.restarted
    assert "could not restart the server" in answer.message


def test_a_server_without_variables_is_tried_out(box: Box) -> None:
    box.config({"mine": {"command": "npx", "args": ["-y", "square-mcp-server"]}})
    (box.log.parent / "broken").touch()
    answer, spawns = _update(box, "mine")
    assert answer.message == "Update command failed: SyntaxError"
    assert [argv for argv, _env in spawns] == [TRY]


def _env(env: dict[str, str], *named: str, **secrets: str) -> dict[str, str]:
    entry = LocalMcpServerConfig(command="npx", args=["own"], env=env)
    config = ResolvedServerConfig(name="own", source="user", config=entry)
    return download_env(config, secrets, named)


def test_nothing_of_the_entry_goes_along_but_what_the_download_needs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COPY_OF_IT", REAL)
    monkeypatch.setenv("HEADERS", "another value than the entry has")
    monkeypatch.setenv("REGISTRY_LOGIN_TOKEN", "for-a-private-registry")
    left_out = {
        "PLAIN": REAL,
        "HEADERS": '{"Authorization": "Bearer abc"}',
        "ENDPOINT": "https://api.example/mcp?key=abc",
        "MODE": "read-only",
        "PMCP_AUTH_TOKEN": "of-a-gateway",
    }
    needed = {
        "UV_INDEX_OWN_PASSWORD": "op://vault/item/field",
        "NPM_TOKEN": REAL,
        "NODE_AUTH_TOKEN": REAL,
        "HTTPS_PROXY": "http://proxy.example",
        "SSL_CERT_FILE": "/own/ca.pem",
        "NODE_EXTRA_CA_CERTS": "/own/extra.pem",
        "NODE_USE_SYSTEM_CA": "1",
        "SYSTEMROOT": "/own/windows",
    }
    env = _env({**left_out, **needed}, UV_INDEX_OWN_PASSWORD="resolved")
    assert not {*left_out, "COPY_OF_IT"} & set(env)
    assert needed | {"UV_INDEX_OWN_PASSWORD": "resolved"} == {k: env[k] for k in needed}
    assert env["REGISTRY_LOGIN_TOKEN"] == "for-a-private-registry"


@pytest.mark.parametrize("exported", [True, False])
def test_an_env_file_of_uv_is_never_read(
    monkeypatch: pytest.MonkeyPatch, exported: bool
) -> None:
    if exported:
        monkeypatch.setenv("UV_ENV_FILE", "/some/.env")
    assert "UV_ENV_FILE" not in _env({} if exported else {"UV_ENV_FILE": "/own/.env"})


@pytest.mark.parametrize(("value", "stays"), [("1234567", True), ("12345678", False)])
def test_only_a_longer_value_counts_as_a_copy(
    monkeypatch: pytest.MonkeyPatch, value: str, stays: bool
) -> None:
    monkeypatch.setenv("ANOTHER_SETTING", value)
    env = _env({"OWN": value})
    assert "OWN" not in env and ("ANOTHER_SETTING" in env) is stays


def test_a_short_key_leaves_paths_and_proxies_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Also a key that is part of a path, or is all of a proxy setting."""
    monkeypatch.setenv("NO_PROXY", "localhost")
    monkeypatch.setenv("MYSQL_HOST", "localhost")
    monkeypatch.setenv("NOT_A_COPY", "http://localhost:1")
    user = Path(os.environ["HOME"]).name
    env = _env({"LOGIN": "op://vault/item/user"}, "MYSQL_HOST", LOGIN=user)
    assert (env["HOME"], env["PATH"]) == (os.environ["HOME"], os.environ["PATH"])
    assert env["NO_PROXY"] == "localhost"
    assert env["NOT_A_COPY"] == "http://localhost:1"
    assert not {"LOGIN", "MYSQL_HOST"} & set(env)


@pytest.mark.parametrize(
    ("server", "second"),
    [
        ("mysql", "MYSQL_PASS"),
        ("aws-kb-retrieval", "AWS_SECRET_ACCESS_KEY"),
        ("chroma", "CHROMA_API_KEY"),
        ("azure", "AZURE_CLIENT_SECRET"),  # only the instructions name it
    ],
)
def test_the_other_exported_keys_of_a_catalog_server_stay_behind(
    monkeypatch: pytest.MonkeyPatch, server: str, second: str
) -> None:
    monkeypatch.setenv(second, REAL)
    entry = load_manifest().servers[server]
    env = download_env(manifest_server_to_config(entry), {}, named_variables(entry))
    assert REAL not in env.values()


def test_a_key_from_the_users_env_file_stays_behind() -> None:
    dotenv = Path(os.environ["HOME"], ".env")
    dotenv.write_text(f"BRIGHTDATA_API_TOKEN={REAL}\n")
    cli.load_startup_env(dotenv_path=str(dotenv))
    config = manifest_server_to_config(load_manifest().servers["brightdata"])
    assert isinstance(config.config, LocalMcpServerConfig)
    assert config.config.env == {"API_TOKEN": REAL}
    assert REAL not in download_env(config, {}, ()).values()


@pytest.mark.parametrize(
    ("args", "kept"),
    [
        (["name"], ["--from", "name"]),
        (["--from", "name", "--", "run"], ["--from", "name"]),
        (["--from=name", "run"], ["--from=name"]),
        (["--with", "x", "name"], ["--with", "x", "--from", "name"]),
        (
            ["--env-file", ".env", "-p", "3.12", "name"],
            ["-p", "3.12", "--from", "name"],
        ),
        (["--env-file=.env", "--from", "name", "run"], ["--from", "name"]),
    ],
)
def test_the_download_of_a_python_package(args: list[str], kept: list[str]) -> None:
    assert uvx_download_args(args) == [*kept, "python", "--version"]


@pytest.mark.parametrize(
    ("args", "env", "exported"),
    [
        (["name"], {"MODE": "x"}, False),
        (["--env-file", ".env", "name"], None, False),
        (["--env-file=.env", "name"], None, False),
        (["name"], None, True),
        (["name", "--env-file", "x"], None, None),  # the server's own argument
    ],
)
async def test_which_python_server_is_only_downloaded(
    monkeypatch: pytest.MonkeyPatch,
    args: list[str],
    env: dict[str, str] | None,
    exported: bool | None,
) -> None:
    if exported:
        monkeypatch.setenv("UV_ENV_FILE", ".env")
    [(command, given)] = await _ran(monkeypatch, PolicyManager(), args, env)
    download = ["--from", "name", "python", "--version"]
    tried = exported is None
    assert command == ["uvx", "--refresh", *(["name", "--help"] if tried else download)]
    assert not {"UV_ENV_FILE", "MODE"} & set(given)


async def test_the_policy_is_asked_again_before_the_download(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    policy = PolicyManager()

    async def resolve(_config: Any) -> dict[str, str]:
        monkeypatch.setattr(policy, "is_server_allowed", lambda _name: False)
        return {}

    monkeypatch.setattr(handlers, "resolve_spawn_env", resolve)
    assert await _ran(monkeypatch, policy, ["name"], None, "blocked by policy") == []


async def _ran(
    monkeypatch: pytest.MonkeyPatch,
    policy: PolicyManager,
    args: list[str],
    env: dict[str, str] | None,
    says: str = "Update command failed",
    **listed: Any,
) -> list[tuple[list[str], dict[str, str]]]:
    """What an update runs, and with which variables, if that fails."""
    entry = LocalMcpServerConfig(command="uvx", args=args, env=env)
    own = ResolvedServerConfig(name="own", source="user", config=entry, **listed)
    gateway = GatewayTools(
        client_manager=MockClientManager(),  # type: ignore[arg-type]
        policy_manager=policy,
    )
    ran: list[tuple[list[str], dict[str, str]]] = []

    async def probe(command: list[str], env: dict[str, str]) -> tuple[bool, str]:
        ran.append((command, env))
        return False, "no"

    monkeypatch.setattr(gateway, "_load_all_configured_servers", lambda: {"own": own})
    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)
    answer = await gateway.update_server({"server_name": "own"})
    assert not answer.ok and says in answer.message
    return ran
