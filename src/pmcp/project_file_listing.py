"""What a project's file sets up, for ``pmcp trust approve``.

The servers, their commands and their keys are what the loaders make of the file,
asked as if it were approved (:func:`pmcp.project_consent.as_if_approved`), so the
list and a later start cannot differ. A value is shown only if it is text that
cannot be a key by what it is: a program, its package, the name of a flag or of a
variable, the host of an address. All other text is left out.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

import httpx2

from pmcp.config.loader import (
    NOT_BESIDE_YOURS,
    listed_for,
    load_configs,
    manifest_server_to_config,
    package_pins,
    parse_config_bytes,
    project_decides,
    was_looked_up,
)
from pmcp.credential_state import (
    PROJECT_CONFIGURED,
    URL_NOT_SET,
    CredentialUnavailableError,
    VariableReason,
)
from pmcp.env_store import (
    TenantStoreNames,
    credential_layers,
    passes_exported,
    project_scope_root,
)
from pmcp.manifest.loader import (
    OPERATOR_OVERLAYS,
    ServerConfig,
    _find_project_manifest,
    credential_storage_key,
    load_manifest,
    users_overlay_vars,
)
from pmcp.parsing import load_json, load_yaml
from pmcp.policy.policy import PROJECT_POLICY_PATHS
from pmcp.project_consent import as_if_approved
from pmcp.provision_gate import _npm_command_specs, operator_safe
from pmcp.remote_auth import collect_remote_header_env_vars
from pmcp.types import LocalMcpServerConfig, McpServerConfig, ResolvedServerConfig
from pmcp.uv_command import uv_tool_requirements
from pmcp.validation import is_address_name

#: Stands for text that is not shown.
CUT = "[...]"
_LONGEST = 100
_FLAG = re.compile(r"(--[A-Za-z][\w-]{0,39}|-[A-Za-z]|--)(.*)", re.DOTALL)
#: A host without a scheme, in a variable that is an address by its name.
_HOST = re.compile(
    r"(localhost|(\d{1,3}\.){3}\d{1,3}|([\w-]+\.)+[A-Za-z]{2,})(:\d+)?(/.*)?"
)
_NOT_GIVEN = "does not get your stored "
_NOT_USED = "pmcp does not use this entry"
#: Where a value that pmcp looked up is from, if not from the user's own files.
_SOURCES = {
    "environment": " from the environment",
    "project_files": " from the project's .env files",
    "auth_connect_project": " from the project's .env files",
}


class CannotListError(ValueError):
    """pmcp cannot say what the file sets up, so it is not to be approved."""


def _shown(text: str) -> str:
    return operator_safe(text[:_LONGEST]) + (CUT if len(text) > _LONGEST else "")


def _address(value: str) -> str | None:
    """Scheme, host and port, as the HTTP client reads them. The rest of an address
    may contain a key. ``None``: there is no host in it."""
    try:
        url = httpx2.URL(value)
        host, port = url.raw_host.decode("ascii"), url.port
    except (httpx2.InvalidURL, ValueError):
        return None
    if not host:
        return None
    shown = f"{url.scheme}://" + (f"[{host}]" if ":" in host else host)
    shown += f":{port}" if port else ""
    more = url.path.strip("/") or url.query or url.fragment
    # Not cut: a host is where a key goes.
    return operator_safe(shown) + (f"/{CUT}" if more else "")


def _set(name: str, value: str) -> str:
    """A variable, and where it points to if it is an address."""
    address = None
    if "://" in value:
        address = _address(value) or CUT
    elif value and (is_address_name(name.upper()) or name.upper().endswith("_PROXY")):
        host = _address(f"http://{value}") if _HOST.fullmatch(value) else None
        address = (host or CUT).replace("http://", "", 1)
    return _shown(name) + (f"={address}" if address else "")


def _command(command: str, args: Iterable[str], root: Path) -> str:
    """The program, its packages and the names of its flags."""
    words = [word for word in args if isinstance(word, str)]
    npm, uv = _npm_command_specs(command, words), uv_tool_requirements(command, words)
    packages = {*(npm or uv or ((), None))[0]}
    # The path of the project may have a blank. Else what is after one is no program.
    inside = command.removeprefix(f"{root.resolve()}{os.sep}")
    program = "".join(inside.split(None, 1)[:1])
    here = "./" if inside != command else ""
    shown = [_shown(here + program)] + [CUT] * (program != inside)
    for word in words:
        flag = _FLAG.fullmatch(word)
        name, value = flag.groups() if flag else ("", word)
        if word in packages and "://" not in word:
            shown.append(_shown(word))
        elif "://" in value:
            joined = "=" if name and value.startswith("=") else ""
            address = _address(value.removeprefix("=")) or CUT
            shown.append(name + joined + address)
        elif flag:
            shown.append(name + (f"={CUT}" if value[:1] == "=" else value and CUT))
        elif shown[-1] != CUT:
            shown.append(CUT)
    return " ".join(shown)


def _stored(name: str, root: Path) -> bool:
    """Did the user store ``name``, in the store or in ``~/.env``?"""
    layers = credential_layers(name, root=root, tenants=TenantStoreNames())
    return bool({"user store", "environment (home_dotenv)"} & {*layers})


def _keys(
    entry: ResolvedServerConfig, server: ServerConfig | None, root: Path
) -> list[str]:
    """What the server gets of the user's and the project's, in lines."""
    run = entry.config
    if not isinstance(run, LocalMcpServerConfig):
        names = collect_remote_header_env_vars(run.headers)
        sent = [_shown(n) + " (you stored it)" * _stored(n, root) for n in names]
        return [f"is sent the values of {', '.join(sent)}"] if sent else []
    gets: dict[str, list[str]] = {}
    fills = entry.credential_lookup.fills if entry.credential_lookup else ()
    for name in run.env or {}:
        kind = entry.credential_sources.get(name, "")
        if kind and was_looked_up(entry, name):
            name = (name in fills and credential_storage_key(server)) or name
            gets.setdefault(_SOURCES.get(kind, ""), []).append(name)
        elif (
            server
            and server.extra_env_sources.get(name) in OPERATOR_OVERLAYS
            and not entry.project_decides
        ):
            gets.setdefault(" from your own overlay", []).append(name)
    kept = [n for n, why in entry.unused_vars.items() if why != NOT_BESIDE_YOURS]
    kept += entry.overlay_vars if entry.project_decides else ()
    lines, reason = [], entry.credential_unavailable
    if isinstance(reason, VariableReason) and reason == PROJECT_CONFIGURED:
        kept.insert(0, reason.variable)
    elif reason:
        lines = [f"does not start now: credential_unavailable ({reason})"]

    def listed(names: Iterable[str]) -> str:
        return ", ".join(map(_shown, dict.fromkeys(names)))

    pins = ", ".join(map(_shown, package_pins(run.command, run.args)))
    for place, names in gets.items():
        lines.append(f"gets {'' if place else 'your stored '}{listed(names)}{place}")
        if pins and not place:
            lines[-1] += f" (version {pins})"
    return lines + ([_NOT_GIVEN + listed(kept)] if kept else [])


def _passed_on(run: McpServerConfig, sets: Mapping[str, str]) -> list[str]:
    """The names in ``sets`` that only pass on the user's exported variable. For a
    variable that pmcp looks up, such a line says nothing."""
    env = getattr(run, "env", None) or {}
    return [n for n, v in sets.items() if passes_exported(n, v) and env.get(n) == v]


def _entry(
    entry: ResolvedServerConfig,
    server: ServerConfig | None,
    sets: Mapping[str, str],
    more: list[str],
    root: Path,
) -> list[str]:
    run, name = entry.config, _shown(entry.name)
    if entry.credential_unavailable == URL_NOT_SET:
        return [f"  {name}: does not start: its address has a variable, not filled in"]
    if isinstance(run, LocalMcpServerConfig):
        # A held entry may have no command.
        runs = f": {_command(run.command, run.args, root)}" if run.command else ""
        more += [f"runs in {_shown(run.cwd)}"] if run.cwd else []
    elif address := _address(run.url):
        runs = f": {address}"
    else:
        raise CannotListError(f"pmcp cannot read the address of {name}")
    passed = _passed_on(run, sets)
    sets = {n: v for n, v in sets.items() if n not in passed}
    if sets:
        # The addresses first: they say where a key would go.
        shown = [_set(name, value) for name, value in sets.items()]
        more.append(f"sets {', '.join(sorted(shown, key=lambda s: '=' not in s))}")
    if passed:
        more.append(f"gets your own exported {', '.join(map(_shown, passed))}")
    more += _keys(entry, server, root)
    return [f"  {name}{runs}", *(f"    {line}" for line in more)]


def _started(server: ServerConfig, root: Path) -> ResolvedServerConfig:
    """What starts for a server that no config file has."""
    try:
        return manifest_server_to_config(server, root)
    except CredentialUnavailableError as exc:
        run = LocalMcpServerConfig(command=server.command, args=server.args)
        entry = ResolvedServerConfig(name=server.name, source="manifest", config=run)
        entry.project_decides = project_decides(server)
        entry.overlay_vars = users_overlay_vars(server)
        entry.credential_unavailable = exc.reason
        return entry


#: What a file says about each server: the variables it sets, and more for the list.
#: ``None``: pmcp does not use the entry.
_Said = dict[str, tuple[Mapping[str, str], list[str]] | None]


def _of_config(
    content: bytes, path: Path, configs: Mapping[str, ResolvedServerConfig]
) -> _Said:
    file = parse_config_bytes(content, path)
    if file is None:
        raise CannotListError("pmcp cannot read it as an MCP config")
    said: _Said = dict.fromkeys([*file.unusable_entries, *file.mcpServers])
    for name in dict.fromkeys([*said, *file.autoStart]):
        entry, used = file.mcpServers.get(name), configs.get(name)
        if entry and used and used.source == "project":
            said[name] = (getattr(entry, "env", None) or {}, [])
        elif name in file.autoStart:
            # Another file's server of this name starts, or the catalog's.
            said[name] = ({}, ["this file's own entry is not used"] * (name in said))
        if name in file.autoStart and (says := said[name]):
            says[1].append("starts together with pmcp")
    return said


def _of_overlay(
    content: bytes, root: Path, servers: Mapping[str, ServerConfig]
) -> _Said:
    if _find_project_manifest(root) is None:
        raise CannotListError("pmcp does not use it: it leads out of the project")
    document = _parsed(load_yaml, content)
    if not isinstance(document, dict):
        raise CannotListError("pmcp cannot read it as a manifest overlay")
    entries = document.get("servers")
    said: _Said = {**dict.fromkeys(entries if isinstance(entries, dict) else ())}
    for name, server in servers.items():
        if server.without_project is None:
            continue
        by, sources = "project_overlay", server.extra_env_sources
        sets = {n: v for n, v in server.extra_env.items() if sources.get(n) == by}
        installs = server.install.values() if server.entry_origin == by else ()
        runs = [server.command, *server.args]
        others = [a for a in installs if isinstance(a, list) and a and a != runs]
        argvs = dict.fromkeys(_command(str(argv[0]), argv[1:], root) for argv in others)
        said[name] = (sets, [f"installs with {argv}" for argv in argvs])
    return said


def _parsed(parse: Any, content: bytes) -> Any:
    try:
        return parse(content, source="project file")
    except Exception:  # noqa: BLE001 - whatever is wrong, pmcp reads nothing from it
        return None


def _sections(content: bytes) -> dict[str, list[str]]:
    """The parts of the file that each loader would use, by the loader's file."""
    config, overlay = _parsed(load_json, content), _parsed(load_yaml, content)
    found: dict[str, list[str]] = {".mcp.json": [], "manifest.yaml": []}
    if isinstance(config, dict):
        found[".mcp.json"] = [k for k in ("mcpServers", "autoStart") if config.get(k)]
    elif isinstance(overlay, dict) and overlay.get("mcpServers"):
        found[".mcp.json"] = ["mcpServers"]
    # The loader of overlays uses nothing of a file with `mcpServers`.
    if isinstance(overlay, dict) and not overlay.get("mcpServers"):
        servers = overlay.get("servers")
        # In a policy, `servers` has two lists of names.
        entries = isinstance(servers, dict) and any(
            isinstance(entry, dict) for entry in servers.values()
        )
        found["manifest.yaml"] = ["servers"] * entries + [
            k for k in ("server_env", "server_version") if overlay.get(k)
        ]
    return found


def list_project_file(content: bytes, path: Path) -> list[str]:
    """The lines about ``content``, which is what the file at ``path`` has.

    How pmcp reads a file depends on its path alone. Raises
    :class:`CannotListError` for a path that pmcp does not read, a file it cannot
    read, and one that says something under another path too: an approval is for the
    file, whatever link leads to it.
    """
    path = path.absolute()
    overlay = path.parts[-2:] == (".pmcp", "manifest.yaml")
    policies = [policy.name for policy in PROJECT_POLICY_PATHS]
    if not overlay and path.name not in (".mcp.json", *policies):
        raise CannotListError(
            "pmcp reads no project file of this name. Give the path that pmcp reads: "
            f".mcp.json, .pmcp/manifest.yaml or {policies[0]} in the project"
        )
    reads = _sections(content)
    reads.pop(path.name, None)
    if others := [part for parts in reads.values() for part in parts]:
        raise CannotListError(
            f"it also has {', '.join(others)}, which pmcp reads from another file of a "
            "project. Remove what does not belong here"
        )
    if path.name in policies:
        return ["This file is a policy. It sets up no server."]
    root = path.parent.parent if overlay else path.parent
    if project_scope_root(root) is None:
        return ["This is your own file: pmcp uses it without an approval."]
    with as_if_approved(path, content):
        configs = {c.name: c for c in load_configs(project_root=root)}
        servers = load_manifest(project_root=root).servers
        said = (
            _of_overlay(content, root, servers)
            if overlay
            else _of_config(content, path, configs)
        )
        lines: list[str] = []
        for name, says in said.items():
            entry = configs.get(name)
            server = listed_for(servers.get(name), entry)
            if overlay and entry and entry.source in ("user", "custom"):
                lines.append(
                    f"  {_shown(str(name))}: {_NOT_USED}: your own config has one"
                )
                continue
            if says and entry is None and server:
                entry = _started(server, root)
            if says is None or entry is None:
                lines.append(f"  {_shown(str(name))}: {_NOT_USED}")
            else:
                lines += _entry(entry, server, *says, root)
    if not lines:
        return ["This file sets up no server."]
    if any(_NOT_GIVEN in line for line in lines):
        lines += [
            "A server for which a project's file says more than its name does not get what",
            "you stored. Export it where pmcp starts. Its own key, and if that is this",
            "project's also the rest, can be stored in the project's directory instead, but",
            "not an address that an exported key goes to:",
            "  pmcp secrets set NAME --scope project",
        ]
    return [
        f"Servers of this file ({CUT} stands for text that is not shown):",
        *lines,
        "Programs also get other variables that are exported where pmcp starts, also keys",
        "and passwords; a server of pmcp's catalog only those keys that are listed for it.",
    ]
