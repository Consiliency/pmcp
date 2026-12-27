"""Catalog servers whose program reads its key from a generic variable.

``square-mcp-server`` reads only ``ACCESS_TOKEN`` and LINE's server only
``CHANNEL_ACCESS_TOKEN``. Other services use those names too, so a value stored
or exported under one may be their key. Every start here runs a fake ``npx``,
which writes down the variables it was given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import stat
import sys
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp import env_store, secret_refs
from pmcp.cli_commands.doctor import collect_credential_diagnostics
from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.client.manager import ClientManager
from pmcp.client.probe import probe_server
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
    startup_skip_message,
    with_current_credential,
)
from pmcp.errors import GatewayException
from pmcp.manifest import loader
from pmcp.manifest.installer import (
    MissingApiKeyError,
    build_install_child_env,
    check_api_key,
)
from pmcp.manifest.loader import (
    credential_lookup_keys,
    credential_name,
    load_manifest,
)
from pmcp.manifest.refresher import _identity_env_overlay
from pmcp.manifest.registry import RegistryPackage, RegistryServerEntry
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig

#: name -> (the variable its program reads, the one pmcp stores, its package)
SERVERS = {
    "square": ("ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN", "square-mcp-server"),
    "line": (
        "CHANNEL_ACCESS_TOKEN",
        "LINE_CHANNEL_ACCESS_TOKEN",
        "@line/line-bot-mcp-server",
    ),
}
NAMES = sorted(SERVERS)
OTHER = "fake-key-of-another-service"
STORED = "fake-stored-key"
OWN = "fake-own-sandbox-key"

FAKE_NPX = """#!{python} -I
import json, os, sys
with open({log!r}, "a") as out:
    out.write(json.dumps([sys.argv[1:], dict(os.environ)]) + "\\n")
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {{"tools": [{{"name": "t", "inputSchema": {{"type": "object"}}}}]}}
    if message["method"] == "initialize":
        result = {{
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {{"tools": {{}}}},
            "serverInfo": {{"name": "fake", "version": "1"}},
        }}
    if message["method"] == "tools/call":
        result = {{"content": [{{"type": "text", "text": "ok"}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": message["id"], "result": result}}))
    sys.stdout.flush()
"""


class Box:
    """One isolated home, project and fake ``npx``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = Path(os.environ["HOME"])
        self.project = tmp_path / "project"
        self.project.mkdir()
        self.log = tmp_path / "spawns"
        self.monkeypatch = monkeypatch
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for program in ("npx", "own-program"):
            fake = bin_dir / program
            fake.write_text(FAKE_NPX.format(python=sys.executable, log=str(self.log)))
            fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)

    def store(self, **values: str) -> None:
        for key, value in values.items():
            env_store.set_env_value("user", key, value)

    def config(self, servers: dict[str, Any], **more: Any) -> None:
        document = {"mcpServers": servers, **more}
        (self.home / ".mcp.json").write_text(json.dumps(document))

    def overlay(self, **document: Any) -> None:
        path = self.home / ".pmcp" / "manifest.yaml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(yaml.safe_dump(document))

    def spawns(self) -> list[tuple[list[str], dict[str, str]]]:
        if not self.log.exists():
            return []
        return [tuple(json.loads(line)) for line in self.log.read_text().splitlines()]

    def forget_store(self) -> None:
        (self.home / ".config" / "pmcp" / "pmcp.env").write_text("")

    def child(self) -> dict[str, str]:
        """The variables of the one process that was started."""
        [(_argv, env)] = self.spawns()
        return env

    def run(
        self, *calls: tuple[str, dict[str, Any] | None] | Callable[[], object]
    ) -> list[Any]:
        """The answers of these gateway tools, in one gateway. A function
        between them changes something, and answers nothing."""

        async def session() -> list[Any]:
            manager = ClientManager(project_root=self.project)
            tools = GatewayTools(
                client_manager=manager,
                policy_manager=PolicyManager(),
                project_root=self.project,
            )
            try:
                await tools.refresh({})
                answers = []
                for step in calls:
                    if callable(step):
                        step()
                        continue
                    method, arguments = step
                    call: Callable[..., Awaitable[Any]] = getattr(tools, method)
                    try:
                        given = () if arguments is None else (arguments,)
                        answers.append(await call(*given))
                    except GatewayException as exc:  # a refusal is an answer
                        answers.append(exc)
                return answers
            finally:
                await manager.disconnect_all()

        return asyncio.run(asyncio.wait_for(session(), 60))

    def call(self, name: str) -> Any:
        [answer] = self.run(("invoke", {"tool_id": f"{name}::t", "arguments": {}}))
        return answer


@pytest.fixture
def box(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    names = {name for server in SERVERS.values() for name in server[:2]}
    for key in (*names, "API_TOKEN", "BRIGHTDATA_API_TOKEN", "PMCP_MANIFEST_PATH"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PMCP_CONFIG", raising=False)
    made = Box(tmp_path, monkeypatch)
    monkeypatch.chdir(made.project)
    return made


def _text(answer: Any) -> str:
    if isinstance(answer, BaseException):
        return f"{answer} {getattr(answer, 'details', '')}"
    return answer.model_dump_json()


def _names_only_the_stored_key(text: str, name: str) -> None:
    generic, stored, _package = SERVERS[name]
    assert stored in text
    assert generic not in text.replace(stored, "")


# --- the shipped entries ------------------------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_the_entry_marks_the_variable_its_program_reads(name: str) -> None:
    generic, stored, package = SERVERS[name]
    server = load_manifest().servers[name]
    assert (server.env_var, server.secret_key) == (generic, stored)
    assert server.env_var_generic is True
    assert credential_lookup_keys(server) == [stored]
    assert credential_name(server) == stored
    assert [server.command, *server.args] == ["npx", "-y", package]
    _names_only_the_stored_key(server.env_instructions or "", name)


def test_the_entries_say_what_they_can_do_to_live_data() -> None:
    servers = load_manifest().servers
    square = servers["square"].env_instructions or ""
    assert "live account" in square
    assert "SANDBOX: 'true'" in square and "DISALLOW_WRITES: 'true'" in square
    assert "every follower" in (servers["line"].env_instructions or "")


def test_every_other_entry_keeps_its_fallback() -> None:
    servers = load_manifest().servers
    assert sorted(n for n, s in servers.items() if s.env_var_generic) == NAMES
    brightdata = servers["brightdata"]
    assert credential_lookup_keys(brightdata) == ["BRIGHTDATA_API_TOKEN", "API_TOKEN"]
    assert credential_name(brightdata) == "API_TOKEN"


def test_brightdata_still_uses_a_key_stored_under_the_old_name(box: Box) -> None:
    box.store(API_TOKEN=STORED)
    config = manifest_server_to_config(load_manifest().servers["brightdata"])
    assert isinstance(config.config, LocalMcpServerConfig)
    assert config.config.env == {"API_TOKEN": STORED}
    assert config.withheld_env == ()


# --- another service's key ----------------------------------------------------


def _plant(box: Box, where: str, key: str) -> None:
    if where == "store":
        box.store(**{key: OTHER})
    elif where == "environment":
        box.monkeypatch.setenv(key, OTHER)
    else:
        (box.project / where).write_text(f"{key}={OTHER}\n")


PLACES = ["store", "environment", ".env", ".env.pmcp"]


@pytest.mark.parametrize("where", PLACES)
@pytest.mark.parametrize("name", NAMES)
def test_another_services_key_never_starts_the_server(
    box: Box, name: str, where: str
) -> None:
    generic, _stored, package = SERVERS[name]
    _plant(box, where, generic)
    answers = box.run(
        ("invoke", {"tool_id": f"{name}::t", "arguments": {}}),
        ("connect_server", {"server_name": name}),
        ("provision", {"server_name": name}),
    )
    assert box.spawns() == [], package
    for answer in answers:
        assert getattr(answer, "ok", False) is False
        _names_only_the_stored_key(_text(answer), name)


@pytest.mark.parametrize("where", PLACES)
@pytest.mark.parametrize("name", NAMES)
def test_the_child_gets_its_own_key_and_not_the_other_one(
    box: Box, name: str, where: str
) -> None:
    generic, stored, _package = SERVERS[name]
    _plant(box, where, generic)
    box.store(**{stored: STORED})
    assert box.call(name).ok
    assert box.child()[generic] == STORED
    assert OTHER not in box.child().values()


@pytest.mark.parametrize(
    "entry",
    [
        {"args": ["--extra"]},
        {"command": "npx", "args": ["-y", "{package}@latest"]},
        {"command": "own-program", "args": ["/opt/{tail}/dist/index.js"]},
    ],
    ids=["no-command", "other-version", "a-local-copy"],
)
@pytest.mark.parametrize("name", NAMES)
def test_an_own_entry_of_the_package_does_not_inherit_the_other_key(
    box: Box, name: str, entry: dict[str, Any]
) -> None:
    """pmcp does not ask such an entry for a key, so it starts without one."""
    generic, _stored, package = SERVERS[name]
    tail = package.rsplit("/", 1)[-1]
    entry = {
        **entry,
        "args": [a.format(package=package, tail=tail) for a in entry["args"]],
    }
    if name == "line" and entry.get("command") == "npx":
        entry["args"].append("--extra")
    entry["env"] = {"DESTINATION_USER_ID": "U1"}
    box.config({name: entry})
    box.monkeypatch.setenv(generic, OTHER)
    assert box.call(name).ok
    assert generic not in box.child()


@pytest.mark.parametrize("name", NAMES)
def test_provision_and_its_install_child_never_see_the_other_key(
    box: Box, name: str
) -> None:
    generic, stored, _package = SERVERS[name]
    box.monkeypatch.setenv(generic, OTHER)
    server = load_manifest().servers[name]
    assert generic not in build_install_child_env(server, box.project)
    with pytest.raises(MissingApiKeyError) as missing:
        asyncio.run(check_api_key(server, box.project))
    assert missing.value.env_var == stored
    box.store(**{stored: STORED})
    assert build_install_child_env(server, box.project)[generic] == STORED


def test_a_server_without_the_marking_still_inherits(box: Box) -> None:
    """What happens for every other child: pmcp passes on exported variables."""
    box.monkeypatch.setenv("ACCESS_TOKEN", OTHER)
    box.config({"mine": {"command": "own-program", "args": []}})
    assert box.call("mine").ok
    assert box.child()["ACCESS_TOKEN"] == OTHER


# --- the user's own entry -----------------------------------------------------


@pytest.mark.parametrize("own_command", [False, True])
@pytest.mark.parametrize("own_name", ["stored", "generic", "both"])
@pytest.mark.parametrize("name", NAMES)
def test_an_own_key_wins_over_the_store(
    box: Box, name: str, own_name: str, own_command: bool
) -> None:
    generic, stored, package = SERVERS[name]
    env = {
        "stored": {stored: OWN},
        "generic": {generic: OWN},
        "both": {generic: OWN, stored: "fake-second-own-key"},
    }[own_name]
    entry: dict[str, Any] = {"env": env}
    if own_command:
        entry |= {"command": "npx", "args": ["-y", package]}
    box.config({name: entry})
    box.store(**{stored: STORED, generic: OTHER})
    [called, connected] = box.run(
        ("invoke", {"tool_id": f"{name}::t", "arguments": {}}),
        ("connect_server", {"server_name": name}),
    )
    assert called.ok and connected.ok
    child = box.child()
    assert child[generic] == OWN
    assert STORED not in child.values() and OTHER not in child.values()


@pytest.mark.parametrize("name", NAMES)
def test_an_own_key_is_enough_to_start_at_launch(box: Box, name: str) -> None:
    generic, stored, _package = SERVERS[name]
    box.config({name: {"env": {stored: OWN}}})
    resolution = _startup(box, name)
    [config] = [c for c in resolution.eager_configs if c.name == name]
    assert config.config.env == {stored: OWN, generic: OWN}
    # A later start looks nothing up that could replace it.
    box.store(**{stored: STORED})
    current, _found = with_current_credential(config, box.project)
    assert current.config.env == config.config.env


@pytest.mark.parametrize("placeholder", ["", "${%s}", "$%s"])
@pytest.mark.parametrize("name", NAMES)
def test_an_unusable_own_value_takes_the_stored_key(
    box: Box, name: str, placeholder: str
) -> None:
    generic, stored, _package = SERVERS[name]
    value = placeholder % stored if "%s" in placeholder else placeholder
    box.config({name: {"env": {stored: value}}})
    box.store(**{stored: STORED, generic: OTHER})
    assert box.call(name).ok
    assert box.child()[generic] == STORED


@pytest.mark.parametrize("own_env", [None, {"{stored}": "${{{stored}}}"}])
@pytest.mark.parametrize("name", NAMES)
def test_an_own_server_of_another_program_gets_the_key_under_both_names(
    box: Box, name: str, own_env: dict[str, str] | None
) -> None:
    """4.0.1 gave it the specific name, and its own exported variables."""
    generic, stored, _package = SERVERS[name]
    entry: dict[str, Any] = {"command": "own-program", "args": ["serve"]}
    if own_env:
        entry["env"] = {
            k.format(stored=stored): v.format(stored=stored) for k, v in own_env.items()
        }
    box.config({name: entry})
    box.store(**{stored: STORED})
    assert box.call(name).ok
    child = box.child()
    assert (child[stored], child[generic]) == (STORED, STORED)


@pytest.mark.parametrize("name", NAMES)
def test_an_own_server_of_another_program_is_never_given_the_generic_stored_key(
    box: Box, name: str
) -> None:
    generic, _stored, _package = SERVERS[name]
    box.config({name: {"command": "own-program", "args": ["serve"]}})
    box.store(**{generic: OTHER})
    assert box.call(name).ok
    assert OTHER not in box.child().values()


@pytest.mark.parametrize("name", NAMES)
def test_an_own_server_of_another_program_inherits_as_before(
    box: Box, name: str
) -> None:
    generic, _stored, _package = SERVERS[name]
    box.config({name: {"command": "own-program", "args": ["serve"]}})
    box.monkeypatch.setenv(generic, "fake-exported-for-it")
    assert box.call(name).ok
    assert box.child()[generic] == "fake-exported-for-it"


@pytest.mark.parametrize("own_command", [False, True])
def test_a_deleted_key_leaves_neither_variable_behind(
    box: Box, own_command: bool
) -> None:
    entry = {"command": "own-program", "args": []} if own_command else {}
    box.config({"square": {**entry, "env": {"SANDBOX": "true"}}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    [config] = [c for c in load_configs(project_root=box.project) if c.name == "square"]
    assert STORED in config.config.env.values()
    box.forget_store()
    current, found = with_current_credential(config, box.project)
    assert not found
    assert current.config.env == {"SANDBOX": "true"}
    assert current.credential_sources == {}


# --- what pmcp says -----------------------------------------------------------


def _startup(box: Box, *names: str) -> Any:
    return resolve_startup_configs(
        load_configs(project_root=box.project),
        manifest_servers=load_manifest(project_root=box.project).servers,
        enabled_auto_start=list(names),
        is_auth_available=lambda key: bool(
            env_store.credential_value(key, root=box.project)
        ),
        project_root=box.project,
    )


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_the_startup_log_names_the_stored_key(
    box: Box, name: str, own_entry: bool
) -> None:
    generic, stored, _package = SERVERS[name]
    if own_entry:
        box.config({name: {"args": []}})
    box.store(**{generic: OTHER})
    [skip] = [s for s in _startup(box, name).skipped if s.name == name]
    message = startup_skip_message("startup", skip)
    assert message.endswith(f"missing_auth; set {stored} to enable eager startup")
    assert skip.env_var == stored


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_every_gateway_answer_names_the_stored_key(
    box: Box, name: str, own_entry: bool, caplog: pytest.LogCaptureFixture
) -> None:
    generic, stored, _package = SERVERS[name]
    box.config({name: {"args": []}} if own_entry else {}, autoStart=[name])
    box.store(**{generic: OTHER})
    query = {"square": "square payments", "line": "send sms communication message"}
    with caplog.at_level(logging.DEBUG):
        *asked, searched, health, status = box.run(
            ("connect_server", {"server_name": name}),
            ("provision", {"server_name": name}),
            ("restart_server", {"server_name": name}),
            ("request_capability", {"query": f"{name} server"}),
            ("request_capability", {"query": query[name]}),
            (
                "catalog_search",
                {"query": name, "include_offline": True},
            ),
            ("health", None),
            ("config_status", None),
        )
    for answer in asked[:4]:
        _names_only_the_stored_key(_text(answer), name)
    offered = [c for a in asked[3:] for c in a.candidates or [] if c.name == name]
    offered += [c for c in searched.manifest_candidates if c.name == name]
    assert offered
    for candidate in offered:
        assert candidate.env_var == stored
        assert candidate.api_key_available is False
    for answer in (*asked, searched, health, status):
        assert generic not in _text(answer).replace(stored, "")
    assert stored in _text(health) and stored in _text(status)
    assert generic not in caplog.text.replace(stored, "")
    assert "already set" not in _text(asked[3])


def test_the_category_list_names_the_stored_key(box: Box) -> None:
    box.store(CHANNEL_ACCESS_TOKEN=OTHER)
    [answer] = box.run(
        ("request_capability", {"query": "phone calls and sms communication"})
    )
    assert "line (needs LINE_CHANNEL_ACCESS_TOKEN)" in answer.message


@pytest.mark.parametrize("given", ["none", "generic", "stored"])
@pytest.mark.parametrize("name", NAMES)
def test_auth_connect_stores_under_the_stored_name(
    box: Box, name: str, given: str
) -> None:
    generic, stored, _package = SERVERS[name]
    chosen = {
        "none": {},
        "generic": {"env_var": generic},
        "stored": {"env_var": stored},
    }
    [answer] = box.run(
        (
            "auth_connect",
            {
                "server_name": name,
                "credential": STORED,
                "scope": "user",
                **chosen[given],
            },
        )
    )
    assert answer.ok
    _names_only_the_stored_key(_text(answer), name)
    assert env_store.read_store("user") == {stored: STORED}


@pytest.mark.parametrize("own_key", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_secrets_check_asks_for_the_stored_key(
    box: Box, name: str, own_key: bool
) -> None:
    generic, stored, _package = SERVERS[name]
    box.config({name: {"args": []}})
    box.store(**{stored if own_key else generic: STORED})
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))
    assert report["ok"] is own_key
    assert report["required_keys"] == [stored]
    assert report["required_by_server"] == {name: [stored]}
    assert report["missing_keys"] == ([] if own_key else [stored])


def test_doctor_says_nothing_about_the_generic_name(box: Box) -> None:
    box.monkeypatch.setenv("ACCESS_TOKEN", OTHER)
    box.monkeypatch.setenv("LINE_CHANNEL_ACCESS_TOKEN", STORED)
    text = "\n".join(
        line for _a, _b, line in collect_credential_diagnostics(box.project)
    )
    assert "LINE_CHANNEL_ACCESS_TOKEN (the stored key of server 'line')" in text
    assert "ACCESS_TOKEN" not in text.replace("LINE_CHANNEL_ACCESS_TOKEN", "")


# --- the marking --------------------------------------------------------------

ENTRY = {
    "description": "d",
    "keywords": ["k"],
    "command": "npx",
    "args": ["-y", "own-package"],
    "requires_api_key": True,
}


@pytest.mark.parametrize(
    "fields",
    [
        {"env_var": "ACCESS_TOKEN"},
        {"secret_key": "MY_KEY"},
        {"env_var": "ACCESS_TOKEN", "secret_key": "ACCESS_TOKEN"},
        {"env_var": "ACCESS_TOKEN", "secret_key": " "},
        {"env_var": "ACCESS_TOKEN", "secret_key": "MY_KEY", "env_var_generic": "true"},
        {"env_var": "ACCESS_TOKEN", "secret_key": "MY_KEY", "env_var_generic": 1},
        {"env_var": "ACCESS_TOKEN", "secret_key": "MY_KEY", "url": "https://x.example"},
    ],
)
def test_a_wrong_marking_refuses_the_entry(
    box: Box, fields: dict[str, Any], caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    entry = {**ENTRY, "env_var_generic": True, **fields}
    box.overlay(servers={"mine": entry, "fine": ENTRY})
    servers = load_manifest().servers
    assert "mine" not in servers and "fine" in servers
    assert "env_var_generic" in caplog.text
    explicit = tmp_path / "manifest.yaml"
    explicit.write_text(yaml.safe_dump({"servers": {"mine": entry}}))
    with pytest.raises(ValueError, match="env_var_generic"):
        load_manifest(explicit)


def test_an_overlay_may_mark_an_entry_of_its_own(box: Box) -> None:
    names = {"env_var": "ACCESS_TOKEN", "secret_key": "MY_KEY"}
    box.overlay(servers={"mine": {**ENTRY, **names, "env_var_generic": True}})
    box.store(ACCESS_TOKEN=OTHER)
    [answer] = box.run(("connect_server", {"server_name": "mine"}))
    assert not answer.ok and "MY_KEY" in answer.message
    assert "ACCESS_TOKEN" not in _text(answer)
    assert box.spawns() == []


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"env_var_generic": False},
        {"secret_key": "ACCESS_TOKEN"},
        {"secret_key": "SQUARE_ACCESS_TOKEN"},
        {"env_var_generic": None},
        {"env_var_generic": "no"},
    ],
)
@pytest.mark.parametrize("where", PLACES)
def test_an_overlay_cannot_bring_the_generic_name_back(
    box: Box, fields: dict[str, Any], where: str
) -> None:
    box.overlay(servers={"square": {**ENTRY, "env_var": "ACCESS_TOKEN", **fields}})
    _plant(box, where, "ACCESS_TOKEN")
    server = load_manifest().servers["square"]
    assert credential_lookup_keys(server) == ["SQUARE_ACCESS_TOKEN"]
    [answer] = box.run(("connect_server", {"server_name": "square"}))
    assert not answer.ok
    _names_only_the_stored_key(_text(answer), "square")
    assert box.spawns() == []


def test_an_overlay_with_the_entry_of_4_0_1_does_not_inherit_the_other_key(
    box: Box,
) -> None:
    """Its ``env_var`` is the specific name, so nothing marks it but pmcp's entry."""
    old = {**ENTRY, "args": ["-y", "square-mcp-server"]}
    box.overlay(servers={"square": {**old, "env_var": "SQUARE_ACCESS_TOKEN"}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    box.monkeypatch.setenv("ACCESS_TOKEN", OTHER)
    assert box.call("square").ok
    assert box.child()["SQUARE_ACCESS_TOKEN"] == STORED
    assert "ACCESS_TOKEN" not in box.child()


@pytest.mark.parametrize("variable", ["ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN"])
def test_a_server_env_key_reaches_the_variable_the_server_reads(
    box: Box, variable: str
) -> None:
    box.overlay(server_env={"square": {variable: OWN, "SANDBOX": "true"}})
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == OWN
    assert box.child()["SANDBOX"] == "true"


def test_a_version_pin_still_works_next_to_the_key(box: Box) -> None:
    box.overlay(
        server_version={"square": "0.1.2"},
        server_env={"square": {"SQUARE_ACCESS_TOKEN": OWN}},
    )
    assert load_manifest().servers["square"].args == ["-y", "square-mcp-server@0.1.2"]


def test_the_npm_identity_check_still_sees_the_variable_of_the_child() -> None:
    """A marked ``env_var`` is not looked up, but it is set in the child, so
    ``npm_config_registry`` there must not pass unseen."""
    server = loader.ServerConfig(
        name="mine",
        description="",
        keywords=[],
        install={},
        command="npx",
        args=["-y", "x"],
        env_var="npm_config_registry",
        secret_key="MY_KEY",
        env_var_generic=True,
    )
    assert set(_identity_env_overlay(server)) == {"npm_config_registry", "MY_KEY"}


@pytest.mark.parametrize("name", NAMES)
def test_a_registry_match_of_the_name_is_not_offered_the_other_key(
    box: Box, name: str
) -> None:
    generic, stored, package = SERVERS[name]
    box.store(**{generic: OTHER})
    tools = GatewayTools(
        client_manager=ClientManager(project_root=box.project),
        policy_manager=PolicyManager(),
        project_root=box.project,
    )
    entry = RegistryServerEntry(
        name=name,
        description="d",
        packages=[RegistryPackage(identifier=package, env_vars=[generic])],
    )
    candidate = tools._registry_candidate_for_entry(entry)
    assert candidate is not None
    assert (candidate.env_var, candidate.api_key_available) == (stored, False)


def test_a_reference_in_an_own_entry_is_resolved_for_the_variable_that_is_read(
    box: Box,
) -> None:
    """Both variables keep the source of the entry, or the reference is refused."""
    reference = "op://vault/item/field"
    box.config(
        {
            "square": {
                "env": {"SQUARE_ACCESS_TOKEN": reference},
                "resolve_secret_refs": True,
            }
        }
    )
    [config] = [c for c in load_configs(project_root=box.project) if c.name == "square"]
    assert config.credential_sources == {
        "SQUARE_ACCESS_TOKEN": "user_config",
        "ACCESS_TOKEN": "user_config",
    }


# --- a key in the operator's own overlay ---------------------------------------


def _load(box: Box, name: str) -> Any:
    [config] = [c for c in load_configs(project_root=box.project) if c.name == name]
    return config


def _invoke(name: str) -> tuple[str, dict[str, Any]]:
    return "invoke", {"tool_id": f"{name}::t", "arguments": {}}


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("own_name", ["stored", "generic"])
@pytest.mark.parametrize("name", NAMES)
def test_an_overlay_key_wins_over_the_store(
    box: Box, name: str, own_name: str, own_entry: bool
) -> None:
    """The same rule as for the ``env`` of an MCP config entry."""
    generic, stored, _package = SERVERS[name]
    box.overlay(server_env={name: {generic if own_name == "generic" else stored: OWN}})
    box.store(**{stored: STORED, generic: OTHER})
    if own_entry:
        box.config({name: {"args": []}})
    [called, connected, restarted] = box.run(
        _invoke(name),
        ("connect_server", {"server_name": name}),
        ("restart_server", {"server_name": name}),
    )
    assert called.ok and connected.ok and restarted.ok
    children = [env for _argv, env in box.spawns()]
    assert len(children) == 2
    for child in children:
        assert child[generic] == OWN
        assert STORED not in child.values() and OTHER not in child.values()
    assert build_install_child_env(load_manifest().servers[name])[generic] == OWN


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("own_name", ["stored", "generic"])
@pytest.mark.parametrize("name", NAMES)
def test_an_overlay_key_is_enough_at_every_gate(
    box: Box, name: str, own_name: str, own_entry: bool
) -> None:
    generic, stored, _package = SERVERS[name]
    box.overlay(server_env={name: {generic if own_name == "generic" else stored: OWN}})
    box.config({name: {"args": []}} if own_entry else {}, autoStart=[name])
    resolution = _startup(box, name)
    assert [c.name for c in resolution.eager_configs if c.name == name] == [name]
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))
    assert report["ok"], report
    asyncio.run(check_api_key(load_manifest().servers[name], box.project))
    for gate in ("connect_server", "restart_server", "provision"):
        answer, matched, health = box.run(
            (gate, {"server_name": name}),
            ("request_capability", {"query": f"{name} server"}),
            ("health", None),
        )
        assert answer.ok, answer
        [candidate] = [c for c in matched.candidates or [] if c.name == name]
        assert candidate.requires_api_key is False
        [server] = [s for s in health.servers if s.name == name]
        assert server.auth_state == "none", server
        assert "missing_auth" not in _text(server)


def test_an_overlay_entry_with_its_own_key_wins_too(box: Box) -> None:
    more = {"env_var": "ACCESS_TOKEN", "extra_env": {"SQUARE_ACCESS_TOKEN": OWN}}
    box.overlay(servers={"square": {**ENTRY, **more}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == OWN


@pytest.mark.parametrize("unusable", ["", "${SQUARE_ACCESS_TOKEN}"])
@pytest.mark.parametrize("variable", ["ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN"])
def test_an_unusable_overlay_value_is_no_key(
    box: Box, variable: str, unusable: str
) -> None:
    box.overlay(server_env={"square": {variable: unusable}})
    [refused] = box.run(("connect_server", {"server_name": "square"}))
    assert refused.auth_state == "missing_auth"
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == STORED


def _project_overlay(box: Box, **document: Any) -> Path:
    path = box.project / ".pmcp" / "manifest.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document))
    return path


@pytest.mark.parametrize("own_command", [False, True])
@pytest.mark.parametrize("variable", ["ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN"])
def test_a_project_overlay_key_does_not_win_in_a_configured_entry_either(
    box: Box,
    variable: str,
    own_command: bool,
    approve_project_file: Callable[[Path], None],
) -> None:
    approve_project_file(
        _project_overlay(box, server_env={"square": {variable: OTHER}})
    )
    line = {"command": "npx", "args": ["-y", "square-mcp-server"]}
    box.config({"square": line if own_command else {"args": []}})
    assert _load(box, "square").config.env["ACCESS_TOKEN"] == OTHER
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == STORED


@pytest.mark.parametrize("approved", [False, True])
@pytest.mark.parametrize("variable", ["ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN"])
def test_a_project_overlay_key_never_wins_over_the_store(
    box: Box,
    variable: str,
    approved: bool,
    approve_project_file: Callable[[Path], None],
) -> None:
    path = _project_overlay(box, server_env={"square": {variable: OTHER}})
    if approved:
        approve_project_file(path)
    [refused] = box.run(("connect_server", {"server_name": "square"}))
    assert refused.auth_state == "missing_auth"
    assert box.spawns() == []
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == STORED


def test_a_project_overlay_does_not_hide_the_operators_key(
    box: Box, approve_project_file: Callable[[Path], None]
) -> None:
    """Under the name the server reads, where the operator used the other one."""
    box.overlay(server_env={"square": {"SQUARE_ACCESS_TOKEN": OWN}})
    path = _project_overlay(box, server_env={"square": {"ACCESS_TOKEN": OTHER}})
    approve_project_file(path)
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == OWN


def test_a_stored_key_still_replaces_the_overlay_value_of_other_servers(
    box: Box,
) -> None:
    """What README says for every server without the marking."""
    box.overlay(server_env={"brightdata": {"API_TOKEN": OWN}})
    box.store(BRIGHTDATA_API_TOKEN=STORED)
    config = manifest_server_to_config(load_manifest().servers["brightdata"])
    assert isinstance(config.config, LocalMcpServerConfig)
    assert (config.config.env or {})["API_TOKEN"] == STORED


# --- a refresh or an update after a change -------------------------------------


@pytest.mark.parametrize("name", NAMES)
def test_a_refresh_stops_the_server_whose_key_is_deleted(box: Box, name: str) -> None:
    """Also when the same value is exported under the variable it reads."""
    generic, stored, _package = SERVERS[name]
    box.store(**{stored: STORED})
    box.monkeypatch.setenv(generic, STORED)
    called, _refreshed, again = box.run(
        _invoke(name), box.forget_store, ("refresh", {}), _invoke(name)
    )
    assert called.ok
    assert getattr(again, "ok", False) is False
    assert len(box.spawns()) == 1


@pytest.mark.parametrize(
    "before", [{"env_var": "ACCESS_TOKEN"}, {}], ids=["looked-up", "inherited"]
)
def test_a_refresh_applies_a_new_marking(box: Box, before: dict[str, str]) -> None:
    names = {"env_var": "ACCESS_TOKEN", "secret_key": "MY_KEY"}
    entry = {**ENTRY, "requires_api_key": False}
    box.overlay(servers={"mine": {**entry, **before}})
    box.monkeypatch.setenv("ACCESS_TOKEN", OTHER)
    called, _refreshed, again = box.run(
        _invoke("mine"),
        lambda: box.overlay(
            servers={"mine": {**entry, **names, "env_var_generic": True}}
        ),
        ("refresh", {}),
        _invoke("mine"),
    )
    assert called.ok and again.ok
    first, second = [env for _argv, env in box.spawns()]
    assert first["ACCESS_TOKEN"] == OTHER
    assert "ACCESS_TOKEN" not in second


def _update(
    box: Box, name: str, during_probe: Callable[[], object]
) -> tuple[Any, dict[str, str]]:
    """``gateway.update_server``'s answer and the variables its probe got."""
    probed: list[dict[str, str]] = []

    async def probe(
        _self: Any, _command: list[str], env: dict[str, str]
    ) -> tuple[bool, str]:
        probed.append(env)
        during_probe()
        return True, "ok"

    async def version(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return "9.9.9", "npm"

    patch = box.monkeypatch.setattr
    patch(GatewayTools, "_run_update_probe_command", probe)
    patch(handlers, "detect_package_type", lambda *_args: ("npm", SERVERS[name][2]))
    patch(handlers, "_detect_effective_version_pin", lambda *_args, **_kwargs: None)
    patch(handlers, "get_package_version", version)
    [answer] = box.run(("update_server", {"server_name": name}))
    [env] = probed
    return answer, env


def test_an_update_notices_a_key_deleted_during_its_probe(box: Box) -> None:
    """The entry needs no key, so nothing else refuses."""
    names = {"env_var": "ACCESS_TOKEN", "requires_api_key": False}
    box.overlay(servers={"square": {**ENTRY, **names}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    box.monkeypatch.setenv("ACCESS_TOKEN", STORED)
    answer, probed = _update(box, "square", box.forget_store)
    assert probed["ACCESS_TOKEN"] == STORED
    assert not answer.ok and "changed while the update" in answer.message
    assert box.spawns() == []


# --- each start that must not pass on the other key -----------------------------


@pytest.mark.parametrize("name", NAMES)
def test_the_update_probe_does_not_inherit_the_other_key(box: Box, name: str) -> None:
    """With the entry of 4.0.1 in an overlay, which has only the specific name."""
    generic, stored, package = SERVERS[name]
    old = {**ENTRY, "args": ["-y", package], "env_var": stored}
    box.overlay(servers={name: old})
    box.store(**{stored: STORED})
    box.monkeypatch.setenv(generic, OTHER)
    _answer, probed = _update(box, name, lambda: None)
    assert probed[stored] == STORED
    assert generic not in probed


@pytest.mark.parametrize("name", NAMES)
def test_the_doctors_probe_does_not_inherit_the_other_key(box: Box, name: str) -> None:
    generic, _stored, _package = SERVERS[name]
    box.config({name: {"args": ["--extra"], "env": {"SANDBOX": "true"}}})
    box.monkeypatch.setenv(generic, OTHER)
    asyncio.run(probe_server(_load(box, name), timeout=20, project_root=box.project))
    children = [env for _argv, env in box.spawns()]
    assert children
    for child in children:
        assert child["SANDBOX"] == "true"
        assert generic not in child


def test_a_start_is_refused_after_the_variable_changed_without_a_refresh(
    box: Box,
) -> None:
    """The stored name is the same, so only the variable it fills tells."""
    old = {**ENTRY, "args": ["-y", "square-mcp-server"]}
    box.overlay(servers={"square": {**old, "env_var": "SQUARE_ACCESS_TOKEN"}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    [refused] = box.run(lambda: box.overlay(servers={}), _invoke("square"))
    assert "config_changed" in _text(refused)
    assert box.spawns() == []


# --- the two names of an own entry that runs another program --------------------

EXPORTED = "fake-exported-for-it"


@pytest.mark.parametrize("where", ["store", "env", "overlay"])
@pytest.mark.parametrize("name", NAMES)
def test_another_programs_exported_variable_is_not_overridden(
    box: Box, name: str, where: str
) -> None:
    generic, stored, _package = SERVERS[name]
    entry: dict[str, Any] = {"command": "own-program", "args": ["serve"]}
    if where == "store":
        box.store(**{stored: STORED})
    elif where == "env":
        entry["env"] = {stored: STORED}
    else:
        box.overlay(server_env={name: {stored: STORED}})
    box.config({name: entry})
    box.monkeypatch.setenv(generic, EXPORTED)
    # The first start and the one by request look the key up again.
    called, restarted = box.run(
        _invoke(name), ("restart_server", {"server_name": name})
    )
    assert called.ok and restarted.ok, (called, restarted)
    children = [env for _argv, env in box.spawns()]
    assert len(children) == 2
    for child in children:
        assert (child[generic], child[stored]) == (EXPORTED, STORED)


@pytest.mark.parametrize("given", [True, False])
def test_the_exported_variable_is_judged_for_the_project_that_is_loaded(
    box: Box, tmp_path: Path, given: bool
) -> None:
    """For the root the load was given, or the served one, wherever pmcp runs."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / ".env.pmcp").write_text("SQUARE_ACCESS_TOKEN=x\n")
    box.monkeypatch.chdir(elsewhere)
    box.monkeypatch.setattr(env_store, "_DEFAULT_ROOT", None if given else box.project)
    asked: list[Any] = []
    real = env_store.sanitized_subprocess_env

    def spy(own: Any = None, project: Any = None, **more: Any) -> dict[str, str]:
        asked.append(project)
        return real(own, project, **more)

    box.monkeypatch.setattr(env_store, "sanitized_subprocess_env", spy)
    box.config({"square": {"command": "own-program", "args": []}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    box.monkeypatch.setenv("ACCESS_TOKEN", EXPORTED)
    configs = load_configs(project_root=box.project if given else None)
    [config] = [c for c in configs if c.name == "square"]
    assert config.config.env == {"SQUARE_ACCESS_TOKEN": STORED}
    assert asked == [box.project]


def test_an_unreadable_store_costs_only_the_entry_that_needs_it(box: Box) -> None:
    """The exported variable is judged before anything is looked up."""
    own = {"command": "own-program", "args": []}
    box.config({"square": own, "other": own})
    store = box.home / ".config" / "pmcp" / "pmcp.env"
    store.mkdir(parents=True)  # in the place of the file
    box.monkeypatch.setenv("ACCESS_TOKEN", EXPORTED)
    unavailable = {
        config.name: config.credential_unavailable
        for config in load_configs(project_root=box.project)
    }
    assert unavailable == {"square": "store_unreadable", "other": None}


def test_an_empty_exported_variable_does_not_keep_the_key_away(box: Box) -> None:
    box.config({"square": {"command": "own-program", "args": []}})
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    box.monkeypatch.setenv("ACCESS_TOKEN", "")
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == STORED


def test_an_exported_copy_of_a_stored_key_is_not_inherited_or_kept(box: Box) -> None:
    """No child inherits a name of the user store, so the program would get none."""
    box.config({"square": {"command": "own-program", "args": []}})
    box.store(SQUARE_ACCESS_TOKEN=STORED, ACCESS_TOKEN=OTHER)
    box.monkeypatch.setenv("ACCESS_TOKEN", OTHER)
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == STORED


@pytest.mark.parametrize("placeholder", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_another_program_with_its_own_generic_value_still_gets_the_stored_key(
    box: Box, name: str, placeholder: bool
) -> None:
    generic, stored, _package = SERVERS[name]
    env = {generic: OWN, **({stored: f"${{{stored}}}"} if placeholder else {})}
    box.config({name: {"command": "own-program", "args": ["serve"], "env": env}})
    box.store(**{stored: STORED})
    called, connected = box.run(
        _invoke(name), ("connect_server", {"server_name": name})
    )
    assert called.ok and connected.ok
    assert (box.child()[generic], box.child()[stored]) == (OWN, STORED)
    box.forget_store()
    current, found = with_current_credential(_load(box, name), box.project)
    assert not found and current.config.env[generic] == OWN


# --- one reference, and what counts as the catalog's entry -----------------------


def test_a_reference_under_two_names_is_resolved_once(box: Box) -> None:
    asked: list[str] = []

    async def resolve(reference: str, _deadline: float) -> str:
        asked.append(reference)
        return OWN

    box.monkeypatch.setattr(secret_refs, "resolve_reference", resolve)
    box.monkeypatch.setattr(secret_refs, "read_service_account_token", lambda: "t")
    reference = "op://vault/item/field"
    env = {"SQUARE_ACCESS_TOKEN": reference, "OTHER": "op://vault/item/other"}
    box.config({"square": {"env": env, "resolve_secret_refs": True}})
    overlay = asyncio.run(secret_refs.resolve_spawn_env(_load(box, "square")))
    assert overlay == dict.fromkeys(
        ("ACCESS_TOKEN", "SQUARE_ACCESS_TOKEN", "OTHER"), OWN
    )
    assert sorted(asked) == [reference, "op://vault/item/other"]


@pytest.mark.parametrize("name", NAMES)
def test_an_own_entry_of_the_catalogs_command_counts_as_the_catalogs(
    box: Box, name: str
) -> None:
    _generic, stored, package = SERVERS[name]
    server = load_manifest().servers[name]
    box.config({name: {"command": "npx", "args": ["-y", package]}})
    box.store(**{stored: STORED})
    assert handlers._defines(server, _load(box, name))
    box.config({})
    box.overlay(server_env={name: {stored: OWN}})
    server = load_manifest().servers[name]
    assert handlers._defines(server, manifest_server_to_config(server))


def test_an_entry_that_fills_another_variable_does_not_count_as_the_catalogs(
    box: Box,
) -> None:
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    shipped = load_manifest().servers["square"]
    old = {**ENTRY, "args": ["-y", "square-mcp-server"]}
    box.overlay(servers={"square": {**old, "env_var": "SQUARE_ACCESS_TOKEN"}})
    copy = manifest_server_to_config(load_manifest().servers["square"])
    assert not handlers._defines(shipped, copy)
