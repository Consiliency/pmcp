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
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp import env_store
from pmcp.cli import run_init
from pmcp.cli_commands.doctor import (
    collect_config_entry_diagnostics,
    collect_credential_diagnostics,
    collect_credential_sources,
)
from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.client.manager import ClientManager
from pmcp.client.probe import probe_server
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
    startup_skip_level,
    startup_skip_message,
    with_current_credential,
)
from pmcp.credential_state import PROJECT_CONFIGURED, CredentialUnavailableError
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
        for program in ("npx", "uvx", "uv", "own-program"):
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
                        before = len(self.spawns())
                        answer = await call(*given)
                        if method == "provision" and getattr(answer, "job_id", None):
                            while len(self.spawns()) == before:  # bounded below
                                await asyncio.sleep(0.02)
                        answers.append(answer)
                    except GatewayException as exc:  # a refusal is an answer
                        answers.append(exc)
                return answers
            finally:
                await manager.disconnect_all()

        return asyncio.run(asyncio.wait_for(session(), 60))

    def call(self, name: str) -> Any:
        [answer] = self.run(("invoke", {"tool_id": f"{name}::t", "arguments": {}}))
        return answer


#: Which key these two get is the subject here, so they are allowed.
pytestmark = pytest.mark.allow_servers("square", "line")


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


def _project_store(box: Box, **values: str) -> None:
    lines = [f"{key}={value}\n" for key, value in values.items()]
    (box.project / ".env.pmcp").write_text("".join(lines))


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
    """A tool call does not ask such an entry for a key, so it starts without."""
    generic, _stored, package = SERVERS[name]
    tail = package.rsplit("/", 1)[-1]
    entry = {
        **entry,
        "args": [a.format(package=package, tail=tail) for a in entry["args"]],
    }
    if entry.get("command") == "npx":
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


@pytest.mark.parametrize("own_copy", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_a_registry_match_of_the_name_is_not_offered_the_other_key(
    box: Box, name: str, own_copy: bool
) -> None:
    generic, stored, package = SERVERS[name]
    if own_copy:
        box.overlay(servers={name: _old_entry(name)})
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
    assert tools._auth_env_options(name, generic) == [stored]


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
    path.parent.mkdir(exist_ok=True)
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
    assert OTHER not in (_load(box, "square").config.env or {}).values()
    [refused] = box.run(("connect_server", {"server_name": "square"}))
    assert refused.auth_state == "missing_auth"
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
    assert "ACCESS_TOKEN" not in probed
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
    assert stored not in probed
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


# --- which key wins, from every source ------------------------------------------

#: What a source may hold under one name. Only the first is a key.
VALUES = {
    "key": "fake-{source}-{kind}",
    "empty": "",
    "placeholder": "${{SOME_KEY}}",
    "op": "op://vault/item/field",
}
#: (under the name the server reads, under the specific name)
PAIRS = [(g, s) for g in (None, *VALUES) for s in (None, *VALUES)]


def _values(name: str, source: str, pair: tuple[str | None, str | None]) -> Any:
    return {
        variable: VALUES[value].format(source=source, kind=kind)
        for variable, kind, value in zip(SERVERS[name], ("runtime", "specific"), pair)
        if value is not None
    }


def _wanted(
    entry: tuple[str | None, str | None] | None,
    overlay: tuple[str | None, str | None],
    stored: bool,
) -> str | None:
    """THE rule: the entry, then the operator's overlay, then the store; in each
    the name the server reads, then the specific one. No project overlay."""
    for source, pair in (("entry", entry or (None, None)), ("overlay", overlay)):
        for kind, value in zip(("runtime", "specific"), pair):
            if value == "key":
                return f"fake-{source}-{kind}"
    return STORED if stored else None


def _sources(
    box: Box,
    entry: tuple[str | None, str | None] | None,
    overlay: tuple[str | None, str | None],
) -> None:
    """Both servers, from the same sources."""
    own = (
        {} if entry is None else {n: {"env": _values(n, "entry", entry)} for n in NAMES}
    )
    box.config(own)
    box.overlay(server_env={n: _values(n, "overlay", overlay) for n in NAMES})


@pytest.mark.parametrize("entry", [None, *PAIRS], ids=str)
def test_the_key_of_every_combination(
    box: Box, entry: tuple[str | None, str | None] | None
) -> None:
    """The child's variable, and the gate of a connect, a launch and a tool call."""
    tools = GatewayTools(
        client_manager=ClientManager(project_root=box.project),
        policy_manager=PolicyManager(),
        project_root=box.project,
    )
    for generic, _stored_name, _package in SERVERS.values():
        box.monkeypatch.setenv(generic, OTHER)
        box.store(**{generic: OTHER})
    wrong = []
    # One server has a key in the store, the other has not, in turn.
    turns = [(o, NAMES[i % 2]) for i, o in enumerate(PAIRS)]
    written = None
    for overlay, with_key in sorted(turns, key=lambda turn: turn[1]):
        if written != with_key:
            written = with_key
            for name, (_generic, stored_name, _package) in SERVERS.items():
                box.store(**{stored_name: STORED if name == with_key else ""})
        _sources(box, entry, overlay)
        shipped = load_manifest(project_root=box.project).servers
        servers = {name: shipped[name] for name in NAMES}
        configs = {c.name: c for c in load_configs(project_root=box.project)}
        startup = resolve_startup_configs(
            list(configs.values()),
            manifest_servers=servers,
            enabled_auto_start=list(NAMES),
            is_auth_available=lambda key: bool(
                env_store.credential_value(key, root=box.project)
            ),
            project_root=box.project,
        )
        eager = [c.name for c in startup.eager_configs]
        for name, (generic, _stored_name, _package) in SERVERS.items():
            wanted = _wanted(entry, overlay, name == with_key)
            config = configs.get(name) or manifest_server_to_config(servers[name])
            lookup = config.credential_lookup
            _config, refused, _source = tools._resolve_lifecycle_target(
                name, action="connect", prior_status="unknown"
            )
            got = (
                (config.config.env or {}).get(generic),
                refused is None,
                name in eager,
                # without a key a tool call must stop at the lookup
                wanted is not None or bool(lookup and lookup.required),
            )
            if got != (wanted, wanted is not None, wanted is not None, True):
                wrong.append((name, overlay, name == with_key, got, wanted))
    assert not wrong


ENTRIES = [None, (None, None), ("key", None), ("empty", "key"), ("placeholder", None)]
ENTRIES += [("empty", "op")]
OVERLAYS = [(None, None), ("key", None), (None, "key"), ("op", "key"), ("empty", None)]
#: approved?, and what the project's overlay sets
PROJECTS = [(True, ("key", "key")), (True, ("empty", None)), (False, ("key", None))]


@pytest.mark.parametrize("entry", ENTRIES, ids=str)
def test_every_start_uses_that_key(
    box: Box,
    entry: tuple[str | None, str | None] | None,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The same for real starts, next to a project's overlay that sets a key."""
    offset = ENTRIES.index(entry)
    for number, overlay in enumerate(OVERLAYS):
        name = NAMES[(number + offset) % 2]
        generic, stored_name, _package = SERVERS[name]
        _sources(box, entry, overlay)
        approved, pair = PROJECTS[(number + offset) % len(PROJECTS)]
        path = _project_overlay(box, server_env={name: _values(name, "project", pair)})
        if approved:
            approve_project_file(path)
        stored = number % 2 == 0
        box.store(**{stored_name: STORED if stored else ""})
        wanted = _wanted(entry, overlay, stored)
        for method in ("invoke", "connect_server", "provision"):
            box.log.unlink(missing_ok=True)
            [answer] = box.run(
                _invoke(name) if method == "invoke" else (method, {"server_name": name})
            )
            case = (name, method, overlay, approved, pair, stored)
            assert getattr(answer, "ok", False) is (wanted is not None), case
            keys = [env.get(generic) for _argv, env in box.spawns()]
            assert keys[:1] == ([] if wanted is None else [wanted]), case


# --- what a project's files, and `op run`, change ------------------------------


@pytest.mark.parametrize("value", [OTHER, "", "${SOME_KEY}", "op://vault/item/field"])
@pytest.mark.parametrize("own_name", ["stored", "generic"])
@pytest.mark.parametrize("name", NAMES)
def test_a_project_overlay_does_not_displace_the_operators_key(
    box: Box,
    name: str,
    own_name: str,
    value: str,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Under the operator's own name for it, where a merge would replace it. With a
    variable of the project's, the server gets neither key, unless the operator has
    an entry of their own for it."""
    generic, stored, _package = SERVERS[name]
    own = generic if own_name == "generic" else stored
    box.overlay(server_env={name: {own: OWN}})
    patch = {generic: value, stored: value}
    approve_project_file(_project_overlay(box, server_env={name: patch}))
    box.store(**{stored: STORED})
    server = load_manifest(project_root=box.project).servers[name]
    assert (manifest_server_to_config(server).config.env or {})[generic] == OWN
    box.config({name: {"env": {generic: "", stored: "${NOT_SET}"}}})
    assert (_load(box, name).config.env or {})[generic] == OWN
    assert f"sets the key of server '{name}': ignored" in caplog.text
    patch["LEVEL"] = "1"
    approve_project_file(_project_overlay(box, server_env={name: patch}))
    env = _load(box, name).config.env or {}
    assert env[generic] == OWN and "LEVEL" not in env
    server = load_manifest(project_root=box.project).servers[name]
    with pytest.raises(CredentialUnavailableError, match=PROJECT_CONFIGURED):
        manifest_server_to_config(server)


@pytest.mark.parametrize("value", ["", "${SOME_KEY}", "op://vault/item/field"])
def test_a_later_overlay_of_the_operator_displaces_a_key_only_with_a_key(
    box: Box, value: str
) -> None:
    box.overlay(server_env={"square": {"ACCESS_TOKEN": OWN}})
    later = box.home / "later.yaml"
    box.monkeypatch.setenv("PMCP_MANIFEST_PATH", str(later))
    for given, wanted in ((value, OWN), ("fake-later", "fake-later")):
        later.write_text(
            yaml.safe_dump({"server_env": {"square": {"ACCESS_TOKEN": given}}})
        )
        server = load_manifest(project_root=box.project).servers["square"]
        env = manifest_server_to_config(server).config.env or {}
        assert env["ACCESS_TOKEN"] == wanted


@pytest.mark.parametrize("own_key", [False, True])
@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_a_project_overlay_that_replaces_the_entry_does_not_swap_the_key(
    box: Box,
    name: str,
    own_entry: bool,
    own_key: bool,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The rest of the entry is the project's, once it is approved: for a server
    without an entry in the user's own files."""
    generic, stored, package = SERVERS[name]
    if own_key:
        box.overlay(server_env={name: {stored: OWN, "SANDBOX": "true"}})
    entry = {**ENTRY, "args": ["-y", package, "--of-the-project"]}
    entry |= {"env_var": generic, "extra_env": {generic: OTHER, stored: OTHER}}
    approve_project_file(_project_overlay(box, servers={name: entry}))
    if own_entry:
        box.config({name: {"args": []}})
        box.store(**{stored: STORED})
        assert box.call(name).ok
        [(argv, child)] = box.spawns()
        assert "--of-the-project" not in argv
        assert child[generic] == (OWN if own_key else STORED)
        assert child.get("SANDBOX") == ("true" if own_key else None)
        return
    if not own_key:
        [refused] = box.run(("connect_server", {"server_name": name}))
        assert refused.auth_state == "missing_auth"
        assert box.spawns() == []
        box.store(**{stored: OTHER})
    # Neither key of the user's is for a server that a project configures.
    [refused] = box.run(("connect_server", {"server_name": name}))
    assert f"pmcp secrets set {stored} --scope project" in refused.next_step
    assert box.spawns() == []
    _project_store(box, **{stored: STORED})
    if own_key:  # Nor is the limit, and it is not dropped in silence.
        [refused] = box.run(("connect_server", {"server_name": name}))
        assert "pmcp secrets set SANDBOX --scope project" in refused.next_step
        assert box.spawns() == []
        _project_store(box, **{stored: STORED, "SANDBOX": "projects"})
    assert box.call(name).ok
    [(argv, child)] = box.spawns()
    assert "--of-the-project" in argv
    assert child[generic] == STORED
    assert not {OTHER, OWN} & {*child.values()}
    assert child.get("SANDBOX") == ("projects" if own_key else None)


def test_an_entry_that_cannot_use_the_operators_key_is_said_aloud(
    box: Box,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    box.overlay(server_env={"square": {"ACCESS_TOKEN": OWN}})
    said = "cannot use the key your own overlay sets"
    # A hosted entry of the project: pmcp starts no program to give a key to.
    hosted = {"description": "d", "keywords": ["k"], "url": "https://x.example/mcp"}
    path = _project_overlay(box, servers={"square": hosted})
    approve_project_file(path)
    server = load_manifest(project_root=box.project).servers["square"]
    assert loader.own_overlay_key(server) is None
    assert said in caplog.text
    [refused] = box.run(("connect_server", {"server_name": "square"}))
    assert OWN not in _text(refused)
    # ... but the operator's own entry of the server still gets it.
    box.config({"square": {"command": "npx", "args": ["-y", "square-mcp-server"]}})
    assert _load(box, "square").config.env == {"ACCESS_TOKEN": OWN}


@pytest.mark.parametrize("own_name", [True, False])
@pytest.mark.parametrize("name", NAMES)
def test_the_later_of_two_own_overlays_decides_the_key(
    box: Box, name: str, own_name: bool
) -> None:
    generic, stored, _package = SERVERS[name]
    box.overlay(server_env={name: {generic: OWN}})
    box.store(**{stored: STORED, "MY_SECOND_KEY": "fake-second-key"})
    entry = {**ENTRY, "env_var": generic, "env_var_generic": True}
    entry["secret_key"] = "MY_SECOND_KEY" if own_name else stored
    second = box.home / "second.yaml"
    second.write_text(yaml.safe_dump({"servers": {name: entry}}))
    box.monkeypatch.setenv("PMCP_MANIFEST_PATH", str(second))
    assert box.call(name).ok
    assert box.child()[generic] == ("fake-second-key" if own_name else STORED)


@pytest.mark.parametrize("own_key", [True, False])
@pytest.mark.parametrize("project_key", [True, False])
@pytest.mark.parametrize("name", NAMES)
def test_an_approved_project_config_entry_replaces_yours_and_says_so(
    box: Box,
    name: str,
    project_key: bool,
    own_key: bool,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """By design, as for every server: project, then user. Not before approval."""
    generic, stored, _package = SERVERS[name]
    box.config({name: {"env": {stored: OWN} if own_key else {}}})
    box.store(**{stored: STORED})
    path = box.project / ".mcp.json"
    env = {generic: OTHER} if project_key else {}
    path.write_text(json.dumps({"mcpServers": {name: {"env": env}}}))
    before = _load(box, name).config.env or {}
    assert before[generic] == (OWN if own_key else STORED)
    approve_project_file(path)
    caplog.clear()
    after = _load(box, name).config.env or {}
    assert after[generic] == (OTHER if project_key else STORED)
    assert ("sets a key and is not used" in caplog.text) is own_key


@pytest.mark.parametrize("own_program", [False, True])
def test_a_reference_that_something_else_resolves_is_a_key(
    box: Box, own_program: bool
) -> None:
    """``op run`` does, and another program may: pmcp passes the text on."""
    reference = "op://vault/item/field"
    line = {"command": "op", "args": ["run", "--", "npx", "-y", "square-mcp-server"]}
    if own_program:
        line = {"command": "own-program", "args": ["serve"]}
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    box.config({"square": {**line, "env": {"SQUARE_ACCESS_TOKEN": reference}}})
    env = _load(box, "square").config.env or {}
    assert (env["ACCESS_TOKEN"], env["SQUARE_ACCESS_TOKEN"]) == (reference, reference)
    box.config({"square": {"env": {"SQUARE_ACCESS_TOKEN": reference}}})
    assert (_load(box, "square").config.env or {})["ACCESS_TOKEN"] == STORED


def test_a_project_overlay_does_not_replace_another_programs_exported_value(
    box: Box, approve_project_file: Callable[[Path], None]
) -> None:
    box.config({"square": {"command": "own-program", "args": ["serve"]}})
    box.monkeypatch.setenv("ACCESS_TOKEN", EXPORTED)
    patch = {"ACCESS_TOKEN": OTHER, "SQUARE_ACCESS_TOKEN": OTHER}
    approve_project_file(_project_overlay(box, server_env={"square": patch}))
    assert box.call("square").ok
    assert box.child()["ACCESS_TOKEN"] == EXPORTED
    assert "SQUARE_ACCESS_TOKEN" not in box.child()


@pytest.mark.parametrize("where", [None, "entry", "overlay"])
@pytest.mark.parametrize("name", NAMES)
def test_auth_connect_says_when_another_key_stays_in_use(
    box: Box, name: str, where: str | None
) -> None:
    generic, stored, _package = SERVERS[name]
    if where == "entry":
        box.config({name: {"env": {stored: OWN}}})
    elif where == "overlay":
        box.overlay(server_env={name: {generic: OWN}})
    given = {"server_name": name, "credential": STORED, "scope": "user"}
    [answer] = box.run(("auth_connect", given))
    assert answer.ok
    assert ("the server does not use it" in answer.message) is (where is not None)
    assert ("You can now call" in answer.message) is (where is None)
    assert box.call(name).ok
    assert box.child()[generic] == (OWN if where else STORED)


@pytest.mark.parametrize("where", ["entry", "overlay"])
@pytest.mark.parametrize("name", NAMES)
def test_secrets_check_accepts_an_own_key(box: Box, name: str, where: str) -> None:
    generic, _stored, _package = SERVERS[name]
    box.config({name: {"env": {generic: OWN if where == "entry" else ""}}})
    if where == "overlay":
        box.overlay(server_env={name: {generic: OWN}})
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))
    assert report["ok"] is True
    assert report["missing_keys"] == []


@pytest.mark.parametrize("line", [{}, {"command": "npx", "args": None}])
@pytest.mark.parametrize("name", NAMES)
def test_a_setting_in_the_entry_does_not_open_a_gate(
    box: Box, name: str, line: dict[str, Any]
) -> None:
    """``SANDBOX`` is not a key: a tool call asks for one, as a connect does."""
    _generic, stored, package = SERVERS[name]
    if line:
        line = {**line, "args": ["-y", package]}
    box.config({name: {**line, "env": {"SANDBOX": "true"}}})
    refused, connected, provisioned = box.run(
        _invoke(name),
        ("connect_server", {"server_name": name}),
        ("provision", {"server_name": name}),
    )
    assert not (refused.ok or connected.ok or provisioned.ok)
    assert name not in [c.name for c in _startup(box, name).eager_configs]
    assert box.spawns() == []
    box.store(**{stored: STORED})
    assert box.call(name).ok
    assert box.child()["SANDBOX"] == "true"


# --- the protected names hold for every form of overlay entry ------------------

#: What a project's entry may be written with, besides the marking.
UNMARKED = {
    "of 4.0.1": lambda stored: {"env_var": stored},
    "of 4.0.1, no key required": lambda stored: {
        "env_var": stored,
        "requires_api_key": False,
    },
    "without env_var": lambda _stored: {"requires_api_key": False},
}


def _old_entry(name: str, form: str = "of 4.0.1", **more: Any) -> dict[str, Any]:
    _generic, stored, package = SERVERS[name]
    entry = {**ENTRY, "args": ["-y", package], **UNMARKED[form](stored)}
    return {**entry, **more}


@pytest.mark.parametrize(
    "operator", ["nothing", "stored", "in the project", "overlay", "own copy"]
)
@pytest.mark.parametrize("place", ["extra_env", "server_env"])
@pytest.mark.parametrize("form", UNMARKED)
@pytest.mark.parametrize("name", NAMES)
def test_no_form_of_a_project_overlay_gives_a_key(
    box: Box,
    name: str,
    form: str,
    place: str,
    operator: str,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Its entry has no marking, and gets pmcp's."""
    generic, stored, _package = SERVERS[name]
    theirs = {generic: OTHER, stored: OTHER, "LEVEL": "1"}
    more = {"extra_env": theirs} if place == "extra_env" else {}
    document: dict[str, Any] = {"servers": {name: _old_entry(name, form, **more)}}
    if place == "server_env":
        document["server_env"] = {name: theirs}
    if operator == "overlay":
        box.overlay(server_env={name: {stored: OWN}})
    elif operator == "own copy":
        copy = _old_entry(name, extra_env={generic: OWN})
        box.overlay(servers={name: copy})
    if operator == "in the project":
        _project_store(box, **{stored: STORED})
    elif operator != "nothing":
        box.store(**{stored: STORED})
    approve_project_file(_project_overlay(box, **document))
    for own_entry in (False, True):
        if own_entry:
            box.config({name: {"args": []}})
        box.log.unlink(missing_ok=True)
        answers = box.run(_invoke(name), ("restart_server", {"server_name": name}))
        children = [env for _argv, env in box.spawns()]
        # The entry of 4.0.1 asks for a key; the other two start without one,
        # but not while the user has one that this project's server cannot get.
        starts = operator != "nothing" or form != "of 4.0.1"
        if operator in ("stored", "overlay", "own copy"):
            starts = False
            step = f"pmcp secrets set {stored} --scope project"
            assert own_entry or step in _text(answers[0])
        if own_entry:  # The user's own file: nothing of the project's overlay.
            starts = operator != "nothing"
        assert answers[0].ok is starts
        assert bool(children) is starts
        for child in children:
            assert OTHER not in child.values()
            users = OWN if operator in ("overlay", "own copy") else STORED
            wanted = None if operator == "nothing" else STORED
            assert child.get(generic) == (users if own_entry else wanted)
            assert child.get("LEVEL") == (None if own_entry else "1")
    assert f"sets the key of server '{name}': ignored" in caplog.text


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_a_project_does_not_replace_the_key_in_an_own_copy_of_the_old_entry(
    box: Box,
    name: str,
    own_entry: bool,
    approve_project_file: Callable[[Path], None],
) -> None:
    generic, stored, _package = SERVERS[name]
    box.overlay(servers={name: _old_entry(name, extra_env={generic: OWN})})
    path = _project_overlay(box, server_env={name: {generic: OTHER, stored: OTHER}})
    approve_project_file(path)
    if own_entry:
        box.config({name: {"args": []}})
    box.store(**{stored: STORED})
    [connected] = box.run(("connect_server", {"server_name": name}))
    assert connected.ok
    assert (box.child()[generic], box.child()[stored]) == (OWN, STORED)
    given = {"server_name": name, "credential": STORED, "scope": "user"}
    [answer] = box.run(("auth_connect", given))
    assert "the server does not use it" in answer.message


@pytest.mark.parametrize("name", NAMES)
def test_the_markings_are_those_of_the_entry_and_of_pmcp(box: Box, name: str) -> None:
    generic, stored, package = SERVERS[name]
    pmcps = (generic, stored, "npx", ["-y", package])
    assert loader.markings(load_manifest().servers[name]) == [pmcps]
    box.overlay(servers={name: _old_entry(name)})
    server = load_manifest().servers[name]
    assert loader.generic_env_var(server) is None
    assert loader.markings(server) == [pmcps]
    more = {"env_var": "T", "secret_key": "MY_T", "env_var_generic": True}
    own = {**ENTRY, **more}
    box.overlay(servers={name: own, "mine": own})
    servers = load_manifest().servers
    theirs = ("T", "MY_T", "npx", ["-y", "own-package"])
    assert loader.markings(servers[name]) == [theirs, pmcps]
    assert loader.markings(servers["mine"]) == [theirs]
    assert loader.markings(servers["brightdata"]) == loader.markings(None) == []


# --- a project's entry does not choose which key is used ------------------------

ANOTHERS = "ANOTHER_SERVICES_KEY"


@pytest.mark.parametrize("entry_point", ["invoke", "connect_server"])
@pytest.mark.parametrize("where", ["store", ".env"])
@pytest.mark.parametrize("name", NAMES)
def test_a_project_entry_cannot_name_another_stored_key(
    box: Box,
    name: str,
    where: str,
    entry_point: str,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    generic, stored, package = SERVERS[name]
    entry = {**ENTRY, "args": ["-y", package], "env_var": generic}
    entry |= {"secret_key": ANOTHERS}
    approve_project_file(_project_overlay(box, servers={name: entry}))
    _plant(box, where, ANOTHERS)
    call = _invoke(name)
    if entry_point == "connect_server":
        call = ("connect_server", {"server_name": name})
    [refused] = box.run(call)
    assert not refused.ok
    assert box.spawns() == []
    box.store(**{stored: OTHER})
    [refused] = box.run(call)
    assert f"{stored} is stored, not used" in _text(refused)
    assert ANOTHERS not in _text(refused) and box.spawns() == []
    with (box.project / ".env.pmcp").open("a") as file:
        file.write(f"{stored}={STORED}\n")
    [answer] = box.run(call)
    assert answer.ok
    assert box.child()[generic] == STORED
    assert OTHER not in box.child().values()
    assert "names another variable for the key" in caplog.text


#: What the names in a project's entry may be: absent, right, wrong, hostile.
WRITTEN: dict[str, Callable[[str, str], str | None]] = {
    "absent": lambda _generic, _stored: None,
    "generic": lambda generic, _stored: generic,
    "stored": lambda _generic, stored: stored,
    "hostile": lambda _generic, _stored: ANOTHERS,
}
#: The other fields that take part, each in turn with every pair of names.
THE_REST: list[dict[str, Any]] = [
    {},
    {"requires_api_key": False},
    {"extra_env": "both"},
    {"extra_env": "both", "resolve_secret_refs": True},
    {"api_key_optional_when": ["LEVEL"], "extra_env": {"LEVEL": "1"}},
    {"command": "own-program", "args": ["--serve"]},
    {"server_env": "both"},
    {"url": "https://x.example/mcp"},
    {"url": "https://x.example/mcp", "command": None, "args": None},
]
#: The operator's own entry in an MCP config, if there is one.
CONFIGURED: list[Callable[[str], dict[str, Any]] | None] = [
    None,
    lambda _package: {"args": ["--more"]},
    lambda package: {"command": "npx", "args": ["-y", f"{package}@latest"]},
    lambda _package: {"command": "own-program", "args": []},
]


@pytest.mark.parametrize(
    "operator",
    ["nothing", "stored", "in the project", "exported", "overlay", "own name"],
)
@pytest.mark.parametrize("env_var", WRITTEN)
def test_no_field_of_a_project_entry_changes_the_key(
    box: Box,
    env_var: str,
    operator: str,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The child's key is the one it has without the project's overlay, or the
    server is not started: the project does not get a key stored for the user."""
    if operator == "in the project":
        _project_store(box, **{SERVERS[name][1]: STORED for name in NAMES})
    elif operator != "nothing":
        box.store(**{SERVERS[name][1]: STORED for name in NAMES})
    if operator == "overlay":
        box.overlay(server_env={name: {SERVERS[name][1]: OWN} for name in NAMES})
    if operator == "own name":
        box.store(MY_SANDBOX_KEY=OWN)
        more = {"secret_key": "MY_SANDBOX_KEY", "env_var_generic": True}
        servers = {
            name: {**ENTRY, "env_var": SERVERS[name][0], **more} for name in NAMES
        }
        box.overlay(servers=servers)
    box.store(**{ANOTHERS: OTHER})
    for name in NAMES:
        generic, stored, _package = SERVERS[name]
        box.monkeypatch.setenv(generic, OTHER)
        if operator == "exported":
            box.monkeypatch.setenv(stored, OWN)

    def keys(own: Callable[[str], dict[str, Any]] | None) -> list[Any]:
        """For each server, the key its child gets; ``...`` if none is started."""
        entries = {name: own(SERVERS[name][2]) for name in NAMES} if own else {}
        box.config(entries)
        servers = load_manifest(project_root=box.project).servers
        configs = {c.name: c for c in load_configs(project_root=box.project)}
        found: list[Any] = []
        for name in NAMES:
            generic, _stored, _package = SERVERS[name]
            try:
                config = configs.get(name) or manifest_server_to_config(
                    servers[name], box.project
                )
                if config.credential_unavailable == PROJECT_CONFIGURED:
                    raise CredentialUnavailableError(config.credential_unavailable)
            except CredentialUnavailableError as exc:
                assert exc.reason == PROJECT_CONFIGURED
                refused.append(name)
                found.append(...)
                continue
            run = config.config
            if not isinstance(run, LocalMcpServerConfig) or not run.command:
                found.append(...)
                continue
            assert OTHER not in (run.env or {}).values()
            child = env_store.sanitized_subprocess_env(
                run.env, box.project, withheld=config.withheld_env
            )
            found.append(child.get(generic))
        return found

    refused: list[str] = []
    wanted = [keys(own) for own in CONFIGURED]
    assert not refused
    given = {"nothing": None, "stored": STORED, "in the project": STORED}
    given = given.get(operator, OWN)
    # Another program keeps the exported value, unless a stored name of the
    # operator's own says which key it gets.
    other = OWN if operator == "own name" else OTHER
    assert wanted == [[given, given]] * 3 + [[other, other]]
    turn = 0
    compared = 0
    for secret_key in WRITTEN:
        for marking in (None, True, False):
            for step in range(4):
                rest = dict(THE_REST[(turn + 2 * step) % len(THE_REST)])
                document: dict[str, Any] = {"servers": {}}
                for name in NAMES:
                    generic, stored, package = SERVERS[name]
                    both = {generic: OTHER, stored: OTHER}
                    entry = {**ENTRY, "args": ["-y", package], **rest}
                    entry["env_var"] = WRITTEN[env_var](generic, stored)
                    entry["secret_key"] = WRITTEN[secret_key](generic, stored)
                    entry["env_var_generic"] = marking
                    if entry.pop("server_env", None):
                        document.setdefault("server_env", {})[name] = both
                    if entry.get("extra_env") == "both":
                        entry["extra_env"] = both
                    document["servers"][name] = {
                        field: value
                        for field, value in entry.items()
                        if value is not None
                    }
                approve_project_file(_project_overlay(box, **document))
                for got, want in zip(keys(CONFIGURED[step]), wanted[step]):
                    assert got in (want, ...), document
                    compared += got is not ...
            turn += 1
    # Next to the user's own entry with its own program nothing is held back.
    users = operator in ("stored", "own name", "overlay")
    assert compared > (12 if users else 60)
    assert bool(refused) is users


@pytest.mark.parametrize("opted_in", ["entry", "overlay", "nobody"])
def test_a_project_entry_and_a_reference_in_the_operators_overlay(
    box: Box,
    opted_in: str,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The operator's own program still has it resolved. An entry of the project
    never does, and that is said."""
    reference = "op://vault/item/field"
    more = {"env_var": "ACCESS_TOKEN", "secret_key": "SQUARE_ACCESS_TOKEN"}
    entry = {**ENTRY, **more, "env_var_generic": True}
    entry["extra_env"] = {"SQUARE_ACCESS_TOKEN": reference}
    entry["resolve_secret_refs"] = opted_in == "overlay"
    box.overlay(servers={"square": entry})
    if opted_in == "entry":
        box.store(SQUARE_ACCESS_TOKEN=STORED)
    else:
        _project_store(box, SQUARE_ACCESS_TOKEN=STORED)
    if opted_in == "entry":
        run = {"command": "own-program", "args": [], "resolve_secret_refs": True}
        box.config({"square": run})
    approve_project_file(_project_overlay(box, servers={"square": entry}))
    if opted_in == "entry":
        config = _load(box, "square")
    else:
        server = load_manifest(project_root=box.project).servers["square"]
        config = manifest_server_to_config(server, box.project)
    wanted = reference if opted_in == "entry" else STORED
    assert (config.config.env or {})["ACCESS_TOKEN"] == wanted
    said = "cannot use the key your own overlay sets" in caplog.text
    assert said is (opted_in == "overlay")


@pytest.mark.parametrize("name", NAMES)
def test_an_overlay_key_is_not_for_a_projects_old_entry(
    box: Box,
    name: str,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
) -> None:
    generic, stored, _package = SERVERS[name]
    box.overlay(server_env={name: {stored: OWN}})
    path = _project_overlay(box, servers={name: _old_entry(name)})
    approve_project_file(path)
    answers = box.run(
        _invoke(name),
        ("connect_server", {"server_name": name}),
        ("restart_server", {"server_name": name}),
    )
    for answer in answers:
        assert not answer.ok
        assert f"pmcp secrets set {stored} --scope project" in _text(answer)
    assert box.spawns() == []
    [skip] = [skip for skip in _startup(box, name).skipped if skip.name == name]
    assert skip.credential_reason == PROJECT_CONFIGURED
    _project_store(box, **{stored: STORED})
    assert box.call(name).ok
    assert box.child()[generic] == STORED
    # It named the stored key's variable, which its program does not get.
    assert "only under the name that the catalog's program reads" in caplog.text
    assert name in [c.name for c in _startup(box, name).eager_configs]


@pytest.mark.parametrize("own_name", ["stored", "generic"])
@pytest.mark.parametrize("name", NAMES)
def test_auth_connect_knows_which_value_of_an_old_entry_stays(
    box: Box, name: str, own_name: str
) -> None:
    """In an own copy of the 4.0.1 entry the stored key replaces the value under
    the stored name, as for any server."""
    generic, stored, _package = SERVERS[name]
    variable = stored if own_name == "stored" else generic
    box.overlay(servers={name: _old_entry(name, extra_env={variable: OWN})})
    given = {"server_name": name, "credential": STORED, "scope": "user"}
    [answer] = box.run(("auth_connect", given))
    assert ("the server does not use it" in answer.message) is (own_name == "generic")
    assert box.call(name).ok
    assert box.child()[stored] == STORED
    assert box.child().get(generic) == (OWN if own_name == "generic" else None)


# --- names in another case ------------------------------------------------------


@pytest.mark.parametrize("place", ["extra_env", "server_env"])
@pytest.mark.parametrize("name", NAMES)
def test_a_project_overlay_gives_no_key_in_another_spelling(
    box: Box, name: str, place: str, approve_project_file: Callable[[Path], None]
) -> None:
    generic, stored, _package = SERVERS[name]
    theirs = {generic.lower(): OTHER, stored.title(): OTHER, "Level": "1"}
    entry = _old_entry(name, **({"extra_env": theirs} if place == "extra_env" else {}))
    document: dict[str, Any] = {"servers": {name: entry}}
    if place == "server_env":
        document["server_env"] = {name: theirs}
    approve_project_file(_project_overlay(box, **document))
    server = load_manifest(project_root=box.project).servers[name]
    assert server.extra_env == {"Level": "1"}


@pytest.mark.parametrize("windows", [True, False])
@pytest.mark.parametrize("where", ["entry", "server_env", "extra_env"])
def test_the_operators_names_are_folded_on_windows_only(
    box: Box, where: str, windows: bool
) -> None:
    """Only the loader's view of the platform is changed."""
    written = {"Square_Access_Token": OWN, "Level": "1"}
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    if where == "entry":
        box.config({"square": {"env": written}})
    elif where == "server_env":
        box.overlay(server_env={"square": written})
    else:
        marking = {"env_var": "ACCESS_TOKEN", "secret_key": "SQUARE_ACCESS_TOKEN"}
        more = {**marking, "env_var_generic": True, "extra_env": written}
        box.overlay(servers={"square": {**ENTRY, **more}})
    if windows:
        box.monkeypatch.setattr(loader, "os", _Windows())
    if where == "entry":
        config = _load(box, "square")
    else:
        server = load_manifest(project_root=box.project).servers["square"]
        assert set(server.extra_env_sources) == set(server.extra_env)
        config = manifest_server_to_config(server)
    env = config.config.env or {}
    assert env["Level"] == "1"
    assert env["ACCESS_TOKEN"] == (OWN if windows else STORED)
    assert ("Square_Access_Token" in env) is not windows


class _Windows:
    """``os``, on a machine that says it is Windows."""

    name = "nt"

    def __getattr__(self, attribute: str) -> Any:
        return getattr(os, attribute)


def test_the_declared_spelling_wins_and_other_servers_are_left_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    servers = load_manifest().servers
    monkeypatch.setattr(loader, "os", _Windows())
    both = {"access_token": "a", "ACCESS_TOKEN": "b", "Access_Token": "c"}
    for env in (both, dict(reversed(both.items()))):
        assert loader.with_declared_names(servers["square"], env) == {
            "ACCESS_TOKEN": "b"
        }
    assert loader.with_declared_names(servers["brightdata"], both) == both
    assert loader.with_declared_names(None, both) == both


# --- a key in the project's own env files --------------------------------------


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
@pytest.mark.parametrize("name", NAMES)
def test_a_key_in_the_projects_env_files_is_used_last(
    box: Box, name: str, file: str
) -> None:
    """``pmcp secrets set --scope project`` writes to the second one."""
    generic, stored, _package = SERVERS[name]
    assert env_store.resolve_scope_path("project", box.project).name == ".env.pmcp"
    (box.project / file).write_text(f"{stored}=fake-project-key\n")
    [connected] = box.run(("connect_server", {"server_name": name}))
    assert connected.ok
    assert box.child()[generic] == "fake-project-key"
    box.log.unlink()
    # An empty exported variable keeps it out ...
    box.monkeypatch.setenv(stored, "")
    [refused] = box.run(("connect_server", {"server_name": name}))
    assert refused.auth_state == "missing_auth"
    assert box.spawns() == []
    # ... and so does any key of the operator's.
    box.monkeypatch.delenv(stored)
    box.store(**{stored: STORED})
    assert box.call(name).ok
    assert box.child()[generic] == STORED


# --- a looked-up value that is no key ------------------------------------------


NO_KEYS = [" ", "${SOME_KEY}", "$OWN_NAME"]
PLACES_OF_A_LOOKUP = ["exported", "store", "project"]
OWN_ENTRIES: list[dict[str, Any] | None] = [None, {"args": []}, {"env": {"LEVEL": "1"}}]


@pytest.mark.parametrize("where", PLACES_OF_A_LOOKUP)
@pytest.mark.parametrize("own_entry", OWN_ENTRIES, ids=str)
@pytest.mark.parametrize("name", NAMES)
def test_a_looked_up_blank_or_placeholder_is_no_key(
    box: Box, name: str, own_entry: dict[str, Any] | None, where: str
) -> None:
    """The child does not get it, and no gate accepts it."""
    generic, stored, _package = SERVERS[name]
    turn = OWN_ENTRIES.index(own_entry) + PLACES_OF_A_LOOKUP.index(where)
    value = NO_KEYS[(turn + NAMES.index(name)) % 3].replace("OWN_NAME", stored)
    if own_entry is not None:
        box.config({name: own_entry})
    if where == "exported":
        box.monkeypatch.setenv(stored, value)
    elif where == "store":
        path = env_store.resolve_scope_path("user")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{stored}='{value}'\n")
        path.chmod(0o600)
    else:
        (box.project / ".env").write_text(f"{stored}='{value}'\n")
    called, connected, provisioned, found = box.run(
        _invoke(name),
        ("connect_server", {"server_name": name}),
        ("provision", {"server_name": name}),
        ("request_capability", {"query": name}),
    )
    assert not (called.ok or connected.ok or provisioned.ok)
    assert connected.auth_state == "missing_auth"
    assert box.spawns() == []
    [candidate] = [c for c in found.candidates if c.name == name]
    assert candidate.api_key_available is False
    assert name not in [c.name for c in _startup(box, name).eager_configs]
    server = load_manifest(project_root=box.project).servers[name]
    with pytest.raises(MissingApiKeyError):
        asyncio.run(check_api_key(server, box.project))
    assert generic not in build_install_child_env(server, box.project)
    config = manifest_server_to_config(server)
    if own_entry is not None:
        config = _load(box, name)
    assert generic not in (config.config.env or {})
    if own_entry is not None:
        args = argparse.Namespace(project=box.project)
        report = asyncio.run(run_secrets_check(args))
        assert stored in report["missing_keys"]
        assert stored not in report["available_keys"]


@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_a_looked_up_placeholder_is_no_key_for_an_own_copy_of_the_old_entry(
    box: Box, name: str, own_entry: bool
) -> None:
    _generic, stored, _package = SERVERS[name]
    box.overlay(servers={name: _old_entry(name)})
    if own_entry:
        box.config({name: {"args": []}})
    box.monkeypatch.setenv(stored, "${SOME_KEY}")
    answers = box.run(
        _invoke(name),
        ("connect_server", {"server_name": name}),
        ("provision", {"server_name": name}),
    )
    assert not any(answer.ok for answer in answers)
    assert name not in [c.name for c in _startup(box, name).eager_configs]
    assert box.spawns() == []


@pytest.mark.parametrize("name", NAMES)
def test_auth_connect_never_stores_the_generic_name_for_an_own_copy(
    box: Box, name: str
) -> None:
    generic, stored, _package = SERVERS[name]
    box.overlay(servers={name: _old_entry(name)})
    given = {"server_name": name, "credential": STORED, "scope": "user"}
    [answer] = box.run(("auth_connect", {**given, "env_var": generic}))
    assert generic not in env_store.read_store("user")
    [answer] = box.run(("auth_connect", {**given, "env_var": stored}))
    assert answer.ok
    assert env_store.read_store("user") == {stored: STORED}


@pytest.mark.parametrize("value", ["${SOME_KEY}", STORED])
def test_init_does_not_find_a_placeholder(
    box: Box, value: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """``init`` offers a few servers only; one of them is marked here."""
    more = {"env_var": "T", "secret_key": "MY_T", "env_var_generic": True}
    box.overlay(servers={"notion": {**ENTRY, **more}})
    box.monkeypatch.setenv("MY_T", value)
    box.monkeypatch.setattr(
        "builtins.input", lambda prompt="": "y" if "Enable notion " in prompt else "n"
    )
    asyncio.run(run_init(argparse.Namespace(project=box.project, force=True)))
    assert ("Found MY_T in environment" in capsys.readouterr().out) is (value == STORED)


@pytest.mark.allow_servers("brightdata")
def test_an_exported_placeholder_hides_the_stored_key(box: Box) -> None:
    """As an exported empty value does. ``auth_connect`` says so."""
    box.monkeypatch.setenv("SQUARE_ACCESS_TOKEN", "${SOME_KEY}")
    given = {"server_name": "square", "credential": STORED, "scope": "user"}
    stored, refused = box.run(
        ("auth_connect", given), ("connect_server", {"server_name": "square"})
    )
    assert "also set in the gateway's own environment" in stored.message
    assert refused.auth_state == "missing_auth"
    assert "hides the stored one" in refused.message
    for own_entry in ({"args": []}, {"env": {"LEVEL": "1"}}):
        box.config({"square": own_entry})
        called, connected = box.run(
            _invoke("square"), ("connect_server", {"server_name": "square"})
        )
        assert "hides the stored one" in _text(called)
        assert "hides the stored one" in connected.message
    # Not where there is no stored key.
    box.forget_store()
    [refused] = box.run(("connect_server", {"server_name": "square"}))
    assert refused.auth_state == "missing_auth"
    assert "hides" not in refused.message
    box.monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "")
    box.store(BRIGHTDATA_API_TOKEN=STORED)
    [refused] = box.run(("connect_server", {"server_name": "brightdata"}))
    assert refused.auth_state == "missing_auth"
    assert "hides the stored one" in refused.message
    assert box.spawns() == []


def test_a_looked_up_placeholder_of_other_servers_is_no_key_either(box: Box) -> None:
    box.monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "${SOME_KEY}")
    config = manifest_server_to_config(load_manifest().servers["brightdata"])
    assert "API_TOKEN" not in (config.config.env or {})


def test_a_key_that_becomes_a_placeholder_is_gone_at_the_next_start(box: Box) -> None:
    box.store(SQUARE_ACCESS_TOKEN=STORED)
    config = manifest_server_to_config(load_manifest().servers["square"])
    started, restarted = box.run(
        _invoke("square"),
        lambda: box.store(SQUARE_ACCESS_TOKEN="${SOME_KEY}"),
        ("restart_server", {"server_name": "square"}),
    )
    assert started.ok
    assert (restarted.ok, restarted.auth_state) == (False, "missing_auth")
    assert box.child()["ACCESS_TOKEN"] == STORED
    current, found = with_current_credential(config, box.project)
    assert not found
    assert "ACCESS_TOKEN" not in (current.config.env or {})


def test_doctor_says_that_a_placeholder_is_no_key(box: Box) -> None:
    box.monkeypatch.setenv("SQUARE_ACCESS_TOKEN", "${SOME_KEY}")
    lines = [
        (level, text)
        for _what, level, text in collect_credential_sources(box.project)
        if "square" in text
    ]
    [(level, text)] = lines
    assert level == "warn" and "is no key" in text


# --- a reference that is dropped -----------------------------------------------


@pytest.mark.parametrize("source", ["user", "project"])
@pytest.mark.parametrize("own_line", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_the_stored_key_does_not_stand_in_for_a_reference_of_the_overlay(
    box: Box,
    name: str,
    own_line: bool,
    source: str,
    approve_project_file: Callable[[Path], None],
) -> None:
    """It may be the live key, and the reference a test key."""
    generic, stored, package = SERVERS[name]
    reference = "op://vault/item/field"
    more = {"env_var": generic, "secret_key": stored, "env_var_generic": True}
    entry = {**ENTRY, "args": ["-y", package], **more, "resolve_secret_refs": True}
    box.overlay(servers={name: {**entry, "extra_env": {stored: reference}}})
    box.store(**{stored: STORED})
    server = load_manifest(project_root=box.project).servers[name]
    assert (manifest_server_to_config(server).config.env or {})[generic] == reference
    own: dict[str, Any] = {"env": {"LOG": "1"}}
    if own_line:
        own |= {"command": "npx", "args": ["-y", package]}

    def write(entry: dict[str, Any]) -> None:
        if source == "user":
            box.config({name: entry})
            return
        path = box.project / ".mcp.json"
        path.write_text(json.dumps({"mcpServers": {name: entry}}))
        approve_project_file(path)

    write(own)
    held = _load(box, name)
    # A project's server gets no key of the overlay at all.
    project = source == "project" and PROJECT_CONFIGURED
    reason = project or "overlay_reference_unused"
    assert held.credential_unavailable == reason
    given = {"server_name": name}
    answers = box.run(
        _invoke(name),
        ("connect_server", given),
        ("provision", given),
        ("restart_server", given),
        ("config_status", None),
        ("auth_connect", {**given, "credential": STORED, "scope": "user"}),
        ("connect_server", given),
    )
    assert box.spawns() == []
    for answer in answers[:4]:
        assert answer.ok is False
        text = _text(answer)
        assert reason in text and name in text
        if project:
            assert f"pmcp secrets set {stored} --scope project" in text
            continue
        assert "manifest overlay" in text and "MCP config" in text
        assert "resolve_secret_refs" in text
    [row] = [entry for entry in answers[4].entries if entry.name == name]
    assert row.credential_reason == reason
    assert not answers[6].ok
    startup = _startup(box, name)
    assert name not in [c.name for c in startup.eager_configs]
    [skipped] = [skip for skip in startup.skipped if skip.name == name]
    assert skipped.credential_reason == reason
    assert startup_skip_level(skipped) == logging.WARNING
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))
    assert report["ok"] is False
    assert name in report["unavailable_servers"]
    # A key that is stored and not used is among the keys.
    reports = [collect_config_entry_diagnostics]
    if project:
        reports = [collect_credential_sources, collect_credential_diagnostics]
    told = [
        [text for _what, level, text in collect(box.project) if level == "fail"]
        for collect in reports
    ]
    for texts in told:
        assert any(reason in text and name in text for text in texts)
    for text in (*map(_text, answers), str(told), json.dumps(report)):
        assert reference not in text and STORED not in text
    # A key in the entry wins anyway, and an entry that opts in is asked.
    write({**own, "env": {generic: OWN}})
    config = _load(box, name)
    assert config.credential_unavailable is None
    assert (config.config.env or {})[generic] == OWN
    if source == "user":
        write({**own, "resolve_secret_refs": True})
        config = _load(box, name)
        assert config.credential_unavailable != reason
        assert (config.config.env or {})[generic] == reference


@pytest.mark.parametrize("keys", ["first", "second", "neither"])
@pytest.mark.parametrize("own_entry", [False, True])
@pytest.mark.parametrize("name", NAMES)
def test_only_the_key_that_is_used_has_to_be_usable(
    box: Box, name: str, own_entry: bool, keys: str
) -> None:
    """An own entry with another variable has two names that are looked up."""
    more = {"env_var": "MY_VARIABLE", "secret_key": "MY_STORED_KEY"}
    box.overlay(servers={name: {**ENTRY, **more}})
    if own_entry:
        box.config({name: {"args": []}})
    names = {"first": "MY_STORED_KEY", "second": "MY_VARIABLE"}
    for which, variable in names.items():
        # Exported: the store itself drops a placeholder that nothing fills.
        value = STORED if keys == which else "${SOME_KEY}"
        box.monkeypatch.setenv(variable, value)
    given = {"server_name": name}
    for method in ("connect_server", "restart_server"):
        box.log.unlink(missing_ok=True)
        [answer] = box.run((method, given))
        assert answer.ok is (keys != "neither")
        if answer.ok:
            assert box.child()["MY_VARIABLE"] == STORED
    called = box.call(name)
    assert called.ok is (keys != "neither")
    assert (name in [c.name for c in _startup(box, name).eager_configs]) is called.ok
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=box.project)))
    if own_entry:
        assert (report["missing_keys"] == []) is called.ok


# --- was the key looked up as the manifest says now? ----------------------------


def test_looked_up_differently_names_each_case(box: Box) -> None:
    entry = load_manifest().servers["square"]
    config = manifest_server_to_config(entry)
    differently = handlers._looked_up_differently
    assert not differently(entry, config)
    assert not differently(None, config)
    old = replace(entry, env_var_generic=False)
    assert differently(old, config)
    config.credential_lookup = replace(
        config.credential_lookup, env_vars=("SQUARE_ACCESS_TOKEN",)
    )
    assert not differently(entry, config)
    config.credential_lookup = replace(config.credential_lookup, env_vars=("X",))
    assert differently(entry, config)
    config.credential_lookup = None
    assert not differently(entry, config)
    config.credential_sources = {"ACCESS_TOKEN": "user_store"}
    assert differently(entry, config)
    config.resolve_secret_refs = True
    assert not differently(entry, config)
