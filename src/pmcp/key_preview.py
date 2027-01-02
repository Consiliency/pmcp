"""What pmcp 9.0 will change for servers of its catalog, for doctor and the log.

Nothing here decides what a server gets: ``config.loader.keys_not_for_catalog_server``
is the coming rule, and no start uses it yet. Names only, never a value.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from pmcp.catalog_program import catalog_server_of
from pmcp.config.loader import (
    exported_lines,
    keys_not_for_catalog_server,
    npx_itself_gets,
    servers_in_use,
    was_looked_up,
    withheld_beside_project,
)
from pmcp.display import display_safe
from pmcp.env_store import exported_key_names, operator_managed_secret_keys
from pmcp.manifest.loader import (
    ServerConfig,
    named_variables,
    reads_exported,
    shipped_servers,
)
from pmcp.types import ResolvedServerConfig

#: The entries whose programs run other programs, or code, of the user's. pmcp cannot
#: know which keys those need.
_RUNS_OTHERS = frozenset({"browser-use", "dbt", "kubernetes", "serena"})


@dataclass(frozen=True)
class KeyPreview:
    #: Each server that will not get a variable which it gets today, and which ones.
    #: Left out is one that another server in use will still get, as most likely that
    #: one needs it, but not for the servers of ``check``.
    lost: dict[str, set[str]]
    #: All these variables. First those that begin like a variable of a server that
    #: loses them, last those that the catalog lists for some other server, such as
    #: ``STRIPE_SECRET_KEY``.
    keys: list[str]
    #: Those that npx itself will get for its login, wherever it starts such a server.
    for_npx: set[str]
    #: Those of the servers whose program runs others (``_RUNS_OTHERS``).
    check: list[str]


def _variables(server: ServerConfig) -> set[str]:
    """Those that the catalog lists for *server*."""
    return {*named_variables(server), *server.also_reads}


def _own_words(server: ServerConfig) -> set[str]:
    """The first words of the variables of *server*, and of its name."""
    names = {*_variables(server), server.name.upper().replace("-", "_")}
    return {name.split("_")[0] for name in names}


def _will_get(
    config: ResolvedServerConfig, server: ServerConfig | None, gone: set[str]
) -> set[str]:
    """The exported keys that *config* gets in 9.0 and that are known to be meant for
    it: its catalog entry *server* or its ``env`` names them. ``gone``: not today."""
    env = getattr(config.config, "env", None) or {}
    meant = {name for name, why in exported_lines(config).items() if not why}
    meant |= {name for name in env if was_looked_up(config, name)}
    exported = exported_key_names()
    if server is not None:
        meant |= {n for n in exported if n not in env and reads_exported(server, n)}
    return (meant & exported) - gone


def preview_in_use(
    configs: Sequence[ResolvedServerConfig],
    servers: Mapping[str, ServerConfig],
    on: Collection[str],
    project_root: Path | None,
) -> KeyPreview:
    """For the servers in use, from the loaded *configs*, the catalog's *servers* and the
    names that are ``turned_on``. Doctor and the gateway both ask here, so they count
    the same ones."""
    used, _failed = servers_in_use(configs, servers, on, project_root)
    return key_preview(used, project_root)


def key_preview(
    configs: Iterable[ResolvedServerConfig], project_root: Path | None
) -> KeyPreview:
    """For the servers *configs*, which are in use."""
    # A stored key goes only to its own server already.
    stored = operator_managed_secret_keys()
    losing: list[tuple[ResolvedServerConfig, ServerConfig, set[str]]] = []
    kept: set[str] = set()
    for config in configs:
        if config.found:
            continue
        server = catalog_server_of(config)
        gone = {*stored, *config.withheld_env}
        gone.update(withheld_beside_project(config, project_root))
        kept |= _will_get(config, server, gone)
        if server is not None:
            losing.append(
                (config, server, {*keys_not_for_catalog_server(config)} - gone)
            )
    lost: dict[str, set[str]] = {}
    check: list[str] = []
    related: set[str] = set()
    npx: set[str] = set()
    not_npx: set[str] = set()
    for config, server, names in sorted(losing, key=lambda one: one[0].name):
        runs_others = server.name in _RUNS_OTHERS
        if not runs_others:
            names = names - kept
        if not names:
            continue
        lost[config.name] = names
        if runs_others:
            check.append(config.name)
        if server.command == "npx":
            login = {*npx_itself_gets(config, names)}
            npx |= login
            not_npx |= names - login
        words = _own_words(server)
        related |= {name for name in names if name.split("_")[0] in words}
    others = {name for s in shipped_servers().values() for name in _variables(s)}
    keys = sorted(
        set().union(*lost.values()),
        key=lambda name: (name not in related, name in others, name),
    )
    return KeyPreview(lost, keys, npx - not_npx, check)


def _listed(names: Sequence[str]) -> str:
    *first, last = map(display_safe, names)
    return f"{', '.join(first)} and {last}" if first else last


def doctor_line(preview: KeyPreview) -> str | None:
    """The one line of ``pmcp doctor``, or ``None`` if nothing will change."""
    lost, keys, check = preview.lost, preview.keys, preview.check
    if not keys:
        return None
    every = all(len(names) == len(keys) for names in lost.values())
    shown = [
        display_safe(name)
        + (" (npx itself still will, for your npm login)" * (name in preview.for_npx))
        for name in keys
    ]
    todo = "Most likely there is nothing to do."
    if check:
        they = "it runs" if len(check) == 1 else "they run"
        todo = (
            f"Check {_listed(check)}: programs that {they} may need keys of your own."
        )
        if len(check) < len(lost):
            todo += " For the others there is most likely nothing to do."
    return (
        "No action is needed for this version. From pmcp 9.0 on, servers of pmcp's "
        "catalog get only the exported keys that the catalog lists for them. "
        f"{_listed([*lost])} will then no longer get {'' if every else 'some of '}these: "
        f"{', '.join(shown)}. {todo} If a server needs one, add "
        '"NAME": "${NAME}" to the env of its entry; this works now.'
    )


def log_line(preview: KeyPreview) -> str | None:
    """The one line at the start of a gateway, or ``None`` if nothing will change."""
    count = len(preview.keys)
    if not count:
        return None
    return (
        "Nothing changes now. From pmcp 9.0 on, servers of pmcp's catalog will not "
        f"get {count} of the variables exported here, as the catalog does not list "
        "them for these servers. Most people need to do nothing; `pmcp doctor`, run "
        "where the same variables are exported, names them."
    )
