"""Where ``npx`` is started, so that it reads nothing of the start directory.

npm takes settings (``.npmrc``), packages (``package.json``, ``node_modules``) and
programs (``node_modules/.bin`` goes first on the PATH of what it runs) from the
directory it is started in and from those above it. A server without a ``cwd``
starts in pmcp's own directory, which nobody chose for that. So npx is started in
the root of the file system, the one directory it would look at in any case, and
``_npx_start.js`` gives the server itself the directory it always had.

``--prefix`` is no substitute (run with npm 11): ``node_modules/.bin`` of the
directory stays on the PATH, so its ``node`` runs the server, and npx no longer
finds what the user installed with ``npm install -g``.

Only a command that asks for a package of the registry is started this way: with
``-y``, or with a version. ``npx my-server`` may mean the one that is installed in
the directory, and ``npx ./my-server`` names it.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from urllib.parse import urljoin

from pmcp.provision_gate import _NPM_EXEC, _NPX_PACKAGE_OPTIONS, _NPX_SWITCHES
from pmcp.validation import (
    NPM_FILE_TYPE_RE,
    normalized_executable_name,
    unwrapped_argv,
)

_PRELOAD = Path(__file__).with_name("_npx_start.js")

#: Also shortened, or in a group of letters (``-yq``), as npm takes it.
_YES = re.compile(r"--y(?:es?)?|-[A-Za-z]*y[A-Za-z]*")
#: The command runs only what is installed already.
_NO = frozenset({"--no", "--no-install", "--no-yes", "--yes=false"})
#: The command names a part of the project.
_WORKSPACE = frozenset({"-w", "--workspace", "-ws", "--workspaces"})
#: The folder that npm takes for the project. A relative one is in the directory.
_PREFIX = frozenset({"--prefix", "-C"})
#: npm settings that are paths, as options and as variables. A relative one counts
#: from the start directory, as npm did there.
_PATHS = frozenset(
    {"--cache", "--cafile", "--globalconfig", "--logs-dir", "--userconfig"}
)
_PATH_VARIABLES = frozenset(
    f"npm_config_{option[2:].replace('-', '_')}" for option in _PATHS | {"--prefix"}
) | {"node_extra_ca_certs"}

#: Options that ``NODE_OPTIONS`` may have and that take a module: as `require` reads
#: it, or as `import` does.
_REQUIRE = frozenset({"--require", "-r"})
_IMPORT = frozenset({"--import", "--loader", "--experimental-loader"})
#: And those that take a file or folder.
_NODE_PATHS = frozenset(
    f"--{name}"
    for name in (
        "allow-fs-read",
        "allow-fs-write",
        "cpu-prof-dir",
        "diagnostic-dir",
        "env-file",
        "env-file-if-exists",
        "experimental-config-file",
        "heap-prof-dir",
        "icu-data-dir",
        "localstorage-file",
        "openssl-config",
        "redirect-warnings",
        "report-dir",
        "report-directory",
        "snapshot-blob",
        "tls-keylog",
        "trace-event-file-pattern",
    )
)


class NpxStartError(OSError):
    """The command cannot be started outside the directory. Says what to do."""


def _is_local(spec: str) -> bool:
    """Does a package spec name a folder or file relative to the directory?"""
    if "://" in spec and not spec.startswith("file:"):
        return False  # an address, also of a `.tgz`
    path = spec.removeprefix("file:")
    if os.path.isabs(path):
        return False
    return (
        path != spec
        or path.startswith((".", "~"))
        or (not spec.startswith("@") and bool(NPM_FILE_TYPE_RE.search(spec)))
    )


def _has_version(spec: str) -> bool:
    return "@" in spec[1:]


def asks_the_registry(argv: list[str]) -> bool:
    """Is this an ``npx`` or ``npm exec`` that fetches what it names, rather than
    one that may be meant to run what the start directory has?"""
    return _path_arguments(argv) is not None


def _path_arguments(argv: list[str]) -> list[int] | None:
    """Where *argv* has the path of an npm setting. ``None`` if it is not a command
    as :func:`asks_the_registry` means."""
    command, *args = unwrapped_argv(argv) or [""]
    if os.path.dirname(command) and not os.path.isabs(command):
        return None  # `node_modules/.bin/npx`: a program of the directory
    name = normalized_executable_name(command)
    if name not in ("npx", "npm"):
        return None

    first = len(argv) - len(args)
    paths: list[int] = []
    yes = False
    versioned = False
    specs: list[str] = []
    words: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            words += args[index:]
            break
        if not arg.startswith("-"):
            words.append(arg)
            if name == "npx":
                break  # the rest is the server's
            continue  # npm reads its options up to `--`
        option, joined, value = arg.partition("=")
        # To npx, `-n` is an old option with a value, which it drops.
        if arg in _NO or option in _WORKSPACE or (arg == "-n" and name == "npm"):
            return None
        if _YES.fullmatch(option):
            yes = True
        if arg in _NPX_SWITCHES:
            continue
        following = args[index] if index < len(args) else "-"
        if not joined and not following.startswith("-"):
            if name == "npm" and following in _NPM_EXEC:
                continue
            value = following
            index += 1
        if option in _NPX_PACKAGE_OPTIONS:
            specs.append(value)
        elif option in _PREFIX:
            if not os.path.isabs(value):
                return None
        elif option in _PATHS:
            paths.append(first + index - 1)
        elif not joined and value:
            # The value of this option, or the package after a switch: only npm
            # knows. One with a version is taken for the package.
            if _is_local(value):
                return None
            if _has_version(value):
                versioned = True
                if name == "npx":
                    break
    if name == "npm":
        if not words or words.pop(0) not in _NPM_EXEC:
            return None
    specs = specs or words[:1]
    if any(_is_local(spec) for spec in specs):
        return None
    if yes or versioned or any(_has_version(spec) for spec in specs):
        return paths
    return None


def _node_options(text: str) -> list[str] | None:
    """``NODE_OPTIONS`` in parts, as Node splits it. ``None`` if Node refuses it."""
    parts: list[str] = []
    quoted = escaped = False
    begin = True
    for char in text:
        if escaped:
            escaped = False
        elif char == "\\" and quoted:
            escaped = True
            continue
        elif char == " " and not quoted:
            begin = True
            continue
        elif char == '"':
            quoted = not quoted
            continue
        if begin:
            parts.append("")
            begin = False
        parts[-1] += char
    return None if quoted or escaped else parts


def _quoted(part: str) -> str:
    return '"' + part.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _is_installed(module: str, start: Path) -> bool:
    """Does Node find this package in the start directory, or above it?"""
    package = "/".join(module.split("/")[: 2 if module.startswith("@") else 1])
    # In the root of the file system npx finds it too.
    return any(
        (directory / "node_modules" / package).exists()
        for directory in (start, *start.parents)
        if directory != Path(start.anchor)
    )


def _from_start(option: str, value: str, start: Path) -> str:
    """The *value* of a Node option, when Node is not started in *start*."""
    relative = value in (".", "..") or value.startswith(("./", "../", ".\\", "..\\"))
    if option in _NODE_PATHS:
        return value if value in ("", "*") else str(start / value)
    if relative and option in _REQUIRE:
        return str(start / value)
    if relative and option in _IMPORT:
        return urljoin(f"{start.as_uri().rstrip('/')}/", value)
    if (
        option in _REQUIRE | _IMPORT
        and not os.path.isabs(value)
        and re.match(r"[@\w]", value)
        and ":" not in value
        and _is_installed(value, start)
    ):
        raise NpxStartError(
            f"NODE_OPTIONS has {option} with a package that is installed in the "
            "directory pmcp runs in, where npx is not started. Write its full path "
            'there, or set "cwd" in the entry of the server.'
        )
    return value


def _node_options_from(text: str, start: Path) -> str:
    """``NODE_OPTIONS`` with the paths that count from *start* written in full."""
    parts = _node_options(text)
    if parts is None:
        return text
    moved: list[str] = []
    index = 0
    while index < len(parts):
        option, joined, value = parts[index].partition("=")
        option = option.replace("_", "-")
        index += 1
        if option not in _REQUIRE | _IMPORT | _NODE_PATHS:
            moved.append(parts[index - 1])
        elif joined:
            moved.append(f"{option}={_from_start(option, value, start)}")
        else:
            moved.append(option)
            if index < len(parts):
                moved.append(_from_start(option, parts[index], start))
                index += 1
    return text if moved == parts else " ".join(map(_quoted, moved))


def npx_directory(
    argv: list[str], cwd: str | None, env: dict[str, str] | None = None
) -> str | None:
    """The ``cwd`` to start *argv* with, for a server whose entry says *cwd*.

    That is *cwd*, unless there is none and :func:`asks_the_registry`. Then it is
    the root of the file system, and *env*, the environment of this one child, gets
    what makes npx start the server in pmcp's own directory. The paths of npm
    settings that count from there are written in full, in *env* and in *argv*.

    Raises :class:`NpxStartError` if *env* has an option of Node that cannot be
    followed from there.
    """
    paths = None if cwd is not None else _path_arguments(argv)
    if paths is None:
        return cwd
    try:
        start = Path.cwd()
    except OSError:  # it was removed; npx says so itself
        return None
    if env is not None:
        for at in paths:
            option, joined, value = "", "", argv[at]
            if value.startswith("--"):
                option, joined, value = value.partition("=")
            if value and not value.startswith("~"):
                argv[at] = f"{option}{joined}{start / value}"
        for name in [name for name in env if name.lower() in _PATH_VARIABLES]:
            if env[name] and not env[name].startswith("~"):
                env[name] = str(start / env[name])
        options = f"--require {_quoted(str(_PRELOAD))}"
        env["PMCP_START_DIRECTORY"] = str(start)
        if own := env.get("NODE_OPTIONS"):
            env["PMCP_START_NODE_OPTIONS"] = own
            options = f"{options} {_node_options_from(own, start)}"
        env["NODE_OPTIONS"] = options
    return start.anchor
