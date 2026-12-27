"""The Python packages a ``uvx`` or ``uv tool run`` command line fetches.

`pmcp.provision_gate` checks them against the package lists of the policy, as
it does the packages an ``npx`` command names. Reading only: nothing here runs
``uv``, opens a file or uses the network.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from pmcp.validation import normalized_executable_name

#: Each value names packages that uv installs beside the command's own.
_WITH_OPTIONS = frozenset({"--with", "-w"})
#: Each value is a file or folder that decides what else is installed.
_UNREADABLE_OPTIONS = frozenset({"--with-requirements", "--with-editable"})

#: The name of a PEP 508 requirement, and what may follow it: extras, a
#: version, a marker, or ``@`` with a version (uv's own form) or a URL.
_REQUIREMENT_NAME = re.compile(
    r"\s*([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:[\[<>=!~;(@].*)?", re.DOTALL
)
#: uv reads a bare ``name.whl`` as a file, not as a package of that name.
_ARCHIVE_SUFFIXES = (
    ".whl",
    ".zip",
    ".tar",
    ".gz",
    ".tgz",
    ".bz2",
    ".tbz",
    ".xz",
    ".txz",
    ".lz",
    ".tlz",
    ".lzma",
    ".zst",
)


def requirement_name(requirement: str) -> str | None:
    """The package a requirement names, as written, or ``None``.

    ``browser-use`` for ``browser-use[cli]==1.0``. A URL, a path or a file
    names no package that can be read here.
    """
    found = _REQUIREMENT_NAME.fullmatch(requirement)
    if found is None or found.group(1).lower().endswith(_ARCHIVE_SUFFIXES):
        return None
    return found.group(1)


def _split_requirements(value: str) -> list[str]:
    """The requirements in one ``--with`` value, which uv splits at commas.

    Not at a comma between extras (``name[a,b]``) or between the parts of one
    version range (``name>=1,<2``).
    """
    parts: list[str] = []
    for part in re.split(r",(?![^\[]*\])", value):
        if parts and re.match(r"\s*[<>=!~]", part):
            parts[-1] += f",{part}"
        elif part.strip():
            parts.append(part)
    return parts


def _options(args: list[str]) -> Iterator[tuple[str, str | None, int]]:
    """The leading options of *args*: name, value and the index after each.

    Ends at the first argument that is no option. An option that cannot be
    placed is given last, with the index ``-1``: pmcp does not know it, so it
    may take the next argument or install something, or its value is missing.
    """
    # Here, not above: the manifest package loads the loader and the installer.
    from pmcp.manifest.version_checker import _UVX_BOOLEAN_FLAGS, _UVX_VALUE_FLAGS

    takes_value = _UVX_VALUE_FLAGS | _WITH_OPTIONS | _UNREADABLE_OPTIONS | {"--from"}
    index = 0
    while index < len(args):
        arg = args[index]
        if not arg.startswith("-") or arg in ("-", "--"):
            return
        index += 1
        value: str | None = None
        if arg.startswith("--"):
            name, joined, rest = arg.partition("=")
            value = rest if joined else None
            if name in _UVX_BOOLEAN_FLAGS and not joined:
                yield name, None, index
                continue
        else:
            # Short options may share a dash, and the last may hold its value:
            # ``-qwname`` is ``-q -w name``.
            letters = arg[1:]
            while letters and f"-{letters[0]}" in _UVX_BOOLEAN_FLAGS:
                letters = letters[1:]
            if not letters:
                yield arg, None, index
                continue
            name = f"-{letters[0]}"
            value = letters[1:].removeprefix("=") or None
        if name not in takes_value:
            yield arg, None, -1
            return
        if value is None:
            if index >= len(args) or args[index].startswith("-"):
                yield arg, None, -1
                return
            value = args[index]
            index += 1
        yield name, value, index


def _tool_run_args(command: str, args: list[str]) -> tuple[list[str], str | None]:
    """The arguments of ``uvx``, or those after ``uv tool run``, and the
    option that hides whether this is one. ``[]`` for any other command."""
    executable = normalized_executable_name(command)
    if executable == "uvx":
        return args, None
    if executable not in ("uv", "uvw"):
        return [], None
    # uv takes its general options before and after `tool`.
    for subcommands in ({"tool"}, {"run", "uvx"}):
        index = 0
        for name, _value, index in _options(args):
            if index < 0:
                return [], name if subcommands & set(args) else None
        if index >= len(args) or args[index] not in subcommands:
            return [], None
        args = args[index + 1 :]
    return args, None


def uv_tool_requirements(
    command: str, args: list[str]
) -> tuple[list[str], str | None] | None:
    """Every requirement a uv command line fetches, and what hid the rest.

    ``None`` unless the command is ``uvx`` or ``uv tool run``. The requirements
    are the value of ``--from``, or without it the first argument that is no
    option, and every ``--with``. After ``--from`` that first argument is the
    command to run, not a package, and all that follows belongs to the server.

    The second value is the first option pmcp cannot place, or one that takes
    its packages from a file or folder; ``None`` when all could be read.
    """
    args, hidden = _tool_run_args(command, list(args))
    if hidden is not None:
        return [], hidden
    if not args:
        return None
    requirements: list[str] = []
    from_given = False
    index = 0
    for name, value, index in _options(args):
        if index < 0:
            return requirements, hidden or name
        if name in _UNREADABLE_OPTIONS:
            hidden = hidden or name
        elif name == "--from" and value is not None:
            from_given = True
            requirements.append(value)
        elif name in _WITH_OPTIONS and value is not None:
            requirements.extend(_split_requirements(value))
    if index < len(args) and args[index] == "--":
        index += 1
    if not from_given and index < len(args):
        requirements.append(args[index])
    return requirements, hidden
