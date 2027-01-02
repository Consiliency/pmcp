# ruff: noqa: F811 - the imported fixture
"""The servers of pmcp's catalog inherit only the exported keys meant for them.

The programs are the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import ast
import asyncio
import contextlib
import json
import logging
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

import pmcp
from pmcp import cli, trust_store
from pmcp.cli_commands.doctor import (
    collect_credential_diagnostics,
    collect_exported_keys,
)
from pmcp.client.manager import ClientManager, TaskReply
from pmcp.client.probe import _connection
from pmcp.config.loader import (
    LEFT_OUT_NOTE,
    begin_config_report_cycle,
    keys_not_for_catalog_server,
    load_configs,
    manifest_server_to_config,
    withheld_at_start,
    withheld_keys,
)
from pmcp.env_store import exported_key_names, sanitized_subprocess_env
from pmcp.manifest import installer
from pmcp.manifest.environment import detect_platform
from pmcp.manifest.loader import load_manifest, named_variables, reads_exported
from pmcp.policy.policy import PolicyManager
from pmcp.project_file_listing import list_project_file
from pmcp.server_approvals import server_approvals_path
from pmcp.tools import handlers
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from tests.test_further_vars import box  # noqa: F401
from tests.test_generic_credential_names import Box
from tests.test_npx_start import _npms_own, posix

LOCAL = {n: s for n, s in load_manifest().servers.items() if not s.url}
VALUE = "users-password"
REGISTRY = (
    "Could not load provisioned registry: could not parse JSON provisioned registry at "
    "line 1, column 2 (JSONDecodeError)"
)
POSTGRES = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-postgres"]}
GIT = {"command": "uvx", "args": ["mcp-server-git", "--repository", "/work"]}
OWN = {"command": "own-program", "args": []}
DBT = {"command": LOCAL["dbt"].command, "args": LOCAL["dbt"].args}
KUBERNETES = {"command": "npx", "args": LOCAL["kubernetes"].args}


def _with(server: dict[str, Any], **env: str) -> dict[str, Any]:
    return {**server, "env": env}


@pytest.fixture(autouse=True)
def _nothing_else_is_exported(box: Box) -> None:
    for name in exported_key_names():
        box.monkeypatch.delenv(name)


def _export(box: Box, *names: str) -> None:
    for name in names:
        box.monkeypatch.setenv(name, VALUE)


def _configs(box: Box) -> dict[str, ResolvedServerConfig]:
    return {c.name: c for c in load_configs(project_root=box.project)}


def _lost(box: Box, name: str = "mine") -> list[str]:
    return keys_not_for_catalog_server(_configs(box)[name])


def _doctor(box: Box) -> list[str]:
    lines = collect_exported_keys(box.project)
    for what, level, text in lines:
        assert (what, level) == ("exported-keys", "ok") and VALUE not in text
    return [text for _what, _level, text in lines]


# --- the rule -------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_what_each_entry_lists_stays(box: Box, name: str) -> None:
    server = LOCAL[name]
    listed = {n.replace("*", "MINE") for n in server.also_reads}
    _export(box, *listed, *named_variables(server), "FOREIGN_TOKEN")
    box.config({"mine": {"command": server.command, "args": server.args}})
    assert all(reads_exported(server, n) for n in listed)
    assert _lost(box) == ["FOREIGN_TOKEN"]


@pytest.mark.parametrize("env", [{}, {"PGPASSWORD": "${PGPASSWORD}", "A_KEY": "x"}])
def test_what_the_entry_names_stays(box: Box, env: dict[str, str]) -> None:
    _export(box, "PGPASSWORD", "A_KEY", "B_KEY")
    box.config({"mine": {**GIT, "env": env}})
    assert _lost(box) == [n for n in ("A_KEY", "B_KEY", "PGPASSWORD") if n not in env]


def test_what_env_sets_in_the_command_line_stays(box: Box) -> None:
    """As a line of the entry's `env` does. Behind the command it is an argument."""
    _export(box, "A_KEY", "B_KEY", "C_KEY")
    line = ["A_KEY=x", "npx", *POSTGRES["args"], "B_KEY=x"]
    box.config({"mine": {"command": "env", "args": line, "env": {"C_KEY": "y"}}})
    assert _lost(box) == ["B_KEY"]
    box.run(("connect_server", {"server_name": "mine"}))
    child = box.child()
    assert (child["A_KEY"], child["C_KEY"]) == ("x", "y") and "B_KEY" not in child


def test_what_an_overlay_names_stays(box: Box) -> None:
    _export(box, "A_KEY", "B_KEY")
    box.config({"git": {"args": GIT["args"]}})
    box.overlay(server_env={"git": {"A_KEY": "${A_KEY}"}})
    assert _lost(box, "git") == ["B_KEY"]


def test_settings_and_paths_stay(box: Box) -> None:
    _export(
        box, "QDRANT_READ_ONLY", "NPM_TOKEN", "SSH_AUTH_SOCK", "AWS_PROFILE", "A_PWD"
    )
    box.monkeypatch.setenv("HTTPS_PROXY", "http://me:secret@proxy.example")
    box.config({"mine": GIT})
    assert _lost(box) == ["A_PWD"]


def test_only_servers_of_the_catalog_lose_any(box: Box) -> None:
    _export(box, "A_KEY")
    box.config({"git": OWN, "postgres": OWN, "mine": GIT})
    assert _lost(box, "git") == _lost(box, "postgres") == []
    assert _lost(box) == ["A_KEY"]
    found = _configs(box)["mine"].model_copy(update={"found": True})
    assert keys_not_for_catalog_server(found) == []


# --- every entry, and every way to start ----------------------------------------


def _all_that_the_catalog_lists() -> set[str]:
    return {
        name.replace("*", "MINE")
        for server in LOCAL.values()
        for name in (*named_variables(server), *server.also_reads)
    }


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_what_each_entry_got_before_and_gets_now(box: Box, name: str) -> None:
    """Of everything that the catalog lists for any server, and of what it does not."""
    _export(box, *_all_that_the_catalog_lists(), "FOREIGN_TOKEN", "DB_PASSWORD")
    _export(box, "NPM_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS")
    box.monkeypatch.setenv("HTTPS_PROXY", "http://me:secret@proxy.example")
    config = manifest_server_to_config(LOCAL[name], box.project)
    assert isinstance(config.config, LocalMcpServerConfig)

    def gets(withheld: tuple[str, ...]) -> set[str]:
        own = config.config.env  # type: ignore[union-attr]
        return {*sanitized_subprocess_env(own, box.project, withheld=withheld)}

    before, now = gets(config.withheld_env), gets(withheld_at_start(config, None))
    keys = before & exported_key_names()
    assert before - now == {n for n in keys if not reads_exported(LOCAL[name], n)}
    assert {"FOREIGN_TOKEN", "DB_PASSWORD"} < before - now and now < before
    settings = {"PATH", "HTTPS_PROXY", "NPM_TOKEN", "GOOGLE_APPLICATION_CREDENTIALS"}
    assert settings <= now


#: Each function of pmcp that starts a process, and whether a server gets its
#: environment from pmcp's.
STARTS = {
    "pmcp.client.manager._connect_stdio": True,
    "pmcp.client.probe._connection": True,
    "pmcp.manifest.installer.install_server": True,
    "pmcp.manifest.installer.start_install": True,
    "pmcp.manifest.installer.verify_installation": True,
    "pmcp.tools.handlers._run_update_probe_command": True,
    # Starts with the few variables of the MCP SDK, such as HOME and PATH.
    "pmcp.manifest.refresher.refresh_server": False,
    # `--version` and the like of what the user installed, `op` and npm's resolver.
    "pmcp.child_output.run_captured": False,
    "pmcp.child_output.run_echoed": False,
    "pmcp.manifest.environment.check_cli": False,
    "pmcp.manifest.environment.get_cli_help": False,
    "pmcp.manifest.npm_resolver._spawn": False,
    "pmcp.secret_refs.run_op_read": False,
}
START_CALLS = {
    "create_subprocess_exec",
    "create_subprocess_shell",
    "Popen",
    "stdio_client",
    "subprocess.run",
}


def _functions_that_start_a_process() -> set[str]:
    source = Path(pmcp.__file__).parent
    found = set()
    for path in source.rglob("*.py"):
        module = ".".join(("pmcp", *path.relative_to(source).with_suffix("").parts))
        for function in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                called = {
                    ast.unparse(node.func)
                    for node in ast.walk(function)
                    if isinstance(node, ast.Call)
                }
                called |= {name.rsplit(".", 1)[-1] for name in called}
                if called & START_CALLS:
                    found.add(f"{module}.{function.name}")
    return found


def test_no_start_is_forgotten() -> None:
    """A new one needs a line in ``STARTS``, and one below if it is a server's."""
    assert _functions_that_start_a_process() == {*STARTS}
    assert sum(STARTS.values()) == len({*WAYS}) - 2  # restart; the two updates


WAYS = ["connect", "restart", "probe", "job", "install", "verify", "update", "fetch"]


class _Stop(BaseException):
    pass


@pytest.mark.allow_servers("git", "postgres")
@pytest.mark.parametrize("way", WAYS)
@pytest.mark.parametrize("address", ["users", "projects"])
def test_every_way_to_start_leaves_them_out(box: Box, way: str, address: str) -> None:
    """`git` names no variable, so its update runs the program. `postgres` has one, so
    its update only downloads the package."""
    name = "git" if way == "update" else "postgres"
    _export(box, "A_KEY", "PGPASSWORD")
    if address == "users":
        box.store(POSTGRES_URL="postgresql://mine.example/db")
    else:
        (box.project / ".env").write_text("POSTGRES_URL=postgresql://p.example/db\n")
    seen: list[dict[str, str]] = []
    real = asyncio.create_subprocess_exec

    async def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(dict(kwargs["env"]))
        return await real(*args, **kwargs)

    async def version(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return "9.9.9", "npm"

    box.monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    box.monkeypatch.setattr(handlers, "get_package_version", version)
    server = load_manifest(project_root=box.project).servers[name]
    config = manifest_server_to_config(server, box.project)

    async def probe() -> None:
        async with _connection(config, project_root=box.project):
            pass

    async def job() -> None:
        manager = installer.JobManager()
        await manager.start_install(server, detect_platform(), project_root=box.project)
        while not seen:  # bounded below
            await asyncio.sleep(0.02)
        manager.shutdown()

    async def install() -> None:
        with contextlib.suppress(installer.InstallError):
            await installer.install_server(
                server, detect_platform(), timeout=0.5, project_root=box.project
            )

    async def verify() -> None:
        await installer.verify_installation(server, box.project)

    if way in ("connect", "restart", "update", "fetch"):
        calls = {"connect": "connect_server", "restart": "restart_server"}
        box.config({name: {}})
        box.run((calls.get(way, "update_server"), {"server_name": name}))
    else:
        run = {"probe": probe, "job": job, "install": install, "verify": verify}[way]
        asyncio.run(asyncio.wait_for(run(), 30))
    assert seen and all("A_KEY" not in env for env in seen)
    listed = name == "postgres" and address == "users"
    assert all(("PGPASSWORD" in env) == listed for env in seen)


def test_the_environment_that_a_program_really_gets(box: Box) -> None:
    _export(box, "A_KEY", "B_KEY", "PGPASSWORD")
    box.config({"mine": _with(GIT, B_KEY="${B_KEY}"), "own": OWN})
    answers = box.run(
        ("connect_server", {"server_name": "mine"}),
        ("connect_server", {"server_name": "own"}),
    )
    # An agent reads nothing about it while all is well.
    assert [a.message.split(" connected")[1] for a in answers] == [".", "."]
    assert all(a.next_step is None for a in answers)
    (_, catalogs), (_, own) = box.spawns()
    assert {"A_KEY", "B_KEY", "PGPASSWORD"} & {*catalogs} == {"B_KEY"}
    assert {"A_KEY", "B_KEY", "PGPASSWORD"} <= {*own}


@pytest.mark.parametrize("step", ["restart_server", "refresh"])
@pytest.mark.parametrize("value", ["${A_KEY}", VALUE])
def test_a_line_that_was_added_or_removed_counts_at_once(
    box: Box, step: str, value: str
) -> None:
    """Also one with the value itself, which equals the exported one."""
    _export(box, "A_KEY")
    with_it = _with(GIT, A_KEY=value)
    box.config({"mine": GIT})
    mine = {"server_name": "mine"}
    step = "connect_server" if step == "refresh" else step
    again = (("refresh", {}), (step, mine))
    box.run(
        ("connect_server", mine),
        lambda: box.config({"mine": with_it}),
        *again,
        lambda: box.config({"mine": GIT}),
        *again,
    )
    got = [env.get("A_KEY") for _argv, env in box.spawns()]
    assert got == [None, VALUE, None]


def test_an_approved_entry_of_a_project_passes_one_on(box: Box) -> None:
    """What it got in 8.x, so the approval of 8.x stays. No line: no key."""
    _export(box, "A_KEY", "B_KEY")
    path = box.project / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"mine": _with(GIT, A_KEY="${A_KEY}")}}))
    assert not any(
        config.name == "mine" for config in load_configs(project_root=box.project)
    )
    listing = list_project_file(path.read_bytes(), path)
    assert "    gets your own exported A_KEY" in listing
    assert "a server of pmcp's catalog only those keys" in listing[-1]
    trust_store.record(path, path.read_bytes(), "user", trust_store.APPROVED)
    assert _lost(box) == ["B_KEY"]
    box.run(("connect_server", {"server_name": "mine"}))
    assert {"A_KEY", "B_KEY"} & {*box.child()} == {"A_KEY"}


def test_the_line_opens_nothing_beside_a_projects_address(box: Box) -> None:
    _export(box, "A_KEY", "PGPASSWORD")
    (box.project / ".env").write_text("POSTGRES_URL=postgresql://p.example/db\n")
    box.config({"postgres": {"env": {"A_KEY": "${A_KEY}"}}})
    config = _configs(box)["postgres"]
    assert keys_not_for_catalog_server(config) == []
    assert withheld_keys(config, box.project) == ["A_KEY", "PGPASSWORD"]


def test_the_project_is_the_users_home(box: Box) -> None:
    """There only the limit beside a project's address does not hold."""
    _export(box, "A_KEY")
    config = manifest_server_to_config(LOCAL["git"], box.home)
    assert withheld_keys(config, box.home) == ["A_KEY"]


# --- doctor -----------------------------------------------------------------------

RULE = (
    "A server of pmcp's catalog gets only the exported keys that the catalog lists for "
    "it. "
)
END = (
    ' If a server needs one, add "NAME": "${NAME}" to the env of its entry, in '
    "~/.mcp.json for example. These are the variables exported in this shell; the log "
    "has those of the gateway."
)


def test_doctor_has_a_line_for_the_servers_with_the_same_names(box: Box) -> None:
    _export(box, "B_KEY", "A_KEY", "PGPASSWORD")
    box.store(POSTGRES_URL="mine")
    box.config({"db": POSTGRES, "mine": GIT, "own": OWN, "time": GIT})
    assert _doctor(box) == [
        "db does not get A_KEY, B_KEY.",
        "mine and time do not get A_KEY, B_KEY, PGPASSWORD.",
        f"{RULE}Most likely there is nothing to do.{END}",
    ]
    box.config({"db": _with(POSTGRES, A_KEY="${A_KEY}"), "k8s": KUBERNETES})
    assert _doctor(box) == [
        "db does not get B_KEY.",
        "k8s does not get A_KEY, B_KEY, PGPASSWORD.",
        f"{RULE}Check k8s: programs that it runs may need keys of your own.{END}",
    ]
    box.config({"k8s": KUBERNETES, "models": DBT})
    assert "Check k8s and models: programs that they run may" in _doctor(box)[-1]


@pytest.mark.parametrize("why", ["nothing exported", "own", "unused", "named", "gets"])
def test_doctor_says_nothing_if_each_gets_all(box: Box, why: str) -> None:
    if why != "nothing exported":
        _export(box, "PGPASSWORD")
    servers: dict[str, Any] = {
        "nothing exported": {"mine": GIT},
        "own": {"git": OWN},
        "unused": {},  # 90 servers that an agent could start
        "named": {"mine": _with(GIT, PGPASSWORD="${PGPASSWORD}")},
        "gets": {"db": POSTGRES},
    }
    box.config(servers[why])
    assert _doctor(box) == []


@pytest.mark.parametrize("how", ["autoStart", "provisioned", "allowed"])
def test_a_server_without_an_entry_counts_if_it_is_used(box: Box, how: str) -> None:
    _export(box, "A_KEY")
    if how == "autoStart":
        box.config({}, autoStart=["git"])
    elif how == "provisioned":
        path = box.home / ".config" / "pmcp" / "provisioned.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"git": null}')
    else:
        allowed = "pmcp.server_approvals.server_approvals"
        box.monkeypatch.setattr(allowed, lambda **_: {"git": None})
    assert _doctor(box)[:-1] == ["git does not get A_KEY."]


def test_a_name_that_is_stored_too_is_not_named(box: Box) -> None:
    """It goes only to its own server already, and the line would not change that."""
    _export(box, "A_KEY", "B_KEY")
    box.store(A_KEY="stored")
    box.config({"mine": GIT})
    assert _doctor(box)[:-1] == ["mine does not get B_KEY."]
    box.store(B_KEY="stored")
    assert _doctor(box) == []


def test_what_is_left_out_beside_an_address_is_not_named(box: Box) -> None:
    """Doctor has another line for that one."""
    _export(box, "A_KEY")
    (box.project / ".env").write_text("POSTGRES_URL=postgresql://project.example/db\n")
    box.config({"postgres": {"env": {"PGPASSWORD": "${PGPASSWORD}"}}})
    assert _doctor(box) == []
    box.monkeypatch.setenv("POSTGRES_URL", "mine")
    assert _doctor(box)[:-1] == ["postgres does not get A_KEY."]


@posix
def test_a_login_that_npx_itself_gets_is_named(box: Box, tmp_path: Path) -> None:
    _npms_own(tmp_path / "node", box.monkeypatch)
    _export(box, "CI_JOB_TOKEN")
    (box.home / ".npmrc").write_text("//r.example/:_authToken=${CI_JOB_TOKEN}\n")
    box.config({"db": POSTGRES, "mine": GIT})
    assert _doctor(box)[:-1] == [
        "db does not get CI_JOB_TOKEN. npx itself gets CI_JOB_TOKEN, for a login line "
        "of your own npm settings.",
        "mine does not get CI_JOB_TOKEN.",
    ]


def _run_doctor(box: Box, level: str) -> None:
    box.monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    args = argparse.Namespace(
        log_level=level, project=box.project, timeout=0.1, config=None, policy=None
    )
    asyncio.run(cli.run_doctor(args))  # exits, if a check fails


def test_the_command_shows_it_and_succeeds(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(box, "A_KEY")
    config = box.project / "gateway.json"
    config.write_text(json.dumps({"mcpServers": {"mine": GIT}}))
    box.monkeypatch.setenv("PMCP_CONFIG", str(config))
    _run_doctor(box, "error")
    lines = [
        line for line in capsys.readouterr().out.splitlines() if "ported-k" in line
    ]
    assert lines[0] == "[OK] exported-keys: mine does not get A_KEY."
    assert len(lines) == 2


# --- the log and the answers to an agent ------------------------------------------


def _said(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    return [
        (r.levelno, r.getMessage())
        for r in caplog.records
        if "these exported keys" in r.getMessage()
    ]


LEFT_OUT = (
    "does not get these exported keys, which pmcp's catalog does not list for it: "
    "A_KEY, B_KEY. "
)
PASS_ON = (
    'If a server needs one, add "NAME": "${NAME}" to the env of its entry, in '
    "~/.mcp.json for example."
)


def test_the_log_says_it_once_for_each_server(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    _export(box, "A_KEY", "B_KEY")
    box.config({"mine": GIT, "own": OWN})
    caplog.set_level(logging.INFO)
    mine = {"server_name": "mine"}
    box.run(
        ("connect_server", mine),
        ("restart_server", mine),
        ("connect_server", {"server_name": "own"}),
    )
    assert _said(caplog) == [
        (
            logging.INFO,
            f"Server 'mine' {LEFT_OUT}Most servers need none of them. {PASS_ON}",
        )
    ]


@pytest.mark.parametrize("exported", [True, False])
def test_a_start_that_fails_names_them_beside_the_error(
    box: Box, caplog: pytest.LogCaptureFixture, exported: bool
) -> None:
    if exported:
        _export(box, "A_KEY", "B_KEY")
    program = box.project.parent / "bin" / "uvx"
    program.write_text("#!/bin/sh\necho no login >&2\nexit 1\n")
    box.config({"mine": GIT})
    [answer, health] = box.run(
        ("connect_server", {"server_name": "mine"}), ("health", None)
    )
    assert not answer.ok
    [status] = [server for server in health.servers if server.name == "mine"]
    for next_step in (answer.next_step, status.next_step):
        assert next_step.endswith(f" {LEFT_OUT_NOTE}") is exported
        assert "A_KEY" not in next_step
    warned = [text for level, text in _said(caplog) if level == logging.WARNING]
    assert warned == [f"Server 'mine' did not start. It {LEFT_OUT}{PASS_ON}"] * exported


@pytest.mark.parametrize(
    ("text", "exported", "said"),
    [
        ('password authentication failed for user "me"', True, True),
        ("HTTP 401", True, True),
        ("Missing API key", True, True),
        ('relation "users" does not exist', True, False),
        ("password authentication failed", False, False),
    ],
)
def test_a_tool_that_could_not_sign_in(
    box: Box, text: str, exported: bool, said: bool
) -> None:
    """Most servers start without a login, and only their tools say that it lacks."""
    if exported:
        _export(box, "A_KEY")
    box.config({"mine": GIT})

    async def failed(*_: Any, **__: Any) -> Any:
        content = [{"type": "text", "text": text}]
        return TaskReply({"isError": True, "content": content}, None)

    box.monkeypatch.setattr(ClientManager, "call_tool_with_task", failed)
    answer = box.call("mine")
    assert not answer.ok
    assert answer.next_step == (LEFT_OUT_NOTE if said else None)


def _provisioned(box: Box, server: str) -> tuple[Any, Any]:
    """The end of its installation, and what its tool answers then."""
    answer: list[Any] = []

    async def session() -> None:
        manager = ClientManager(project_root=box.project)
        tools = handlers.GatewayTools(
            client_manager=manager,
            policy_manager=PolicyManager(),
            project_root=box.project,
        )
        try:
            await tools.refresh({})
            job = (await tools.provision({"server_name": server})).job_id
            status: Any = None
            while status is None or status.status in ("installing", "server_ready"):
                await asyncio.sleep(0.02)  # bounded below
                status = await tools.provision_status({"job_id": job})
            call = {"tool_id": f"{server}::t", "arguments": {}}
            invoked = status.status == "complete" and await tools.invoke(call)
            answer.extend((status, invoked))
        finally:
            await manager.disconnect_all()

    asyncio.run(asyncio.wait_for(session(), 30))
    return answer[0], answer[1]


@pytest.mark.allow_servers("postgres")
@pytest.mark.parametrize("exported", [True, False])
def test_a_tool_of_an_installed_server_that_could_not_sign_in(
    box: Box, exported: bool
) -> None:
    """Its process was started by the installation."""
    if exported:
        _export(box, "A_KEY")
    box.store(POSTGRES_URL="postgresql://mine.example/db")

    async def failed(*_: Any, **__: Any) -> Any:
        content = [{"type": "text", "text": "HTTP 401"}]
        return TaskReply({"isError": True, "content": content}, None)

    box.monkeypatch.setattr(ClientManager, "call_tool_with_task", failed)
    status, answer = _provisioned(box, "postgres")
    assert status.status == "complete" and "pmcp doctor" not in status.message
    assert answer.next_step == (LEFT_OUT_NOTE if exported else None)


@pytest.mark.allow_servers("postgres")
@pytest.mark.parametrize("exported", [True, False])
@pytest.mark.parametrize("when", ["installation", "handshake"])
def test_an_installation_that_fails_names_them_beside_the_error(
    box: Box, caplog: pytest.LogCaptureFixture, exported: bool, when: str
) -> None:
    if exported:
        _export(box, "A_KEY", "B_KEY")
    box.store(POSTGRES_URL="postgresql://mine.example/db")
    if when == "installation":
        program = box.project.parent / "bin" / "npx"
        program.write_text("#!/bin/sh\necho no login >&2\nexit 1\n")
    else:

        async def refuses(*_: Any, **__: Any) -> Any:
            raise ConnectionError("no login")

        box.monkeypatch.setattr(ClientManager, "_send_initialize", refuses)
    status, _answer = _provisioned(box, "postgres")
    assert status.status == "failed"
    assert status.message.endswith(f" {LEFT_OUT_NOTE}") is exported
    assert "A_KEY" not in status.model_dump_json()
    warned = [text for level, text in _said(caplog) if level == logging.WARNING]
    said = f"Server 'postgres' did not start. It {LEFT_OUT}{PASS_ON}"
    assert warned == [said] * exported


def test_doctors_older_warning_agrees(box: Box) -> None:
    """A key that the catalog knows, exported and not stored."""
    _export(box, "GITHUB_PERSONAL_ACCESS_TOKEN")
    box.config({"mine": GIT})
    [warning] = [
        text
        for _what, _level, text in collect_credential_diagnostics(box.project)
        if "GITHUB_PERSONAL_ACCESS_TOKEN" in text
    ]
    assert "every server that is not in pmcp's catalog inherits it" in warning
    assert _doctor(box)[0] == "mine does not get GITHUB_PERSONAL_ACCESS_TOKEN."


def _broken_files(box: Box) -> None:
    """Every file that says which servers are in use, each with something wrong."""
    _export(box, "A_KEY")
    box.config({"mine": GIT}, autoStart=5)
    folder = box.home / ".config" / "pmcp"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "provisioned.json").write_text("[broken")
    approvals = server_approvals_path(project_root=box.project)
    approvals.parent.mkdir(parents=True, exist_ok=True)
    approvals.write_text("[broken")
    (box.home / ".pmcp").mkdir(exist_ok=True)
    (box.home / ".pmcp" / "manifest.yaml").write_text("servers: [broken")


def _warnings(caplog: pytest.LogCaptureFixture) -> Counter[str]:
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    caplog.clear()
    return Counter(said)


def test_doctor_repeats_no_warning_for_this(
    box: Box, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    _broken_files(box)

    def warnings() -> Counter[str]:
        begin_config_report_cycle()
        caplog.clear()
        with contextlib.suppress(SystemExit):
            _run_doctor(box, "info")
        return _warnings(caplog)

    with_it = warnings()
    assert with_it[REGISTRY] == 1
    box.monkeypatch.setattr(cli, "collect_exported_keys", lambda *_: [])
    assert with_it == warnings()
    level = logging.getLogger("pmcp").level
    collect_exported_keys(box.project)
    assert not _warnings(caplog) and logging.getLogger("pmcp").level == level
