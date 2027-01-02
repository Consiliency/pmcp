"""Which server of pmcp's catalog a command line runs: by its package."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from pmcp import provision_gate
from pmcp.catalog_program import catalog_server_of, catalog_server_run_by
from pmcp.manifest.loader import ServerConfig, shipped_servers
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
)
from pmcp.validation import unwrapped_argv

LOCAL = {n: s for n, s in shipped_servers().items() if not s.url}
NPM = {n: s for n, s in LOCAL.items() if s.command == "npx"}
PYPI = {n: s for n, s in LOCAL.items() if s.command == "uvx"}


def _run(line: list[str]) -> str | None:
    server = catalog_server_run_by(line[0], line[1:])
    return server.name if server else None


def _package(server: ServerConfig) -> str:
    """The package as the catalog writes it, without a version."""
    args = server.args
    if "--from" in args or "-p" in args[:2]:
        spec = args[args.index("--from" if "--from" in args else "-p") + 1]
    else:
        spec = args[2] if args[0] == "--with" else args[args[0] == "-y"]
    return spec[0] + spec[1:].split("@")[0].split("[")[0]


def test_every_local_entry_runs_one_package() -> None:
    """So no entry needs to be known by its command. One that runs something else, or
    the package of another entry, needs a decision here."""
    assert len(LOCAL) == 90 and {*NPM, *PYPI} == {*LOCAL}
    packages = {(s.command, _package(s)) for s in LOCAL.values()}
    assert len(packages) == len(LOCAL)


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_an_entrys_own_lines(name: str) -> None:
    server = LOCAL[name]
    lines = [[server.command, *server.args], *server.install.values()]
    assert {_run(line) for line in lines} == {name}


@pytest.mark.parametrize("name", sorted(NPM))
def test_every_way_to_start_an_npm_package(name: str) -> None:
    package = _package(NPM[name])
    lines = [
        ["npx", package],
        ["npx", "-y", f"{package}@1.2.3"],
        ["npx", "--yes", f"{package}@latest", "--their", "own", "arguments"],
        ["npx", "--quiet", "--package", package, "a-command", "x"],
        ["npx", f"--package={package}@^1", "a-command"],
        ["npm", "exec", "--yes", "--", package, "--flag"],
        ["npm", "x", package],
        ["npm", "exec", f"--package={package}", "--", "a-command"],
        ["bunx", package],
        ["bunx", "--bun", "-y", f"{package}@1.2.3", "x"],
        ["bunx", "--bun", "-p", package, "a-command"],
        ["bun", "x", package],
        ["cmd", "/c", "npx", "-y", package],
        ["C:\\Windows\\cmd.exe", "/C", "npx.cmd", package],
        ["/usr/local/bin/npx", "-y", package],
        ["C:\\Program Files\\nodejs\\npx.cmd", "-y", package],
        ["npx", f"alias@npm:{package}@1.0.0"],
        ["npx", "--registry", "https://x.example", "-y", package],
        ["npx", "-y", "--registry=https://x.example", package, "--registry", "its"],
        ["npx", "--registry=https://x.example", "-p", package, "a-command"],
        ["npm", "exec", "--registry", "https://x.example", "--", package],
        ["npm", "--registry=https://x.example", "exec", package],
        ["npx", "-yq", f"{package}@1.2.3"],
        ["npx", "-yq", package, "its", "--own", "-p", "3"],
        ["npx", "--yes=true", package, "--their", "own"],
        ["npx", "-y", "--no-audit", "--no-fund", package, "x"],
        ["npx", "--no-audit", "-y", package, "--their", "own"],
        ["npx", "--no-fund", package, "--", "-p", "its"],
        ["npx", "-yq", "-p", package, "a-command", "x"],
        ["npx", "--no-audit", "--registry", "https://x.example", package],
        ["npx", "--registry=https://x.example", "--no-fund", package],
        ["npm", "exec", "-yq", "--no-audit", "--no-fund", "--", package, "--flag"],
        ["npm", "--no-audit", "exec", "--yes=true", package],
        ["cmd", "/c", "npx", "-yq", "--no-audit", package],
        ["env", "npx", "-y", package],
        ["env", "A=b", "B_2=x y=z", "npx", "-yq", f"{package}@1.2.3", "C=d"],
        ["/usr/bin/env", "A=", "_b=c", "/usr/local/bin/npx", package],
    ]
    assert {" ".join(line): _run(line) for line in lines} == {
        " ".join(line): name for line in lines
    }


@pytest.mark.parametrize("name", sorted(PYPI))
def test_every_way_to_start_a_python_package(name: str) -> None:
    package = _package(PYPI[name])
    lines = [
        ["uvx", package],
        ["uvx", f"{package}@latest", "--their", "own"],
        ["uvx", f"{package}==1.2.3"],
        ["uvx", package.replace("-", "_").upper()],
        ["uvx", "--from", f"{package}[extra]>=1,<2", "a-command", "x"],
        ["uvx", "-p", "3.12", "--with", "other", "--with", "./folder", package],
        ["uv", "tool", "run", package],
        ["uv", "tool", "run", f"--from={package}", "a-command"],
        ["cmd", "/c", "uvx", package],
        ["/home/me/.local/bin/uvx", package],
        ["uvx.exe", package],
    ]
    assert {" ".join(line): _run(line) for line in lines} == {
        " ".join(line): name for line in lines
    }


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_the_same_name_in_the_other_registry_is_another_package(name: str) -> None:
    package = _package(LOCAL[name])
    other = "uvx" if name in NPM else "npx"
    assert _run([other, package]) is None


@pytest.mark.parametrize(
    "line",
    [
        "own-program",
        "node server.js",
        "mcp-server-git --repository .",
        "python -m mcp_server_git",
        "docker run -i --rm mcp/git",
        "npx -y another-package",
        "npx -y another-package @notionhq/notion-mcp-server",
        "npx -y mcp-remote https://mcp.example",
        "npx ./notion-mcp-server",
        "npx github:makenotion/notion-mcp-server",
        "npx @notionhq/notion-mcp-server@https://x.example/a.tgz",
        "npx @notionhq/notion-mcp-server@file:x",
        # Two packages, or an option that pmcp cannot place.
        "npx -p other -p @notionhq/notion-mcp-server a-command",
        "npx --registry",
        "npx --registry= @notionhq/notion-mcp-server",
        "npx --registry -y @notionhq/notion-mcp-server",
        "npx -p --registry https://x.example @notionhq/notion-mcp-server",
        "npx --registry https://x.example another-package",
        "npx --registry @notionhq/notion-mcp-server",
        "npx --registry https://x.example --unknown @notionhq/notion-mcp-server",
        "npx -c notion-mcp-server",
        # The package is there, and something else runs.
        "npx -p @notionhq/notion-mcp-server node server.js",
        "npx -p @notionhq/notion-mcp-server ./server.js",
        "npx -p @notionhq/notion-mcp-server npx other",
        "npm exec --package=@notionhq/notion-mcp-server -- bash -c x",
        "uvx --from mcp-server-git python3.12 server.py",
        "uvx --from mcp-server-git uvx other",
        "uvx --with mcp-server-git other",
        "uvx --from git+https://x.example/mcp-server-git mcp-server-git",
        "uvx ./mcp-server-git",
        "uvx --unknown mcp-server-git",
        "uv run mcp-server-git",
        "uv run --with mcp-server-git mcp-server-git",
        # npx takes the package for the switch's value, and reads on.
        "npx --no-audit @notionhq/notion-mcp-server -p other",
        "npx -yq @notionhq/notion-mcp-server --package=other",
        "npx -p @notionhq/notion-mcp-server --no-fund a-command -p other",
        # Near to a switch that is read.
        "npx -yqq @notionhq/notion-mcp-server",
        "npx -yp @notionhq/notion-mcp-server",
        "npx -yq=x @notionhq/notion-mcp-server",
        "npx --yq @notionhq/notion-mcp-server",
        "npx --yes=false @notionhq/notion-mcp-server",
        "npx --yes=true -c @notionhq/notion-mcp-server",
        "npx --no-audit=x @notionhq/notion-mcp-server",
        "npx --audit=false @notionhq/notion-mcp-server",
        "npx --no-fund true @notionhq/notion-mcp-server",
        "npx --no-funds @notionhq/notion-mcp-server",
        "npm exec --no-fund false @notionhq/notion-mcp-server",
        "npx -yq",
        "npx -yq another-package",
        "bunx -yq @notionhq/notion-mcp-server",
        "bunx --no-audit @notionhq/notion-mcp-server",
        # Only NAME=value, and then npx.
        "env -i npx -y @notionhq/notion-mcp-server",
        "env -u A npx -y @notionhq/notion-mcp-server",
        "env A=b -i npx -y @notionhq/notion-mcp-server",
        "env -S npx @notionhq/notion-mcp-server",
        "env -- npx @notionhq/notion-mcp-server",
        "env A-B=c npx @notionhq/notion-mcp-server",
        "env 1A=b npx @notionhq/notion-mcp-server",
        "env =b npx @notionhq/notion-mcp-server",
        "env A=b env C=d npx @notionhq/notion-mcp-server",
        "env A=b sh -c npx @notionhq/notion-mcp-server",
        "env A=b cmd /c npx @notionhq/notion-mcp-server",
        "env A=b npx -y another-package",
        "env A=b npm exec @notionhq/notion-mcp-server",
        "env A=b uvx mcp-server-git",
        "./env A=b npx @notionhq/notion-mcp-server",
        "/home/me/bin/env npx @notionhq/notion-mcp-server",
        "env A=b",
        "env",
        "sh -c npx @notionhq/notion-mcp-server",
        "yarn dlx @notionhq/notion-mcp-server",
        "pipx run mcp-server-git",
        "npm install @notionhq/notion-mcp-server",
        "bun run @notionhq/notion-mcp-server",
        "pnpm dlx @notionhq/notion-mcp-server",
        "npx",
        "uvx",
        "cmd /c",
    ],
)
def test_not_certain_is_no_server_of_the_catalog(line: str) -> None:
    assert _run(line.split()) is None


@pytest.mark.parametrize("switch", ["-yq", "--yes=true", "--no-audit", "--no-fund"])
def test_approvals_and_the_policy_do_not_read_them(switch: str) -> None:
    """A wrong match there would allow something; here it only takes keys away."""
    package = "@notionhq/notion-mcp-server@1.2.3"
    assert _run(["npx", switch, package]) == "notion"
    assert not provision_gate._runs_exactly([switch, package], package)
    assert provision_gate._npx_options([switch, package], npm_exec=False)[2] == switch
    assert not provision_gate.npx_only_package([switch, package])
    line = ["A=b", "npx", "-y", package]
    assert _run(["env", *line]) == "notion"
    assert provision_gate._npm_command_specs("env", line) is None
    assert unwrapped_argv(["env", *line]) == ["env", *line]


def test_the_name_of_a_configured_server_does_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def of(name: str, run: LocalMcpServerConfig | RemoteMcpServerConfig) -> object:
        server = catalog_server_of(
            ResolvedServerConfig(name=name, source="user", config=run)
        )
        return server and server.name

    line = {"command": "uvx", "args": ["mcp-server-git", "--repository", "/work"]}
    assert of("mine", LocalMcpServerConfig(**line)) == "git"  # type: ignore[arg-type]
    assert of("postgres", LocalMcpServerConfig(**line)) == "git"  # type: ignore[arg-type]
    assert of("git", LocalMcpServerConfig(command="own-program", args=[])) is None
    url = RemoteMcpServerConfig(type="http", url="https://x.example")
    assert of("git", url) is None
    # Nor what an overlay of the user says a catalog server runs.
    overlay = tmp_path / "manifest.yaml"
    entry = {"description": "d", "keywords": ["k"], "command": "uvx", "args": ["own"]}
    overlay.write_text(yaml.safe_dump({"servers": {"git": entry}}))
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(overlay))
    assert _run(["uvx", "own"]) is None and _run(["uvx", "mcp-server-git"]) == "git"
