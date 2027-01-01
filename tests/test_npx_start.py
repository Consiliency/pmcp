"""npx takes nothing from the directory that pmcp happens to start in.

The tests with `real` run the npx that is installed here against a registry on the
loopback interface (`tests/npx_stand_in.py`), with a HOME and a cache of their own.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from pmcp.client.manager import ClientManager
from pmcp.client.probe import _connection
from pmcp.manifest import installer, refresher
from pmcp.manifest.environment import detect_platform
from pmcp.manifest.loader import ServerConfig, load_manifest
from pmcp.manifest.npm_resolver import NpmResolver
from pmcp.npx_start import _PRELOAD, asks_the_registry, npx_directory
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
    ],
)
def test_a_command_that_fetches_what_it_names(argv: list[str]) -> None:
    assert asks_the_registry(argv)


@pytest.mark.parametrize(
    "argv",
    [
        # It may be installed in the directory on purpose.
        ["npx", "srv"],
        ["npx", "srv", "-y"],
        ["npx", "tsx", "./server@2.ts"],
        ["npm", "exec", "srv", "--", "--yes"],
        ["npx", "--no-install", "srv@1"],
        # It names something in the directory.
        ["npx", "-y", "."],
        ["npx", "-y", "./srv"],
        ["npx", "-y", "file:srv"],
        ["npx", "-y", "srv.tgz"],
        ["npx", "-y", "-p", "../srv", "srv"],
        ["npx", "-y", "--prefix", "tools", "srv"],
        ["npx", "-y", "-w", "tools", "srv"],
        ["node_modules/.bin/npx", "-y", "srv"],
        # Not npx.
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


def _server() -> ServerConfig:
    argv = ["npx", "-y", "srv"]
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
    ],
)
async def test_real_npx_in_its_other_forms(
    npm: SimpleNamespace, argv: list[str]
) -> None:
    _npmrc(npm)
    _installed(npm)
    seen = await _run(argv)
    assert (seen["from"], seen["cwd"]) == ("user", str(npm.project))
    assert npm.projects.requests == []


@real
async def test_real_npx_still_runs_what_the_user_installed_globally(
    npm: SimpleNamespace,
) -> None:
    write_program(npm.tmp / "global" / "bin" / "srv", PROGRAM % "global")
    assert (await _run(["npx", "-y", "srv", "--help"]))["from"] == "global"


@real
async def test_real_npx_follows_a_cwd_and_a_command_without_yes(
    npm: SimpleNamespace,
) -> None:
    """The two ways to run what a project has, and the proof that the cases above
    would give the project's answer without the change."""
    _installed(npm)
    assert (await _run(["npx", "srv", "--help"]))["from"] == "project"
    tools = GatewayTools.__new__(GatewayTools)
    _ok, output = await tools._run_update_probe_command(
        ["npx", "-y", "srv", "--help"], dict(os.environ), str(npm.project)
    )
    assert json.loads(output.splitlines()[0])["from"] == "project"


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


def test_the_preload_is_shipped_beside_the_module() -> None:
    assert _PRELOAD.is_file()
    artifacts = (Path(__file__).parents[1] / "pyproject.toml").read_text()
    assert f'"src/pmcp/{_PRELOAD.name}"' in artifacts
