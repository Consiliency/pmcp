"""What pmcp 9.0 will change for servers of its catalog, for doctor and the log.

Nothing here decides what a server gets: ``config.loader.keys_not_for_catalog_server``
is the coming rule, and no start uses it yet. Names only, never a value.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from pmcp.catalog_program import catalog_server_of
from pmcp.config.loader import (
    keys_not_for_catalog_server,
    npx_itself_gets,
    withheld_beside_project,
)
from pmcp.display import display_safe
from pmcp.env_store import operator_managed_secret_keys
from pmcp.manifest.loader import ServerConfig, named_variables, shipped_servers
from pmcp.types import ResolvedServerConfig

#: How many names a line has. The rest are counted.
_SHOWN = 10


@dataclass(frozen=True)
class KeyPreview:
    #: The servers that will not get a variable which they get today.
    servers: list[str]
    #: Each such variable, and the servers in use that will still get it. First those
    #: that begin like a variable of a server that loses them, last those that the
    #: catalog lists for some other server, such as ``STRIPE_SECRET_KEY``.
    keys: dict[str, list[str]]
    #: Those that npx itself will get for its login, wherever it starts such a server.
    for_npx: set[str]


def _variables(server: ServerConfig) -> set[str]:
    """Those that the catalog lists for *server*."""
    return {*named_variables(server), *server.also_reads}


def _own_words(server: ServerConfig) -> set[str]:
    """The first words of the variables of *server*, and of its name."""
    names = {*_variables(server), server.name.upper().replace("-", "_")}
    return {name.split("_")[0] for name in names}


def key_preview(
    configs: Iterable[ResolvedServerConfig], project_root: Path | None
) -> KeyPreview:
    """For the servers *configs*, which are in use."""
    # A stored key goes only to its own server already.
    stored = operator_managed_secret_keys()
    lost: dict[str, set[str]] = {}
    related: set[str] = set()
    npx: set[str] = set()
    not_npx: set[str] = set()
    for config in configs:
        server = catalog_server_of(config)
        if server is None or config.found:
            continue
        gone = {*stored, *config.withheld_env}
        gone.update(withheld_beside_project(config, project_root))
        names = {n for n in keys_not_for_catalog_server(config) if n not in gone}
        lost[config.name] = names
        if server.command == "npx":
            login = {*npx_itself_gets(config, names)}
            npx |= login
            not_npx |= names - login
        words = _own_words(server)
        related |= {name for name in names if name.split("_")[0] in words}
    keys = {
        name: sorted(server for server, names in lost.items() if name not in names)
        for name in sorted(set().union(*lost.values()))
    }
    others = {name for s in shipped_servers().values() for name in _variables(s)}
    order = sorted(keys, key=lambda name: (name not in related, name in others))
    return KeyPreview(
        sorted(server for server, names in lost.items() if names),
        {name: keys[name] for name in order},
        npx - not_npx,
    )


def _listed(items: Sequence[str]) -> str:
    more = len(items) - _SHOWN
    shown = ", ".join(items[:_SHOWN])
    return f"{shown} and {more} more" if more > 0 else shown


def doctor_line(preview: KeyPreview) -> str | None:
    """The one line of ``pmcp doctor``, or ``None`` if nothing will change."""
    if not preview.keys:
        return None
    names = []
    for name, still in preview.keys.items():
        notes = []
        if still:
            notes.append(f"only {_listed(list(map(display_safe, still)))} will")
        if name in preview.for_npx:
            notes.append("npx itself will, for your npm login")
        shown = display_safe(name)
        names.append(f"{shown} ({'; '.join(notes)})" if notes else shown)
    servers = _listed(list(map(display_safe, preview.servers)))
    return (
        "Nothing changes now, and most people need to do nothing. From pmcp 9.0 on, "
        "a server of pmcp's catalog gets only the exported keys that the catalog lists "
        f"for it. Of your servers, {servers} will not get these exported variables: "
        f"{_listed(names)}. Only if a server needs one of them, name it in the env of "
        'the server\'s entry: "NAME": "${NAME}". You can do that now.'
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
