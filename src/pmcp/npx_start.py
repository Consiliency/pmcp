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

npm signs in to a registry with what the user's ``~/.npmrc`` says, and that may name
an exported variable: ``//host/:_authToken=${CI_JOB_TOKEN}``. Where the server does not
inherit that variable, npx gets it from here all the same (:func:`npm_login`).
``_npx_start.js`` lets npm look it up, and npm passes it to no process it starts:
not to the server, nor to a package's install script. That is so for the settings of one
registry, whose lines start with ``//``. npm passes most others on, filled in, such as
the address in ``registry=https://user:${CI_JOB_TOKEN}@host``, so a variable that is
also anywhere else in the settings is not passed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import stat
from collections.abc import Mapping
from pathlib import Path
from urllib.parse import urljoin

from pmcp.home_identity import optional_home_path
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


#: ``${NAME}`` or ``${NAME?}``: what npm fills in, wherever it is in the file.
_NAMED = re.compile(r"\$\{([^${}?]+)\??\}")
#: They choose another settings file, which can be one of a project.
_SETTINGS = _PREFIX | {"--globalconfig", "--userconfig"}
#: A longer settings file counts as one that names nothing.
_MAX_SETTINGS = 1024 * 1024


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


def _only_in_logins(text: str) -> set[str]:
    """The variables that npm settings take a login from, and nothing else.

    npm keeps a setting to itself if its key starts with ``//``. Its parser ends a line
    at CR or LF, and the key at the first ``=``. What is not surely such a line counts
    as one that is passed on: a comment after a value, a key in quotes. A section makes
    other settings of its lines, and a backslash can hide a name in any but these.
    """
    logins: set[str] = set()
    others: set[str] = set()
    for line in re.split(r"[\r\n]+", text):
        line = line.strip(" \t")
        if line.startswith(("#", ";")):
            continue
        key, _, value = line.partition("=")
        if line.startswith("//"):
            logins.update(_NAMED.findall(value))
            others.update(_NAMED.findall(key))
        elif line.startswith("[") or "\\" in line:
            return set()
        else:
            others.update(_NAMED.findall(line))
    return logins - others


def _logins_in_users_settings(env: Mapping[str, str]) -> set[str]:
    """The variables that only the logins of the user's own npm settings name: those of
    ``~/.npmrc``, or of the file that ``npm_config_userconfig`` names. None if npm would
    read a file with a relative path: that is one of the start directory. Nor if the home
    directory is in a checkout."""
    given = [(k.lower(), v) for k, v in env.items() if v]
    files = {v for k, v in given if k == "npm_config_userconfig"}
    others = [v for k, v in given if k == "npm_config_globalconfig"]
    path = files.pop() if files else "~/.npmrc"
    if path.startswith(("~/", "~\\")):
        path = str(optional_home_path(path[2:]) or "")
    if files or not all(map(os.path.isabs, [path, *others])):
        return set()
    try:
        # Not blocking: it may be a pipe.
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        with os.fdopen(fd, "rb") as file:
            if not stat.S_ISREG(os.fstat(file.fileno()).st_mode):
                return set()
            text = file.read(_MAX_SETTINGS + 1)
    except (OSError, ValueError):
        return set()
    if len(text) > _MAX_SETTINGS:
        return set()
    return _only_in_logins(text.decode("utf-8", "replace"))


def _is_npms_own(command: str, env: Mapping[str, str]) -> bool:
    """Is *command* npm's own program, run by Node itself? Only then is it sure that
    ``_npx_start.js`` runs in it. Not so for the ``npx`` of a version manager, which
    starts another one, nor for ``npx.cmd``."""

    def program(name: str) -> str:
        found = shutil.which(name, path=env.get("PATH")) or ""
        if not os.path.isabs(found) or Path(found).parent.name == ".bin":
            return ""  # one of a project
        return os.path.basename(os.path.realpath(found))

    return program(command) in ("npx-cli.js", "npm-cli.js") and program("node") in (
        "node",
        "nodejs",
    )


def npm_login(
    argv: list[str],
    cwd: str | None,
    env: Mapping[str, str],
    withheld: Mapping[str, str],
) -> dict[str, str]:
    """Which of the variables *withheld* from a server, which are not in *env*, its
    npx gets all the same: those that a login in the user's own npm settings names."""
    if not withheld or cwd is not None or not asks_the_registry(argv):
        return {}
    if any(argument.partition("=")[0] in _SETTINGS for argument in argv):
        return {}
    # npm passes its options on to the server, filled in, and its variables are options.
    options = [
        f"{k}={v}" for k, v in env.items() if k.lower().startswith("npm_config_")
    ]
    said = {name for text in (*argv, *options) for name in _NAMED.findall(text)}
    names = (_logins_in_users_settings(env) & withheld.keys()) - said
    if not names or not _is_npms_own(argv[0], env):
        return {}
    return {name: withheld[name] for name in sorted(names)}


def npx_directory(
    argv: list[str],
    cwd: str | None,
    env: dict[str, str] | None = None,
    withheld: Mapping[str, str] | None = None,
) -> str | None:
    """The ``cwd`` to start *argv* with, for a server whose entry says *cwd*.

    That is *cwd*, unless there is none and :func:`asks_the_registry`. Then it is
    the root of the file system, and *env*, the environment of this one child, gets
    what makes npx start the server in pmcp's own directory. The paths of npm
    settings that count from there are written in full, in *env* and in *argv*.

    Raises :class:`NpxStartError` if *env* has an option of Node that cannot be
    followed from there.

    *withheld*: the variables that *env* lacks and that npx may have
    (``config.loader.only_for_npx``). It gets those of :func:`npm_login`.
    """
    paths = None if cwd is not None else _path_arguments(argv)
    if paths is None:
        return cwd
    try:
        start = Path.cwd()
    except OSError:  # it was removed; npx says so itself
        return None
    if env is not None:
        login = npm_login(argv, cwd, env, withheld or {})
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
        if login:
            env["PMCP_START_NPM_LOGIN"] = json.dumps(login)
    return start.anchor
