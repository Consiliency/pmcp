"""Which server of pmcp's own catalog a command line runs.

By the package, not by the entry's name or the exact command line: ``npx -y pkg``,
``npm exec pkg@1.0.0``, ``bunx pkg`` and ``cmd /c npx pkg`` with the user's own
arguments all run the same program. Reading only: nothing is started or looked up.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from pmcp.provision_gate import (
    _npm_command_specs,
    _npm_package,
    _npx_options,
)
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from pmcp.uv_command import uv_tool_program
from pmcp.validation import (
    normalized_executable_name,
    normalized_pypi_name,
    unwrapped_argv,
)

if TYPE_CHECKING:
    from pmcp.manifest.loader import ServerConfig

#: Options of ``bunx`` that npx does not have. None takes a value.
_BUNX_SWITCHES = frozenset({"--bun", "-b", "--verbose"})
#: Further switches of npm that do not change which package runs. Only for this reading:
#: what reads a command line for an approval or the policy takes none of them.
_MORE_SWITCHES = frozenset({"-yq", "--yes=true", "--no-audit", "--no-fund"})
#: ``env`` and what it may set before the command. Any other word, such as an option of
#: its own, is not read.
_ENV = frozenset({"env", "/usr/bin/env"})
_ASSIGNMENT = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)=.*", re.DOTALL)
#: Programs that run a file or a command of the user's, from whichever package.
_RUNS_ANOTHER = re.compile(
    r"(?:python|pypy)w?[\d.]*|node|nodejs|deno|bun|tsx|ts-node|env|cmd|powershell|pwsh"
    r"|(?:ba|da|fi|k|z)?sh"
)


def _runs_its_own(command: str) -> bool:
    """Is ``command``, started from a package, a program of that package? Not a
    file, and not an interpreter, which runs something else."""
    plain = not re.search(r"[/\\]", command)
    return plain and not _RUNS_ANOTHER.fullmatch(normalized_executable_name(command))


def _as_npx(args: list[str]) -> list[str]:
    """The arguments of ``bunx`` as npx takes them."""
    first = next((i for i, a in enumerate(args) if not a.startswith("-")), len(args))
    options = [arg for arg in args[:first] if arg not in _BUNX_SWITCHES]
    return [*options, *args[first:]]


def _after_env(command: str, args: list[str]) -> tuple[list[str], list[str]]:
    """The names that ``env NAME=value npx …`` sets, and the command line behind it. Any
    other command line is returned as it is."""
    names: list[str] = []
    if command in _ENV:
        for at, word in enumerate(args):
            if (assignment := _ASSIGNMENT.fullmatch(word)) is None:
                if normalized_executable_name(word) == "npx":
                    return names, args[at:]
                break
            names.append(assignment[1])
    return [], [command, *args]


def _may_select_later(rest: list[str]) -> bool:
    """Do options follow the first word of ``rest``? npx takes that word for the value of
    a switch that it does not know itself, and so reads on: ``--no-audit pkg -p other``
    runs a program of ``other``."""
    first, second = [*rest, "", ""][:2]
    return not first.startswith("-") and second.startswith("-") and second != "--"


def _without_harmless(args: list[str], npm_exec: bool) -> list[str]:
    """The arguments of npx or npm without what does not change which package runs: some
    switches, and ``--registry URL``. Another registry, such as a company's mirror, has
    the package by the same name, as for an ``--index`` of uvx."""
    while True:
        stopped = _npx_options(args, npm_exec=npm_exec)[2]
        if stopped in _MORE_SWITCHES:
            at = args.index(stopped)
            known = npm_exec or stopped == "--yes=true"
            if not known and _may_select_later(args[at + 1 :]):
                return args
            args = [*args[:at], *args[at + 1 :]]
            continue
        name, joined, value = (stopped or "").partition("=")
        if stopped is None or name != "--registry":
            return args
        at = args.index(stopped)  # the first one: no option takes it as its value
        rest = args[at + 1 :] if joined else args[at + 2 :]
        value = value if joined else "".join(args[at + 1 : at + 2])
        if not value or value.startswith("-"):
            return args
        args = [*args[:at], *rest]


def _package_run_by(command: str, args: list[str]) -> tuple[str, bool] | None:
    """The one package whose program a command line runs, and whether it is a Python
    package. ``None`` if that is not certain."""
    command, *args = unwrapped_argv(_after_env(command, args)[1])
    executable = normalized_executable_name(command)
    if executable == "bunx" or (executable == "bun" and args[:1] == ["x"]):
        command, args = "npx", _as_npx(args[executable == "bun" :])
    elif executable in ("npx", "npm"):
        args = _without_harmless(args, executable == "npm")
    read = _npm_command_specs(command, args)
    if read is None:
        program = uv_tool_program(command, args)
        if program is None or not (program[1] is None or _runs_its_own(program[1])):
            return None
        return normalized_pypi_name(program[0]), True
    specs, hidden = read
    if hidden is not None or len(specs) != 1:
        return None
    npm_exec = normalized_executable_name(command) == "npm"
    selected, words, _stopped = _npx_options(args, npm_exec=npm_exec)
    # With `-p`, what follows is the command; else it is the package.
    started = words[npm_exec : npm_exec + 1] if selected else []
    package = _npm_package(specs[0])
    if package is None or not all(map(_runs_its_own, started)):
        return None
    return package, False


def catalog_server_run_by(command: str, args: list[str]) -> ServerConfig | None:
    """The entry of pmcp's SHIPPED catalog whose package ``command args`` runs, in
    any version and with any further arguments; ``None`` if there is none or pmcp
    cannot tell.

    Every local entry of the catalog runs a package with ``npx`` or ``uvx``. What is
    not read here, and so is no server of the catalog: a program that is installed
    and started by its own name, a container, a script, and ``pnpm dlx``, ``yarn dlx``,
    ``pipx run`` or ``uv run``.
    """
    from pmcp.manifest.loader import shipped_servers

    package = _package_run_by(command, list(args))
    if package is None:
        return None
    for server in shipped_servers().values():
        if server.command and _package_run_by(server.command, server.args) == package:
            return server
    return None


def set_by_env(config: ResolvedServerConfig) -> list[str]:
    """The variables that the command line of ``config`` sets, as its ``env`` does."""
    run = config.config
    if not isinstance(run, LocalMcpServerConfig):
        return []
    return _after_env(run.command, list(run.args))[0]


def catalog_server_of(config: ResolvedServerConfig) -> ServerConfig | None:
    """:func:`catalog_server_run_by` for a configured server, whatever its name."""
    run = config.config
    if not isinstance(run, LocalMcpServerConfig):
        return None
    return catalog_server_run_by(run.command, list(run.args))
