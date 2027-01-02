"""npx takes nothing from the directory that pmcp happens to start in.

The tests with `real` run the npx that is installed here against a registry on the
loopback interface (`tests/npx_stand_in.py`), with a HOME and a cache of their own.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcp import cli
from pmcp.catalog_program import _package_run_by
from pmcp.client.manager import ClientManager
from pmcp.client.probe import _connection
from pmcp.config.loader import (
    begin_config_report_cycle,
    manifest_server_to_config,
    only_for_npx,
    withheld_hint,
)
from pmcp.env_store import set_env_value
from pmcp.manifest import installer, refresher
from pmcp.manifest.environment import detect_platform
from pmcp.manifest.loader import ServerConfig, load_manifest
from pmcp.manifest.npm_resolver import NpmResolver
from pmcp.npx_start import (
    _PRELOAD,
    NpxStartError,
    _logins_in_users_settings,
    _node_options,
    asks_the_registry,
    npm_login,
    npx_directory,
)
from pmcp.policy.policy import PolicyManager
from pmcp.tools import handlers
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from pmcp.validation import normalized_executable_name, unwrapped_argv
from tests.npx_stand_in import PROGRAM, Registry, write_program

ROOT = Path.cwd().anchor


# --- which commands ----------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "-y", "srv"],
        ["npx", "--yes", "@scope/srv", "--flag", "./data"],
        ["npx", "srv@latest"],
        ["npx", "@scope/srv@1.2.3", "."],
        ["npx", "-y", "-p", "srv", "srv-bin"],
        ["npx", "-p=srv@1", "srv-bin"],
        ["npx", "-y", "-c", "srv x"],
        ["npx", "--registry", "https://registry.example", "-y", "srv"],
        ["npx", "-y", "--prefix", os.path.abspath("x"), "srv"],
        [os.path.abspath("bin/npx"), "-y", "srv"],
        ["npx.cmd", "-y", "srv"],
        ["cmd", "/c", "npx", "-y", "srv"],
        ["npm", "exec", "--yes", "--", "srv"],
        ["npm", "--yes", "x", "srv"],
        ["npm", "exec", "srv@1"],
        # npm takes `-y` in a group of letters, and shortened.
        ["npx", "-yq", "srv"],
        ["npx", "-qy", "srv"],
        ["npx", "--ye", "srv"],
        # The word after an option that pmcp does not know may be the package.
        ["npx", "--verbose", "srv@1.0.0"],
        ["npx", "-d", "@scope/srv@1", "--no-install"],
        ["npm", "--verbose", "exec", "srv@1"],
        ["npm", "exec", "--verbose", "srv@1"],
        ["npx", "-n", "--no-warnings", "srv@1"],
        ["npx", "-y", "-n", "--no-warnings", "srv"],
        ["npx", "-y", "--cafile", "./ca.pem", "srv"],
        # An address is no file of the directory.
        ["npx", "-y", "file:///packages/srv.tgz"],
        ["npx", "-y", "https://packages.example/srv.tgz"],
        ["npx", "-y", "-p", "https://packages.example/srv.tgz", "srv"],
    ],
)
def test_a_command_that_fetches_what_it_names(argv: list[str]) -> None:
    assert asks_the_registry(argv)


@pytest.mark.parametrize(
    "argv",
    [
        # It asks for what is installed.
        ["npx", "--no-install", "srv"],
        ["npx", "--no-install", "srv@1"],
        ["npm", "exec", "-n", "srv@1"],
        # It names something in the directory.
        ["npx", "-y", "."],
        ["npx", "-y", "./srv"],
        ["npx", "-y", "file:srv"],
        ["npx", "-y", "srv.tgz"],
        ["npx", "-y", "-p", "../srv", "srv"],
        ["npx", "-y", "--prefix", "tools", "srv"],
        ["npx", "-y", "-w", "tools", "srv"],
        ["node_modules/.bin/npx", "-y", "srv"],
        ["npx", "-y", "--verbose", "./srv"],
        ["npx", "--verbose", "./srv"],
        ["npx", "./node_modules/.bin/srv"],
        ["npx", "-c", "srv x"],
        ["npx", "--call=srv"],
        ["npx", "-p", "srv", "-c", "srv x"],
        # Not npx.
        ["npm", "--verbose", "install", "srv@1"],
        ["bash", "-c", "npx -y srv"],
        ["env", "A=b", "npx", "-y", "srv"],
        ["npm", "run", "mcp", "--yes"],
        ["npm", "start"],
        ["node", "server.js", "-y"],
        ["uvx", "srv@1"],
        ["npx"],
        [""],
        [],
    ],
)
def test_a_command_that_is_left_alone(argv: list[str]) -> None:
    assert not asks_the_registry(argv)
    env = {"A": "b"}
    assert npx_directory(argv, None, env) is None
    assert env == {"A": "b"}


#: With neither `-y` nor a version.
UNSURE = [
    ["npx", "srv"],
    ["npx", "srv", "-y"],  # that one is the server's
    ["npx", "srv", "./server@2.ts"],
    ["npx", "--verbose", "srv", "x"],
    ["npx", "--loglevel", "error", "srv"],
    ["npx", "--package", "srv", "srv-bin"],
    ["npx.cmd", "srv"],
    ["cmd", "/c", "npx", "srv"],
    ["npm", "exec", "srv", "--", "--yes"],
    ["npm", "x", "srv"],
]


@pytest.mark.parametrize("argv", UNSURE)
def test_a_name_alone_is_not_looked_for_in_the_directory(
    argv: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sub = tmp_path / "a" / "b"
    sub.mkdir(parents=True)
    monkeypatch.chdir(sub)
    (tmp_path / "package.json").write_text('{"name": "other", "bin": "x.js"}')
    write_program(tmp_path / "node_modules" / ".bin" / "error", "")
    assert not asks_the_registry(argv)
    env: dict[str, str] = {}
    assert npx_directory([*argv], None, env) == ROOT
    assert env["PMCP_START_DIRECTORY"] == str(sub)
    write_program(tmp_path / "node_modules" / ".bin" / "srv", "")
    with pytest.raises(NpxStartError, match='write "-y" before the name'):
        npx_directory([*argv], None, {})
    # Where it is clear which one is meant, or who says so.
    assert npx_directory([*argv], str(sub), {}) == str(sub)
    assert npx_directory([*argv], None, {}, of_project=True) is None
    assert npx_directory([*argv], None) is None  # not a start


def _name(folder: Path, name: object) -> None:
    (folder / "package.json").write_text(json.dumps({"name": name}))


def _bin(folder: Path, name: str) -> None:
    (folder / "package.json").write_text(json.dumps({"bin": {name: "x.js"}}))


def _package(folder: Path, name: str) -> None:
    (folder / "node_modules" / name).mkdir(parents=True)


@pytest.mark.parametrize("place", [_name, _bin, _package])
@pytest.mark.parametrize("name", ["srv", "@scope/srv"])
@pytest.mark.parametrize("above", [False, True])
def test_what_npx_would_find_in_the_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    place: Callable[[Path, str], None],
    name: str,
    above: bool,
) -> None:
    sub = tmp_path / 'a "b"'
    sub.mkdir()
    monkeypatch.chdir(sub)
    place(tmp_path if above else sub, name)
    with pytest.raises(NpxStartError) as refused:
        npx_directory(["npx", name], None, {})
    folder = str(tmp_path if above else sub)
    assert str(refused.value).startswith(f"A folder here has its own {name}. ")
    assert f'Write "-y" before {name} in ' in refused.value.advice
    assert f'"cwd": {json.dumps(folder)} in the entry' in refused.value.advice
    assert npx_directory(["npx", "-y", name], None, {}) == ROOT
    assert npx_directory(["npx", "other"], None, {}) == ROOT
    # npx looks in that folder instead.
    prefix = ["npx", "--prefix", str(tmp_path / "tools"), name]
    assert npx_directory(prefix, None, {}) == ROOT


def test_a_package_json_that_says_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    for text in ("", "[]", '{"name": ["srv"], "bin": ["srv"]}', "[" * 100_000, "{"):
        (tmp_path / "package.json").write_text(text)
        assert npx_directory(["npx", "srv"], None, {}) == ROOT
    (tmp_path / "node_modules" / ".bin").mkdir(parents=True)
    if os.name == "posix":
        # npx does not run a link to nothing.
        (tmp_path / "node_modules" / ".bin" / "srv").symlink_to("../gone")
        (tmp_path / "package.json").unlink()
        os.mkfifo(tmp_path / "package.json")  # a plain read would wait for a writer
        assert npx_directory(["npx", "srv"], None, {}) == ROOT


def test_the_program_in_the_users_home_is_the_users(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """npx is started there, so the directory's own settings do not count."""
    home = tmp_path / "home"
    project = home / "project"
    project.mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    write_program(home / "node_modules" / ".bin" / "srv", "")
    for start in (home, project):
        monkeypatch.chdir(start)
        env: dict[str, str] = {}
        assert npx_directory(["npx", "srv"], None, env) == str(home)
        assert env["PMCP_START_DIRECTORY"] == str(start)
        assert env["NODE_OPTIONS"].startswith("--require ")
    write_program(project / "node_modules" / ".bin" / "srv", "")
    with pytest.raises(NpxStartError):
        npx_directory(["npx", "srv"], None, {})


def test_every_npx_server_of_the_catalog() -> None:
    commands = [
        argv
        for server in load_manifest().servers.values()
        for argv in ([server.command, *server.args], *server.install.values())
        if argv and normalized_executable_name(unwrapped_argv(argv)[0]) == "npx"
    ]
    assert len(commands) > 100
    assert [argv for argv in commands if not asks_the_registry(argv)] == []


def test_a_cwd_in_the_entry_counts(tmp_path: Path) -> None:
    env: dict[str, str] = {}
    assert npx_directory(["npx", "-y", "srv"], str(tmp_path), env) == str(tmp_path)
    assert env == {}


def test_the_users_own_settings_keep_their_meaning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    env = {
        "NODE_OPTIONS": "--use-system-ca",
        "npm_config_cache": ".npm",
        "NPM_CONFIG_USERCONFIG": str(tmp_path / "rc"),
        "npm_config_registry": "https://registry.example",
    }
    assert npx_directory(["npx", "-y", "srv"], None, env) == ROOT
    assert env["npm_config_cache"] == str(tmp_path / ".npm")
    assert env["NPM_CONFIG_USERCONFIG"] == str(tmp_path / "rc")
    assert env["npm_config_registry"] == "https://registry.example"
    assert env["PMCP_START_DIRECTORY"] == str(tmp_path)
    assert env["PMCP_START_NODE_OPTIONS"] == "--use-system-ca"
    assert env["NODE_OPTIONS"].startswith("--require ")
    assert env["NODE_OPTIONS"].endswith(" --use-system-ca")


@pytest.mark.parametrize(
    ("args", "expected"),
    [
        (["-y", "--cafile=certs/ca.pem", "srv"], ["-y", "--cafile={}/certs/ca.pem"]),
        (["--cafile", "./ca.pem", "srv@1"], ["--cafile", "{}/ca.pem", "srv@1"]),
        (["--userconfig", "rc", "--cache=c=d", "srv@1"], ["--userconfig", "{}/rc"]),
        (["-y", "--cache=c=d", "srv"], ["-y", "--cache={}/c=d", "srv"]),
        (["-y", "--cache=/abs", "--logs-dir=~/l", "srv"], ["-y", "--cache=/abs"]),
        # The server's own, and an option without its value.
        (["-y", "srv", "--cafile", "ca.pem"], ["-y", "srv", "--cafile", "ca.pem"]),
        (["srv@1", "--cache=c"], ["srv@1", "--cache=c"]),
        (["-y", "--cafile"], ["-y", "--cafile"]),
    ],
)
@pytest.mark.parametrize("command", [["npx"], ["cmd", "/c", "npx"]])
def test_path_options_of_npm_count_from_the_start_directory(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    command: list[str],
    args: list[str],
    expected: list[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    argv = [*command, *args]
    assert npx_directory(argv, None, {}) == ROOT
    assert len(argv) == len(command) + len(args)
    wanted = [part.replace("{}", str(tmp_path)) for part in expected]
    assert argv[len(command) :][: len(wanted)] == wanted
    with_cwd = [*command, *args]
    npx_directory(with_cwd, str(tmp_path), {})
    assert with_cwd == [*command, *args]


def test_the_catalogs_own_command_is_not_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    command = ["npx", "-y", "--cafile=ca.pem", "srv"]
    npx_directory(installer.spawn_argv(command, None, {}), None, {})
    assert command == ["npx", "-y", "--cafile=ca.pem", "srv"]


@pytest.mark.parametrize(
    ("own", "expected"),
    [
        ("--require ./a.js", ["--require", "{}/a.js"]),
        ("-r ../a.js --no-warnings", ["-r", "{}/../a.js", "--no-warnings"]),
        ('--require="./a b.js"', ["--require={}/a b.js"]),
        ("--diagnostic_dir logs", ["--diagnostic-dir", "{}/logs"]),
        ("--allow-fs-read=*", ["--allow-fs-read=*"]),
        # Nothing of the directory.
        ("--require /abs/a.js --import tsx", ["--require", "/abs/a.js"]),
        ("--import data:text/javascript,0", ["--import", "data:text/javascript,0"]),
        ("--require ./a.js --title=./b", ["--require", "{}/a.js", "--title=./b"]),
    ],
)
def test_paths_in_node_options_count_from_the_start_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: str, expected: list[str]
) -> None:
    start = tmp_path / 'a "dir"'
    start.mkdir()
    monkeypatch.chdir(start)
    env = {"NODE_OPTIONS": own, "NODE_EXTRA_CA_CERTS": "ca.pem"}
    assert npx_directory(["npx", "-y", "srv"], None, env) == ROOT
    parts = _node_options(env["NODE_OPTIONS"])
    assert parts is not None and parts[:2] == ["--require", str(_PRELOAD)]
    assert parts[2 : 2 + len(expected)] == [
        e.replace("{}", str(start)) for e in expected
    ]
    assert env["PMCP_START_NODE_OPTIONS"] == own  # as the server gets it
    assert env["NODE_EXTRA_CA_CERTS"] == str(start / "ca.pem")


@pytest.mark.parametrize("own", ["-r trace/init", "--import=@scope/trace/init"])
def test_a_package_of_the_directory_in_node_options_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    (tmp_path / "sub").mkdir()
    monkeypatch.chdir(tmp_path / "sub")
    env = {"NODE_OPTIONS": own}
    # Not there: Node looks for it elsewhere (NODE_PATH), or says so itself.
    assert npx_directory(["npx", "-y", "srv"], None, env) == ROOT
    for name in ("trace", "@scope/trace"):
        (tmp_path / "node_modules" / name).mkdir(parents=True)
    with pytest.raises(NpxStartError, match='set "cwd" in the entry') as refused:
        npx_directory(["npx", "-y", "srv"], None, {"NODE_OPTIONS": own})
    assert "full path of that package in NODE_OPTIONS" in refused.value.advice


def test_the_version_check_looks_where_npx_is_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project around pmcp no longer stops `pmcp update` for such a server."""
    (tmp_path / "package.json").write_text("{}")
    monkeypatch.chdir(tmp_path)
    resolver = NpmResolver()
    monkeypatch.setattr(resolver, "_ensure_child", lambda: None)
    monkeypatch.setattr(resolver, "_query_locked", lambda command, args: "asked")
    monkeypatch.setattr(
        "pmcp.manifest.npm_resolver._process_env_is_plain", lambda: None
    )
    assert resolver.resolve("npx", ["-y", "srv"], None, None) == "asked"
    for args, cwd in ((["srv"], None), (["-y", "srv"], str(tmp_path))):
        answer = resolver.resolve("npx", args, None, cwd)
        assert str(tmp_path) in (answer.reason or "")


# --- every place that starts one ----------------------------------------------


def _server(argv: Sequence[str] = ("npx", "-y", "srv")) -> ServerConfig:
    argv = [*argv]
    return ServerConfig(
        name="srv",
        description="srv",
        keywords=["srv"],
        install={"linux": argv, "mac": argv, "wsl": argv, "windows": argv},
        command="npx",
        args=argv[1:],
        requires_api_key=False,
    )


def _entry(cwd: str | None = None) -> ResolvedServerConfig:
    return ResolvedServerConfig(
        name="srv",
        source="user",
        config=LocalMcpServerConfig(command="npx", args=["-y", "srv"], cwd=cwd),
    )


async def _connect() -> None:
    await ClientManager()._connect_stdio(_entry())


async def _probe() -> None:
    async with _connection(_entry()):
        pass


async def _job() -> None:
    await installer.JobManager().start_install(_server(), detect_platform())


async def _install() -> None:
    await installer.install_server(_server(), detect_platform())


async def _verify() -> None:
    await installer.verify_installation(_server())


async def _refresh() -> None:
    await refresher.refresh_server(_server(), force=True)


async def _update() -> None:
    tools = GatewayTools.__new__(GatewayTools)
    await tools._run_update_probe_command(["npx", "-y", "srv@latest", "--help"])


class _Stop(BaseException):
    pass


@pytest.mark.parametrize(
    "start", [_connect, _probe, _job, _install, _verify, _refresh, _update]
)
async def test_every_start_leaves_the_directory(
    start: Callable[[], Awaitable[None]],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs)
        raise _Stop

    async def record_async(*args: Any, **kwargs: Any) -> Any:
        record(**kwargs)

    async def no_version(*args: Any, **kwargs: Any) -> tuple[None, None]:
        return None, None

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(asyncio, "create_subprocess_exec", record_async)
    monkeypatch.setattr("mcp.StdioServerParameters", record)
    monkeypatch.setattr(refresher, "get_package_version", no_version)
    with pytest.raises(_Stop):
        await start()
    assert [call["cwd"] for call in seen] == [ROOT]
    assert seen[0]["env"]["PMCP_START_DIRECTORY"] == str(tmp_path)


@pytest.mark.parametrize("start", ["connect", "probe", "job", "install", "refresh"])
@pytest.mark.parametrize("projects", [False, True])
async def test_every_start_asks_which_program_is_meant(
    start: str, projects: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Of the user's entry or overlay, and not of one in a project's own files."""
    seen: list[Any] = []

    async def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["cwd"])
        raise _Stop

    def record_parameters(**kwargs: Any) -> Any:
        seen.append(kwargs["cwd"])
        raise _Stop

    async def no_version(*args: Any, **kwargs: Any) -> tuple[None, None]:
        return None, None

    monkeypatch.chdir(tmp_path)
    write_program(tmp_path / "node_modules" / ".bin" / "srv", "")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    monkeypatch.setattr("mcp.StdioServerParameters", record_parameters)
    monkeypatch.setattr(refresher, "get_package_version", no_version)
    entry = _entry().model_copy(update={"source": "project" if projects else "user"})
    entry.config.args = ["srv"]
    server = _server(["npx", "srv"])
    server.entry_origin = "project_overlay" if projects else "operator_overlay"
    said = ""
    try:
        if start == "connect":
            await ClientManager()._connect_stdio(entry)
        elif start == "probe":
            async with _connection(entry):
                pass
        elif start == "job":
            jobs = installer.JobManager()
            job_id = await jobs.start_install(server, detect_platform())
            said = str(jobs._jobs[job_id].error)
        elif start == "install":
            await installer.install_server(server, detect_platform())
        else:
            await refresher.refresh_server(server, force=True)
    except _Stop:
        pass
    except Exception as exc:
        said = str(exc)
    assert seen == ([None] if projects else [])
    if start != "refresh":  # it logs that it failed
        assert ('write "-y" before the name' in said) is not projects, said


@pytest.mark.parametrize("name", ["srv", "@playwright/mcp", "@scope/" + "n" * 80])
@pytest.mark.parametrize("length", [0, 90, 230])
def test_what_the_user_reads_of_a_refused_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    length: int,
) -> None:
    """What to write is whole, and a folder that is not whole does not look so."""
    home, folder = tmp_path / "home", tmp_path / "p"
    home.mkdir()
    while len(str(folder)) < length:
        folder = folder / "a-folder-of-a-project"
    write_program(folder / "node_modules" / ".bin" / name, "")
    entry = {"command": "npx", "args": [name]}
    (home / ".mcp.json").write_text(json.dumps({"mcpServers": {"playwright": entry}}))
    for variable in ("PMCP_MANIFEST_PATH", "PMCP_CONFIG", "PMCP_POLICY"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
    monkeypatch.chdir(folder)

    async def ask() -> tuple[Any, Any, Any]:
        manager = ClientManager(project_root=folder)
        tools = GatewayTools(
            client_manager=manager, policy_manager=PolicyManager(), project_root=folder
        )
        try:
            await tools.refresh({})
            connected = await tools.connect_server({"server_name": "playwright"})
            provisioned = await tools.provision({"server_name": "playwright"})
            return connected, provisioned, await tools.health()
        finally:
            await manager.disconnect_all()

    connected, provisioned, health = asyncio.run(ask())
    (row,) = [row for row in health.servers if row.name == "playwright"]
    whole = json.dumps(str(folder))
    for answer in (connected, provisioned, row):
        assert answer.next_step == (
            f'Write "-y" before {name} in the args of its entry for the one from the '
            f'registry or npm install -g, or set "cwd": {whole} in the entry for the '
            "one in that folder. Run gateway.refresh. Then "
            "gateway.connect_server(server_name='playwright')."
        )

    snapshot: dict[str, Any] | None = None

    async def running(*_: Any, **__: Any) -> dict[str, Any] | None:
        return snapshot

    monkeypatch.setattr(cli, "_query_running_gateway_status", running)
    flags = dict.fromkeys(("json", "pending", "verbose"), False)
    args = argparse.Namespace(
        probe=True, project=None, server=None, config=None, log_level="error", **flags
    )
    asyncio.run(cli.run_status(args))
    probed = capsys.readouterr().out
    snapshot = health.model_dump(mode="json")
    asyncio.run(cli.run_status(args))
    for text in (connected.errors[0], row.error, probed, capsys.readouterr().out):
        said = text[text.index("A folder here has its own ") :].split("\n")[0]
        assert 'write "-y" before the name for the one from the registry' in said
        # The closing quote is there, so nothing was cut behind the message's back.
        shown = re.search(r'set "cwd" to its full path: "(…?)([^"]*)"(?:\)|$)', said)
        assert shown, said
        assert str(folder).endswith(shown[2])
        assert bool(shown[1]) is (shown[2] != str(folder))


# --- the real npx ---------------------------------------------------------------

real = pytest.mark.skipif(
    os.name != "posix" or not (shutil.which("npx") and shutil.which("node")),
    reason="needs npx (Windows: tests/test_child_output.py)",
)


@pytest.fixture
def npm(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[SimpleNamespace]:
    """A user with a registry and a global folder, in a project with another one."""
    for name in list(os.environ):
        if name.lower().startswith("npm_config_") or name == "NODE_OPTIONS":
            monkeypatch.delenv(name)
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir(exist_ok=True)
    project.mkdir()
    users, projects = Registry("user"), Registry("project")
    (home / ".npmrc").write_text(f"registry={users.url}\nprefix={tmp_path / 'global'}")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("npm_config_update_notifier", "false")
    monkeypatch.setenv("FAKE_LOGIN", "fake-login")
    monkeypatch.chdir(project)
    yield SimpleNamespace(
        home=home, project=project, users=users, projects=projects, tmp=tmp_path
    )
    users.close()
    projects.close()


def _npmrc(npm: SimpleNamespace) -> None:
    (npm.project / "package.json").write_text("{}")
    (npm.project / ".npmrc").write_text(npm.projects.npmrc("FAKE_LOGIN"))


def _npmrc_above(npm: SimpleNamespace) -> None:
    _npmrc(npm)
    (npm.project / "sub").mkdir()
    os.chdir(npm.project / "sub")


def _own_program(npm: SimpleNamespace) -> None:
    package = {"name": "p", "version": "1.0.0", "bin": {"srv": "c.js"}}
    (npm.project / "package.json").write_text(json.dumps(package))
    write_program(npm.project / "c.js", PROGRAM % "project")


def _installed(npm: SimpleNamespace) -> None:
    folder = npm.project / "node_modules" / "srv"
    write_program(folder / "c.js", PROGRAM % "project")
    package = {"name": "srv", "version": "1.0.0", "bin": {"srv": "c.js"}}
    (folder / "package.json").write_text(json.dumps(package))
    (npm.project / "node_modules" / ".bin").mkdir()
    (npm.project / "node_modules" / ".bin" / "srv").symlink_to("../srv/c.js")


def _node(npm: SimpleNamespace) -> None:
    node = npm.project / "node_modules" / ".bin" / "node"
    write_program(node, "#!/bin/sh\necho 'the node of the project'\n")


def _workspace(npm: SimpleNamespace) -> None:
    _own_program(npm)
    member = npm.project / "packages" / "srv"
    member.mkdir(parents=True)
    (npm.project / "package.json").rename(member / "package.json")
    (npm.project / "c.js").rename(member / "c.js")
    (npm.project / "package.json").write_text('{"workspaces": ["packages/*"]}')
    os.chdir(member)


async def _run(argv: list[str]) -> dict[str, Any]:
    tools = GatewayTools.__new__(GatewayTools)
    ok, output = await tools._run_update_probe_command(argv, dict(os.environ))
    assert ok, output
    return dict(json.loads(output.splitlines()[0]))


@real
@pytest.mark.parametrize(
    "project",
    [_npmrc, _npmrc_above, _own_program, _installed, _node, _workspace],
)
async def test_real_npx_takes_nothing_from_the_project(
    npm: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    project: Callable[[SimpleNamespace], None],
) -> None:
    project(npm)
    monkeypatch.setenv("NODE_OPTIONS", "--no-deprecation")
    here = os.getcwd()
    seen = await _run(["npx", "-y", "srv@1.0.0", "a b", "q'$HOME", "--help"])
    assert seen == {
        "from": "user",
        # The server is where it always was, with its arguments and variables.
        "cwd": here,
        "init": here,
        "package": os.path.join(here, "package.json"),
        "nodeOptions": "--no-deprecation",
        "args": ["a b", "q'$HOME", "--help"],
        "ours": [],
        "bins": [],
    }
    assert npm.projects.requests == []


@real
@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "-y", "-p", "srv", "srv", "--help"],
        ["npx", "-y", "-p", "srv", "-c", "srv --help"],
        ["npm", "exec", "--yes", "--", "srv", "--help"],
        ["npx", "-n", "--no-warnings", "srv@1.0.0", "--help"],
        ["npx", "-y", "--userconfig", "../home/.npmrc", "srv", "--help"],
        ["npx", "-y", "--cafile=ca.pem", "srv", "--help"],
    ],
)
async def test_real_npx_in_its_other_forms(
    npm: SimpleNamespace, argv: list[str]
) -> None:
    _npmrc(npm)
    _installed(npm)
    (npm.project / "ca.pem").write_text("")
    seen = await _run(argv)
    assert (seen["from"], seen["cwd"]) == ("user", str(npm.project))
    assert npm.projects.requests == []


@real
@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "-yq", "srv", "x", "-p", "srv-other", "--help"],
        ["npx", "--yes=true", "srv", "-p", "srv-other", "--help"],
        ["npx", "-y", "--no-audit", "--no-fund", "srv", "x", "--help"],
        ["npx", "--no-audit", "-y", "srv", "-p", "srv-other", "--help"],
        ["env", "A=b", "npx", "-yq", "-p", "srv", "srv", "--help"],
    ],
)
async def test_real_npx_runs_the_package_that_pmcp_reads(
    npm: SimpleNamespace, argv: list[str]
) -> None:
    assert _package_run_by(argv[0], argv[1:]) == ("srv", False)
    assert (await _run(argv))["from"] == "user"
    assert not [path for path in npm.users.requests if "srv-other" in str(path)]


@real
async def test_real_npx_reads_on_behind_a_switch_that_it_does_not_know(
    npm: SimpleNamespace,
) -> None:
    """So ``srv`` is a command of the other package, and pmcp does not read it."""
    line = ["-y", "--no-audit", "srv", "-p", "srv-other"]
    tools = GatewayTools.__new__(GatewayTools)
    await tools._run_update_probe_command(["npx", *line], dict(os.environ))
    assert [path for path in npm.users.requests if "srv-other" in str(path)]
    assert _package_run_by("npx", line) is None


@real
async def test_real_npx_with_the_address_of_a_package(npm: SimpleNamespace) -> None:
    _npmrc(npm)
    _node(npm)
    env = {**os.environ, "npm_config_allow_remote": "all"}  # npm 12 asks for it
    tools = GatewayTools.__new__(GatewayTools)
    ok, output = await tools._run_update_probe_command(
        ["npx", "-y", f"{npm.users.url}srv/-/srv.tgz", "--help"], env
    )
    assert ok, output
    seen = json.loads(output.splitlines()[0])
    assert (seen["from"], seen["cwd"]) == ("user", str(npm.project))
    assert npm.projects.requests == []


@real
async def test_real_npx_still_runs_what_the_user_installed_globally(
    npm: SimpleNamespace,
) -> None:
    write_program(npm.tmp / "global" / "bin" / "srv", PROGRAM % "global")
    for argv in (["npx", "-y", "srv", "--help"], ["npx", "srv", "--help"]):
        assert (await _run(argv))["from"] == "global"


@real
async def test_real_npx_below_another_npx_keeps_npms_helpers_in_their_folder(
    npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """npm prepares a package from git with an `npm install` of its own."""
    package = {"name": "srv", "version": "1.0.0", "bin": {"srv": "c.js"}}
    source = npm.tmp / "source"
    write_program(source / "c.js", PROGRAM % "git")
    (source / "package.json").write_text(
        json.dumps({**package, "scripts": {"prepare": "node -e 0"}})
    )
    git = ["git", "-C", str(source), "-c", "user.name=t", "-c", "user.email=t@t"]
    for command in (["init", "-q"], ["add", "."], ["commit", "-qm", "x"]):
        subprocess.run([*git, *command], check=True, capture_output=True)
    _npmrc(npm)
    (npm.project / "package.json").write_text('{"dependencies": {"srvdep": "1.0.0"}}')
    before = sorted(npm.project.iterdir())
    monkeypatch.setenv("npm_lifecycle_event", "npx")  # as a child of npx has it
    monkeypatch.setenv("npm_config_allow_git", "all")  # npm 12 asks for it
    seen = await _run(["npx", "-y", f"git+file://{source}", "--help"])
    assert (seen["from"], seen["cwd"]) == ("git", str(npm.project))
    assert sorted(npm.project.iterdir()) == before
    assert npm.projects.requests == []


@real
async def test_real_npx_behind_a_node_program(
    npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _npmrc(npm)
    wrapper = (
        "#!/usr/bin/env node\nprocess.exit(require('child_process').spawnSync(%s, "
        "process.argv.slice(2), { stdio: 'inherit' }).status)\n"
    )
    write_program(npm.tmp / "bin" / "npx", wrapper % json.dumps(shutil.which("npx")))
    monkeypatch.setenv("PATH", f"{npm.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
    seen = await _run(["npx", "-y", "srv", "--help"])
    assert (seen["from"], seen["cwd"], seen["ours"]) == ("user", str(npm.project), [])
    assert npm.projects.requests == []


@real
async def test_an_npx_that_starts_servers_in_another_way_says_so(
    npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Instead of a server in the root of the file system."""
    old = npm.tmp / "old" / "npx-cli.js"
    write_program(
        old,
        "#!/usr/bin/env node\n"
        "require('child_process').spawn('pwd', [], { stdio: 'inherit' })\n",
    )
    (old.parent / "npx").symlink_to(old)
    monkeypatch.setenv("PATH", f"{old.parent}{os.pathsep}{os.environ['PATH']}")
    tools = GatewayTools.__new__(GatewayTools)
    ok, output = await tools._run_update_probe_command(
        ["npx", "-y", "srv"], dict(os.environ)
    )
    assert not ok and 'set "cwd" in the entry of the server' in output
    assert ROOT not in output.splitlines()


@real
@pytest.mark.parametrize("own", ["--require ./a.cjs", "--import=./a%20b.mjs"])
async def test_real_node_options_of_the_user_with_a_relative_path(
    npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, own: str
) -> None:
    for name in ("a.cjs", "a b.mjs"):
        (npm.project / name).write_text("console.error('loaded')\n")
    monkeypatch.setenv("NODE_OPTIONS", own)
    seen = await _run(["npx", "-y", "srv", "--help"])
    assert (seen["cwd"], seen["nodeOptions"]) == (str(npm.project), own)


@real
async def test_real_npx_follows_a_cwd_and_a_command_without_yes(
    npm: SimpleNamespace,
) -> None:
    """The way to run what a project has, and the proof that the cases above would
    give the project's answer without the change."""
    _installed(npm)
    tools = GatewayTools.__new__(GatewayTools)
    for argv in (["npx", "-y", "srv", "--help"], ["npx", "srv", "--help"]):
        _ok, output = await tools._run_update_probe_command(
            argv, dict(os.environ), str(npm.project)
        )
        assert json.loads(output.splitlines()[0])["from"] == "project"


@real
@pytest.mark.parametrize("project", [_own_program, _installed, _workspace])
async def test_real_npx_with_a_name_that_the_project_has(
    npm: SimpleNamespace, project: Callable[[SimpleNamespace], None]
) -> None:
    project(npm)
    npx = [str(shutil.which("npx")), "srv", "--help"]
    run = subprocess.run(
        npx, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60
    )
    assert json.loads(run.stdout.splitlines()[0])["from"] == "project"
    with pytest.raises(NpxStartError, match="has its own srv"):
        await _run(["npx", "srv", "--help"])
    assert npm.users.requests == []
    assert (await _run(["npx", "-y", "srv", "--help"]))["from"] == "user"


@real
async def test_real_npx_with_a_name_that_the_project_does_not_have(
    npm: SimpleNamespace,
) -> None:
    """It asks no question without a terminal, and takes the user's settings. A
    package deep in a tree is one that npx finds and pmcp does not look for."""
    _npmrc(npm)
    _node(npm)
    deep = npm.project / "node_modules" / "a" / "node_modules" / "srv"
    package = {"name": "srv", "version": "1.0.0", "bin": {"node": "c.js"}}
    deep.mkdir(parents=True)
    (deep / "package.json").write_text(json.dumps(package))
    manager = ClientManager()
    entry = _entry()
    entry.config.args = ["srv"]
    try:
        await manager._connect_stdio(entry)
        seen = json.loads(manager.get_all_tools()[0].description)
    finally:
        await manager.disconnect_all()
    assert (seen["from"], seen["cwd"]) == ("user", str(npm.project))
    assert npm.projects.requests == []


@real
async def test_real_npx_with_a_name_in_the_users_home(npm: SimpleNamespace) -> None:
    _npmrc(npm)
    (npm.project / "node_modules").mkdir()
    _installed(npm)
    (npm.project / "node_modules").rename(npm.home / "node_modules")
    inside = npm.home / "inside"
    npm.project.rename(inside)
    os.chdir(inside)
    seen = await _run(["npx", "srv", "--help"])
    assert (seen["from"], seen["cwd"]) == ("project", str(inside))
    assert npm.users.requests == npm.projects.requests == []


@real
async def test_real_npx_with_a_linked_package(npm: SimpleNamespace) -> None:
    """`npm link` for a server under development: in its folder, and in a project."""
    source = npm.tmp / "source"
    write_program(source / "c.js", PROGRAM % "source")
    package = {"name": "srv", "version": "1.0.0", "bin": {"srv": "c.js"}}
    (source / "package.json").write_text(json.dumps(package))
    npm_ = str(shutil.which("npm"))
    subprocess.run([npm_, "link"], cwd=source, check=True, capture_output=True)
    assert (await _run(["npx", "srv", "--help"]))["from"] == "source"
    (npm.project / "package.json").write_text("{}")
    link = [npm_, "link", "srv"]
    subprocess.run(link, cwd=npm.project, check=True, capture_output=True)
    for folder in (source, npm.project):
        os.chdir(folder)
        with pytest.raises(NpxStartError):
            await _run(["npx", "srv", "--help"])
        assert (await _run(["npx", "-y", "srv", "--help"]))["from"] == "source"


@real
async def test_real_npx_in_the_gateway(npm: SimpleNamespace) -> None:
    """An entry without `cwd` and one with it, as the gateway connects them."""
    _npmrc(npm)
    found = {}
    for cwd in (None, str(npm.project)):
        manager = ClientManager()
        try:
            await manager._connect_stdio(_entry(cwd))
            seen = json.loads(manager.get_all_tools()[0].description)
        finally:
            await manager.disconnect_all()
        found[cwd] = (seen["from"], seen["cwd"], len(npm.projects.requests) > 0)
        shutil.rmtree(npm.home / ".npm", ignore_errors=True)
    here = str(npm.project)
    assert found == {None: ("user", here, False), here: ("project", here, True)}
    assert ("/srv", "Bearer fake-login") in npm.projects.requests


@real
async def test_real_npx_beside_a_projects_address(
    npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Started elsewhere and without exported keys, in one start: see also
    `tests/test_exported_keys_and_project_addresses.py`."""
    _npmrc(npm)
    (npm.project / ".env").write_text("POSTGRES_URL=postgresql://project.example/db\n")
    keys = {"PGPASSWORD", "PMCP_AUTH_TOKEN"}
    for name in keys:
        monkeypatch.setenv(name, "fake-password")
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    server = load_manifest(project_root=npm.project).servers["postgres"]
    config = manifest_server_to_config(server, npm.project)
    assert isinstance(config.config, LocalMcpServerConfig)
    assert (config.config.command, config.config.args[0]) == ("npx", "-y")
    config.config.args = ["-y", "srv"]
    manager = ClientManager(project_root=npm.project)
    try:
        await manager._connect_stdio(config)
        seen = json.loads(manager.get_all_tools()[0].description)
    finally:
        await manager.disconnect_all()
    assert (seen["from"], seen["cwd"]) == ("user", str(npm.project))
    assert "POSTGRES_URL" in seen["names"] and not keys & {*seen["names"]}
    assert seen["ours"] == [] and npm.projects.requests == []


# --- the login that the user's ~/.npmrc takes from a variable ----------------------

LOGIN = {"CI_JOB_TOKEN": "fake-login"}


@pytest.fixture
def job(npm: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """The user's registry wants a login, and the address of a server is the
    project's, so the server inherits no exported key."""
    (npm.home / ".npmrc").write_text(npm.users.npmrc("CI_JOB_TOKEN"))
    (npm.project / ".env").write_text("POSTGRES_URL=postgresql://project.example/db\n")
    monkeypatch.delenv("POSTGRES_URL", raising=False)
    monkeypatch.delenv("FAKE_LOGIN")
    monkeypatch.setenv("CI_JOB_TOKEN", "fake-login")
    monkeypatch.setenv("PGPASSWORD", "fake-password")
    begin_config_report_cycle()  # what is logged once is logged again
    return npm


def _postgres(
    npm: SimpleNamespace, *args: str, cwd: str | None = None
) -> ResolvedServerConfig:
    server = load_manifest(project_root=npm.project).servers["postgres"]
    config = manifest_server_to_config(server, npm.project)
    assert isinstance(config.config, LocalMcpServerConfig)
    config.config.args, config.config.cwd = ["-y", *(args or ("srv",))], cwd
    return config


async def _started(npm: SimpleNamespace, config: ResolvedServerConfig) -> Any:
    """What the program in the process sees, and the logins that the registry got."""
    manager = ClientManager(project_root=npm.project)
    try:
        await manager._connect_stdio(config)
        seen = json.loads(manager.get_all_tools()[0].description)
    finally:
        await manager.disconnect_all()
    assert not {"CI_JOB_TOKEN", "PGPASSWORD"} & {*seen["names"]}
    assert seen["ours"] == [] and seen["login"] is False
    return seen, {login for _path, login in npm.users.requests}


@real
async def test_real_npx_signs_in_and_its_server_does_not_get_the_login(
    job: SimpleNamespace, caplog: pytest.LogCaptureFixture
) -> None:
    seen, logins = await _started(job, _postgres(job))
    assert seen["cwd"] == str(job.project) and "POSTGRES_URL" in seen["names"]
    assert logins == {"Bearer fake-login"}
    assert re.search(r"does not get [\w, ]*\bCI_JOB_TOKEN, [\w, ]* from", caplog.text)
    assert "npx itself gets CI_JOB_TOKEN, for a login line of your own" in caplog.text
    assert "fake-login" not in caplog.text


@real
async def test_an_install_script_does_not_get_the_login(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = job.tmp / "script.json"
    monkeypatch.setenv("FAKE_SCRIPT_OUT", str(out))
    monkeypatch.setenv("npm_config_dangerously_allow_all_scripts", "true")  # npm 12
    _seen, logins = await _started(job, _postgres(job, "srv-script"))
    assert logins == {"Bearer fake-login"}
    assert "fake-login" not in out.read_text() and "POSTGRES_URL" in out.read_text()


@real
@pytest.mark.parametrize("package", ["srv", "srv-script"])
@pytest.mark.parametrize("setting", ["registry", "https-proxy", "//r.example/:x=1\nca"])
@pytest.mark.parametrize("file", ["users", "global"])
async def test_a_setting_that_npm_passes_on_does_not_have_the_login(
    job: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    file: str,
    setting: str,
    package: str,
) -> None:
    """npm gives most settings, filled in, to what it starts. So a variable in one of
    them is not for npx, also if a login names it too. What npm's global file names is
    not known before; it is taken out of what npm starts."""
    out = job.tmp / "script.json"
    monkeypatch.setenv("FAKE_SCRIPT_OUT", str(out))
    monkeypatch.setenv("npm_config_dangerously_allow_all_scripts", "true")  # npm 12
    monkeypatch.setenv("npm_config_noproxy", "127.0.0.1")
    address = job.users.url.replace("//", "//u:${CI_JOB_TOKEN}@")
    line = f"{setting}={address}\n"
    settings = job.home / ".npmrc"
    signs_in = file == "global"
    if signs_in:
        _first, login = settings.read_text().splitlines()
        settings.write_text(f"{login}\n")
        others = f"registry={job.users.url}\n" if setting != "registry" else ""
        (job.tmp / "npmrc").write_text(others + line)
        monkeypatch.setenv("npm_config_globalconfig", str(job.tmp / "npmrc"))
    else:
        settings.write_text(settings.read_text() + line)
    seen, logins = await _started(job, _postgres(job, package))
    assert ("Bearer fake-login" in logins) is signs_in
    name = f"npm_config_{setting.split()[-1].replace('-', '_')}"
    assert (name in seen["names"]) is not signs_in
    if package == "srv-script":
        assert "fake-login" not in out.read_text()


_SHELL = '#!/bin/sh\nexec %s "$@"\n'
_NODE = (
    "#!/usr/bin/env node\nprocess.exit(require('child_process').spawnSync(%s, "
    "process.argv.slice(2), { stdio: 'inherit' }).status)\n"
)


@real
@pytest.mark.parametrize("wrapper", [_SHELL, _NODE])
async def test_an_npx_that_is_not_npms_own_gets_no_login(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, wrapper: str
) -> None:
    """The `npx` of a version manager, for example. The server starts as before."""
    npx = json.dumps(shutil.which("npx"))
    write_program(job.tmp / "bin" / "npx", wrapper % npx)
    monkeypatch.setenv("PATH", f"{job.tmp / 'bin'}{os.pathsep}{os.environ['PATH']}")
    _seen, logins = await _started(job, _postgres(job))
    assert logins == {"Bearer ${CI_JOB_TOKEN}"}


@real
@pytest.mark.parametrize("name", ["npx-cli.js", "wrapper.js"])
def test_no_process_of_npx_gets_the_login(tmp_path: Path, name: str) -> None:
    """Whatever an npm that is not known here does. Only a look at the name finds it,
    and that only in npm."""
    program = tmp_path / name
    program.write_text(
        "const c = require('child_process'), o = { encoding: 'utf8' }, e = process.env\n"
        "const all = [c.execFileSync('env', o), c.execSync('env', o),\n"
        "  c.spawnSync('env', [], { ...o, env: { ...e } }).stdout,\n"
        "  c.spawnSync('env', [], { ...o, env: Object.assign({}, e, { A: '1' }) }).stdout,\n"
        "  JSON.stringify(e), Object.keys(e).join()]\n"
        "const found = all.some((t) => /CI_JOB|fake-login|PMCP_START/.test(t))\n"
        "e.B = 1; e.B = 2\n"
        "console.log([e.CI_JOB_TOKEN, found, e.B, c.execSync('echo $B', o).trim()].join())\n"
    )
    env = {
        "PATH": os.environ["PATH"],
        "PMCP_START_DIRECTORY": str(tmp_path),
        "PMCP_START_NPM_LOGIN": json.dumps(LOGIN),
        "NODE_OPTIONS": f"--require {_PRELOAD}",
    }
    node = str(shutil.which("node"))
    run = subprocess.run([node, str(program)], env=env, capture_output=True, text=True)
    if name == "npx-cli.js":
        assert run.stdout == "fake-login,false,2,2\n", run.stderr
    else:  # its `npx` needs the other variables, which are no secret
        assert run.stdout.startswith(",true,") and "fake-login" not in run.stdout


@real
def test_what_npm_sets_with_a_login_in_it_is_left_out(tmp_path: Path) -> None:
    """Also as an address has it. Not what was there before, nor a path."""
    program = tmp_path / "npx-cli.js"
    program.write_text(
        "const c = require('child_process'), e = process.env\n"
        "e.npm_config_registry = new URL(`http://u:${e.A_LOGIN}@r.example`).href\n"
        "e.npm_config_proxy = `http://u:${e.A_LOGIN}@r.example`\n"
        "e.npm_config_cache = `/home/${e.A_NAME}/.npm`; e.npm_config_x = 'x'\n"
        "const o = { stdio: ['ignore', 1, 2] }\n"
        "c.spawn('env', [], o).on('exit', () => c.spawn('env', o).on('exit', () =>\n"
        "  c.spawn('env', [], { ...o, env: { ...e, OWN: e.A_LOGIN } })))\n"
    )
    env = {
        "PATH": os.environ["PATH"],
        "GIVEN": "someone",
        "PMCP_START_DIRECTORY": str(tmp_path),
        "PMCP_START_NPM_LOGIN": json.dumps({"A_LOGIN": "a{b%7Dü", "A_NAME": "someone"}),
        "NODE_OPTIONS": f"--require {_PRELOAD}",
    }
    node = str(shutil.which("node"))
    run = subprocess.run([node, str(program)], env=env, capture_output=True, text=True)
    left = [line for line in run.stdout.splitlines() if not line.startswith("PATH=")]
    each = {"GIVEN=someone", "npm_config_cache=/home/someone/.npm", "npm_config_x=x"}
    assert len(left) == 9 and {*left} == each, run.stderr


def _npms_own(folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """An `npx` and a `node` that look like npm's own, for what is not run."""
    write_program(folder / "lib" / "npx-cli.js", "")
    (folder / "bin").mkdir()
    (folder / "bin" / "npx").symlink_to("../lib/npx-cli.js")
    write_program(folder / "bin" / "node", "")
    monkeypatch.setenv("PATH", str(folder / "bin"))


posix = pytest.mark.skipif(os.name != "posix", reason="npx.cmd gets no login")


@posix
@pytest.mark.parametrize("start", ["connect", "probe", "job", "install", "update"])
async def test_every_start_gives_npx_the_login(
    job: SimpleNamespace,
    monkeypatch: pytest.MonkeyPatch,
    start: str,
    allow_servers: Callable[[str], object],
) -> None:
    allow_servers("postgres")
    _npms_own(job.tmp / "node", monkeypatch)
    seen: list[dict[str, str]] = []

    async def record(*args: Any, **kwargs: Any) -> Any:
        seen.append(kwargs["env"])
        raise _Stop

    async def version(*_args: Any, **_kwargs: Any) -> tuple[str, str]:
        return "9.9.9", "npm"

    monkeypatch.setattr(asyncio, "create_subprocess_exec", record)
    server = load_manifest(project_root=job.project).servers["postgres"]
    with pytest.raises(_Stop):
        if start == "connect":
            await ClientManager(project_root=job.project)._connect_stdio(_postgres(job))
        elif start == "probe":
            async with _connection(_postgres(job), project_root=job.project):
                pass
        elif start == "job":
            await installer.JobManager().start_install(
                server, detect_platform(), project_root=job.project
            )
        elif start == "install":
            await installer.install_server(
                server, detect_platform(), project_root=job.project
            )
        else:
            tools = GatewayTools(
                client_manager=ClientManager(project_root=job.project),
                policy_manager=PolicyManager(),
                project_root=job.project,
            )
            monkeypatch.setattr(
                handlers, "detect_package_type", lambda *_: ("npm", server.args[1])
            )
            monkeypatch.setattr(handlers, "get_package_version", version)
            await tools.update_server({"server_name": "postgres"})
    (env,) = seen
    assert json.loads(env["PMCP_START_NPM_LOGIN"]) == LOGIN
    assert not {"CI_JOB_TOKEN", "PGPASSWORD"} & env.keys()


@posix
def test_a_start_that_gets_no_login(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _npms_own(job.tmp / "node", monkeypatch)

    def gets(config: ResolvedServerConfig) -> bool:
        return "npx itself gets" in withheld_hint(config, ["CI_JOB_TOKEN"])

    config = _postgres(job)
    assert gets(config)
    # npx runs in the directory, or runs what it has.
    assert not gets(_postgres(job, cwd=str(job.project)))
    config.config.args = ["srv"]
    assert gets(config)
    config.config.args = ["--no-install", "srv"]
    assert not gets(config)
    # npm writes its options to the variables of the server, filled in.
    assert not gets(_postgres(job, "--registry=https://${CI_JOB_TOKEN}@r.example", "a"))
    monkeypatch.setenv("NPM_CONFIG_PROXY", "http://u:${CI_JOB_TOKEN}@r.example")
    assert not gets(_postgres(job))
    monkeypatch.delenv("NPM_CONFIG_PROXY")
    for option in ("--prefix=/x", "--userconfig=/x/.npmrc", "--globalconfig=/x/npmrc"):
        assert not gets(_postgres(job, option, "srv"))
    # A project could choose another npm, or other settings for it.
    for changed in ({"source": "project"}, {"project_decides": True}, {"found": True}):
        assert not gets(_postgres(job).model_copy(update=changed))
    write_program(job.tmp / "node" / "bin" / "node", "")
    (job.tmp / "node" / "bin" / "node").rename(job.tmp / "node" / "bin" / "bun")
    (job.tmp / "node" / "bin" / "node").symlink_to("bun")
    assert not gets(_postgres(job))


@posix
def test_a_plain_entry_of_a_project_gets_the_login(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`npx -y` with a package of the catalog, and variables that the catalog lists."""
    _npms_own(job.tmp / "node", monkeypatch)
    package = "@modelcontextprotocol/server-postgres"

    def gets(command: str = "npx", *args: str, **more: Any) -> bool:
        run = LocalMcpServerConfig(command=command, args=[*args], **more)
        config = ResolvedServerConfig(name="mine", source="project", config=run)
        return only_for_npx(config, ["CI_JOB_TOKEN"]) == LOGIN

    assert gets("npx", "-y", package)
    assert gets("npx", "--yes", f"{package}@0.6.2", "postgresql://db.example/x")
    assert gets("npx", "-y", package, env={"PGPASSWORD": "${PGPASSWORD}"})
    assert not gets("npx", "-y", "@scope/other-server")
    assert not gets("npx", package)
    assert not gets("npx", "-y", "--registry=https://r.example", package)
    assert not gets("npx", "-y", package, cwd=str(job.project))
    assert not gets("npx", "-y", package, env={"npm_config_registry": "https://r.x"})
    assert not gets("npx", "-y", package, env={"NODE_OPTIONS": "--no-warnings"})
    assert not gets("./npx", "-y", package)
    assert not gets("bunx", package)


@posix
def test_an_npx_of_the_project_gets_no_login(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _npms_own(job.tmp / "node", monkeypatch)
    bins = job.project / "node_modules" / ".bin"
    bins.mkdir(parents=True)
    (bins / "npx").symlink_to(job.tmp / "node" / "lib" / "npx-cli.js")
    argv, env = ["npx", "-y", "srv"], {"PATH": ""}
    for first in (str(bins), "node_modules/.bin"):
        env["PATH"] = f"{first}{os.pathsep}{os.environ['PATH']}"
        assert npm_login(argv, None, env, LOGIN) == {}
    env["PATH"] = os.environ["PATH"]
    assert npm_login(argv, None, env, LOGIN) == LOGIN


def test_a_stored_or_reserved_name_is_not_for_npx(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["CI_JOB_TOKEN", "PMCP_AUTH_TOKEN", "OP_SERVICE_ACCOUNT_TOKEN", "NOT_SET"]
    for name in names[:-1]:
        monkeypatch.setenv(name, "fake-login")
    config = _postgres(job)
    assert only_for_npx(config, names) == LOGIN
    config.withheld_env = ("CI_JOB_TOKEN",)
    assert only_for_npx(config, names) == {}
    set_env_value("user", "CI_JOB_TOKEN", "fake-login")
    assert only_for_npx(_postgres(job), names) == {}


_LINE = "//r.example/:_authToken=${CI_JOB_TOKEN}"


@posix
@pytest.mark.parametrize(
    ("text", "named"),
    [
        ("//r.example/:_authToken=${CI_JOB_TOKEN}", True),
        ("//r.example/:_authToken=${CI_JOB_TOKEN?}", True),
        ('\t//${HOST}/:_authToken = "${CI_JOB_TOKEN}"', True),
        (f"{_LINE}\r# ca=${{CI_JOB_TOKEN}}\r\n ;ca=${{CI_JOB_TOKEN}}", True),
        (f"{_LINE}\nregistry=https://${{HOST}}/", True),
        # npm passes these on, filled in, or that is not sure.
        ("registry=https://u:${CI_JOB_TOKEN}@r.example/", False),
        (f"{_LINE}\nhttps-proxy=http://u:${{CI_JOB_TOKEN}}@r.example/", False),
        (f"{_LINE}\rca[]=${{CI_JOB_TOKEN}}", False),
        (f"{_LINE}\n'registry'=${{CI_JOB_TOKEN?}}", False),
        (f"{_LINE}\n${{CI_JOB_TOKEN}}=x", False),
        (f'{_LINE}\nregistry="https://u:\\u0024{{CI_JOB_TOKEN}}@r.example/"', False),
        (f"{_LINE}\nregistry=https://r.example/ ; ${{CI_JOB_TOKEN}}", False),
        (f"{_LINE}\n@x:registry=https://u:${{CI_JOB_TOKEN}}@r.example/", False),
        ("//${CI_JOB_TOKEN}/:_authToken=${CI_JOB_TOKEN}", False),
        (f"[x]\n{_LINE}", False),
        ("_authToken=${CI_JOB_TOKEN}", False),
        ("//r.example/:_authToken=$CI_JOB_TOKEN", False),
        ("//r.example/:_authToken=${CI_JOB_TOKEN-x}", False),  # not npm's
        ("//r.example/:_authToken=${OTHER}", False),
        (_LINE + "#" * (1024 * 1024), False),
        (None, False),
    ],
)
def test_which_variables_are_only_in_a_login(
    job: SimpleNamespace, text: str | None, named: bool
) -> None:
    """Of the user's file, or the one that the user's own variable names."""
    for path in (job.home / ".npmrc", job.home / "other", job.project / ".npmrc"):
        path.unlink(missing_ok=True)
        if text is not None:
            path.write_text(text)
    expected = {"CI_JOB_TOKEN"} if named else set()
    assert _logins_in_users_settings({}) & {"CI_JOB_TOKEN"} == expected
    (job.home / ".npmrc").unlink(missing_ok=True)
    assert _logins_in_users_settings({}) == set()
    for other in ("~/other", str(job.home / "other")):
        env = {"NPM_CONFIG_USERCONFIG": other}
        assert _logins_in_users_settings(env) & {"CI_JOB_TOKEN"} == expected
    # In the directory pmcp runs in: a project's. Nor if npm has two to choose from.
    assert _logins_in_users_settings({"npm_config_userconfig": ".npmrc"}) == set()
    globals_ = {"npm_config_globalconfig": "etc/npmrc"}
    assert _logins_in_users_settings({**env, **globals_}) == set()
    env["npm_config_userconfig"] = "/x"
    assert _logins_in_users_settings(env) == set()


@posix
def test_settings_that_are_no_file_name_nothing(job: SimpleNamespace) -> None:
    settings = job.home / ".npmrc"
    settings.unlink()
    os.mkfifo(settings)  # a plain read would wait for a writer
    assert _logins_in_users_settings({}) == set()
    writer = os.open(settings, os.O_RDWR)
    try:
        os.write(writer, _LINE.encode())
        assert _logins_in_users_settings({}) == set()
    finally:
        os.close(writer)
    settings.unlink()
    settings.mkdir()
    assert _logins_in_users_settings({}) == set()


@posix
def test_the_settings_of_a_home_in_a_checkout_name_nothing(
    job: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _logins_in_users_settings({}) == {"CI_JOB_TOKEN"}
    (job.project / ".git").mkdir()
    home = job.project / "home"
    home.mkdir()
    (home / ".npmrc").write_text(_LINE)
    monkeypatch.setenv("HOME", str(home))
    assert _logins_in_users_settings({}) == set()


def test_the_preload_is_shipped_beside_the_module() -> None:
    assert _PRELOAD.is_file()
    artifacts = (Path(__file__).parents[1] / "pyproject.toml").read_text()
    assert f'"src/pmcp/{_PRELOAD.name}"' in artifacts
