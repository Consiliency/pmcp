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
from pathlib import Path

from pmcp.provision_gate import _NPM_EXEC, _NPX_PACKAGE_OPTIONS, _NPX_SWITCHES
from pmcp.validation import (
    NPM_FILE_TYPE_RE,
    normalized_executable_name,
    unwrapped_argv,
)

_PRELOAD = Path(__file__).with_name("_npx_start.js")

_YES = frozenset({"-y", "--yes", "--yes=true"})
#: The command runs only what is installed already.
_NO = frozenset({"--no", "--no-install", "--no-yes", "--yes=false", "-n"})
#: The command names a part of the project.
_WORKSPACE = frozenset({"-w", "--workspace", "-ws", "--workspaces"})
#: npm settings that are paths, as options. A relative one names something in
#: the directory.
_PATHS = frozenset({"--prefix", "-C", "--userconfig", "--globalconfig", "--cache"})
#: The same as variables: counted from the start directory, as npm did there.
_PATH_VARIABLES = frozenset(
    f"npm_config_{name}"
    for name in ("cache", "userconfig", "globalconfig", "prefix", "cafile")
)


def _is_local(spec: str) -> bool:
    """Does a package spec name a folder or file relative to the directory?"""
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
    command, *args = unwrapped_argv(argv) or [""]
    if os.path.dirname(command) and not os.path.isabs(command):
        return False  # `node_modules/.bin/npx`: a program of the directory
    name = normalized_executable_name(command)
    if name not in ("npx", "npm"):
        return False

    yes = False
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
        if arg in _NO or option in _WORKSPACE:
            return False
        if arg in _YES:
            yes = True
        if arg in _NPX_SWITCHES:
            continue
        # As npx reads it: what follows an option it does not know is its value.
        if not joined and index < len(args) and not args[index].startswith("-"):
            value = args[index]
            index += 1
        if option in _NPX_PACKAGE_OPTIONS:
            specs.append(value)
        elif option in _PATHS and not os.path.isabs(value):
            return False
    if name == "npm":
        if not words or words.pop(0) not in _NPM_EXEC:
            return False
    specs = specs or words[:1]
    if any(_is_local(spec) for spec in specs):
        return False
    return yes or any(_has_version(spec) for spec in specs)


def npx_directory(
    argv: list[str], cwd: str | None, env: dict[str, str] | None = None
) -> str | None:
    """The ``cwd`` to start *argv* with, for a server whose entry says *cwd*.

    That is *cwd*, unless there is none and :func:`asks_the_registry`. Then it is
    the root of the file system, and *env*, the environment of this one child, gets
    what makes npx start the server in pmcp's own directory.
    """
    if cwd is not None or not asks_the_registry(argv):
        return cwd
    try:
        start = Path.cwd()
    except OSError:  # it was removed; npx says so itself
        return None
    if env is not None:
        for name in [name for name in env if name.lower() in _PATH_VARIABLES]:
            if env[name] and not env[name].startswith("~"):
                env[name] = str(start / env[name])
        # Node reads `\` in the quotes as an escape.
        preload = str(_PRELOAD).replace("\\", "\\\\").replace('"', '\\"')
        options = f'--require "{preload}"'
        env["PMCP_START_DIRECTORY"] = str(start)
        if own := env.get("NODE_OPTIONS"):
            env["PMCP_START_NODE_OPTIONS"] = own
            options = f"{options} {own}"
        env["NODE_OPTIONS"] = options
    return start.anchor
