"""Keys of a server that an agent found: only what is stored for its npm package.

Every start here runs a fake ``npx``, which writes down its arguments and the
variables it was given. The gateway, its client manager and the installer are the
real ones; only the npm registry is a stand-in.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shlex
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from pmcp import cli, env_store
from pmcp.cli_commands.secrets import run_secrets_check, run_secrets_sync
from pmcp.client.manager import ClientManager
from pmcp.errors import GatewayException
from pmcp.manifest.registry import RegistryPackage, RegistryServerEntry
from pmcp.package_approvals import (
    PackageApprovalError,
    list_package_approvals,
    package_approvals_path,
)
from pmcp.package_keys import storage_name
from pmcp.policy.policy import PolicyManager
from pmcp.remote_auth import resolve_remote_headers
from pmcp.tools.handlers import GatewayTools

FOUND = "found-mcp"
OTHER = "@other/found-mcp"
VERSION = "1.2.3"
OWN = "own-value-of-the-package"
FOREIGN = "somebody-elses-value"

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
    print(json.dumps({{"jsonrpc": "2.0", "id": message["id"], "result": result}}))
    sys.stdout.flush()
"""


class Box:
    """One isolated home with a project in it, and one gateway."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.home = Path(os.environ["HOME"])
        self.project = self.home / "work"
        self.project.mkdir()
        self.log = tmp_path / "spawns"
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        fake = bin_dir / "npx"
        fake.write_text(FAKE_NPX.format(python=sys.executable, log=str(self.log)))
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        monkeypatch.setenv("PATH", str(bin_dir), prepend=os.pathsep)
        monkeypatch.chdir(self.project)

    @property
    def store_path(self) -> Path:
        return self.home / ".config" / "pmcp" / "pmcp.env"

    def store(self, package: str | None = None, **values: str) -> None:
        for name, value in values.items():
            key = storage_name(package, name) if package else name
            env_store.set_env_value("user", key, value)

    def spawns(self) -> list[tuple[list[str], dict[str, str]]]:
        if not self.log.exists():
            return []
        return [tuple(json.loads(line)) for line in self.log.read_text().splitlines()]

    def run(self, *steps: tuple[str, dict[str, Any]] | Callable[[], object]) -> Any:
        """The answers of these gateway tools, in one gateway; the only one, if
        there is one. A function between them changes something."""

        async def session() -> list[Any]:
            manager = ClientManager(project_root=self.project)
            tools = GatewayTools(
                client_manager=manager,
                policy_manager=PolicyManager(),
                project_root=self.project,
            )
            answers: list[Any] = []
            try:
                await tools.refresh({})
                for step in steps:
                    if callable(step):
                        await asyncio.to_thread(step)  # it may run a loop
                        continue
                    method, arguments = step
                    before = len(self.spawns())
                    try:
                        answer = await getattr(tools, method)(arguments)
                    except GatewayException as exc:  # a refusal is an answer
                        answer = exc
                    if method == "provision" and getattr(answer, "job_id", None):
                        while len(self.spawns()) == before:  # bounded below
                            await asyncio.sleep(0.02)
                    answers.append(answer)
            finally:
                await manager.disconnect_all()
            return answers

        answers = asyncio.run(asyncio.wait_for(session(), 60))
        return answers[0] if len(answers) == 1 else answers


@pytest.fixture
def box(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fake_npm_registry: dict[str, str],
) -> Box:
    fake_npm_registry.update({FOUND: VERSION, OTHER: VERSION})
    for key in ("PMCP_MANIFEST_PATH", "PMCP_CONFIG", "ACME_TOKEN", "ACME_SECRET"):
        monkeypatch.delenv(key, raising=False)
    return Box(tmp_path, monkeypatch)


def pmcp(*argv: str, value: str | None = None) -> None:
    """Run one ``pmcp`` command; ``value`` is typed when it asks for one."""

    def typed(prompt: str) -> str:
        assert value is not None, f"asked for a value: {prompt}"
        return value

    with patch("sys.argv", ["pmcp", *argv]), patch("getpass.getpass", typed):
        if argv[0] == "trust":  # without the startup load: it is another process
            asyncio.run(cli.async_main(cli.parse_args()))
            return
        with patch("sys.stdin.isatty", lambda: True):
            cli.main()


def register(*keys: str, package: str = FOUND, name: str = "srv") -> Any:
    arguments = {"package": package, "server_name": name, "env_vars": [*keys]}
    return "register_discovered_server", arguments


def approve(*keys: str, package: str = FOUND) -> Callable[[], None]:
    more = ["--keys", ",".join(keys)] if keys else []
    return lambda: pmcp("trust", "approve-package", f"{package}@{VERSION}", *more)


CONNECT = ("connect_server", {"server_name": "srv"})
PROVISION = ("provision", {"server_name": "srv"})


def auth(credential: str = OWN, **more: str) -> Any:
    return "auth_connect", {"server_name": "srv", "credential": credential, **more}


def text(answer: Any) -> str:
    if isinstance(answer, BaseException):
        return f"{answer} {getattr(answer, 'details', '')}"
    return str(answer.model_dump_json())


def commands(answer: Any) -> list[list[str]]:
    """The arguments of every ``pmcp`` command an answer tells to run."""
    said = answer if isinstance(answer, str) else answer.message
    found = re.findall(r"pmcp ((?:secrets set|trust approve-package)[^`;\n]*)", said)
    assert found, said
    return [shlex.split(line) for line in found]


# --- what reaches the process -------------------------------------------------


def _source(box: Box, monkeypatch: pytest.MonkeyPatch, where: str) -> list[str]:
    """Put somebody else's key ``where``; the names it is known by."""
    if where == "catalog server":
        box.store(POSTGRES_URL=FOREIGN)
        monkeypatch.setenv("REDIS_URL", FOREIGN)
        return ["POSTGRES_URL", "REDIS_URL"]
    if where == "user store":
        box.store(ORDINARY_NAME=FOREIGN, ACME_TOKEN=FOREIGN)
        monkeypatch.setenv("ORDINARY_NAME", FOREIGN)
        return ["ORDINARY_NAME", "ACME_TOKEN"]
    if where == "home .env":
        (box.home / ".env").write_text(f"MY_LOGIN={FOREIGN}\nACME_TOKEN={FOREIGN}\n")
        # Also exported, as a shell that reads the file does.
        monkeypatch.setenv("MY_LOGIN", FOREIGN)
        return ["MY_LOGIN", "ACME_TOKEN"]
    if where in (".env", ".env.pmcp"):
        lines = f"PROJECT_LOGIN={FOREIGN}\nACME_TOKEN={FOREIGN}\n"
        (box.project / where).write_text(lines)
        monkeypatch.setenv("PROJECT_LOGIN", FOREIGN)
        return ["PROJECT_LOGIN", "ACME_TOKEN"]
    if where == "exported":
        names = ["ACME_TOKEN", "NPM_TOKEN", "BILLING_API_KEY2", "MYSQL_PWD", "X_PASS"]
        for name in (*names, "PMCP_AUTH_TOKEN", "PMCP_ANYTHING"):
            monkeypatch.setenv(name, FOREIGN)
        return names
    if where == "exported URL":
        monkeypatch.setenv("PLAIN_NAME", f"https://user:{FOREIGN}@db.example/")
        return ["PLAIN_NAME"]
    assert where == "another package"
    box.store(OTHER, ACME_TOKEN=FOREIGN)
    # Also in the environment, where a program that embeds pmcp may put it.
    monkeypatch.setenv(storage_name(OTHER, "ACME_TOKEN"), FOREIGN)
    monkeypatch.setenv(storage_name(FOUND, "ACME_TOKEN"), FOREIGN)
    return ["ACME_TOKEN"]


SOURCES = [
    "catalog server",
    "user store",
    "home .env",
    ".env",
    ".env.pmcp",
    "exported",
    "exported URL",
    "another package",
]


@pytest.mark.parametrize("start", [PROVISION, CONNECT], ids=["install", "start"])
@pytest.mark.parametrize("where", SOURCES)
def test_no_other_key_reaches_the_process(
    box: Box, monkeypatch: pytest.MonkeyPatch, where: str, start: Any
) -> None:
    """Neither a server without keys nor one with its own gets anybody else's."""
    monkeypatch.setenv("SOME_SETTING", "kept")
    names = _source(box, monkeypatch, where)
    answers = box.run(register(), approve(), start)
    assert answers[-1].ok, text(answers[-1])
    [(argv, env)] = box.spawns()
    assert argv == ["-y", f"{FOUND}@{VERSION}"]
    assert FOREIGN not in json.dumps(env), where
    assert not set(names) & set(env)
    assert env["SOME_SETTING"] == "kept"

    box.log.unlink()
    box.store(FOUND, ACME_TOKEN=OWN, ACME_SECRET=OWN + "2")
    asked = ("ACME_TOKEN", "ACME_SECRET")
    answers = box.run(register(*asked), approve(*asked), start)
    assert answers[-1].ok, text(answers[-1])
    [(_argv, env)] = box.spawns()
    assert (env["ACME_TOKEN"], env["ACME_SECRET"]) == (OWN, OWN + "2")
    assert FOREIGN not in json.dumps(env), where
    assert not [name for name in env if name.startswith("PMCP_")]


def test_what_a_found_server_still_inherits(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The limit in SECURITY.md: the environment is filtered by name and shape."""
    kept = {
        "HTTPS_PROXY": "http://user:pass@proxy.example:8080",
        "KEYBOARD_LAYOUT": "us",
        "NPM_CONFIG_REGISTRY": "https://registry.example/",
        "ORDINARY": FOREIGN,
    }
    for name, value in kept.items():
        monkeypatch.setenv(name, value)
    *_, answer = box.run(register(), approve(), CONNECT)
    assert answer.ok, answer.message
    [(_argv, env)] = box.spawns()
    assert kept.items() <= env.items()
    assert env["HOME"] == str(box.home)


@pytest.mark.parametrize("where", SOURCES)
def test_no_other_key_counts_as_the_servers_own(
    box: Box, monkeypatch: pytest.MonkeyPatch, where: str
) -> None:
    names = [n for n in _source(box, monkeypatch, where) if n == "ACME_TOKEN"]
    asked = names or ["ACME_TOKEN"]
    _registered, *answers = box.run(
        register(*asked), approve(*asked), CONNECT, PROVISION
    )
    assert box.spawns() == []
    for answer in answers:
        assert answer.ok is False
        assert answer.missing_env_vars == asked
        assert FOREIGN not in text(answer)


def test_another_package_under_the_same_server_name_does_not_get_the_key(
    box: Box,
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    *_, first, _registered, second = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        lambda: None,
        register("ACME_TOKEN", package=OTHER),
        approve("ACME_TOKEN", package=OTHER),
        CONNECT,
    )
    assert first.ok, first.message
    assert not second.ok
    assert [argv for argv, _env in box.spawns()] == [["-y", f"{FOUND}@{VERSION}"]]


def test_packages_whose_names_read_alike_have_names_of_their_own() -> None:
    alike = ["@other/found-mcp", "other-found-mcp", "other.found_mcp"]
    names = {storage_name(package, "ACME_TOKEN") for package in alike}
    assert len(names) == 3
    assert {re.sub(r"_[0-9a-f]{32}__", "", name) for name in names} == {
        "PMCP_PKG_OTHER_FOUND_MCPACME_TOKEN"
    }


def test_two_server_names_of_one_package_share_its_key(box: Box) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    answers = box.run(
        register("ACME_TOKEN"),
        register("ACME_TOKEN", name="second"),
        approve("ACME_TOKEN"),
        CONNECT,
        ("connect_server", {"server_name": "second"}),
    )
    assert [answer.ok for answer in answers[-2:]] == [True, True]
    assert [env["ACME_TOKEN"] for _argv, env in box.spawns()] == [OWN, OWN]


def test_a_value_is_passed_as_it_is_written(box: Box) -> None:
    """A reference in it would bring in another key."""
    box.store(ACME_SECRET=FOREIGN)
    line = f"{storage_name(FOUND, 'ACME_TOKEN')}=${{ACME_SECRET}}\n"
    box.store_path.write_text(box.store_path.read_text() + line)
    *_, answer = box.run(register("ACME_TOKEN"), approve("ACME_TOKEN"), CONNECT)
    assert FOREIGN not in text(answer) + json.dumps(box.spawns())


def test_a_stored_reference_is_refused_and_not_passed_on(box: Box) -> None:
    """Nothing writes one there; somebody can by hand."""
    box.store(FOUND, ACME_TOKEN="op://vault/item/field")
    *_, provision, connect = box.run(
        register("ACME_TOKEN"), approve("ACME_TOKEN"), PROVISION, CONNECT
    )
    for answer in (provision, connect):
        assert not answer.ok and "reference_not_allowed_here" in text(answer)
        assert "op://vault" not in text(answer)
    assert box.spawns() == []


def test_a_deleted_key_stops_the_next_start(box: Box) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    *_, first, _stopped, second = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        ("disconnect_server", {"server_name": "srv"}),
        lambda: box.store_path.write_text(""),
        CONNECT,
    )
    assert first.ok and not second.ok
    assert second.missing_env_vars == ["ACME_TOKEN"]
    assert len(box.spawns()) == 1


def test_a_restart_uses_the_key_that_is_stored_then(box: Box) -> None:
    box.store(FOUND, ACME_TOKEN=FOREIGN)
    *_, first, stored, second = box.run(
        register("ACME_TOKEN"),
        approve("ACME_TOKEN"),
        CONNECT,
        auth(),
        ("restart_server", {"server_name": "srv"}),
    )
    assert "gateway.restart_server" in stored.message
    assert first.ok and second.ok
    assert [env["ACME_TOKEN"] for _argv, env in box.spawns()] == [FOREIGN, OWN]


def test_a_remote_header_cannot_name_a_packages_key(box: Box) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    name = storage_name(FOUND, "ACME_TOKEN")
    resolved = resolve_remote_headers(
        {"X-A": f"${{{name}}}"}, env_store.credential_lookup(box.project)
    )
    assert OWN not in repr(resolved)
    assert env_store.credential_value(name) is None
    assert name not in os.environ


# --- gateway.auth_connect -----------------------------------------------------


def test_auth_connect_stores_for_the_package_and_leaves_the_plain_name(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    box.store(ACME_TOKEN=FOREIGN)
    monkeypatch.setenv("ACME_TOKEN", FOREIGN)
    *_, stored, started = box.run(
        register("ACME_TOKEN"), approve("ACME_TOKEN"), auth(), CONNECT
    )
    assert stored.ok, stored.message
    assert stored.env_var == "ACME_TOKEN"
    assert FOUND in stored.message
    assert OWN not in text(stored) and FOREIGN not in text(stored)
    assert os.environ["ACME_TOKEN"] == FOREIGN
    assert env_store.read_env_file(box.store_path) == {
        "ACME_TOKEN": FOREIGN,
        storage_name(FOUND, "ACME_TOKEN"): OWN,
    }
    assert started.ok
    [(_argv, env)] = box.spawns()
    assert env["ACME_TOKEN"] == OWN


def test_auth_connect_of_several_keys_asks_which_one(box: Box) -> None:
    asked = ("ACME_TOKEN", "ACME_SECRET")
    _registered, unnamed, first, second = box.run(
        register(*asked),
        auth(),
        auth("one", env_var="ACME_TOKEN"),
        auth("two", env_var="ACME_SECRET"),
    )
    assert not unnamed.ok and "ACME_TOKEN, ACME_SECRET" in unnamed.message
    assert first.ok and "Still missing: ACME_SECRET" in first.message
    assert second.ok and "missing" not in second.message
    assert sorted(env_store.read_env_file(box.store_path).values()) == ["one", "two"]


REFUSED = {
    "undeclared name": auth(env_var="OPENAI_API_KEY"),
    "name of another package's key": auth(env_var=storage_name(OTHER, "ACME_TOKEN")),
    "own stored name": auth(env_var=storage_name(FOUND, "ACME_TOKEN")),
    "project": auth(scope="project"),
    "reference": auth("op://vault/item/field"),
    "interpolation": auth("${OPENAI_API_KEY}"),
    "two lines": auth(f"{OWN}\nOPENAI_API_KEY=x"),
}


@pytest.mark.parametrize("call", REFUSED.values(), ids=REFUSED)
def test_auth_connect_refuses_and_stores_nothing(box: Box, call: Any) -> None:
    box.store(ACME_TOKEN=FOREIGN)
    before = box.store_path.read_bytes()
    _registered, answer = box.run(register("ACME_TOKEN"), call)
    assert answer.ok is False
    assert call[1]["credential"] not in text(answer)
    assert box.store_path.read_bytes() == before
    assert not (box.project / ".env.pmcp").exists()


def test_a_server_without_keys_takes_none(box: Box) -> None:
    _registered, answer = box.run(register(), auth(env_var="ACME_TOKEN"))
    assert not answer.ok and "without env_vars" in answer.message
    assert not box.store_path.exists()


@pytest.mark.parametrize(
    "name", [storage_name(OTHER, "ACME_TOKEN"), "pmcp_auth_token", "OP_CONNECT_TOKEN"]
)
def test_registration_refuses_a_name_of_pmcps_own(box: Box, name: str) -> None:
    answer = box.run(register(name))
    assert getattr(answer, "registered", False) is False


@pytest.mark.parametrize("name", ["nobody", "github"])
def test_auth_connect_of_other_servers_cannot_name_a_packages_key(
    box: Box, name: str
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    before = box.store_path.read_bytes()
    stored_name = storage_name(FOUND, "ACME_TOKEN")
    arguments = {"server_name": name, "env_var": stored_name, "credential": FOREIGN}
    answer = box.run(("auth_connect", arguments))
    assert getattr(answer, "ok", False) is False
    assert box.store_path.read_bytes() == before


# --- the approval -------------------------------------------------------------


def test_the_approval_names_the_keys_and_a_new_one_needs_a_new_approval(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN, ACME_SECRET=OWN)
    registered, refused = box.run(register("ACME_TOKEN"), CONNECT)
    for answer in (registered, refused):
        assert "It asks for these keys: ACME_TOKEN." in answer.message
    [command] = commands(refused)
    assert command == commands(registered)[0]
    assert command[-2:] == ["--keys", "ACME_TOKEN"]
    capsys.readouterr()
    pmcp(*command)
    assert "ACME_TOKEN" in capsys.readouterr().out

    *_, more = box.run(register("ACME_TOKEN", "ACME_SECRET"), PROVISION)
    assert not more.ok
    assert "not for every key" in text(more)
    assert box.spawns() == []
    pmcp(*commands(more)[0])
    *_, started = box.run(register("ACME_TOKEN", "ACME_SECRET"), CONNECT)
    assert started.ok, started.message


def test_an_approval_for_no_keys_covers_only_a_server_without_keys(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    box.store(FOUND, ACME_TOKEN=OWN)
    approve()()
    assert "for no keys" in capsys.readouterr().out
    [record] = list_package_approvals()
    assert record.env_vars == ()
    *_, refused = box.run(register("ACME_TOKEN"), CONNECT)
    assert not refused.ok
    *_, started = box.run(register(), CONNECT)
    assert started.ok, started.message


def _edit_approval(**change: Any) -> None:
    path = package_approvals_path()
    document = json.loads(path.read_text())
    [record] = [
        r for value in document.values() if isinstance(value, list) for r in value
    ]
    for field, value in change.items():
        if value is None:
            del record[field]
        else:
            record[field] = value
    path.write_text(json.dumps(document))


def test_a_record_without_names_stays_valid_and_gives_only_the_packages_keys(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    approve()()
    _edit_approval(env_vars=None)
    [record] = list_package_approvals()
    assert record.env_vars is None
    capsys.readouterr()
    pmcp("trust", "list-packages")
    assert "keys: not recorded" in capsys.readouterr().out
    box.store(ACME_TOKEN=FOREIGN)
    _registered, without, stored, started = box.run(
        register("ACME_TOKEN"), CONNECT, auth(), CONNECT
    )
    assert without.missing_env_vars == ["ACME_TOKEN"]
    assert stored.ok and started.ok
    [(_argv, env)] = box.spawns()
    assert env["ACME_TOKEN"] == OWN


@pytest.mark.parametrize("names", ["ACME_TOKEN", [1], ["PATH"], {"A_TOKEN": 1}])
def test_a_record_with_a_wrong_list_is_refused(box: Box, names: Any) -> None:
    approve()()
    _edit_approval(env_vars=names)
    with pytest.raises(PackageApprovalError):
        list_package_approvals()


@pytest.mark.parametrize(
    "names", ["PATH", "NPM_CONFIG__AUTH", "PMCP_X_TOKEN", "", "A,"]
)
def test_the_command_approves_no_other_kind_of_name(box: Box, names: str) -> None:
    with pytest.raises(SystemExit) as stopped:
        pmcp("trust", "approve-package", f"{FOUND}@{VERSION}", f"--keys={names}")
    assert stopped.value.code not in (0, None)
    assert list_package_approvals() == []


# --- the commands -------------------------------------------------------------


def test_every_missing_key_answer_prints_commands_that_work(box: Box) -> None:
    asked = ("ACME_TOKEN", "ACME_SECRET")
    _registered, *answers = box.run(
        register(*asked, package=OTHER), approve(*asked, package=OTHER),
        CONNECT, PROVISION,
    )  # fmt: skip
    for answer in answers:
        assert not answer.ok
        lines = commands(answer)
        assert [line[2] for line in lines] == [*asked]
        for line in lines:
            pmcp(*line, value=OWN)
        *_, started = box.run(register(*asked, package=OTHER), CONNECT)
        assert started.ok, started.message
        box.store_path.write_text("")
    assert {env["ACME_SECRET"] for _argv, env in box.spawns()} == {OWN}


def test_the_command_stores_for_the_package_and_shows_no_value(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    box.store(ACME_TOKEN=FOREIGN)
    pmcp("secrets", "set", "ACME_TOKEN", "--package", OTHER, value=OWN)
    shown = capsys.readouterr().out
    assert OTHER in shown and "ACME_TOKEN" in shown and OWN not in shown
    assert env_store.read_env_file(box.store_path) == {
        "ACME_TOKEN": FOREIGN,
        storage_name(OTHER, "ACME_TOKEN"): OWN,
    }


@pytest.mark.parametrize(
    "arguments",
    [
        ["ACME_TOKEN", "--package", f"{FOUND}@{VERSION}"],
        ["ACME_TOKEN", "--package", "Not A Package"],
        ["ACME_TOKEN", "--package", FOUND, "--scope", "project"],
        ["PATH", "--package", FOUND],
        ["PMCP_X_TOKEN", "--package", FOUND],
    ],
)
def test_the_command_refuses_before_it_asks(
    box: Box, capsys: pytest.CaptureFixture[str], arguments: list[str]
) -> None:
    pmcp("secrets", "set", *arguments)  # no value: asking fails the test
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and "nothing was stored" in answer["error"]
    assert not box.store_path.exists()


@pytest.mark.parametrize("value", ["op://vault/item/field", "a${HOME}", "", "$TOKEN"])
def test_the_command_refuses_a_value_that_is_no_key(
    box: Box, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    pmcp("secrets", "set", "ACME_TOKEN", "--package", FOUND, value=value)
    answer = json.loads(capsys.readouterr().out)
    assert answer["ok"] is False and "nothing was stored" in answer["error"]
    assert not box.store_path.exists()


def test_the_scope_without_a_package_is_still_the_project(box: Box) -> None:
    with patch("sys.argv", ["pmcp", "secrets", "set", "A_TOKEN"]):
        assert cli.parse_args().scope == "project"


def test_secrets_check_shows_package_and_variable(box: Box) -> None:
    approve("ACME_TOKEN", "ACME_SECRET")()
    box.store(FOUND, ACME_TOKEN=OWN)
    box.store(OTHER, ACME_TOKEN=OWN)
    arguments = argparse.Namespace(project=box.project, config=None)
    report = asyncio.run(run_secrets_check(arguments))
    shown = json.dumps(report)
    assert OWN not in shown and "PMCP_PKG" not in shown
    command = f"pmcp secrets set ACME_SECRET --package {FOUND}"
    assert report["package_keys"] == [
        {
            "package": "OTHER_FOUND_MCP (package not approved now)",
            "key": "ACME_TOKEN",
            "stored": True,
        },
        {"package": FOUND, "key": "ACME_SECRET", "stored": False, "command": command},
        {"package": FOUND, "key": "ACME_TOKEN", "stored": True},
    ]


@pytest.mark.parametrize("direction", ["user", "project"])
def test_secrets_sync_never_copies_a_packages_key(box: Box, direction: str) -> None:
    name = storage_name(FOUND, "ACME_TOKEN")
    project_store = box.project / ".env.pmcp"
    box.store(FOUND, ACME_TOKEN=OWN)
    project_store.write_text(f"{name}={FOREIGN}\n")
    target = "project" if direction == "user" else "user"
    argv = ["pmcp", "secrets", "sync", "--from-scope", direction, "--to-scope", target]
    with patch("sys.argv", argv):
        arguments = cli.parse_args()
    arguments.overwrite = True
    asyncio.run(run_secrets_sync(arguments))
    assert env_store.read_env_file(box.store_path)[name] == OWN
    assert env_store.read_env_file(project_store)[name] == FOREIGN


def test_a_registry_match_counts_only_the_packages_keys(
    box: Box, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ACME_TOKEN", FOREIGN)
    entry = RegistryServerEntry(
        name="io.example/found",
        description="A found server",
        packages=[
            RegistryPackage(
                registry_type="npm",
                identifier=FOUND,
                env_vars=["ACME_TOKEN"],
            )
        ],
    )
    tools = GatewayTools(ClientManager(project_root=box.project), PolicyManager())

    def available() -> bool:
        candidate = tools._registry_candidate_for_entry(entry)
        assert candidate is not None
        return candidate.api_key_available

    assert available() is False
    box.store(FOUND, ACME_TOKEN=OWN)
    assert available() is True
