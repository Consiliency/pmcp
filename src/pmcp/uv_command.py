"""The Python packages a ``uvx`` or ``uv tool run`` command line fetches.

`pmcp.provision_gate` checks them against the package lists of the policy, as
it does the packages an ``npx`` command names. While a denylist is in force, a
command passes only if every argument before the tool's name is understood, so
whatever is not certain here is reported as unread, never skipped. Reading
only: nothing here runs ``uv``, opens a file or uses the network.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

from packaging.requirements import InvalidRequirement, Requirement
from packaging.version import InvalidVersion, Version

from pmcp.validation import normalized_executable_name

#: Each value names packages that uv installs beside the command's own.
_WITH_OPTIONS = frozenset({"--with", "-w"})
#: Each value is a file or folder that decides what else is installed.
_UNREADABLE_OPTIONS = frozenset({"--with-requirements", "--with-editable"})

#: Programs that fetch and run packages. Where npx or uvx starts one of them,
#: that program chooses the packages, from arguments that are not read here.
PACKAGE_RUNNERS = frozenset({"npm", "npx", "uv", "uvw", "uvx"})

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

    ``browser-use`` for ``browser-use[cli]==1.0`` and for ``browser-use@1.0``,
    uv's own form. ``None`` for a URL, a path or a file, with a name before it
    or not (what it holds cannot be read here), and for any other text.
    """
    text = requirement.strip()
    if "@" in text:
        text, _, version = text.partition("@")
        if re.search(r"\s", text + version) or not is_version(version):
            return None
    try:
        name = Requirement(text).name
    except InvalidRequirement:
        return None
    return None if name.lower().endswith(_ARCHIVE_SUFFIXES) else name


def is_version(text: str) -> bool:
    try:
        return text == "latest" or bool(Version(text))
    except InvalidVersion:
        return False


def is_package_runner(command: str) -> bool:
    """Does *command* start one of `PACKAGE_RUNNERS`?

    By name, by path, or with a version as uvx takes one (``uv@0.5``, ``uv==0.5``).
    """
    named = (command, requirement_name(command) or "")
    return any(normalized_executable_name(name) in PACKAGE_RUNNERS for name in named)


def _split_requirements(value: str) -> list[str]:
    """The requirements in one ``--with`` value, split at the commas uv splits at.

    Not at a comma inside brackets (``name[a,b]``), nor at one before a
    comparison, which goes on with a version range (``name>=1,<2``). Quotes mean
    nothing to uv here, so they mean nothing here.
    """
    parts: list[str] = []
    depth = start = 0
    for index, char in enumerate(value):
        if char == "[":
            depth += 1
        elif char == "]":
            depth = max(depth - 1, 0)
        elif char == "," and depth == 0:
            if not value[index + 1 :].lstrip().startswith(("!", "=", "<", ">", "~")):
                parts.append(value[start:index])
                start = index + 1
    parts.append(value[start:])
    return [part.strip() for part in parts if part.strip()]


def _options(args: list[str]) -> Iterator[tuple[str, str | None, int]]:
    """The leading options of *args*: name, value and the index after each.

    Ends at the first argument that is no option. An option that cannot be
    placed is given last, with the index ``-1``: pmcp does not know it, so it
    may take the next argument or install something, or its value is missing or
    empty (``-p=``). Nothing after it is read.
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
            value = letters[1:].removeprefix("=") if letters[1:] else None
        if name not in takes_value or value == "":
            yield arg, None, -1
            return
        if value is None:
            if index >= len(args) or args[index].startswith("-"):
                yield arg, None, -1
                return
            value = args[index]
            index += 1
        yield name, value, index


def uvx_run_args(args: list[str]) -> tuple[list[str], str | None]:
    """The arguments of ``uvx`` that say what to install and run: its options and
    the package, or with ``--from`` the command. None of the server's own.

    ``[]`` when they name nothing to run, or hold an option pmcp cannot place.
    That option is the second value.
    """
    index = 0
    for name, _value, index in _options(args):
        if index < 0:
            return [], name
    if index < len(args) and args[index] == "--":
        index += 1
    return (args[: index + 1] if index < len(args) else []), None


def uvx_download_args(args: list[str]) -> list[str]:
    """``args``, as :func:`uvx_run_args` gives them, to install the same and run
    only ``python --version``. An env file is for the server, so it is left out."""
    kept: list[str] = []
    start, source = 0, ["--from", args[-1]]
    for name, _value, index in _options(args):
        if name == "--from":
            source = []
        if name != "--env-file":
            kept += args[start:index]
        start = index
    return [*kept, *source, "python", "--version"]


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


def uv_tool_program(command: str, args: list[str]) -> tuple[str, str | None] | None:
    """The package whose program ``uvx`` or ``uv tool run`` runs, and with ``--from``
    the command it runs from it. ``None`` for any other command, and when pmcp cannot
    name the package. What ``--with`` adds is not meant."""
    args, hidden = _tool_run_args(command, list(args))
    if hidden is not None:
        return None
    source: str | None = None
    index = 0
    for name, value, index in _options(args):
        if index < 0:
            return None
        if name == "--from":
            source = value
    index += args[index : index + 1] == ["--"]
    if index >= len(args) or is_package_runner(args[index]):
        return None
    package = requirement_name(args[index] if source is None else source)
    if package is None:
        return None
    return package, None if source is None else args[index]


def uv_tool_requirements(
    command: str, args: list[str]
) -> tuple[list[str], str | None] | None:
    """Every requirement a uv command line fetches, and what hid the rest.

    ``None`` unless the command is ``uvx`` or ``uv tool run``. The requirements
    are the value of ``--from``, or without it the first argument that is no
    option, and every ``--with``. After ``--from`` that first argument is the
    command to run, not a package, and all that follows belongs to the server.

    The second value is the first option pmcp cannot place, or one that takes
    its packages from a file or folder, or a command that is itself a package
    runner (``uvx uv tool run x``); ``None`` when all could be read.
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
            for part in _split_requirements(value):
                requirements.append(part)
                if "@" in part:  # a URL or a path here, whatever follows
                    hidden = hidden or part
    if index < len(args) and args[index] == "--":
        index += 1
    if index < len(args):
        if not from_given:
            requirements.append(args[index])
        if hidden is None and is_package_runner(args[index]):
            hidden = args[index]
    return requirements, hidden
