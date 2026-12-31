"""`packages` lists and Python packages: what `uvx` and `uv tool run` fetch.

The lists apply to a manifest server that runs `uvx` wherever they apply to one
that runs `npx`, and names are compared as PyPI compares them. Offline: nothing
here runs uv; the function that would start a server is recorded instead.
"""

from __future__ import annotations

import asyncio
import itertools
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from pmcp.config.loader import manifest_server_to_config
from pmcp.manifest import refresher
from pmcp.manifest.loader import Manifest, ServerConfig, load_manifest, named_variables
from pmcp.manifest import version_checker
from pmcp.manifest.npm_resolver import NpmResolution
from pmcp.manifest.version_checker import (
    _UVX_BOOLEAN_FLAGS,
    _UVX_VALUE_FLAGS,
    detect_package_type,
)
from pmcp.policy.policy import PolicyManager, _matches_pypi_name
from pmcp.provision_gate import evaluate_provision, manifest_refusal
from pmcp.tools import handlers as handlers_module
from pmcp.types import (
    LocalMcpServerConfig,
    PackagePolicy,
    RefreshOutput,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)
from pmcp.uv_command import (
    _split_requirements,
    requirement_name,
    uv_tool_requirements,
    uvx_download_args,
    uvx_run_args,
)
from tests.test_lifecycle_supersession import _HANG_GUARD_S, _patched, _World
from tests.test_pkgid_panel_fixes import _gateway, _manifest_server, _policy
from tests.test_policy_at_automatic_start import (
    _launching,
    _real_refreshing,
    _refreshing,
)

NO_LISTS = "servers: {}\n"
UNRELATED = "packages:\n  denylist: [nothing-of-this-name]\n"
DENY = "packages:\n  denylist: [Denied_Server]\n"
ALLOW_OTHER = 'packages:\n  allowlist: ["@acme/*"]\n'

#: The ways an entry can name `denied-server` in its command.
SHAPES: dict[str, tuple[str, list[str]]] = {
    "name": ("uvx", ["denied-server"]),
    "version": ("uvx", ["denied-server@1.2.3", "--flag"]),
    "from": ("uvx", ["--from", "denied-server[cli]==1.0", "some-command"]),
    "uv-tool-run": ("uv", ["tool", "run", "denied-server"]),
}


@pytest.fixture
def world() -> Iterator[_World]:
    made = _World()
    with _patched(made):
        yield made


def _manifest(shape: str = "name", *, denied: bool = True) -> Manifest:
    command, args = SHAPES[shape]
    if not denied:
        args = [arg.replace("denied-server", "allowed-server") for arg in args]
    return Manifest(
        version="1.0",
        cli_alternatives={},
        servers={
            "python": _manifest_server("python", command=command, args=args),
            "control": _manifest_server(
                "control", command="uvx", args=["control-server", "denied-server"]
            ),
        },
        discovery_queue_path=".mcp-gateway/discovery_queue.json",
    )


# --- every way a server can start ----------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [DENY, NO_LISTS, UNRELATED, ALLOW_OTHER])
@pytest.mark.parametrize("shape", SHAPES)
async def test_provision_connect_restart_and_update(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, body: str
) -> None:
    server = _manifest(shape).servers["python"]
    gateway, manager, jobs = _gateway(
        monkeypatch, _policy(tmp_path, body), manifest_servers={"python": server}
    )
    probes: list[list[str]] = []

    async def probe(command: list[str], env: Any = None) -> tuple[bool, str]:
        probes.append(command)
        return False, "probe output"

    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)

    name = {"server_name": "python"}
    provisioned = await gateway.provision(name)
    connected = await gateway.connect_server(name)
    restarted = await gateway.restart_server(name)
    updated = await gateway.update_server(name)

    if body == DENY:
        for answer in (provisioned, connected, restarted):
            assert answer.ok is False
            assert answer.auth_state == "policy_denied"
            assert "denied-server is on a packages.denylist" in answer.message
        assert "denied-server is on a packages.denylist" in updated.message
        assert (jobs.calls, manager.connected, probes) == ([], [], [])
    else:
        assert provisioned.ok and connected.ok and restarted.ok
        assert (len(jobs.calls), len(manager.connected)) == (1, 2)
        assert "denylist" not in updated.message


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [DENY, ALLOW_OTHER])
@pytest.mark.parametrize("shape", SHAPES)
async def test_auto_start_at_launch_and_the_first_description_refresh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str, body: str
) -> None:
    described: list[str] = []

    async def refresh_server(config: ServerConfig, *_: Any, **__: Any) -> None:
        described.append(config.name)

    monkeypatch.setattr(refresher, "refresh_server", refresh_server)
    gateway, started = _launching(
        tmp_path,
        monkeypatch,
        body,
        _manifest(shape),
        auto_start={"python", "control"},
    )

    await gateway.initialize()

    expected = ["control"] if body == DENY else ["python", "control"]
    assert started == described == expected
    observed = gateway._gateway_tools._startup_observations["python"]
    assert (observed.startup_skip_reason == "policy_denied") is (body == DENY)


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [DENY, NO_LISTS])
@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("shape", SHAPES)
async def test_gateway_refresh_starts_none_and_stops_a_running_one(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    running: bool,
    body: str,
) -> None:
    manifest = _manifest(shape)
    gateway, manager = _refreshing(
        tmp_path,
        monkeypatch,
        body,
        manifest,
        auto_start=set() if running else {"python", "control"},
    )
    if running:
        for server in manifest.servers.values():
            manager.add_connected_server(manifest_server_to_config(server))

    assert (await gateway.refresh({"reason": "test"})).ok is True

    up = (
        set(manager.connected_config_map)
        if running
        else {config.name for config in manager.connected_configs}
    )
    assert up == ({"control"} if body == DENY else {"python", "control"})
    health = {server.name: server for server in (await gateway.health()).servers}
    if body == DENY:
        assert health["python"].startup_skip_reason == "policy_denied"


@pytest.mark.parametrize("denied", [True, False])
@pytest.mark.parametrize("shape", SHAPES)
async def test_the_first_call_and_a_reconnect(
    world: _World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    shape: str,
    denied: bool,
) -> None:
    manifest = _manifest(shape, denied=denied)
    gateway = _real_refreshing(
        world, tmp_path, monkeypatch, manifest, auto_start=set(), body=DENY
    )
    manager = world.manager
    config = manifest_server_to_config(manifest.servers["python"])
    manager.register_lazy_configs([config])

    if denied:
        with pytest.raises(handlers_module._LazyStartRefused) as refused:
            await gateway._start_registered("python")
        assert refused.value.output.auth_state == "policy_denied"
        assert world.spawned == []
    else:
        assert await gateway._start_registered("python") is True
        assert world.spawned == [SHAPES[shape][0]]
        return

    async def no_wait(*_: Any) -> None: ...

    manager._servers["python"] = ServerStatus(
        name="python", status=ServerStatusEnum.OFFLINE, tool_count=0
    )
    with monkeypatch.context() as patched:
        patched.setattr("pmcp.client.manager.asyncio.sleep", no_wait)
        await asyncio.wait_for(manager._reconnect_loop("python", config), _HANG_GUARD_S)
    assert world.spawned == []
    assert "denied-server" in (manager._servers["python"].last_error or "")


@pytest.mark.parametrize("shape", SHAPES)
def test_pmcp_refresh(tmp_path: Path, shape: str) -> None:
    manifest = _manifest(shape)
    refused = refresher.refused_targets(
        manifest, manifest.servers, _policy(tmp_path, DENY)
    )
    assert list(refused) == ["python"]


# --- the shipped catalog ----------------------------------------------------------


def _python_servers() -> dict[str, ServerConfig]:
    return {
        name: server
        for name, server in load_manifest().servers.items()
        if server.command == "uvx"
    }


@pytest.mark.parametrize("name", sorted(_python_servers()))
def test_every_catalog_uvx_server_is_stopped_by_its_package(
    tmp_path: Path, allow_servers: Callable[..., None], name: str
) -> None:
    allow_servers(name)
    server = _python_servers()[name]
    read = uv_tool_requirements(server.command, list(server.args))
    assert read is not None and read[1] is None
    # `mcp<2` only limits the MCP SDK.
    (requirement,) = [text for text in read[0] if text != "mcp<2"]
    package = requirement_name(requirement)
    assert package is not None

    def refusal(pattern: str) -> str | None:
        body = f"packages:\n  denylist: ['{pattern}']\n"
        return manifest_refusal(server, _policy(tmp_path, body))

    assert package in (refusal(package) or "")
    assert refusal(package.upper().replace("-", "_")) is not None
    assert refusal("*") is not None
    # An unrelated list stops none of them: every command can be read.
    assert refusal("nothing-of-this-name") is None


async def _updated(
    monkeypatch: pytest.MonkeyPatch, policy: PolicyManager, server: ServerConfig
) -> tuple[Any, list[list[str]]]:
    """The answer of ``gateway.update_server`` and the commands it ran."""
    for key in filter(None, (server.env_var, server.secret_key, *server.further_vars)):
        monkeypatch.setenv(key, "stand-in")
    gateway, _, _ = _gateway(
        monkeypatch, policy, manifest_servers={server.name: server}
    )
    ran: list[list[str]] = []

    async def probe(command: list[str], env: Any = None, cwd: Any = None) -> Any:
        ran.append(command)
        login = "https://user:" + "sentinel-login" * 40
        return False, f"no answer from {login}@index.example/simple"

    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)
    return await gateway.update_server({"server_name": server.name}), ran


#: How many arguments say what to run, for the entries with more than the package.
_RUN_ARGS = {"sqlite": 3, "browser-use": 3, "index-it-mcp": 3, "serena": 5}


@pytest.mark.asyncio
@pytest.mark.parametrize("name", sorted(_python_servers()))
async def test_an_update_runs_a_catalog_server_as_its_entry_does(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Callable[..., None],
    name: str,
) -> None:
    server = _python_servers()[name]
    policy = _policy(tmp_path, NO_LISTS)
    if server.risk is not None and server.risk.can:
        answer, ran = await _updated(monkeypatch, policy, server)
        assert (answer.ok, ran) == (False, []) and "is off" in answer.message
    allow_servers(name)
    answer, ran = await _updated(monkeypatch, policy, server)
    run = server.args[: _RUN_ARGS.get(name, 1)]
    if named_variables(server) or server.extra_env:  # only downloaded
        assert ran == [["uvx", "--refresh", *uvx_download_args(run)]]
    else:
        assert ran == [["uvx", "--refresh", *run, "--help"]]
    assert "Update command failed" in answer.message
    assert "sentinel-login" not in answer.message
    # Every package it would fetch counts for the policy.
    for requirement in (uv_tool_requirements("uvx", run) or ([], None))[0]:
        denied = _policy(
            tmp_path, f"packages:\n  denylist: ['{requirement_name(requirement)}']\n"
        )
        answer, ran = await _updated(monkeypatch, denied, server)
        assert (answer.ok, ran) == (False, [])
        assert "packages.denylist" in answer.message


@pytest.mark.parametrize(
    ("args", "run"),
    [
        (["name", "--with", "x"], ["name"]),
        (
            ["--with=a", "-p", "3.12", "name", "-p", "80"],
            ["--with=a", "-p", "3.12", "name"],
        ),
        (
            ["--from=name[cli]>=1", "--", "tool", "--key", "x"],
            ["--from=name[cli]>=1", "--", "tool"],
        ),
        (["--from", "name"], []),
        (["--unknown", "name"], []),
        ([], []),
    ],
)
def test_the_run_arguments_end_with_what_uvx_runs(
    args: list[str], run: list[str]
) -> None:
    unread = "--unknown" if "--unknown" in args else None
    assert uvx_run_args(args) == (run, unread)


@pytest.mark.asyncio
async def test_an_update_refreshes_once_and_moves_no_version(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = _policy(tmp_path, NO_LISTS)
    own = _manifest_server("own", command="uvx", args=["--refresh", "name", "--flag"])
    _, ran = await _updated(monkeypatch, policy, own)
    assert ran == [["uvx", "--refresh", "name", "--help"]]
    for args in (["name@1.2.3"], ["--with", "a", "name==1.2.3"], ["--from", "name"]):
        own = _manifest_server("own", command="uvx", args=args)
        answer, ran = await _updated(monkeypatch, policy, own)
        assert (answer.ok, ran) == (False, []), args


_INDEX = ["--index", "https://user:sentinel-login@index.example/simple"]
_KEY = ["--api-key", "sentinel-login", "-ksentinel-login"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("command", "args", "said"),
    [
        ("uvx", [*_INDEX, "name==1.2.3", *_KEY], "is pinned to '1.2.3'"),
        ("uvx", [*_INDEX, "name@1.2.3", *_KEY], "is pinned to '1.2.3'"),
        ("npx", ["-y", "name@1.2.3", *_KEY], "is pinned to '1.2.3'"),
        ("uvx", [*_INDEX, "--from", "name"], "`uvx ...`: it names nothing to run"),
        ("uvx", ["--odd=sentinel-login", "name"], "its option `--odd<redacted>`"),
        ("uvx", ["--odd", "name", *_KEY], "its option `--odd`"),
        ("uvx", ["-q", "-wsentinel-login", "name"], "its option `-w<redacted>`"),
        ("uvx", ["name==https://u:sentinel-login@host.example/x"], "is pinned to"),
        ("npm", ["run", "mcp", *_KEY], "from `npm run ...`"),
        ("npx", ["-y", "git+https://sentinel-login@host.example/x"], "`npx ...`"),
        ("npx", ["-y", "a@https://u:sentinel-login@host.example/x"], "`npx ...`"),
        ("npm run mcp --key sentinel-login", [], "from `npm run ...`"),
        (
            "npx",
            ["git+https://sentinel-login@host.example/x"],
            "git+https://<redacted>`",
        ),
        ("my-server", ["sentinel-login"], "from `my-server ...`"),
        ("KEY=sentinel-login uvx", ["name"], "from `KEY=... ...`"),
        ("https://u:sentinel-login@host.example/x", [], "`https://host.example/x`"),
        ("uvx", ["git+https://sentinel-login@host.example/x"], "Update command failed"),
        ("uvx", ["git+https://host.example/x?token=sentinel-login"], "command failed"),
        ("uvx", ["--with", "name", "python@3.12", *_KEY], "Update command failed"),
    ],
)
async def test_an_answer_of_an_update_holds_no_argument_that_may_be_a_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    command: str,
    args: list[str],
    said: str,
) -> None:
    own = _manifest_server("own", command=command, args=args)
    with caplog.at_level("DEBUG"):
        answer, ran = await _updated(monkeypatch, _policy(tmp_path, NO_LISTS), own)
    assert not answer.ok and said in answer.message
    assert bool(ran) == ("failed" in said)
    assert "sentinel-login" not in answer.model_dump_json() + caplog.text


def test_the_log_leaves_out_what_npm_quotes_of_an_argument(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class Refusing:
        def resolve(self, *_: Any) -> NpmResolution:
            return NpmResolution(status="REFUSED", reason="not read: sentinel-login")

    monkeypatch.setattr(version_checker, "get_resolver", Refusing)
    with caplog.at_level("DEBUG"):
        assert detect_package_type("npx", ["x"], None, None) == ("unknown", None)
    assert "not read" in caplog.text and "sentinel-login" not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "login", ["https://sentinel-login", "ssh://git:sentinel-login"]
)
async def test_a_done_update_names_an_address_without_its_login(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    login: str,
) -> None:
    address = f"git+{login}@host.example/x"
    own = _manifest_server("own", command="uvx", args=[address])
    gateway, _, _ = _gateway(
        monkeypatch, _policy(tmp_path, NO_LISTS), manifest_servers={"own": own}
    )

    async def probe(*_: Any, **__: Any) -> tuple[bool, str]:
        return True, ""

    async def refresh(_: Any) -> Any:
        return RefreshOutput(
            ok=True, servers_seen=1, servers_online=1, tools_indexed=0, revision_id="1"
        )

    monkeypatch.setattr(gateway, "_run_update_probe_command", probe)
    monkeypatch.setattr(gateway, "refresh", refresh)
    with caplog.at_level("DEBUG"):
        answer = await gateway.update_server({"server_name": "own"})
    assert answer.ok and "host.example/x" in answer.message
    assert "sentinel-login" not in answer.model_dump_json() + caplog.text


@pytest.mark.asyncio
async def test_an_update_runs_in_the_folder_of_the_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With a stand-in for uvx that reads the file its option names."""
    folder, programs = tmp_path / "server", tmp_path / "bin"
    programs.mkdir()
    uvx = programs / "uvx"
    uvx.write_text(
        f"#!{sys.executable}\nimport pathlib, sys\n"
        "print('read', pathlib.Path(sys.argv[3]).read_text())\nsys.exit(1)\n"
    )
    uvx.chmod(0o755)
    monkeypatch.setenv("PATH", f"{programs}{os.pathsep}{os.environ['PATH']}")
    entry = LocalMcpServerConfig(
        command="uvx", args=["--with-requirements", "own.txt", "name"], cwd=str(folder)
    )
    gateway, _, _ = _gateway(monkeypatch, _policy(tmp_path, NO_LISTS))
    monkeypatch.setattr(
        gateway,
        "_load_all_configured_servers",
        lambda: {"own": ResolvedServerConfig(name="own", source="user", config=entry)},
    )
    missing = await gateway.update_server({"server_name": "own"})
    assert not missing.ok and "Nothing was run" in missing.message
    assert "cwd" in missing.message
    folder.mkdir()
    (folder / "own.txt").write_text("its own list")
    answer = await gateway.update_server({"server_name": "own"})
    assert answer.message == "Update command failed: read its own list"


def test_an_allowlist_stops_no_catalog_server(
    tmp_path: Path, allow_servers: Callable[..., None]
) -> None:
    allow_servers(*load_manifest().servers)
    policy = _policy(tmp_path, ALLOW_OTHER)
    for server in load_manifest().servers.values():
        assert manifest_refusal(server, policy) is None


# --- names ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pattern", "name", "denied"),
    [
        ("mcp-server-git", "mcp-server-git", True),
        ("Mcp_Server.Git", "mcp-server-git", True),
        ("mcp-server-git", "MCP__Server.git", True),
        ("mcp_server_*", "mcp-server-git", True),
        ("MCP.*", "mcp_server_git", True),
        ("mcp[_.]server[-_]git", "mcp-server-git", True),
        ("[M]cp-server-gi?", "mcp-server-git", True),
        ("*", "mcp-server-git", True),
        ("mcp-server", "mcp-server-git", False),
        ("mcpservergit", "mcp-server-git", False),
        ("@mcp/*", "mcp-server-git", False),
        ("mcp-server-[!g]*", "mcp-server-git", False),
        ("mcp-server-[!t]*", "mcp-server-git", True),
        ("mcp-server-[!G]*", "mcp-server-git", False),
        ("MCP-SERVER-GIT", "mcp-server-git", True),
        ("mcp[_.]server-git", "mcp-server-git", True),
        ("mcp[_][.]server-git", "mcp-server-git", True),
        ("mcp[.]server[_]git", "MCP-Server-Git", True),
        ("mcp[!-]server-git", "mcp-server-git", True),
        ("mcp[-_.]*[-_.]git", "mcp-server-git", True),
        ("mcp[_a]server-git", "mcpaserver-git", True),
        ("mcp[ab]server-git", "mcp-server-git", False),
        ("mcp__server..git", "mcp-server-git", True),
        ("mcp??server-git", "mcp-server-git", False),
        ("mcp?server-gi[A-Z]", "mcp-server-git", True),
        ("mcp-[server-git", "mcp-server-git", False),
        ("mcp-server-git*", "mcp-server-git", True),
        ("*-git-*", "mcp-server-git", False),
    ],
)
def test_names_match_as_pypi_compares_them(
    tmp_path: Path, pattern: str, name: str, denied: bool
) -> None:
    policy = _policy(tmp_path, f"packages:\n  denylist: ['{pattern}']\n")
    expected = "denied" if denied else "unspecified"
    assert policy.evaluate_pypi_package_name_policy(name) == expected


#: Every way to write one separator of a name, in a name and in a pattern.
_MARKS = ("-", "_", ".", "--", "_.")
_MARK_PATTERNS = (*_MARKS, "[-_.]", "[_.]", "[-]", "[_]", "[.]", "[!a]", "?", "*")


def test_no_spelling_passes_a_pattern_that_covers_the_name() -> None:
    names = [f"mcp{a}Server{b}git" for a, b in itertools.product(_MARKS, _MARKS)]
    for a, b in itertools.product(_MARK_PATTERNS, _MARK_PATTERNS):
        pattern = f"mcp{a}server{b}Git"
        for name in names:
            assert _matches_pypi_name(name, [pattern]), (name, pattern)
            assert not _matches_pypi_name(name + "hub", [pattern]), (name, pattern)


@pytest.mark.parametrize("entry", ["pkg==1.0", "pkg>=1", "pkg<2", "pkg@1.0"])
def test_an_entry_with_a_version_is_refused_at_load(tmp_path: Path, entry: str) -> None:
    with pytest.raises(ValidationError, match="names a version"):
        PackagePolicy(denylist=[entry])
    # By its place in the list: an entry's own text is never repeated.
    body = f"packages:\n  denylist: [fine-*, '{entry}', '{entry}']\n"
    with pytest.raises(ValueError, match="remove the version") as refused:
        _policy(tmp_path, body)
    message = str(refused.value)
    assert "entry 2 of packages.denylist: " in message
    assert "entry 3 of packages.denylist: " in message
    assert "entry 1 of" not in message and entry not in message


def test_npm_names_stay_case_sensitive(tmp_path: Path) -> None:
    policy = _policy(tmp_path, "packages:\n  denylist: [Some_Server]\n")
    npm = _manifest_server("npm", args=["-y", "some-server"])
    assert manifest_refusal(npm, policy) is None
    assert policy.evaluate_package_name_policy("some-server") == "unspecified"


def test_a_project_policy_can_deny_a_python_package(tmp_path: Path) -> None:
    for sub in ("user", "project"):
        (tmp_path / sub).mkdir()
    user = _policy(tmp_path / "user", "packages:\n  allowlist: [denied-server]\n")
    assert user.evaluate_pypi_package_name_policy("Denied.Server") == "allowed"
    user._project_policy = _policy(tmp_path / "project", DENY)._policy
    assert user.evaluate_pypi_package_name_policy("Denied.Server") == "denied"


def test_the_package_field_of_a_uvx_entry_is_a_python_name(tmp_path: Path) -> None:
    server = _manifest_server(
        "field", command="uvx", args=["launcher"], package="Denied.Server"
    )
    assert manifest_refusal(server, _policy(tmp_path, DENY)) is not None


def test_the_install_command_alone_is_read(tmp_path: Path) -> None:
    server = _manifest_server(
        "own", command="installed", args=[], install=["uvx", "denied-server"]
    )
    assert manifest_refusal(server, _policy(tmp_path, DENY)) is not None
    assert manifest_refusal(server, _policy(tmp_path, UNRELATED)) is None


# --- reading the command ----------------------------------------------------------


@pytest.mark.parametrize(
    ("command", "args", "names"),
    [
        ("uvx", ["pkg"], ["pkg"]),
        ("uvx", ["pkg@latest", "--from", "server-option"], ["pkg"]),
        ("uvx", ["pkg==1.0"], ["pkg"]),
        ("uvx", ["pkg[a,b]@1.0"], ["pkg"]),
        ("uvx", ["--", "pkg"], ["pkg"]),
        ("uvx", ["pkg", "--with", "x"], ["pkg"]),
        ("uvx", ["--from", "pkg", "-p", "3.13", "command"], ["pkg"]),
        ("uvx", ["--from=pkg[cli]>=1,<2", "command"], ["pkg"]),
        ("uvx", ["--from", "pkg@1.0", "c"], ["pkg"]),
        ("uvx", ["--pre", "--preview-features", "x", "--constraint=y", "pkg"], ["pkg"]),
        ("uvx", ["-p", "", "pkg"], ["pkg"]),
        ("uvx", ["--with", ",a, ,b,", "pkg"], ["a", "b", "pkg"]),
        ("uvx", ["--with", "a; sys_platform != ']',b", "pkg"], ["a", "b", "pkg"]),
        ("uvx", ["--from", "pkg", "--", "command"], ["pkg"]),
        ("uvx", ["--with", "a,b[x,y]>=1,<2,c", "pkg"], ["a", "b", "c", "pkg"]),
        ("uvx", ["-w", "a", "-wb", "-w=c", "pkg"], ["a", "b", "c", "pkg"]),
        ("uvx", ["-qnwa", "-qp3.12", "pkg"], ["a", "pkg"]),
        ("uvx", ["--index-url", "https://example.test/simple", "pkg"], ["pkg"]),
        ("uvx", ["--python=3.12", "--isolated", "--quiet", "pkg"], ["pkg"]),
        ("UVX.EXE", ["pkg"], ["pkg"]),
        ("C:\\tools\\uvx.exe", ["pkg"], ["pkg"]),
        ("/usr/local/bin/uvx", ["pkg"], ["pkg"]),
        ("uv", ["tool", "run", "--from", "pkg", "command"], ["pkg"]),
        ("uv", ["--quiet", "--directory", "/x", "tool", "-q", "run", "pkg"], ["pkg"]),
        ("uv", ["tool", "uvx", "pkg"], ["pkg"]),
        ("uvw.exe", ["tool", "run", "pkg"], ["pkg"]),
        ("uvx", [], None),
        # Not a tool run: another command of uv, or another program.
        ("uv", ["run", "server.py"], None),
        ("uv", ["run", "tool", "run"], None),
        ("uv", ["--unknown", "run", "server.py"], None),
        ("uv", ["tool", "list"], None),
        ("uv", [], None),
        ("pipx", ["run", "pkg"], None),
        ("npx", ["pkg"], None),
        ("", [], None),
    ],
)
def test_the_packages_a_uv_command_names(
    command: str, args: list[str], names: list[str] | None
) -> None:
    read = uv_tool_requirements(command, args)
    if names is None:
        assert read is None
    else:
        assert read is not None and read[1] is None
        assert [requirement_name(item) for item in read[0]] == names


_UNREADABLE = [
    (["git+https://user:hunter2@example.test/x", "c"], "git+https://<redacted>"),
    (["--from", "git+https://user:hunter2@example.test/x", "c"], "git+https://"),
    (["--from", "./local", "command"], "./local"),
    (["local/folder"], "local/folder"),
    (["pkg-1.0-py3-none-any.whl"], "pkg-1.0-py3-none-any.whl"),
    (["--with-editable", ".", "pkg"], "--with-editable"),
    (["--with-requirements=hunter2.txt", "pkg"], "--with-requirements"),
    (["--with", "pkg,./local", "pkg"], "./local"),
    (["--unknown=hunter2", "pkg"], "--unknown<redacted>"),
    (["--unknown", "pkg"], "--unknown"),
    (["-Z", "pkg"], "-Z"),
    (["--from"], "--from"),
    (["--from", "--quiet", "pkg"], "--from"),
    (["--quiet=yes", "pkg"], "--quiet<redacted>"),
    # An empty joined value: the next argument is not the option's.
    (["-p=", "pkg"], "-p<redacted>"),
    (["-qi=", "pkg"], "-q<redacted>"),
    (["--python=", "pkg"], "--python<redacted>"),
    # A URL or a path decides what is installed, not the name before it.
    (["--from", "pkg @ https://user:hunter2@example.test/x.whl", "c"], "pkg"),
    (["pkg@./local"], "<redacted>"),
    (["--with", "pkg@1.0", "other"], "<redacted>"),
    (["--with", "a[b,pkg", "other"], "<redacted>"),
    (["--from", "a,pkg", "other"], "<redacted>"),
    (["--from", "a b", "other"], "a<redacted>"),
    # uv, or npm, chooses the packages then, from arguments that are not read.
    (["uv", "tool", "run", "denied-server"], "uv"),
    (["uv==0.5", "tool", "run", "denied-server"], "<redacted>"),
    (["--from", "uv", "uvw", "tool", "run", "denied-server"], "uvw"),
    (["uvx@latest", "denied-server"], "uvx@<redacted>"),
    (["--from", "uv", "uvx", "denied-server"], "uvx"),
    (["--from=uv[x]>=0.5", "UVX.exe", "denied-server"], "UVX.exe"),
    (["--with", "uv", "--from", "pkg", "--", "/usr/bin/uv", "x"], "/usr/bin/uv"),
    (["--from", "nodejs-wheel", "npx", "denied-server"], "npx"),
    ([""], "''"),
]


def _spellings_of_the_denied_package() -> Iterator[list[str]]:
    """uvx commands that fetch `denied-server`, by every way uv has to write it.

    Each names it to uv, or is an error to uv; none hides it from uv alone.
    """
    names = ["denied-server", "Denied_Server", "denied.-server"]
    tails = ["", "==1.0", ">=1,<2", "[a,b]", "[a]==1.0", "[]"]
    tails += [
        "; sys_platform != ']'",
        "; sys_platform != '['",
        "; sys_platform != ','",
        '; sys_platform != "],["',
        "[a] ; python_version > '3' and extra == 'x'",
    ]
    requirements = [name + tail for name in names for tail in tails]
    short = sorted(o for o in _UVX_VALUE_FLAGS if len(o) == 2 and o != "-w")
    long = sorted(
        o for o in _UVX_VALUE_FLAGS if len(o) > 2 and not o.startswith("--with")
    )
    placed = [[], ["--"], ["-q"], ["-qn"]]
    placed += [[flag] for flag in sorted(_UVX_BOOLEAN_FLAGS)]
    for option in short:
        placed += [[option, "x"], [f"{option}x"], [f"{option}=x"], [f"{option}="]]
        placed += [[option, ""], [f"-q{option[1]}", "x"], [f"-q{option[1]}="]]
        placed += [[f"-qn{option[1]}=x"], [f"{option}==x"]]
    for option in long:
        placed += [[option, "x"], [f"{option}=x"], [f"{option}="], [option, ""]]
    for before in placed:
        yield [*before, "denied-server", "stdio"]
        if before != ["--"]:
            yield [*before, "--from", "denied-server", "command"]
            yield [*before, "--with", "denied-server", "other"]
    for requirement in requirements:
        yield [requirement]
        yield ["--from", requirement, "command"]
        yield [f"--from={requirement}", "command"]
        lists = [requirement, f"a,{requirement}", f"a[x,y]==1.0 , {requirement},b"]
        lists += [f"a; sys_platform != ']',{requirement}", f"a]],{requirement}"]
        lists += [f"a[x,{requirement}", f"a; extra == ',{requirement}'"]
        for value in lists:
            for option in (["--with", value], [f"--with={value}"], ["-w", value]):
                yield [*option, "other"]
            for joined in (f"-w{value}", f"-w={value}", f"-qnw{value}", f"-qw={value}"):
                yield [joined, "other"]
    yield from (["denied-server@1.0"], ["denied-server@latest"], ["denied-server@"])


@pytest.mark.parametrize("prefix", [["uvx"], ["uv", "-q", "tool", "run"]])
def test_no_spelling_of_a_denied_package_passes(
    tmp_path: Path, prefix: list[str]
) -> None:
    policy = _policy(tmp_path, DENY)
    commands = list(_spellings_of_the_denied_package())
    assert len(commands) > 1000
    for args in commands:
        server = _manifest_server("own", command=prefix[0], args=[*prefix[1:], *args])
        assert manifest_refusal(server, policy) is not None, args


def test_a_with_value_is_split_where_uv_splits_it() -> None:
    assert _split_requirements("a==1.0,b; sys_platform != ']'") == [
        "a==1.0",
        "b; sys_platform != ']'",
    ]
    assert _split_requirements(" a[x,y]>=1, <2 ,, b ,") == ["a[x,y]>=1, <2", "b"]
    assert _split_requirements(" , ") == []


@pytest.mark.parametrize(("args", "shown"), _UNREADABLE)
@pytest.mark.parametrize("prefix", [["uvx"], ["uv", "tool", "run"]])
def test_an_unreadable_command_is_refused_only_under_a_denylist(
    tmp_path: Path, prefix: list[str], args: list[str], shown: str
) -> None:
    server = _manifest_server("own", command=prefix[0], args=[*prefix[1:], *args])

    decision = evaluate_provision(
        server, None, source="manifest", policy=_policy(tmp_path, UNRELATED)
    )

    assert (decision.allowed, decision.reason) == (False, "denied")
    assert decision.remedy is not None
    assert "uvx command would fetch could not be determined" in decision.remedy
    assert shown in decision.remedy
    assert "hunter2" not in decision.remedy
    for body in (NO_LISTS, ALLOW_OTHER):
        assert manifest_refusal(server, _policy(tmp_path, body)) is None


def test_an_unknown_option_before_the_uv_subcommand_hides_the_package(
    tmp_path: Path,
) -> None:
    server = _manifest_server(
        "own", command="uv", args=["--unknown", "tool", "run", "pkg"]
    )
    refusal = manifest_refusal(server, _policy(tmp_path, UNRELATED))
    assert refusal is not None and "--unknown" in refusal


def test_a_package_before_the_unreadable_part_is_still_named(tmp_path: Path) -> None:
    server = _manifest_server(
        "own", command="uvx", args=["--with", "denied-server", "--unknown", "pkg"]
    )
    refusal = manifest_refusal(server, _policy(tmp_path, DENY))
    assert refusal is not None and "denied-server is on" in refusal


def test_a_failing_python_name_check_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(self: PolicyManager, name: str) -> Any:
        raise RuntimeError("the lists cannot be read")

    monkeypatch.setattr(PolicyManager, "evaluate_pypi_package_name_policy", broken)
    server = _manifest_server("own", command="uvx", args=["pkg"])
    assert manifest_refusal(server, _policy(tmp_path, NO_LISTS)) is not None
