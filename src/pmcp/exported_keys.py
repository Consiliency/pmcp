"""What ``pmcp doctor`` says about the exported keys that the servers in use do not get.

Nothing here decides what a server gets: ``config.loader.keys_not_for_catalog_server``
is the rule. Names only, never a value.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from pathlib import Path

from pmcp.catalog_program import catalog_server_of
from pmcp.config.loader import (
    PASS_ONE_ON,
    inherited_keys_left_out,
    npx_hint,
    servers_in_use,
)
from pmcp.display import display_safe
from pmcp.manifest.loader import ServerConfig
from pmcp.types import ResolvedServerConfig

#: The entries whose programs run other programs, or code, of the user's. pmcp cannot
#: know which keys those need.
_RUNS_OTHERS = frozenset({"browser-use", "dbt", "kubernetes", "serena"})


def _listed(names: Sequence[str]) -> str:
    *first, last = map(display_safe, names)
    return f"{', '.join(first)} and {last}" if first else last


def doctor_lines(
    configs: Sequence[ResolvedServerConfig],
    servers: Mapping[str, ServerConfig],
    on: Collection[str],
    project_root: Path | None,
) -> list[str]:
    """One line for the servers in use that do not get the same variables, and then one
    on what to do. Nothing if each gets all. From the loaded *configs*, the catalog's
    *servers* and the names that are ``turned_on``."""
    used, _failed = servers_in_use(configs, servers, on, project_root)
    groups: dict[str, list[str]] = {}
    check: list[str] = []
    for config in sorted(used, key=lambda config: config.name):
        names = inherited_keys_left_out(config, project_root)
        if not names:
            continue
        text = ", ".join(map(display_safe, names)) + npx_hint(config, names)
        groups.setdefault(text, []).append(config.name)
        server = catalog_server_of(config)
        if server is not None and server.name in _RUNS_OTHERS:
            check.append(config.name)
    if not groups:
        return []
    lines = [
        f"{_listed(names)} {'does' if len(names) == 1 else 'do'} not get {text}."
        for text, names in groups.items()
    ]
    todo = "Most likely there is nothing to do."
    if check:
        they = "it runs" if len(check) == 1 else "they run"
        todo = (
            f"Check {_listed(check)}: programs that {they} may need keys of your own."
        )
    return [
        *lines,
        "A server of pmcp's catalog gets only the exported keys that the catalog lists "
        f"for it. {todo} {PASS_ONE_ON} These are the variables exported in this shell; "
        "the log has those of the gateway.",
    ]
