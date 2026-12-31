"""What a project's file sets up, for ``pmcp trust approve``.

For each server of a ``.mcp.json`` or a manifest overlay: its command or address,
the names of the variables the file sets, and which of the keys that the user
stored it can get. Values are left out, because one may be a key: only the host of
an address is shown. Who gets which key is not decided here, but by
:func:`pmcp.config.loader.project_decides`, as at the start.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pmcp.auth import sanitize_auth_diagnostic
from pmcp.config.loader import (
    _is_plain_mcp_remote,
    parse_config_bytes,
    project_decides,
)
from pmcp.env_store import TenantStoreNames, credential_layers, project_scope_root
from pmcp.home_identity import operator_home
from pmcp.manifest.loader import (
    ServerConfig,
    _parse_overlay_document,
    credential_lookup_keys,
    load_manifest,
)
from pmcp.parsing import load_json
from pmcp.provision_gate import operator_safe
from pmcp.remote_auth import collect_remote_header_env_vars
from pmcp.types import (
    LocalMcpServerConfig,
    ResolvedServerConfig,
)
from pmcp.validation import is_address_name

#: Stands for text that is not shown.
CUT = "[...]"
_LONGEST_WORD = 100
#: A flag whose value may be a key, and a value that looks like one.
_KEY_FLAG = re.compile(r"key|token|secret|pass|auth|cred|header|cookie", re.IGNORECASE)
_KEY_TEXT = re.compile(
    r"(?=.*\d)(?=.*[A-Za-z])[A-Za-z0-9_+=]{20,}|[0-9a-fA-F]{8}(-[0-9a-fA-F]+){4}"
)
_NOT_GIVEN = "does not get your stored "


def _address(value: str) -> str:
    """Scheme, host and port. The rest of an address may contain a key."""
    try:
        parts = urlsplit(value if "://" in value else f"//{value}")
        host, port = parts.hostname, parts.port
    except ValueError:
        return CUT
    if not host:
        return CUT
    host = f"[{host}]" if ":" in host else host
    shown = (f"{parts.scheme}://" if parts.scheme else "") + host
    shown += f":{port}" if port else ""
    more = parts.path.strip("/") or parts.query or parts.fragment
    return operator_safe(shown) + (f"/{CUT}" if more else "")


def _sets(name: str, value: str) -> str:
    """A variable, and where it points to if it is an address."""
    shown = operator_safe(name)
    if value.strip() and ("://" in value or is_address_name(name.upper())):
        shown += f"={_address(value)}"
    return shown


def _word(word: str, before: str) -> str:
    """One word of a command line, without a value that may be a key."""
    name, equals, value = word.partition("=")
    if equals and re.fullmatch(r"[\w.-]+", name):
        return _sets(name, value) if "://" in value else f"{operator_safe(name)}={CUT}"
    if "://" in word:
        return _address(word)
    after_a_flag = before.startswith("-") and _KEY_FLAG.search(before)
    if (
        (after_a_flag and not word.startswith("-"))
        or _KEY_TEXT.fullmatch(word)
        or sanitize_auth_diagnostic(word, max_length=None) != word
    ):
        return CUT
    return operator_safe(word[:_LONGEST_WORD]) + (
        CUT if len(word) > _LONGEST_WORD else ""
    )


def _command(words: Iterable[str]) -> str:
    listed = list(words)
    return " ".join(map(_word, listed, ["", *listed]))


def _stored(names: Iterable[str], root: Path) -> list[str]:
    """Those of ``names`` that the user stored, in the store or in ``~/.env``."""
    none = TenantStoreNames()
    users = {"user store", "environment (home_dotenv)"}
    return [
        name
        for name in dict.fromkeys(names)
        if users & {*credential_layers(name, root=root, tenants=none)}
    ]


def _sent(headers: Mapping[str, str] | None, root: Path) -> list[str]:
    """What an address is sent, in lines. It gets what its headers name."""
    names = collect_remote_header_env_vars(headers)
    stored = _stored(names, root)
    marked = [f"{n} (you stored it)" if n in stored else n for n in names]
    return [f"is sent the values of {', '.join(marked)}"] if marked else []


def _keys(
    server: ServerConfig, decides: bool, root: Path, names: Iterable[str] = ()
) -> list[str]:
    """What a program can get of the user's, in lines."""
    keys = _stored([*names, *credential_lookup_keys(server)], root)
    if not decides:
        found = [*keys[:1], *_stored(server.further_vars, root)]
        return [f"gets your stored {', '.join(found)}"] if found else []
    return [_NOT_GIVEN + ", ".join(keys)] if keys else []


def _entry(
    name: str,
    runs: str,
    env: Mapping[str, str],
    keys: list[str],
    more: Iterable[str] = (),
) -> list[str]:
    details = [*more]
    if env:
        # The addresses first: they say where a key would go.
        shown = sorted(
            (_sets(n, v) for n, v in env.items()), key=lambda s: "=" not in s
        )
        details.append(f"sets {', '.join(shown)}")
    return [f"  {operator_safe(name)}: {runs}", *(f"    {d}" for d in details + keys)]


def _of_config(content: bytes, path: Path, root: Path) -> list[str]:
    config = parse_config_bytes(content, path)
    if config is None:
        return []
    manifest = load_manifest(project_root=root)
    source: Literal["project", "user"]
    source = "project" if project_scope_root(root) else "user"
    lines: list[str] = []
    for name, own in config.mcpServers.items():
        server = manifest.get_server(name)
        if isinstance(own, LocalMcpServerConfig):
            keys: list[str] = []
            entry = ResolvedServerConfig(name=name, source=source, config=own)
            if server is not None and not _is_plain_mcp_remote(server, entry):
                keys = _keys(server, project_decides(server, own, source), root)
            command = own.command or (server.command if server else "")
            args = own.args or (server.args if server and not own.command else [])
            runs = _command([command, *args]) if command else "the server of that name"
            more = [f"runs in {operator_safe(own.cwd)}"] if own.cwd else []
            lines += _entry(name, runs, own.env or {}, keys, more)
        else:
            same = server is not None and own.url == server.url
            headers = {**((same and server and server.headers) or {})}
            sent = _sent({**headers, **(own.headers or {})}, root)
            lines += _entry(name, _address(own.url), {}, sent)
    return lines


def _of_overlay(content: bytes, path: Path, root: Path) -> list[str]:
    servers, _clis, server_env, versions = _parse_overlay_document(path, content)
    # Without the project's own overlay, of which this may be an earlier state.
    known = load_manifest(project_root=operator_home()).servers
    lines: list[str] = []
    for name in dict.fromkeys([*servers, *server_env, *versions]):
        server = servers.get(name) or known.get(name)
        if server is None:
            continue  # a patch of an unknown server counts for nothing
        env = {
            **(server.extra_env if name in servers else {}),
            **server_env.get(name, {}),
        }
        judged = replace(
            server,
            entry_origin="project_overlay" if name in servers else server.entry_origin,
            extra_env={**server.extra_env, **env},
            extra_env_sources={
                **server.extra_env_sources,
                **dict.fromkeys(env, "project_overlay"),
            },
        )
        command = [server.command, *server.args]
        runs = _address(server.url) if server.url else _command(command)
        installs = {
            _command(argv): None
            for argv in (server.install.values() if name in servers else ())
            if argv and list(argv) != command
        }
        more = [f"installs with {argv}" for argv in installs]
        if name in versions:
            more.append(f"runs version {operator_safe(str(versions[name]))}")
        if server.url:
            keys = _sent(server.headers, root)
        else:
            catalogs = credential_lookup_keys(known.get(name))
            keys = _keys(judged, project_decides(judged), root, catalogs)
        lines += _entry(name, runs, env, keys, more)
    return lines


def list_project_file(content: bytes, path: Path) -> list[str]:
    """The lines about ``content``, which is what the file at ``path`` has. None for
    a file of another kind, such as a policy."""
    root = path.resolve().parent
    root = root.parent if root.name == ".pmcp" else root
    try:
        document = load_json(content, source="project file")
    except ValueError:
        document = None
    if isinstance(document, dict) and "mcpServers" in document:
        lines = _of_config(content, path, root)
    elif path.suffix in (".yaml", ".yml"):
        lines = _of_overlay(content, path, root)
    else:
        lines = []
    if not lines:
        return []
    if any(_NOT_GIVEN in line for line in lines):
        lines += [
            "A server for which a project's file says more than its name does not get",
            "your stored key. To give this project one, run in its directory:",
            "  pmcp secrets set NAME --scope project",
        ]
    return [f"Servers of this file ({CUT} stands for text that is not shown):", *lines]
