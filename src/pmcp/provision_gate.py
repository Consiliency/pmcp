"""The one decision `provision` consults before an install may spawn.

Consiliency/pmcp#230 (IF-0-PKGID-1), closing review finding S-01: policy
checked the agent-chosen *server name* while `provision` ran the agent-chosen
*package* with `npx -y`, so allowlisting `internal-approved-tool` executed
`npx -y totally-arbitrary-evil-package`. This gate decides on the package's
resolved identity instead, and on nothing the agent can relabel.

**The decision order is frozen**, and every step fails closed:

1. the composed package policy says ``"denied"`` -> deny (``denied``) -- for
   the resolved identity, or, for a manifest lookup (which has none), for any
   npm or Python package name the trusted manifest config names;
2. the config came from a manifest lookup: if pmcp's own catalog marks it as
   able to send, spend, delete or reach widely into the computer (``risk``) and
   the user has not allowed it (`pmcp.server_approvals`) -> deny
   (``server_not_allowed``); else allow (``manifest_backed``);
3. no usable identity -> deny (``unresolvable_identity``);
4. the argv does not run exactly ``name@resolved_version`` -> deny
   (``unpinned_configured_argv``);
5. an operator approval is recorded for the identity, and for every variable
   the server asks a key for -> allow (``package_approved``);
6. the composed package policy says ``"allowed"`` -> allow (``policy_allowed``),
   but not for the package of a marked catalog server that is off: a policy
   pattern is no answer to "may this server run", and an agent registers it;
7. anything else, ``"unspecified"`` included -> deny (``not_approved``, or
   ``keys_not_approved`` when only a variable is missing in the approval);
8. any exception along the way -> deny.

Rule 4 precedes BOTH allow rules, and that placement is the rule. An approval
of ``pkg@1.2.3`` attached to an argv of ``npx -y pkg`` approves nothing: npx
re-resolves ``latest`` at every spawn, so the bytes that run are not the bytes
approved. An earlier revision checked the pin after rules 5 and 6, which had
already returned -- S-01 again, for exactly the servers an operator trusted.

``source`` is an argument, never read off ``server_config``: the caller sets it
from the lookup that produced the config, because every field on a discovered
config was composed from agent input.
"""

from __future__ import annotations

import logging
import re
import shlex
from collections.abc import Collection
from dataclasses import dataclass, replace
from pathlib import Path, PurePath
from typing import TYPE_CHECKING, Literal

from pmcp.argument_errors import exception_text
from pmcp.package_approvals import is_package_approved
from pmcp.server_approvals import server_approvals
from pmcp.uv_command import (
    PACKAGE_RUNNERS,
    is_package_runner,
    requirement_name,
    uv_tool_requirements,
)
from pmcp.validation import (
    NPM_FILE_TYPE_RE,
    is_valid_package_name,
    is_valid_package_version,
    normalized_executable_name,
    normalized_pypi_name,
    parse_package_spec,
    version_separator_index,
)

if TYPE_CHECKING:
    # Annotation only, as in `pmcp.policy.policy`: the manifest package's
    # `__init__` pulls in the loader and installer.
    from pmcp.manifest.loader import ServerConfig
    from pmcp.manifest.package_identity import PackageIdentity
    from pmcp.policy.policy import PolicyManager
    from pmcp.types import ServerRisk

logger = logging.getLogger(__name__)

ProvisionSource = Literal["manifest", "configured", "discovered"]

#: The closed reason vocabulary, one per rule (rule 8 reuses ``not_approved``).
PROVISION_REASONS = frozenset(
    {
        "denied",
        "server_not_allowed",
        "manifest_backed",
        "unresolvable_identity",
        "unpinned_configured_argv",
        "package_approved",
        "policy_allowed",
        "keys_not_approved",
        "not_approved",
    }
)

APPROVE_PACKAGE_COMMAND = "pmcp trust approve-package"
APPROVE_SERVER_COMMAND = "pmcp trust approve-server"

#: Flags that may precede the package in a pinned `npx` argv. An allowlist, and
#: short on purpose: `-p`/`--package` installs a *second* package before the
#: named one runs, and `--registry`/`--call` change what runs, so an argv that
#: carries anything else before the package slot is not pinned to the identity.
_NPX_LEADING_FLAGS = frozenset({"-y", "--yes", "-q", "--quiet"})
_NPX_EXECUTABLES = frozenset({"npx", "npx.cmd", "npx.exe"})
#: npx's package selectors. Each installs the package it names before anything
#: runs, and may be repeated.
_NPX_PACKAGE_OPTIONS = frozenset({"-p", "--package"})
#: The other options npx may carry before the package and still be read. Exact
#: spellings, and short on purpose: npm also takes abbreviations, joined short
#: options and unknown names, and after some of them (``--no-audit``) npx does
#: not take the next argument for the package.
_NPX_SWITCHES = _NPX_LEADING_FLAGS | {
    "-s",
    "--silent",
    "--no-install",
    "--offline",
    "--prefer-offline",
    "--prefer-online",
    "--ignore-scripts",
}
_NPX_VALUE_OPTIONS = _NPX_PACKAGE_OPTIONS | {"--loglevel"}
#: Every way npm takes to write its ``exec`` command.
_NPM_EXEC = frozenset({"exec", "exe", "x"})

#: What may follow an npm name: a version, a range or a dist-tag. Not a URL, a
#: git host, a GitHub ``owner/repo`` or a path.
_NPM_SELECTOR = re.compile(r"[A-Za-z0-9^~<>=|*][A-Za-z0-9^~<>=|*.+_ -]*")
_NPM_ALIAS = re.compile(r"(@?[^@]+)@npm:(.+)", re.IGNORECASE)
#: A command npm's shell can only read as one program's name or path.
_PLAIN_COMMAND = re.compile(r"[\w@+:,./\\-]+", re.ASCII)


@dataclass(frozen=True)
class ProvisionDecision:
    """The gate's answer. ``remedy`` is ``None`` exactly when ``allowed``."""

    allowed: bool
    reason: str
    remedy: str | None
    identity: PackageIdentity | None
    #: The variables a found server asks a key for, when an approval would name
    #: them.
    keys: tuple[str, ...] = ()


class ServerOff(str):
    """What an agent is told about a marked server its user has not allowed.

    A type, so that the text keeps its reason and its command on the way through
    the answers that carry it.
    """

    refusal_reason = "server_not_allowed"
    approve_command: str


#: Ends what a `ServerOff` says about the server. The rest is for an agent.
_ONLY_THE_USER = " Only the user can turn it on."


def off_for_operator(text: str, command: object) -> str:
    """A `ServerOff` text, also as a gateway answered it, for the person at the
    terminal, who is the one to run its ``command``."""
    return f"{text.partition(_ONLY_THE_USER)[0]} To turn it on, run: {command}"


def operator_safe(value: str) -> str:
    """Render an agent- or registry-controlled value for an operator's terminal.

    The same two-step rule as `pmcp.project_consent._operator_safe` (kept private
    there, so restated here rather than imported across a phase boundary):
    escape every non-printable character -- C0/C1 controls, bidi overrides,
    zero-width characters -- so the line cannot rewrite itself as it prints;
    THEN ``shlex.quote`` unconditionally, so a pasted line expands nothing. The
    order matters: CONSENT shipped a version that used ``repr()`` instead of
    quoting when a control character was present, and ``repr()`` picks double
    quotes, inside which a shell still expands ``$(...)``.
    """
    from pmcp.display import display_safe

    return shlex.quote(display_safe(value))


def approve_package_command(
    identity: PackageIdentity, keys: Collection[str] = ()
) -> str:
    """The exact, paste-safe command that approves *identity*, with the variables
    it asks a key for."""
    return (
        f"{APPROVE_PACKAGE_COMMAND} "
        f"{operator_safe(f'{identity.name}@{identity.resolved_version}')}"
    ) + (f" --keys {operator_safe(','.join(keys))}" if keys else "")


def _asked_keys(server_config: ServerConfig) -> tuple[str, ...]:
    """The variables a server that an agent registered asks a key for."""
    from pmcp.manifest.loader import found_server_keys

    return tuple(found_server_keys(server_config) or ())


def server_off(
    server: ServerConfig, *, project_root: Path | None = None
) -> ServerOff | None:
    """THE rule for marked servers: the refusal of a manifest server that pmcp's
    catalog marks and the user has not allowed, else ``None``.

    Only the shipped catalog sets ``risk``, so a whole entry in an overlay,
    which only the user's own files or an approved one can hold, has none.
    Approvals that cannot be read allow nothing.
    """
    if server.risk is None or not server.risk.can:
        return None
    unusable = ""
    try:
        if server.name in server_approvals(project_root=project_root):
            return None
    except Exception:  # noqa: BLE001 -- fail closed
        unusable = (
            " pmcp cannot use its list of allowed servers at the moment; the "
            "command says why."
        )
    name = operator_safe(server.name)
    command = f"{APPROVE_SERVER_COMMAND} {name}"
    off = ServerOff(
        f"{name} is off. {server.risk.why}{_ONLY_THE_USER}{unusable} "
        "Ask them to run this in their own terminal, then try again: "
        f"`{command}`. Do not run this command yourself."
    )
    off.approve_command = command
    return off


def marked_servers() -> dict[str, tuple[ServerConfig, ServerRisk]]:
    """Every marked server of pmcp's own catalog, with its mark, by name."""
    from pmcp.manifest.loader import shipped_servers

    return {
        name: (server, server.risk)
        for name, server in shipped_servers().items()
        if server.risk is not None and server.risk.can
    }


def _package_names(entry: ServerConfig) -> set[tuple[str, bool]]:
    """The packages *entry* names, a Python one in the form its index compares."""
    return {
        (normalized_pypi_name(name) if pypi else name, pypi)
        for name, pypi in _manifest_packages(entry).names
    }


def marked_catalog_servers(entry: ServerConfig) -> list[ServerConfig]:
    """The marked servers of pmcp's own catalog that *entry* is: by its name, its
    address or a package that the catalog lists. Two of them may name the same."""
    # Not by the MCP SDK, which an entry names only to limit its version.
    packages = _package_names(entry) - {("mcp", True)}
    return [
        server
        for name, (server, _risk) in marked_servers().items()
        if name == entry.name
        or (server.url and entry.url == server.url)
        or packages & _package_names(server)
    ]


def catalog_server_off(
    entry: ServerConfig, policy: PolicyManager
) -> tuple[ServerConfig, ServerOff] | None:
    """The marked catalog server that lists a package or the address of *entry*,
    with its refusal, unless the user has allowed one that does."""
    # Not by the name, which the caller of a registration chose.
    servers = marked_catalog_servers(replace(entry, name=""))
    offs = [server_off(server, project_root=policy.project_root) for server in servers]
    found = [(server, off) for server, off in zip(servers, offs) if off is not None]
    if not found or len(found) < len(servers):
        return None
    # One the policy lets the user turn on, if there is one.
    return next((f for f in found if policy.is_server_allowed(f[0].name)), found[0])


def _package_off(
    entry: ServerConfig,
    identity: PackageIdentity,
    policy: PolicyManager,
    *,
    listed: bool,
) -> ServerOff | None:
    """The refusal of a registered *entry* that runs the package of a marked
    catalog server the user has not allowed, else ``None``.

    ``listed``: the policy allows the package. Then the user's answer for the
    server is all that is missing; else only one for this version starts it.
    """
    found = catalog_server_off(entry, policy)
    if found is None:
        return None
    server, off = found
    assert server.risk is not None
    name, catalog = operator_safe(entry.name), operator_safe(server.name)
    command = package = approve_package_command(identity, _asked_keys(entry))
    # Nobody is sent to allow a server that the policy refuses.
    usable = policy.is_server_allowed(server.name)
    why_not = " A package pattern in the policy does not change that." * listed
    also = " That allows this version only."
    if usable and listed:
        command = off.approve_command
        also = f" Or, for this version only: `{package}`."
    elif usable:
        also += (
            f" Or, to use the catalog's own {catalog} in its place: "
            f"`{off.approve_command}`, then gateway.provision with that name."
        )
    refusal = ServerOff(
        f"{name} is off: it runs {operator_safe(identity.name)}, a package that "
        f"pmcp's catalog lists for its server {catalog}, which is off. "
        f"{server.risk.why}{why_not}{_ONLY_THE_USER} Ask them to run this in their "
        f"own terminal, then try again: `{command}`.{also} Do not run this yourself."
    )
    refusal.approve_command = command
    return refusal


def _identity_is_argv_safe(identity: PackageIdentity) -> bool:
    """Would this identity's name and version be safe to compose into argv?

    `resolve_package_identity` and registration both validate, but the gate
    does not rely on its callers: an identity it cannot pin is no identity.
    """
    return (
        bool(identity.registry)
        and is_valid_package_name(identity.name)
        and is_valid_package_version(identity.resolved_version)
    )


def _package_slot(args: list[str]) -> str | None:
    """The package slot of an `npx` argument list, or ``None`` if it has none.

    Structural: the first argument that is not an allowlisted leading flag.
    Anything after it belongs to the server, whatever it looks like.
    """
    for arg in args:
        if arg in _NPX_LEADING_FLAGS:
            continue
        return arg
    return None


def _runs_exactly(args: list[str], spec: str) -> bool:
    """Is *spec* the package slot of an `npx` argument list?

    Structural, not a substring search: the first argument that is not an
    allowlisted leading flag must BE the spec. Anything after it belongs to the
    server. ``["-y", "other", "pkg@1.2.3"]`` runs ``other``, and
    ``["-p", "evil", "-y", "pkg@1.2.3"]`` installs ``evil`` first; neither is
    pinned to ``pkg@1.2.3``.
    """
    slot = _package_slot(args)
    return slot is not None and slot == spec


def _is_npx(executable: str) -> bool:
    return PurePath(executable).name in _NPX_EXECUTABLES


def _config_runs_exactly(server_config: ServerConfig, spec: str) -> bool:
    """Do the spawn argv AND every install argv run exactly *spec* under npx?

    Both, because both spawn: `client/manager.py` starts the server with
    ``command`` + ``args``, and `start_install` runs the platform's ``install``
    argv. Pinning one and not the other approves ``pkg@1.2.3`` and runs
    ``latest``. The executable must be npx: an approval is for an npm identity,
    and ``bash pkg@1.2.3`` merely spells its name.
    """
    if not _is_npx(server_config.command) or not _runs_exactly(
        list(server_config.args), spec
    ):
        return False
    for argv in server_config.install.values():
        if not argv:
            continue
        if not _is_npx(argv[0]) or not _runs_exactly(list(argv[1:]), spec):
            return False
    return True


def _npx_selected_specs(args: list[str]) -> tuple[list[str], str | None]:
    """The specs and the unplaced argument of :func:`_read_npx_args`."""
    specs, stopped_at, _command = _read_npx_args(args)
    return specs, stopped_at


def npx_selected_command(args: list[str]) -> str | None:
    """The command an `npx` argument list runs from a ``-p``/``--package`` one.

    ``todoist-mcp`` in ``-y -p @todoist/mcp todoist-mcp``. ``None`` without a
    selector, or when an argument before the command cannot be placed.
    """
    return _read_npx_args(args)[2]


def _npx_options(
    args: list[str], *, npm_exec: bool
) -> tuple[list[str], list[str], str | None]:
    """The selected specs, the other words, and what stopped the reading.

    npx reads options up to its first word, which is the package or the
    command; the rest belongs to the server. ``npm exec`` reads them anywhere
    up to ``--``, and takes a ``true``, ``false`` or ``null`` after a switch as
    its value.

    What stops the reading is the first argument that could not be placed: an
    option not in the tables above (``--registry X``, ``-c``, ``--call=...``),
    or one whose value is missing, empty or begins with ``-``.
    """
    specs: list[str] = []
    words: list[str] = []
    index = 0
    while index < len(args):
        arg = args[index]
        index += 1
        if arg == "--":
            return specs, [*words, *args[index:]], None
        if not arg.startswith("-"):
            words.append(arg)
            if npm_exec:
                continue
            return specs, [arg, *args[index:]], None
        name, joined, value = arg.partition("=")
        if npm_exec and name == "-p":  # npm's own `-p` selects no package
            return specs, words, arg
        if arg in _NPX_SWITCHES:
            if npm_exec and args[index : index + 1] in (["true"], ["false"], ["null"]):
                return specs, words, arg
            continue
        if name not in _NPX_VALUE_OPTIONS:
            return specs, words, arg
        if not joined:
            value = args[index] if index < len(args) else ""
            index += 1
        if not value or value.startswith("-"):
            return specs, words, arg
        if name in _NPX_PACKAGE_OPTIONS:
            specs.append(value)
    return specs, words, None


def _read_npx_args(args: list[str]) -> tuple[list[str], str | None, str | None]:
    """Every package spec an `npx` argument list selects, what stopped the
    reading, and the command it runs from a selected package.

    What the first word holds depends on whether a selector came first. Without
    one it is the package spec, and is returned. With one it is the COMMAND npx
    runs from the selected packages -- ``npx --package=pkg node server.js``
    runs ``node`` and fetches no package of that name -- so it is the third
    value, not a package.

    What was selected before the reading stopped is still returned.
    """
    specs, words, stopped_at = _npx_options(args, npm_exec=False)
    return _npx_result(specs, words, stopped_at)


def npx_only_package(args: list[str]) -> bool:
    """Does an `npx` argument list select one package, and is nothing in it left
    that may fetch another?"""
    specs, hidden = _npm_command_specs("npx", args) or ([], None)
    return hidden is None and len(specs) == 1


def _npx_result(
    specs: list[str], words: list[str], stopped_at: str | None
) -> tuple[list[str], str | None, str | None]:
    if stopped_at is not None:
        return specs, stopped_at, None
    if specs:
        return specs, None, words[0] if words else None
    return words[:1], None, None


def _npm_command_specs(
    command: str, args: list[str]
) -> tuple[list[str], str | None] | None:
    """Every package spec an ``npx`` or ``npm exec`` command fetches, and what
    hid the rest. ``None`` for any other command.

    npx is known here under any platform spelling (``NPX.CMD``, ``npx.bat``):
    this only reads a trusted manifest entry, where recognising more spellings
    can only add names a denylist may match. The pin check keeps the strict
    `_is_npx`: there a wider match would accept argv as pinned.
    """
    executable = normalized_executable_name(command)
    if executable == "npx":
        specs, hidden, started = _read_npx_args(args)
    elif executable == "npm":
        specs, words, hidden = _npx_options(args, npm_exec=True)
        if words:
            if words[0] not in _NPM_EXEC:
                return None
        # An argument that cannot be placed can hide the subcommand too.
        elif hidden is None or not _NPM_EXEC & set(args):
            return None
        specs, hidden, started = _npx_result(specs, words[1:], hidden)
    else:
        return None
    if hidden is None:
        if started is not None:
            if is_package_runner(started) or not _PLAIN_COMMAND.fullmatch(started):
                hidden = started
        elif specs and _npm_package(specs[0]) in PACKAGE_RUNNERS:
            hidden = specs[0]
    return specs, hidden


def _npm_package(spec: str) -> str | None:
    """The registry package a spec makes npm fetch, or ``None``.

    ``pkg`` for ``pkg@1.0`` and, since npm fetches the package behind an alias,
    for ``any@npm:pkg@1.0``. ``None`` for a URL, a git repository, a tarball or
    a folder, with a name before it or not: what it holds cannot be read here.
    """
    alias = _NPM_ALIAS.fullmatch(spec)
    if alias is not None:
        if _npm_package(alias[1]) is None:
            return None
        spec = alias[2]
    try:
        name, selector = parse_package_spec(spec)
    except ValueError:
        return None
    # npm takes an unscoped `name.tgz` for a file, and `@scope/name.tgz` for a name.
    if not name.startswith("@") and NPM_FILE_TYPE_RE.search(name):
        return None
    if selector is not None and (
        NPM_FILE_TYPE_RE.search(selector) or not _NPM_SELECTOR.fullmatch(selector)
    ):
        return None
    return name


def _spec_name(spec: str) -> str | None:
    try:
        name, _version = parse_package_spec(spec)
    except ValueError:
        return None
    return name


def npx_package_name(args: list[str]) -> str | None:
    """The name of the package in an `npx` argument list's package slot."""
    slot = _package_slot(args)
    return None if slot is None else _spec_name(slot)


def npx_single_package(args: list[str]) -> tuple[str, str] | None:
    """``(spec, name)`` of the one package an `npx` argument list selects, by
    position or with ``-p``/``--package``; ``None`` if pmcp cannot tell."""
    specs, stopped_at = _npx_selected_specs(args)
    if stopped_at is not None or len(specs) != 1:
        return None
    name = _spec_name(specs[0])
    return None if name is None else (specs[0], name)


@dataclass(frozen=True)
class _ManifestPackages:
    """What a manifest config's own fields and commands say it fetches."""

    #: Each package name once, in order, and whether it is a Python package's.
    names: list[tuple[str, bool]]
    #: The first argument that hid a package, and the program that reads it.
    undetermined: tuple[str, str] | None = None


def _manifest_packages(server_config: ServerConfig) -> _ManifestPackages:
    """The packages a manifest config names, and what hid the rest.

    Names, in order and once each, from: the ``package`` field; and, from the
    command with its ``args`` and from every platform ``install`` argv,

    * under ``npx`` and ``npm exec``, every spec `_npm_command_specs` reads:
      every package selector's value, and the first word only when there is no
      selector -- with one, that word is the command npx runs, not a package;
    * under ``uvx`` and ``uv tool run``, every requirement
      `uv_tool_requirements` reads, by the same rule for ``--from``.

    Only a manifest config is read this way: its fields are shipped, not
    agent-composed.

    ``undetermined`` is the first argument that stopped the reading, or that
    selected something that is not a valid package spec (``github:x/y``,
    ``./dir``), or that starts another package runner (``npx npm exec x``) -- in
    each case a package no name here stands for may be fetched. ``None`` when
    every selected package was named. The ``package``
    field is metadata rather than argv, so an unparseable one names nothing and
    hides nothing.
    """
    names: list[tuple[str, bool]] = []
    hidden: list[tuple[str, str]] = []
    runs_uv = False

    argvs = [[server_config.command, *server_config.args]]
    argvs.extend(list(argv) for argv in server_config.install.values() if argv)
    for command, *args in argvs:
        pypi = False
        read = _npm_command_specs(command, args)
        if read is None:
            read = uv_tool_requirements(command, args)
            if read is None:
                continue
            pypi = runs_uv = True
        specs, stopped_at = read
        runner = "uvx" if pypi else normalized_executable_name(command)
        for spec in specs:
            name = requirement_name(spec) if pypi else _npm_package(spec)
            if name is None:
                hidden.append((spec, runner))
            else:
                names.append((name, pypi))
        if stopped_at is not None:
            hidden.append((stopped_at, runner))

    if server_config.package:
        # The field does not say which registry it means; the command does.
        name = requirement_name(server_config.package) if runs_uv else None
        name = name or _npm_package(server_config.package)
        name = name or _spec_name(server_config.package)
        if name is not None:
            names.insert(0, (name, runs_uv))
    return _ManifestPackages(list(dict.fromkeys(names)), next(iter(hidden), None))


def _manifest_denial(server_config: ServerConfig, policy: PolicyManager) -> str | None:
    """The remedy for refusing a manifest config under rule 1, or ``None``.

    Refused when policy denies any package name the config names, or -- only
    when a ``packages.denylist`` is in force -- when some package npx or uvx
    would fetch could not be named, since that one cannot be checked against
    it. Without a denylist an unreadable entry loses nothing, and is left alone.

    A policy object without the name-level predicates answers as it did before
    names were read: every name ``"unspecified"``, no denylist. `PolicyManager`
    always has them, and a predicate that is present and raises still fails
    closed through rule 8.
    """
    packages = _manifest_packages(server_config)
    evaluate_npm = getattr(policy, "evaluate_package_name_policy", None)
    evaluate_pypi = getattr(policy, "evaluate_pypi_package_name_policy", None)
    for name, pypi in packages.names:
        evaluate_name = evaluate_pypi if pypi else evaluate_npm
        if evaluate_name is not None and evaluate_name(name) == "denied":
            return _denied_remedy(name)
    has_denylist = getattr(policy, "has_package_denylist", None)
    if (
        packages.undetermined is not None
        and has_denylist is not None
        and has_denylist()
    ):
        return _undetermined_remedy(*packages.undetermined)
    return None


def _deny(
    reason: str, remedy: str, identity: PackageIdentity | None
) -> ProvisionDecision:
    return ProvisionDecision(
        allowed=False, reason=reason, remedy=remedy, identity=identity
    )


def _allow(reason: str, identity: PackageIdentity | None) -> ProvisionDecision:
    return ProvisionDecision(
        allowed=True, reason=reason, remedy=None, identity=identity
    )


def _denied_remedy(name: str) -> str:
    # Rule 1 outranks every approval, so offering `approve-package` here would
    # advertise a command that cannot work. Takes a NAME: a manifest denial has
    # no identity.
    return (
        f"Package {operator_safe(name)} is on a packages.denylist in the "
        "gateway policy, which overrides any recorded approval. To allow it, "
        "remove it from the denylist in the operator's policy file "
        "(~/.claude/gateway-policy.yaml, or an approved project "
        ".mcp-gateway-policy.yaml)."
    )


_WITHHELD = "<redacted>"
#: A spec with nowhere to hold a credential: ``owner/repo``, ``./dir``.
_PLAIN_SPEC = re.compile(
    r"(?!.*//)(?:(?:github|gitlab|bitbucket|gist|file):)?[\w.~/\\-]+", re.ASCII
)
#: ``--registry``, or one short option: in ``-pvalue`` the value has no separator.
_OPTION_NAME = re.compile(r"--[\w.-]+|-\w", re.ASCII)
_SPEC_SCHEME = re.compile(
    r"(?:git\+)?(?:https?|ssh|file|git)://|(?:github|gitlab|bitbucket|gist|file|npm):"
)


def _name_before_version(spec: str) -> str:
    """``pkg@`` of ``pkg@${VERSION}``, or ``""``.

    Only if what follows is a known scheme or has no ``:`` or ``/``. Otherwise
    it can be a host, and what comes before it a login.
    """
    at = version_separator_index(spec)
    if at < 0 or not is_valid_package_name(spec[:at]):
        return ""
    rest = spec[at + 1 :]
    known = _SPEC_SCHEME.match(rest) or not re.search(r"[:/]", rest)
    return spec[: at + 1] if known else ""


def _argument_without_values(argument: str) -> str:
    """An npx, npm or uvx *argument* pmcp could not place, fit to show to anyone.

    It comes from the manifest or an overlay and may carry a credential
    (``--registry=https://user:password@host``, ``git+https://token@host/x``),
    so only what cannot is kept: an option's name, a spec without a URL, the
    scheme, or else the package's name before its version. An option's name is kept by what a name consists of, not
    cut at a known separator, so nothing that follows it is ever shown.
    """
    if argument.startswith("-"):
        option = _OPTION_NAME.match(argument)
        kept = option.group() if option else ""
    else:
        kept = re.split(r"[?#\s]", argument, maxsplit=1)[0]
        if not _PLAIN_SPEC.fullmatch(kept):
            scheme = _SPEC_SCHEME.match(argument)
            kept = scheme.group() if scheme else _name_before_version(argument)
    return argument if kept == argument else f"{kept}{_WITHHELD}"


def _undetermined_remedy(argument: str, runner: str) -> str:
    # No name, so nothing to take off a denylist; say what hid it instead.
    argument = _argument_without_values(argument)
    return (
        f"The packages this manifest entry's {runner} command would fetch could not be "
        f"determined: pmcp cannot place the argument {operator_safe(argument)}. "
        "A packages.denylist is in force in the gateway policy, and it cannot be "
        "checked against a package that cannot be named. To start this server, "
        "remove that argument from the entry, or remove the packages.denylist "
        "from the operator's policy file (~/.claude/gateway-policy.yaml, or an "
        "approved project .mcp-gateway-policy.yaml). What can be read is listed "
        "in the README, under \"Discovered packages need an operator's "
        'approval".'
    )


def _unresolvable_remedy(server_config: ServerConfig) -> str:
    # No identity means no name@version to approve; name the lookup instead.
    package = server_config.package
    subject = (
        f"package {operator_safe(package)}" if package else "this server's package"
    )
    return (
        f"The npm registry lookup for {subject} did not resolve to one exact, "
        "valid version, so there is no package identity to approve. Check the "
        "package name, then register the server again with "
        "gateway.register_discovered_server."
    )


def _unpinned_remedy(identity: PackageIdentity) -> str:
    spec = operator_safe(f"{identity.name}@{identity.resolved_version}")
    return (
        f"Pin the version: the server must run as npx -y {spec}, with that exact "
        "version in both its args and its install command. Set it in .mcp.json, "
        "or register the server again, then provision."
    )


def _evaluate(
    server_config: ServerConfig,
    identity: PackageIdentity | None,
    source: ProvisionSource,
    policy: PolicyManager,
) -> ProvisionDecision:
    verdict = policy.evaluate_package_policy(identity)

    # (1) Deny always wins -- over the manifest exemption and any approval.
    if identity is not None and verdict == "denied":
        return _deny("denied", _denied_remedy(identity.name), identity)
    # A manifest lookup carries no identity, so without this a denylisted
    # manifest package provisioned through rule 2. The names come from the
    # trusted config and need no registry lookup.
    if source == "manifest":
        manifest_remedy = _manifest_denial(server_config, policy)
        if manifest_remedy is not None:
            return _deny("denied", manifest_remedy, identity)

    # (2) Only a manifest LOOKUP exempts; nothing on the config can claim it. A
    # marked server needs the user's answer first.
    if source == "manifest":
        off = server_off(server_config, project_root=policy.project_root)
        if off is not None:
            return _deny(off.refusal_reason, off, identity)
        return _allow("manifest_backed", identity)

    # (3) Nothing resolvable, nothing to approve.
    if identity is None or not _identity_is_argv_safe(identity):
        return _deny(
            "unresolvable_identity", _unresolvable_remedy(server_config), identity
        )

    # (4) BEFORE any allow: an approval of name@version is worthless attached to
    # an argv that re-resolves to something else at spawn.
    spec = f"{identity.name}@{identity.resolved_version}"
    if not _config_runs_exactly(server_config, spec):
        return _deny("unpinned_configured_argv", _unpinned_remedy(identity), identity)

    # (5) The operator approved this exact identity.
    # Residency judged against the gateway's bound project too (the policy
    # manager's; Consiliency/pmcp#372 round 17).
    keys = _asked_keys(server_config)
    root = policy.project_root
    if is_package_approved(identity, project_root=root, env_vars=keys):
        return _allow("package_approved", identity)

    # (6) The policy names it. Only the exact verdict "allowed" grants, and not
    # for the package of a marked server that is off.
    listed = verdict == "allowed"
    off = _package_off(server_config, identity, policy, listed=listed)
    if listed and off is None:
        return _allow("policy_allowed", identity)

    # (7) "unspecified" is not permission.
    known = bool(keys) and is_package_approved(identity, project_root=root)
    refusal = _deny(
        "keys_not_approved" if known else "not_approved",
        off or approve_package_command(identity, keys),
        identity,
    )
    return replace(refusal, keys=keys)


def _fallback_remedy(
    server_config: ServerConfig, identity: PackageIdentity | None
) -> str:
    """A refusal message for rule 8 that itself cannot raise."""
    try:
        if identity is not None and _identity_is_argv_safe(identity):
            return approve_package_command(identity, _asked_keys(server_config))
        return _unresolvable_remedy(server_config)
    except Exception:  # noqa: BLE001 -- the refusal must still be returned
        return "The provisioning gate could not evaluate this package; it was refused."


def evaluate_provision(
    server_config: ServerConfig,
    identity: PackageIdentity | None,
    *,
    source: ProvisionSource,
    policy: PolicyManager,
) -> ProvisionDecision:
    """May an install for *server_config* spawn? See the module docstring.

    Never raises (rule 8): any exception reading the policy or the approval
    store is a refusal, because a caller that let one propagate could be written
    to treat it as permission.
    """
    try:
        return _evaluate(server_config, identity, source, policy)
    except Exception as exc:  # noqa: BLE001 -- fail closed; see docstring
        logger.warning(
            "Provisioning gate failed closed for %r: %s",
            getattr(server_config, "name", None),
            exception_text(exc),
        )
        return _deny(
            "not_approved", _fallback_remedy(server_config, identity), identity
        )


def manifest_refusal(server_config: ServerConfig, policy: PolicyManager) -> str | None:
    """Why a manifest server may not start, or ``None`` if it may.

    `evaluate_provision` for the starts no caller names -- at launch, at
    ``gateway.refresh`` and for a description refresh. The answer is the
    decision's remedy, a `ServerOff` when the user has not allowed the server.
    """
    decision = evaluate_provision(server_config, None, source="manifest", policy=policy)
    if decision.allowed:
        return None
    return decision.remedy or "The provisioning gate refused this server."
