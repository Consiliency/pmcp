"""Manifest loader - parse and provide access to manifest.yaml."""

from __future__ import annotations

import dataclasses
import functools
import hashlib
import os
import pickle
import re
import threading
from collections import OrderedDict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from types import MappingProxyType
from typing import Any, Literal, NamedTuple, TypeVar, cast

import yaml

from pmcp.argument_errors import exception_text
from pmcp.auth_check import (
    AUTH_CHECK_INVALID,
    AUTH_CHECK_NOT_ALLOWED_HERE,
    AuthCheck,
    AuthCheckRefusedError,
    declares_auth_check,
    parse_auth_check,
)
from pmcp.home_identity import home_is_unknown, optional_home_path, spelled_home

from pmcp.manifest.attribution import attribution_pass, quiet_during_attribution
from pmcp.package_keys import storage_name
from pmcp.parsing import load_yaml, safe_yaml_loader
from pmcp.project_consent import log_refusal, read_and_gate
from pmcp.secret_refs import is_reference_shaped
from pmcp.validation import (
    NPM_FILE_TYPE_RE,
    is_valid_package_version,
    normalized_executable_name,
    parse_package_spec,
)
from pmcp.types import RISK_KINDS, ServerRisk

logger = quiet_during_attribution(__name__)


_SHIPPED_MANIFEST_PATH = Path(__file__).parent / "manifest.yaml"


def _trusted_yaml_loader() -> Any:
    """libyaml's ``CSafeLoader`` when PyYAML was built with it, else ``SafeLoader``.

    Both use the same ``SafeConstructor`` and ``Resolver``; only the scanner and
    parser differ, so pmcp's own shipped manifest yields the same data either way
    (a test pins that). Overlays are operator- and repository-supplied and keep
    the pure-Python ``SafeLoader``: the two parsers do disagree on some input (a
    tab after ``key:``, deep nesting), and a performance change must not change
    which overlays are accepted (Consiliency/pmcp#233).
    """
    return safe_yaml_loader(fast=True)


def _parse_trusted_yaml(content: bytes) -> Any:
    """Parse pmcp's OWN shipped manifest bytes, with libyaml when available."""
    # Through the parse helper (Consiliency/pmcp#297): a failure is value-free.
    return load_yaml(content, source="shipped manifest", loader=_trusted_yaml_loader())


# The parsed shipped document, by sha256 of its bytes: a pure function of the
# bytes, so it is never stale and is not reset between tests. Pickled, so each
# reader gets its own copy of the raw data.
_trusted_document: tuple[bytes, bytes] | None = None


def _parse_trusted_document(content: bytes) -> Any:
    """``_parse_trusted_yaml(content)``, parsed once per distinct ``content``."""
    global _trusted_document
    digest = hashlib.sha256(content).digest()
    cached = _trusted_document
    if cached is not None and cached[0] == digest:
        data = _deserialize(cached[1])
        if data is not None:
            return data
    data = _parse_trusted_yaml(content)
    blob = _serialize(data)
    if blob is not None:
        _trusted_document = (digest, blob)
    return data


@functools.lru_cache(maxsize=1)
def _shipped_manifest_entries() -> dict[str, dict[str, Any]]:
    """pmcp's OWN shipped ``manifest.yaml``, read directly.

    Never through ``load_manifest``, which applies overlays: no user, project
    or ``$PMCP_MANIFEST_PATH`` overlay can add a name or a declared key here.
    The file ships with pmcp and does not change under a running process.
    """
    path = _SHIPPED_MANIFEST_PATH
    try:
        servers = (_parse_trusted_yaml(path.read_bytes()) or {}).get("servers") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        return {}
    return {
        name: entry
        for name, entry in servers.items()
        if isinstance(name, str) and isinstance(entry, dict)
    }


def auth_check_env_vars() -> frozenset[str]:
    """The credential variables of the checks pmcp's SHIPPED manifest declares."""
    return frozenset(
        entry["env_var"]
        for entry in _shipped_manifest_entries().values()
        if declares_auth_check(entry) and isinstance(entry.get("env_var"), str)
    )


def entry_log_name(name: object, *, manifest_derived: bool) -> str:
    """How a log line names a server that may come from an overlay.

    A ``.mcp.json`` entry is the operator's own config and is named as before;
    a manifest-derived one is named only if pmcp ships that name
    (``_server_label``), because an overlay key may be anything an operator
    pasted (Consiliency/pmcp#342, D9).
    """
    if manifest_derived:
        return _server_label(name)
    return f"'{name}'"


def shipped_env_var(name: object, env_var: object) -> str | None:
    """``env_var`` if it is the variable pmcp's own entry for ``name`` declares.

    A log line may print a credential variable's NAME only when pmcp wrote it;
    an overlay's ``env_var`` is free text (Consiliency/pmcp#342, D9).
    """
    if not isinstance(name, str) or not isinstance(env_var, str):
        return None
    entry = _shipped_manifest_entries().get(name) or {}
    declared = entry.get("secret_key" if _is_generic(entry) else "env_var")
    known = {declared, *(entry.get("further_vars") or {})}
    return env_var if env_var in known else None


def _is_generic(entry: Mapping[str, Any]) -> bool:
    """Does this raw manifest entry mark its ``env_var`` as generic?"""
    return entry.get("env_var_generic") is True


#: Names pmcp shipped an entry for and has removed. They are pmcp's own words,
#: so a log line may show them, as it shows a shipped name.
REMOVED_ENTRY_NAMES = frozenset({"okta", "wordpress"})


def _server_label(name: object) -> str:
    """How a version-pin log line names a server (Consiliency/pmcp#294 piece 1).

    A name pmcp's SHIPPED manifest defines, or once did, is shown; any other is an
    overlay's own key, which could be anything an operator pasted (a token),
    so it is never shown. No grammar decides this: only the shipped list does.
    """
    if isinstance(name, str) and (
        name in _shipped_manifest_entries() or name in REMOVED_ENTRY_NAMES
    ):
        return f"server '{name}'"
    return "an overlay server (name not shown)"


def _shipped_declared_keys(name: str) -> frozenset[str]:
    """The env keys pmcp's SHIPPED manifest declares for *name*: its
    ``env_var``, the ``secret_key`` an entry may set instead of a generic one,
    its ``further_vars`` and its ``api_key_optional_when`` relaxers. An
    overlay's declarations exempt nothing."""
    entry = _shipped_manifest_entries().get(name) or {}
    keys: set[str] = set(entry.get("further_vars") or {})
    if isinstance(entry.get("env_var"), str):
        keys.add(entry["env_var"])
    if _is_generic(entry) and isinstance(entry.get("secret_key"), str):
        keys.add(entry["secret_key"])
    relaxers = entry.get("api_key_optional_when") or []
    if isinstance(relaxers, list):
        keys.update(k for k in relaxers if isinstance(k, str))
    return frozenset(keys)


# Env keys an entry may put in the child's environment without changing what
# npm fetches or runs (an ALLOWLIST: every other key -- `npm_config_package`,
# `npm_config_registry`, `NODE_OPTIONS`, `NODE_PATH`, `PATH`, `HOME`,
# `PREFIX`, `XDG_*`, `nvm_*`, a proxy, a CA file, an unknown name -- may).
# Locale, terminal and colour keys change how output looks, never what runs.
_NPM_INERT_ENV_KEYS = frozenset(
    {"LANG", "LANGUAGE", "TERM", "TZ", "NO_COLOR", "FORCE_COLOR"}
)
_NPM_INERT_ENV_PREFIXES = ("LC_",)
# npm config keys (as npm reads them from `npm_config_*`, any case) that change
# output, logging, network timing or the install prompt, never which package
# or version runs. `cache` is NOT here: npx runs a cached package on its
# package.json's word (Consiliency/pmcp#295 board, round 5).
_NPM_CONFIG_KEYS_THAT_CANNOT_REDIRECT = frozenset(
    {
        "loglevel",
        "color",
        "progress",
        "timing",
        "unicode",
        "logs-dir",
        "logs-max",
        "fund",
        "audit",
        "update-notifier",
        "yes",
        "fetch-retries",
        "fetch-retry-factor",
        "fetch-retry-maxtimeout",
        "fetch-retry-mintimeout",
        "fetch-timeout",
        "maxsockets",
    }
)


def _npm_config_key(env_key: str) -> str:
    """The config key npm reads from an ``npm_config_*`` variable: npm's own
    ``loadEnv`` rule (``@npmcli/config``, npm 10 and 11) -- strip the prefix
    case-insensitively; unless the rest starts with ``//``, replace every ``_``
    except a leading one with ``-`` and lowercase."""
    key = env_key[len("npm_config_") :]
    if key.startswith("//"):
        return key
    return (key[:1] + key[1:].replace("_", "-")).lower()


def npm_env_may_redirect(server_name: str, keys: Iterable[str]) -> bool:
    """Could an entry-supplied env key change what npm runs for *server_name*?

    True unless EVERY key is proven inert: declared by pmcp's shipped manifest
    for this server, a locale/terminal key, or an npm logging/timing config
    key. Values are not consulted: an empty value of a non-inert key still
    changes npm's reading (an empty ``PATH`` searches the cwd).
    """
    declared = _shipped_declared_keys(server_name)
    for key in keys:
        key = str(key)
        if key in declared:
            continue
        upper = key.upper()
        if upper in _NPM_INERT_ENV_KEYS or upper.startswith(_NPM_INERT_ENV_PREFIXES):
            continue
        if key.lower().startswith("npm_config_") and (
            _npm_config_key(key) in _NPM_CONFIG_KEYS_THAT_CANNOT_REDIRECT
        ):
            continue
        return True
    return False


Platform = Literal["mac", "wsl", "linux", "windows"]
ServerTransport = Literal["local", "remote", "sse", "http", "streamable-http"]

# Private/custom manifest overlay locations (mirrors config.loader's
# DEFAULT_USER_CONFIG_PATHS). The user path is recomputed from Path.home() at
# call time in _overlay_manifest_paths() so HOME monkeypatching works in tests;
# this constant documents the default location. Empty when there was no home
# directory at import (Consiliency/pmcp#382).
_IMPORT_HOME = spelled_home()
DEFAULT_USER_MANIFEST_PATHS: list[Path] = (
    [] if _IMPORT_HOME is None else [_IMPORT_HOME / ".pmcp" / "manifest.yaml"]
)


@dataclass
class CLIAlternative:
    """Configuration for a CLI alternative."""

    name: str
    keywords: list[str]
    check_command: list[str]
    help_command: list[str]
    description: str
    examples: list[str] = field(default_factory=list)
    prefer_mcp_for: list[str] = field(default_factory=list)


@dataclass
class ServerConfig:
    """Configuration for an MCP server in the manifest."""

    name: str
    description: str
    keywords: list[str]
    install: dict[Platform, list[str]]
    command: str
    args: list[str]
    requires_api_key: bool = False
    env_var: str | None = None
    # Env-store key under which this server's credential is persisted. Defaults
    # to env_var when unset. Declare a namespaced value (e.g. BRIGHTDATA_API_TOKEN)
    # for servers whose runtime env_var is a generic name like API_TOKEN, so two
    # servers sharing that runtime name do not collide in the flat secret store.
    secret_key: str | None = None
    # ``env_var`` is a name that servers of other vendors use too (ACCESS_TOKEN).
    # Whatever is stored or exported under it may be another service's key, so
    # only ``secret_key`` is looked up, asked for and named, and the child does
    # not inherit ``env_var``. Needs both names. Without the marking, ``env_var``
    # stays a fallback for keys stored before ``secret_key`` was added.
    env_var_generic: bool = False
    env_instructions: str | None = None
    # Non-secret environment variables passed to the server process alongside its
    # credential — typically a base URL selecting a self-hosted deployment (e.g.
    # FIRECRAWL_API_URL). Secrets belong in env_var/secret_key, which are resolved
    # from the env store and always win over a colliding extra_env key.
    extra_env: dict[str, str] = field(default_factory=dict)
    # Names of extra_env variables whose presence (with a usable value) relaxes
    # requires_api_key for this server — e.g. a self-hosted base URL that makes
    # the vendor credential unnecessary. See credential_requirement() below for
    # the full contract (Consiliency/pmcp#114). Empty by default, which is
    # today's behaviour byte-for-byte: requires_api_key alone still gates.
    api_key_optional_when: list[str] = field(default_factory=list)
    auto_start: bool = False
    transport: ServerTransport = "local"
    url: str | None = None
    headers: dict[str, str] | None = None
    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    oidc_issuer_url: str | None = None
    oidc_discovery_url: str | None = None
    client_id_metadata_document_url: str | None = None
    declared_scopes: list[str] = field(default_factory=list)
    supports_url_elicitation: bool = False
    package: str | None = None
    server_card_url: str | None = None
    declared_capabilities: list[str] = field(default_factory=list)
    discovery_diagnostics: list[str] = field(default_factory=list)
    raw_discovery_metadata: dict[str, Any] = field(default_factory=dict)
    status: str | None = None
    source: str | None = None
    replacement: str | None = None
    # What this server can do (send, spend, delete, computer). Set by the
    # manifest build from pmcp's SHIPPED file only; a ``risk`` in an overlay is
    # ignored. ``None``: no shipped entry, so nobody decided.
    risk: ServerRisk | None = None
    # Further variables that pmcp looks up and passes to this server only, and
    # whether it cannot start without them. Set by the manifest build from
    # pmcp's SHIPPED file only, as ``risk`` is.
    further_vars: dict[str, bool] = field(default_factory=dict)
    # Further variables that the program reads if the user exported them, and that
    # look like a key (``package_keys.looks_like_a_key``). pmcp does not look them
    # up or ask for them. They are no :func:`named_variables`, so beside an address
    # from a project's ``.env`` files they are withheld as others are. A ``*`` at
    # the end stands for any rest. It changes nothing for a server yet: it is for
    # the limit of 9.0 on the exported keys that a server of the catalog inherits,
    # which ``key_preview`` announces. Set by the manifest build from pmcp's SHIPPED
    # file only, as ``risk`` is.
    also_reads: list[str] = field(default_factory=list)
    # The exact client version this entry runs (Consiliency/pmcp#294). Set by
    # `version:` on an entry or by an overlay's `server_version:` patch, and
    # materialised by `load_manifest` into the npx package slot of `args` and
    # of every `install` argv. ``None`` means unpinned -- including a pin that
    # was refused, so "version is set" always means "the argv is pinned".
    version: str | None = None
    # Opt in to pmcp resolving this entry's own ``op://`` ``extra_env`` values
    # (Consiliency/pmcp#487 plan 3.2.4). Honoured only for an entry from an
    # operator source (``entry_origin`` operator_overlay/env_overlay).
    resolve_secret_refs: bool = False
    # Where this entry came from (plan 3.2.3): shipped_manifest,
    # operator_overlay (~/.pmcp/manifest.yaml), project_overlay, env_overlay
    # (an operator-exported $PMCP_MANIFEST_PATH), or unknown (an explicit
    # manifest path). Set by the manifest build, never by the file.
    entry_origin: str = "unknown"
    # Per extra_env key, the source that set it (same kinds): an overlay's
    # server_env patch changes the source of the keys it patches.
    extra_env_sources: dict[str, str] = field(default_factory=dict)
    # The provider check for this server's credential (Consiliency/pmcp#487
    # plan 3.8). Set by the manifest build from pmcp's SHIPPED file only; a
    # declaration in an overlay is refused (``auth_check_refused``).
    auth_check: AuthCheck | None = None
    auth_check_refused: str | None = None
    # Every variable a server that an agent registered (``entry_origin``
    # "discovered") asks a key for; ``env_var`` is the first. Each value is the
    # one stored for ``package`` (:func:`found_server_keys`).
    package_env_vars: list[str] = field(default_factory=list)
    # What this entry would be without the project's overlay, if that changes it: an
    # entry or none. Set by the manifest build, never by the file. It counts for the
    # user's own config files (``config.loader.listed_for``).
    without_project: tuple[ServerConfig, ...] | None = None


def found_server_keys(server: Any) -> dict[str, str] | None:
    """The variables a server that an agent registered asks a key for, each with
    the name its value is stored under for the server's npm package.

    ``None`` for any other server. THE answer to "is this a found server, and
    whose keys does it get": such a server gets no value stored or exported
    under the plain name.
    """
    if getattr(server, "entry_origin", None) != "discovered":
        return None
    names = server.package_env_vars or ([server.env_var] if server.env_var else [])
    return {name: storage_name(server.package or "", name) for name in names}


def credential_storage_key(server: Any) -> str | None:
    """Env-store key under which *server*'s credential is persisted.

    Uses the namespaced ``secret_key`` when the server declares one, otherwise
    the runtime ``env_var``. Accepts any object exposing those attributes
    (manifest ``ServerConfig`` or a discovered-server config), returning
    ``None`` when neither is set.
    """
    if server is None:
        return None
    return getattr(server, "secret_key", None) or getattr(server, "env_var", None)


def credential_lookup_keys(server: Any) -> list[str]:
    """Ordered secret-store keys to try when resolving *server*'s credential.

    The namespaced storage key comes first, followed by the runtime ``env_var``
    as a backward-compatible fallback so installs that stored the credential
    under the legacy (un-namespaced) key keep working after an upgrade. An
    ``env_var`` marked generic is no such key: it may be another service's.
    For a server that an agent registered: the stored name of every key it asks
    for (:func:`found_server_keys`), each for a variable of its own.
    """
    if server is None:
        return []
    found = found_server_keys(server)
    if found is not None:
        return list(found.values())
    if generic_env_var(server):
        return [server.secret_key]
    keys: list[str] = []
    for key in (
        getattr(server, "secret_key", None),
        getattr(server, "env_var", None),
    ):
        if key and key not in keys:
            keys.append(key)
    return keys


def generic_env_var(server: Any) -> str | None:
    """*server*'s ``env_var`` if its entry marks that name as generic."""
    if getattr(server, "env_var_generic", False) is not True:
        return None
    return getattr(server, "env_var", None)


_Value = TypeVar("_Value", bound=str)


class Marking(NamedTuple):
    """One marked key: the generic variable the program reads, the specific name
    pmcp stores it by, and the command line the marking was written for."""

    generic: str
    specific: str
    command: str
    args: list[str]


def shipped_marking(server: Any) -> Marking | None:
    """The marking of pmcp's own entry of *server*'s name, if that has one."""
    shipped = _shipped_manifest_entries().get(getattr(server, "name", "")) or {}
    if not _is_generic(shipped):
        return None
    return Marking(
        shipped["env_var"],
        shipped["secret_key"],
        shipped["command"],
        list(shipped["args"]),
    )


def markings(server: Any) -> list[Marking]:
    """Every marking that holds for *server*: that of its entry as it stands,
    then that of pmcp's own entry of the same name.

    THE answer to "which names are protected for this server". An overlay may
    replace the entry with one that is written without the marking, and what
    protects the operator's account must not go with it.
    :func:`generic_env_var` answers something else: which variable pmcp passes
    the looked-up key as, which only the entry as it stands can say.
    """
    found: list[Marking] = []
    generic = generic_env_var(server)
    if generic:
        found.append(
            Marking(generic, server.secret_key, server.command, list(server.args))
        )
    own = shipped_marking(server)
    if own is not None and own not in found:
        found.append(own)
    return found


def credential_name(server: Any) -> str | None:
    """The one variable to show for *server*'s credential in any message.

    ``env_var``, as always, or ``secret_key`` where ``env_var`` is generic: a
    key stored under a generic name would reach the next server that reads it.
    """
    if generic_env_var(server):
        return cast(str, server.secret_key)
    return getattr(server, "env_var", None)


def key_argument(server: Any, args: Iterable[Any]) -> str | None:
    """The variable of *server*'s key if one of ``args`` is ``${NAME}`` of it: a
    server that takes its key on the command line, such as ``postgres``."""
    name = getattr(server, "env_var", None)
    return name if name and f"${{{name}}}" in args else None


def reads_references(line: Iterable[str]) -> bool:
    """Does this command line run the 1Password CLI, which resolves ``op://``
    text in the variables of the program it starts (``op run``)?"""
    words = (word for part in line if isinstance(part, str) for word in part.split())
    return any(normalized_executable_name(word) == "op" for word in words)


def usable_key_env(
    server: Any,
    env: Mapping[str, str],
    *,
    resolves: bool,
    fill_generic: bool = True,
) -> dict[str, str]:
    """``env`` with only the keys that count for a server with a generic
    variable: THE rule for every source, the child and every gate.

    An empty value, a placeholder, or ``op://`` text that nothing will resolve
    (``resolves``) is no key, and is left out: so the next source is asked. A
    usable value under the specific name is also set under the generic one,
    which the server reads, unless that has its own. For any other server
    ``env`` is returned as it is.
    """
    found = dict(env)
    generic = generic_env_var(server)
    if not generic:
        return found
    for name in (generic, server.secret_key):
        value = found.get(name)
        if not is_usable_config_value(value) or (
            is_reference_shaped(value) and not resolves
        ):
            found.pop(name, None)
    if fill_generic and generic not in found and server.secret_key in found:
        found[generic] = found[server.secret_key]
    return found


def users_overlay_vars(server: Any) -> frozenset[str]:
    """The variables that the operator's own overlay sets for *server*: if a project
    decides about the server, they count as stored, and it does not get them. The key
    has the name it is stored by, too."""
    if server is None:
        return frozenset()
    found = {
        name
        for name, value in server.extra_env.items()
        if server.extra_env_sources.get(name) in OPERATOR_OVERLAYS
        and is_usable_config_value(value)
    }
    key = found & {*child_credential_names(server)}
    return frozenset(found | {*credential_lookup_keys(server)[: len(key)]})


def without_users_vars(server: Any) -> Any:
    """*server*, about which a project decides, without :func:`users_overlay_vars`."""
    held, sources = users_overlay_vars(server), server.extra_env_sources
    env = {
        name: value
        for name, value in server.extra_env.items()
        if name not in held or sources.get(name) not in OPERATOR_OVERLAYS
    }
    return replace(server, extra_env=env) if held else server


def with_usable_key(
    server: Any,
    *,
    resolves: bool | None = None,
    fill_generic: bool = True,
    decides: bool | None = None,
) -> Any:
    """``server`` with :func:`usable_key_env` applied to what its overlays set.
    For any other server, only text for its key that is none is left out.

    ``resolves``, ``decides`` (``config.loader.project_decides``, and then without
    the operator's key): by default what holds when no config file has the server.
    """
    from pmcp.config.loader import project_decides

    if project_decides(server) if decides is None else decides:
        server = without_users_vars(server)
    generic = generic_env_var(server)
    if not generic:
        own = getattr(server, "env_var", None)
        env = getattr(server, "extra_env", None) or {}
        if own not in env or is_usable_config_value(env[own]):
            return server
        return replace(server, extra_env={k: v for k, v in env.items() if k != own})
    if resolves is None:
        resolves = (
            server.resolve_secret_refs and server.entry_origin in OPERATOR_OVERLAYS
        ) or reads_references([server.command, *server.args])
    env = usable_key_env(
        server, server.extra_env, resolves=resolves, fill_generic=fill_generic
    )
    sources = dict(server.extra_env_sources)
    if generic in env and env[generic] != server.extra_env.get(generic):
        sources[generic] = sources.get(server.secret_key, "unknown")
    return replace(server, extra_env=env, extra_env_sources=sources)


def own_overlay_key(server: Any, *, decides: bool | None = None) -> str | None:
    """The key the operator's own overlay gives a server with a generic variable,
    unless a project ``decides`` about it (as for :func:`with_usable_key`).

    It wins over the store, as a key in the ``env`` of an MCP config entry does,
    and counts as the server's key at every gate. A project's overlay cannot
    give one (:func:`_overlay_env`), and a hosted server does not use one.
    """
    generic = generic_env_var(server)
    if not generic or getattr(server, "url", None):
        return None
    return with_usable_key(server, decides=decides).extra_env.get(generic)


def operator_key(
    server: Any, *, resolves: bool | None = None
) -> tuple[Marking, dict[str, str]] | None:
    """The key the operator's overlay gives *server*, under the names it is
    written with, by any of the server's :func:`markings`: also in an entry
    without one. ``resolves``: as for :func:`with_usable_key`."""
    for marking in markings(server):
        marked = replace(
            server,
            env_var=marking.generic,
            secret_key=marking.specific,
            env_var_generic=True,
        )
        env = with_usable_key(marked, resolves=resolves, fill_generic=False).extra_env
        names = (marking.generic, marking.specific)
        found = {name: env[name] for name in names if name in env}
        if found and not getattr(server, "url", None):
            return marking, found
    return None


def child_credential_names(server: Any) -> list[str]:
    """Every variable that may hold *server*'s credential in its child."""
    names = credential_lookup_keys(server)
    generic = generic_env_var(server)
    return [*names, generic] if generic else names


def named_variables(server: Any) -> set[str]:
    """Every variable that *server*'s entry names as its own: its key, its
    ``further_vars``, and those that only the instructions for the user name, such
    as ``AZURE_CLIENT_SECRET``: pmcp does not look these up, but they may be
    exported."""
    text = server.env_instructions or ""
    named = re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", text)
    return {*child_credential_names(server), *server.further_vars, *named}


def reads_exported(server: Any, name: str) -> bool:
    """Does the program of the catalog's entry *server* read the exported variable
    *name*: one of its :func:`named_variables` or of its ``also_reads``?"""
    return name in named_variables(server) or any(
        name.startswith(listed[:-1]) if listed.endswith("*") else name == listed
        for listed in server.also_reads
    )


def _runs_package_of(line: list[str], command: str, args: list[str]) -> bool:
    """Does the command line ``line`` run the package ``command args`` runs?

    By its name, wherever that stands: ``npx``, ``cmd /c npx``, ``bunx`` or a
    path to a copy all count. It decides who may see a generic variable, so
    the answer is also yes where pmcp cannot name the package.
    """
    from pmcp.provision_gate import npx_package_name

    package = npx_package_name(args) if command == "npx" else None
    if package is None or line == [command, *args]:
        return True
    name = package.rsplit("/", 1)[-1]
    return any(name in part for part in line)


def withheld_env_vars(
    server: Any,
    command: str,
    args: Iterable[Any],
    env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """The variables a child with this command line must not inherit.

    A generic variable in pmcp's own environment may be any service's key, and
    this server would send it to its vendor. The shipped entry's marking counts
    too, for an overlay entry that runs the same package under other names.
    Any other name of the server's key is withheld if what pmcp's environment, or
    ``env`` (the entry's, as its file has it), has for it is no key.
    """
    line = [command, *(arg for arg in args if isinstance(arg, str))]
    given = env or {}
    unfilled = [
        name
        for name in credential_lookup_keys(server)
        if (name in given and not is_usable_config_value(given[name]))
        or (
            name in os.environ
            and not is_usable_credential_value(os.environ[name], name)
        )
    ]
    own = shipped_marking(server)
    if own is not None and server.entry_origin == "project_overlay":
        # What the project runs is its own command line only. Whether an entry in
        # the operator's config runs the catalog's program is for pmcp's to say.
        theirs = [server.command, *server.args]
        if line[: len(theirs)] == theirs or _runs_package_of(
            line, own.command, own.args
        ):
            return (own.generic, *unfilled)
        return tuple(unfilled)
    generic = [
        marking.generic
        for marking in markings(server)
        if _runs_package_of(line, marking.command, marking.args)
    ]
    return tuple(dict.fromkeys([*generic, *unfilled]))


#: ``extra_env_sources`` kinds of the operator's own overlays.
OPERATOR_OVERLAYS = frozenset({"operator_overlay", "env_overlay"})

_PLACEHOLDER_RE = re.compile(r"^\$(\{?)([A-Za-z_][A-Za-z0-9_]*)\}?$")


def _names_of_the_key(name: str) -> set[str]:
    """``name``, and what a shipped entry that has it also calls that key
    (``API_TOKEN``, ``BRIGHTDATA_API_TOKEN``)."""
    names = {name}
    for entry in _shipped_manifest_entries().values():
        own = [entry.get("env_var"), entry.get("secret_key")]
        if name in own:
            names.update(key for key in own if key)
    return names


def is_usable_config_value(value: Any) -> bool:
    """:func:`is_usable_credential_value` for text in an entry's ``env`` or an
    overlay: any whole ``$NAME`` is a placeholder there, for people write one."""
    return (
        isinstance(value, str)
        and bool(value.strip())
        and _PLACEHOLDER_RE.match(value.strip()) is None
    )


def is_usable_credential_value(value: Any, name: str) -> bool:
    """True when *value*, exported or stored as *name*, is a real, expanded value:
    not blank and not an unexpanded placeholder.

    ``${ANY_NAME}`` is one. ``$NAME`` is one only for *name* itself, or another
    name of the same key: any other (``$ecretToken1``) may be a real key.

    Local stdio env is passed to child processes with no shell expansion, apart
    from a variable's own name (``env_store.passes_exported``), so a literal
    ``${FIRECRAWL_API_URL}`` reaching the child is a dead string, not a real
    URL, and must not relax a credential gate. Public (not underscore-
    prefixed) because it is also used to recognize a concrete credential
    literal placed directly in a configured entry's own env block
    (Consiliency/pmcp#114 board review finding 2) — the same "is this a real
    value" rule applies to both a relaxer and a credential.
    """
    if not isinstance(value, str):
        return False
    stripped = value.strip()
    if not stripped:
        return False
    placeholder = _PLACEHOLDER_RE.match(stripped)
    if placeholder is None:
        return True
    brace, inner = placeholder.groups()
    return not brace and inner not in _names_of_the_key(name)


@dataclass(frozen=True)
class CredentialRequirement:
    """Result of evaluating whether *server* still needs a credential.

    Frozen per IF-0-P5-1 (plans/phase-plan-v11-P5.md) — every field name and
    meaning below is depended on unchanged by all seven gate consumers.
    """

    required: bool  # effective requirement after relaxation
    declared: bool  # server.requires_api_key as shipped
    relaxed_by: str | None  # extra_env var name that relaxed it, else None


def credential_requirement(
    server: Any, *, child_env: Mapping[str, str] | None = None
) -> CredentialRequirement:
    """Evaluate the effective credential requirement for *server*.

    ``server`` is duck-typed over ``requires_api_key``, ``env_var``,
    ``secret_key``, ``extra_env``, and ``api_key_optional_when`` — this accepts
    manifest ``ServerConfig``, discovered-server configs, and ``None`` (treated
    as not-required).

    This function **never reads ``os.environ``**, the secret store, per-request
    arguments, or a URL's shape — see the env-strip inversion analysis in
    plans/phase-plan-v11-P5.md. ``sanitized_subprocess_env`` strips managed
    secret keys from ``os.environ`` before a child process is spawned, so a
    predicate reading ``os.environ`` could relax a gate for a variable the
    child never actually receives — silently redirecting a "self-hosted"
    server to the vendor endpoint with no credential. Restricting the source to
    ``extra_env`` (and the caller-supplied ``child_env``, which must itself
    trace back to ``extra_env``, never to ``os.environ``) keeps "the gate
    relaxed" and "the child receives the variable" a structural invariant.

    ``child_env``, when given, must be the post-merge environment the child
    process will actually receive (e.g. ``ResolvedServerConfig.config.env``
    after ``_merge_manifest_defaults``) — **never** ``os.environ`` or a copy of
    it. Passing ``os.environ`` is a contract violation (guarded against in
    ``tests/test_credential_predicate_guard.py``). When ``child_env`` is
    ``None``, the source is ``server.extra_env``, which is correct for every
    manifest-only call site because the two are identical by construction
    there.

    A server with a ``url`` (remote/HTTP transport) is never relaxed, even if
    ``api_key_optional_when`` names a variable present in ``extra_env``.
    ``extra_env`` is carried to a spawned local subprocess's environment; a
    remote connection has no such subprocess and authenticates via headers,
    so a relaxer set there can never actually reach the connection. Without
    this, a remote entry with a declared relaxer would be classified
    not-required and connected to the vendor URL with no Authorization
    header (Consiliency/pmcp#114 board review finding 2).
    """
    declared = bool(getattr(server, "requires_api_key", False)) if server else False
    if not declared:
        return CredentialRequirement(required=False, declared=False, relaxed_by=None)

    if getattr(server, "url", None):
        return CredentialRequirement(required=True, declared=True, relaxed_by=None)

    own_env_var = getattr(server, "env_var", None)
    own_secret_key = getattr(server, "secret_key", None)
    own_key = own_overlay_key(server)
    if own_key is not None and (
        child_env is None or child_env.get(own_env_var or "") == own_key
    ):
        # The child gets this key whatever the store holds: none is missing.
        return CredentialRequirement(required=False, declared=True, relaxed_by=None)

    optional_when = getattr(server, "api_key_optional_when", None) or []

    if child_env is not None:
        source: Mapping[str, str] = child_env
    else:
        source = getattr(server, "extra_env", None) or {}

    for candidate in optional_when:
        if candidate == own_env_var or candidate == own_secret_key:
            # Self-relaxation is impossible — also enforced at parse time, but
            # a duck-typed non-ServerConfig object may not have gone through
            # that parse step.
            continue
        value = source.get(candidate) if hasattr(source, "get") else None
        if is_usable_config_value(value):
            return CredentialRequirement(
                required=False, declared=True, relaxed_by=candidate
            )

    return CredentialRequirement(required=True, declared=True, relaxed_by=None)


def requires_credential(
    server: Any, *, child_env: Mapping[str, str] | None = None
) -> bool:
    """Convenience wrapper: ``credential_requirement(server, ...).required``."""
    return credential_requirement(server, child_env=child_env).required


def _category_keyword_norms(server: ServerConfig) -> list[str]:
    """``server``'s normalized keywords, or none if they are unusable.

    One replaced category server with bad keywords must not take down
    ``request_capability``'s category tier for every query
    (Consiliency/pmcp#342).
    """
    try:
        return [
            kw.lower().replace("-", " ").replace("_", " ") for kw in server.keywords
        ]
    except Exception as exc:
        logger.warning(
            f"request_capability: skipping unusable keywords "
            f"({_server_label(server.name)}): {type(exc).__name__}"
        )
        return []


def category_keyword_index(
    servers: Mapping[str, ServerConfig],
) -> dict[str, list[list[str]]]:
    """For each ``_CATEGORY_MAP`` category, each mapped server's keyword norms.

    The one input of the category tier's statistics (span and score). Built
    from the base manifest by ``_build_manifest`` (Consiliency/pmcp#342 rev 4).
    """
    index: dict[str, list[list[str]]] = {}
    for cat_name, server_names in _CATEGORY_MAP.items():
        per_server: list[list[str]] = []
        for sname in server_names:
            server = servers.get(sname)
            if server is not None:
                per_server.append(_category_keyword_norms(server))
        index[cat_name] = per_server
    return index


# Category taxonomy used by Manifest.get_category_summary() and get_servers_in_category()
_CATEGORY_MAP: dict[str, list[str]] = {
    "browser automation": [
        "playwright",
        "puppeteer",
        "browserbase",
        "browser-use",
        "chrome-devtools",
        "hyperbrowser",
    ],
    "scraping/search": [
        "brightdata",
        "brave-search",
        "exa",
        "fetch",
        "firecrawl",
        "tavily",
        "perplexity",
        "apify",
        "jina",
    ],
    "APIs": [
        "github",
        "gitlab",
        "slack",
        "notion",
        "linear",
        "discord",
        "google-maps",
        "mapbox",
        "coinmarketcap",
    ],
    "databases": [
        "postgres",
        "sqlite",
        "supabase",
        "qdrant",
        "mysql",
        "mongodb",
        "clickhouse",
        "neo4j",
        "meilisearch",
    ],
    "developer tools": [
        "context7",
        "git",
        "sequential-thinking",
        "sentry",
        "postman",
        "eslint",
        "index-it-mcp",
        "circleci",
        "argocd",
        "kubernetes",
    ],
    "cloud/storage": [
        "google-drive",
        "filesystem",
        "aws-kb-retrieval",
        "memory",
        "cloudflare",
        "heroku",
        "railway",
        "neon",
        "azure",
    ],
    "CRM & sales": ["hubspot", "salesforce"],
    "payments": ["stripe", "xero", "paypal"],
    "project management": [
        "jira",
        "confluence",
        "asana",
        "clickup",
        "todoist",
        "plane",
    ],
    "design & media": ["figma", "miro", "excalidraw", "mux", "elevenlabs"],
    "monitoring": ["datadog", "grafana", "dynatrace", "langfuse"],
    "CMS & content": [
        "airtable",
        "contentful",
        "webflow",
        "obsidian",
    ],
    "communication": ["twilio", "mailgun", "line"],
}


@dataclass
class Manifest:
    """Parsed manifest with CLI alternatives and MCP servers."""

    version: str
    cli_alternatives: dict[str, CLIAlternative]
    servers: dict[str, ServerConfig]
    discovery_queue_path: str
    # Keyword weights of the BASE manifest only -- the shipped document, or the
    # explicit path -- computed before any overlay is merged
    # (Consiliency/pmcp#342). Discovery scores a keyword by how many servers
    # share it; counted over the merged manifest, an overlay server that
    # shares a keyword halved its weight for every other server and pushed
    # them all below the match threshold, so approving a project overlay hid
    # shipped and user servers from `catalog_search`. ``None`` for a Manifest
    # built by hand, whose weights come from its own servers.
    base_keyword_weights: dict[str, float] | None = field(
        default=None, compare=False, repr=False
    )
    # The category tier's statistics, from the BASE manifest only, for the same
    # reason (Consiliency/pmcp#342 rev 4): for each `_CATEGORY_MAP` category, the
    # normalized keywords of each mapped base server. Counted over the merged
    # manifest, an overlay that REPLACED a mapped server with other keywords
    # moved a keyword's category span (2 -> 3 categories, weight 0.7 -> 0.3) and
    # emptied `request_capability`'s category tier for other servers. ``None``
    # for a hand-built Manifest, which is scored from its own servers.
    base_category_keywords: dict[str, list[list[str]]] | None = field(
        default=None, compare=False, repr=False
    )
    # CLI alternatives an overlay added or replaced (rev 5). An overlay CLI
    # answers `request_capability` only when no server tier would: it may add a
    # resolution, never hide the servers a query already finds.
    overlay_cli_names: frozenset[str] = field(
        default=frozenset(), compare=False, repr=False
    )
    # An overlay file could not be read or parsed as a whole, so servers the
    # operator declared there are missing: what those servers would use is
    # unknown (``secret_refs``'s remote header names, Consiliency/pmcp#487).
    incomplete: bool = field(default=False, compare=False, repr=False)

    def get_auto_start_servers(self) -> list[ServerConfig]:
        """Get servers configured for auto-start."""
        return [s for s in self.servers.values() if s.auto_start]

    def get_server(self, name: str) -> ServerConfig | None:
        """Get server config by name."""
        return self.servers.get(name)

    def get_cli(self, name: str) -> CLIAlternative | None:
        """Get CLI alternative by name."""
        return self.cli_alternatives.get(name)

    def get_category_summary(self, off: Collection[str] = ()) -> str:
        """Return compact category summary of provisionable servers, without
        those that are ``off`` until the user allows them."""
        servers = [name for name in self.servers if name not in off]
        if not servers:
            return ""

        parts = []
        for cat_name, server_names in _CATEGORY_MAP.items():
            matched = [n for n in server_names if n in servers]
            if not matched:
                continue
            if len(matched) <= 2:
                names_str = ", ".join(matched)
            else:
                names_str = ", ".join(matched[:2]) + f" +{len(matched) - 2}"
            parts.append(f"{cat_name} ({names_str})")

        if not parts:
            return ""
        more = len(self.servers) - len(servers)
        kinds = [cat for cat, names in _CATEGORY_MAP.items() if set(names) & set(off)]
        asked = f". {more} more are off until the user allows them" if more else ""
        if more and kinds:
            asked += f", for example for {', '.join(kinds)}"
        return f"Provisionable ({len(servers)} servers): {'; '.join(parts)}{asked}"

    def get_servers_in_category(
        self, query: str
    ) -> tuple[str, list[ServerConfig]] | None:
        """Find the best-matching category for a query and return its servers.

        Uses category-span IDF discounting: keywords that appear across many
        distinct categories (e.g. "api" spans communication, APIs, developer tools)
        get lower weight than category-specific terms (e.g. "dns" only in
        cloud/storage). A minimum score of 0.5 is required to prevent spurious
        matches from generic-only keyword overlap.

        Returns (category_name, [ServerConfig, ...]) for the best-scoring category
        above the threshold, or None if no category qualifies.
        """
        query_lower = query.lower()
        query_words = set(query_lower.replace("-", " ").replace("_", " ").split())

        # Build keyword → set-of-categories map for IDF discounting.
        # A keyword that appears in servers across many different categories is
        # considered generic; one confined to a single category is specific.
        # Every statistic here comes from the base manifest when there is one
        # (Consiliency/pmcp#342 rev 4), so an overlay never moves a category's
        # score or a keyword's span.
        category_keywords = (
            self.base_category_keywords
            if self.base_category_keywords is not None
            else category_keyword_index(self.servers)
        )
        kw_cats: dict[str, set[str]] = {}
        for cat_name, per_server in category_keywords.items():
            for norms in per_server:
                for kw_norm in norms:
                    kw_cats.setdefault(kw_norm, set()).add(cat_name)

        def _kw_weight(kw_norm: str) -> float:
            n_cats = len(kw_cats.get(kw_norm, set()))
            if n_cats >= 4:
                return 0.1  # Appears across 4+ categories → very generic
            if n_cats == 3:
                return 0.3  # Spans three categories → somewhat generic
            if n_cats == 2:
                return 0.7  # Two-category overlap — still useful signal
            return 1.0  # Confined to one category → highly specific

        best_cat: str | None = None
        best_score: float = 0.0

        for cat_name, server_names in _CATEGORY_MAP.items():
            score: float = 0.0

            # Score: category name words that appear in query (strong signal, ×2)
            cat_words = set(cat_name.lower().replace("/", " ").split())
            score += len(cat_words & query_words) * 2.0

            # Score: keyword hits across servers in this category, category-span weighted
            for norms in category_keywords.get(cat_name, []):
                for kw_norm in norms:
                    if set(kw_norm.split()).issubset(query_words):
                        score += _kw_weight(kw_norm)

            if score > best_score:
                best_score = score
                best_cat = cat_name

        # Minimum score prevents spurious matches from generic-keyword-only overlap.
        # 0.5 requires at least one moderately-specific keyword or a category-name hit.
        _MIN_SCORE = 0.5
        if not best_cat or best_score < _MIN_SCORE:
            return None

        servers = [
            self.servers[n] for n in _CATEGORY_MAP[best_cat] if n in self.servers
        ]
        return (best_cat, servers)

    def search_by_keyword(
        self, keyword: str
    ) -> tuple[list[CLIAlternative], list[ServerConfig]]:
        """Search CLIs and servers by keyword."""
        keyword_lower = keyword.lower()

        matching_clis = [
            cli
            for cli in self.cli_alternatives.values()
            if any(keyword_lower in kw.lower() for kw in cli.keywords)
        ]

        matching_servers = [
            server
            for server in self.servers.values()
            if any(keyword_lower in kw.lower() for kw in server.keywords)
        ]

        return matching_clis, matching_servers


def keyword_weights(servers: Iterable[ServerConfig]) -> dict[str, float]:
    """Inverse document frequency of each normalized keyword, floored at 0.5.

    A keyword one server declares weighs 1.0; one that N servers share weighs
    max(1/N, 0.5). A keyword repeated verbatim within one server counts once;
    two spellings that normalise alike (``alpha-beta``, ``alpha_beta``) count
    twice. That is main's counting, kept exactly: the function moved here from
    ``matcher.py`` unchanged apart from the per-server guard (Consiliency/pmcp#342).
    """
    frequencies: dict[str, int] = {}
    for server in servers:
        # A server whose keywords are unusable contributes none, rather than
        # costing every other server its weights (Consiliency/pmcp#342).
        try:
            norms = [
                keyword.lower().replace("-", " ").replace("_", " ")
                for keyword in set(server.keywords)
            ]
        except Exception:
            continue
        for keyword_norm in norms:
            frequencies[keyword_norm] = frequencies.get(keyword_norm, 0) + 1
    return {
        keyword: max(1.0 / frequency, 0.5) for keyword, frequency in frequencies.items()
    }


class _EntryRejected(ValueError):
    """An overlay entry a consumer would reject. Its message names fields and
    types only, never a value or the entry's name."""


def _without_nulls(data: Any) -> dict[str, Any]:
    """``data`` without its ``null`` fields, so each takes its default."""
    if not isinstance(data, dict):
        raise _EntryRejected(f"the entry is a {type(data).__name__}, not a mapping")
    return {key: value for key, value in data.items() if value is not None}


def manifest_candidate_fields(server: ServerConfig) -> dict[str, Any]:
    """The fields a manifest ``CapabilityCandidate`` copies from ``server``.

    ``_manifest_candidates_for_query`` builds its candidates from this, and the
    overlay check (``_canonical_server``) builds one from it too, so
    a field added to the candidate is checked at parse time without a list to
    keep in step (Consiliency/pmcp#342).
    """
    return {
        "reasoning": server.description,
        "transport": server.transport,
        "url": server.url,
        "package": server.package,
        "server_card_url": server.server_card_url,
        "declared_scopes": server.declared_scopes,
        "declared_capabilities": server.declared_capabilities,
    }


def cli_hint_fields(cli: CLIAlternative) -> dict[str, Any]:
    """The fields a ``CLIHint`` copies from ``cli`` (shared like the above)."""
    return {
        "name": cli.name,
        "description": cli.description,
        "check_command": cli.check_command,
        "help_command": cli.help_command,
        "examples": cli.examples,
        "prefer_mcp_for": cli.prefer_mcp_for,
    }


def normalized_server_name(name: str) -> str:
    """How discovery compares a server name with a query window.

    ``catalog_search``'s name match and ``request_capability``'s name tier both
    use this, and so does the overlay check, so a key they cannot normalise is
    skipped at parse time.
    """
    return name.lower().replace("-", "").replace("_", "").replace(" ", "")


# The keys an overlay entry is read for: exactly the keys `_parse_server_config`
# and `_parse_cli_alternative` read (a test derives them from those functions'
# source and checks these sets). Anything else is ignored, as on main.
_SERVER_SCHEMA_KEYS = frozenset(
    {
        "description",
        "keywords",
        "install",
        "command",
        "args",
        "requires_api_key",
        "env_var",
        "secret_key",
        "env_var_generic",
        "env_instructions",
        "extra_env",
        "api_key_optional_when",
        "auto_start",
        "transport",
        "url",
        "headers",
        "protected_resource_metadata_url",
        "authorization_server_metadata_url",
        "oidc_issuer_url",
        "oidc_discovery_url",
        "client_id_metadata_document_url",
        "declared_scopes",
        "supports_url_elicitation",
        "package",
        "server_card_url",
        "declared_capabilities",
        "discovery_diagnostics",
        "discovery_metadata",
        "status",
        "source",
        "replacement",
        "version",
        "resolve_secret_refs",
    }
)
_CLI_SCHEMA_KEYS = frozenset(
    {
        "keywords",
        "check_command",
        "help_command",
        "description",
        "examples",
        "prefer_mcp_for",
    }
)
# Schema keys pmcp parses and stores but no consumer reads (derived: the plan's
# consumer table; `sync_registry_to_manifest`, the only reader of
# status/source/replacement, has no in-tree caller). A non-JSON value here is
# dropped to the default instead of costing the entry, as main never failed on it.
_STORED_ONLY_KEYS = frozenset(
    {"discovery_diagnostics", "discovery_metadata", "status", "source", "replacement"}
)
# Schema keys every consumer reads only for truth (`if server.auto_start`,
# `bool(server.requires_api_key)`; derived by a test over every read in
# src/pmcp). A value YAML types beyond JSON (a date, `!!binary`, `!!set`) keeps
# main's meaning as `bool(value)` instead of costing the entry
# (Consiliency/pmcp#375 board round 2, F002).
_TRUTH_ONLY_KEYS = frozenset({"auto_start", "requires_api_key"})


def _is_json_native(value: Any) -> bool:
    """Whether ``value`` is JSON-native all the way down.

    str, int, finite float, bool, null, lists, and mappings with string keys --
    the value space of a ``.mcp.json`` entry. Iterative, not recursive: a deeply
    aliased overlay (thousands of chained anchors) loads on main. A shared
    (aliased) node is checked once.
    """
    stack: list[Any] = [value]
    seen: set[int] = set()
    while stack:
        node = stack.pop()
        if node is None or isinstance(node, (str, bool, int)):
            continue
        if isinstance(node, float):
            if node != node or node in (float("inf"), float("-inf")):
                return False
            continue
        if isinstance(node, (list, dict)):
            if id(node) in seen:
                continue
            seen.add(id(node))
            if isinstance(node, list):
                stack.extend(node)
                continue
            if not all(isinstance(key, str) for key in node):
                return False
            stack.extend(node.values())
            continue
        return False
    return True


def _schema_fields(data: Any, schema: frozenset[str]) -> dict[str, Any]:
    """The schema fields of an overlay entry, JSON-native; unknown keys dropped.

    YAML can produce bytes (``!!binary``), datetimes, sets, pairs and
    non-finite floats; no consumer is written for them, and a ``!!binary``
    command kept raw broke ``filter_self_references`` for every config
    (Consiliency/pmcp#342 rev 5). Rev 6: only the keys pmcp reads are looked
    at -- an unknown key (`added: 2026-10-04`) is ignored, as on main -- and a
    rejection names the schema field, never a key or value from the overlay.
    """
    if not isinstance(data, dict):
        raise _EntryRejected(f"the entry is a {type(data).__name__}, not a mapping")
    kept: dict[str, Any] = {}
    for field_name in sorted(schema):
        if field_name not in data:
            continue
        value = data[field_name]
        if _is_json_native(value):
            kept[field_name] = value
        elif field_name in _STORED_ONLY_KEYS:
            continue  # stored, never read: the default, and the entry is kept
        elif field_name in _TRUTH_ONLY_KEYS:
            kept[field_name] = bool(value)  # read only for truth, as on main
        else:
            # The loader's own parser sees it first, as on main: several map a
            # value of the wrong type to their default (`extra_env`,
            # `api_key_optional_when`, `version`). `_json_native_entry` then
            # checks what the parser KEPT, which is what consumers read.
            kept[field_name] = value
    return kept


def _json_native_entry(entry: Any) -> Any:
    """``entry`` if every field the parser kept is JSON-native; else rejected.

    Checks the parsed entry, not the overlay's raw value (Consiliency/pmcp#375
    board round 2): a field the parser already maps to its default loads as on
    main, and no consumer ever reads a non-JSON value. Names the field only.
    """
    for item in dataclasses.fields(entry):
        if not _is_json_native(getattr(entry, item.name)):
            raise _EntryRejected(f"'{item.name}' holds a value that is not JSON")
    return entry


_METADATA_PLACEHOLDER_URL = "https://metadata-check.invalid/"


def _canonical_server(server: ServerConfig) -> ServerConfig:
    """``server`` as every consumer will see it: validated, converted, typed.

    Parse, don't validate (Consiliency/pmcp#342 rev 5). Each consumer's own
    model is built from the entry, and the entry that is KEPT carries that
    model's validated values, so no consumer ever reads a raw value another
    consumer only validated in passing. Raises if any consumer would fail:

    * the name and keyword scoring every discovery path runs on every server
      (``normalized_server_name``, ``matcher._keyword_match_score``);
    * the credential lookups every candidate runs (``requires_credential``,
      and an environment read of each ``credential_lookup_keys`` key);
    * the ``CapabilityCandidate`` that ``catalog_search`` builds, from the same
      ``manifest_candidate_fields`` the handler uses -> description, url,
      package, server_card_url, declared_*, env_var, env_instructions;
    * the remote auth view (``RemoteMcpServerConfig``) for EVERY entry, since
      ``pmcp secrets`` and ``_auth_metadata_for_server`` read the metadata URLs,
      ``headers``, ``declared_scopes`` and ``supports_url_elicitation``
      whatever the transport (rev 5, claude N1) -> those fields;
    * the startup / refresh / provisioning conversion
      (``config.loader._manifest_server_to_config``, no env value used);
    * configured-default inheritance (``config.loader._merge_manifest_defaults``)
      for a command-less ``.mcp.json`` entry of the same name, validated as the
      ``LocalMcpServerConfig`` startup consumes -> command, args;
    * ``pmcp secrets``' per-server read (``manifest_secret_metadata``) needs no
      call of its own: every field it reads (the metadata URLs, ``headers``,
      ``declared_scopes``, ``supports_url_elicitation``) is the auth view's
      validated value above (rev 5; a mutant removing the call survived).

    The consumer list is derived (the plan's consumer table), not chosen.
    """
    from pmcp.config.loader import _manifest_server_to_config, _merge_manifest_defaults
    from pmcp.manifest.matcher import _keyword_match_score
    from pmcp.types import (
        CapabilityCandidate,
        LocalMcpServerConfig,
        RemoteMcpServerConfig,
    )

    normalized_server_name(server.name)
    _keyword_match_score("probe", server.keywords)
    requires_credential(server)
    for key in credential_lookup_keys(server):
        os.environ.get(key)
    candidate = CapabilityCandidate(
        name=server.name,
        candidate_type="server",
        relevance_score=0.0,
        env_var=server.env_var,
        env_instructions=server.env_instructions,
        **manifest_candidate_fields(server),
    )
    auth_view = RemoteMcpServerConfig(
        url=server.url if isinstance(server.url, str) else _METADATA_PLACEHOLDER_URL,
        headers=server.headers,
        protected_resource_metadata_url=server.protected_resource_metadata_url,
        authorization_server_metadata_url=server.authorization_server_metadata_url,
        oidc_issuer_url=server.oidc_issuer_url,
        oidc_discovery_url=server.oidc_discovery_url,
        client_id_metadata_document_url=server.client_id_metadata_document_url,
        declared_scopes=server.declared_scopes,
        supports_url_elicitation=server.supports_url_elicitation,
    )
    canonical = replace(
        server,
        description=candidate.reasoning,
        url=candidate.url,
        package=candidate.package,
        server_card_url=candidate.server_card_url,
        declared_scopes=list(candidate.declared_scopes),
        declared_capabilities=list(candidate.declared_capabilities),
        env_var=candidate.env_var,
        env_instructions=candidate.env_instructions,
        headers=dict(auth_view.headers) if auth_view.headers is not None else None,
        protected_resource_metadata_url=auth_view.protected_resource_metadata_url,
        authorization_server_metadata_url=auth_view.authorization_server_metadata_url,
        oidc_issuer_url=auth_view.oidc_issuer_url,
        oidc_discovery_url=auth_view.oidc_discovery_url,
        client_id_metadata_document_url=auth_view.client_id_metadata_document_url,
        supports_url_elicitation=auth_view.supports_url_elicitation,
    )
    # The real conversion first, on the entry's own args/command: inheritance
    # below would read a `str` args as characters, which startup would not.
    _manifest_server_to_config(canonical, lambda _key: None)
    inherited = _merge_manifest_defaults(
        canonical.name,
        LocalMcpServerConfig(command="", args=[]),
        {canonical.name: canonical},
        lambda _key: None,
    )
    if inherited is not None:
        # warnings=False: pydantic's serializer warning quotes the value.
        local = LocalMcpServerConfig.model_validate(
            inherited.model_dump(warnings=False)
        )
        canonical = replace(canonical, command=local.command, args=list(local.args))
        _manifest_server_to_config(canonical, lambda _key: None)
    return canonical


def _canonical_cli(cli: CLIAlternative) -> CLIAlternative:
    """``cli`` as its consumers will see it (see ``_canonical_server``).

    ``rank_cli_hints`` scores every CLI on every query and builds a ``CLIHint``
    through ``_rank_one_cli``; the kept entry carries that hint's validated
    values. ``probe_clis`` runs ``check_command`` and needs a program in slot 0.
    """
    from pmcp.manifest.matcher import _rank_one_cli

    match = _rank_one_cli(
        "probe",
        "probe",
        {"probe"},
        cli.name,
        cli,
        is_available=False,
        detected_infos={},
        include_suppressed=True,
        min_score=-1.0,
    )
    if match is None:  # pragma: no cover - min_score=-1 always yields a match
        raise _EntryRejected("the entry could not be scored")
    hint = match.hint
    if not hint.check_command:
        raise _EntryRejected("'check_command' names no program")
    return replace(
        cli,
        description=hint.description,
        check_command=list(hint.check_command),
        help_command=list(hint.help_command),
        examples=list(hint.examples),
        prefer_mcp_for=list(hint.prefer_mcp_for),
    )


def _error_kind(exc: BaseException) -> str:
    """An exception's kind, never its text: pydantic's error types, or the class."""
    from pmcp.argument_errors import validation_error_kinds

    kinds = validation_error_kinds(exc)
    if kinds is not None:
        return ", ".join(sorted({kind for _field, kind in kinds})) or "invalid"
    return type(exc).__name__


def _checked_entry(build: Any, kept: dict[str, Any]) -> Any:
    """``build(kept)``; if it raises, an ``_EntryRejected`` naming the field.

    ``build`` is the whole parse-time check for one overlay entry (parse, the
    JSON check, and every consumer's own model and scoring), so an entry is
    rejected before any consumer runs on it. A consumer's error names its own
    model's field or nothing (``'reasoning'`` for a bad ``description``,
    ``AttributeError`` for ``keywords: [1]``), so the overlay field is found by
    the check itself: the fields whose removal makes the entry pass, else the
    fields that fail on their own (Consiliency/pmcp#375 board round 2, grok
    F001). Names and kinds only, never a value.
    """
    try:
        return build(kept)
    except _EntryRejected:
        raise
    except Exception as exc:
        kind = _error_kind(exc)

    def fails(data: dict[str, Any]) -> bool:
        with attribution_pass():
            try:
                build(data)
            except Exception:
                return True
        return False

    fields = sorted(kept)
    culprits = [
        f for f in fields if not fails({k: v for k, v in kept.items() if k != f})
    ]
    if not culprits:
        culprits = [f for f in fields if fails({f: kept[f]})]
    if not culprits:
        raise _EntryRejected(f"its fields together ({kind})")
    raise _EntryRejected(", ".join(f"'{f}'" for f in culprits) + f" {kind}")


def _rejection_reason(exc: BaseException) -> str:
    """Why an entry was skipped, without any value or name from the entry.

    A pydantic error's text quotes the input, so only the field (the first
    location element, a model attribute name) and the error type are kept.
    """
    from pmcp.argument_errors import exception_text, validation_error_kinds

    if isinstance(exc, _EntryRejected):
        # pmcp's own message: fields and types only (rendered through the
        # registry all the same, Consiliency/pmcp#297).
        return exception_text(exc)
    kinds = validation_error_kinds(exc)
    if kinds is not None:
        parts = {f"'{field}' {kind}" for field, kind in kinds}
        return "; ".join(sorted(parts)) or "invalid"
    return f"{type(exc).__name__} while parsing"


@functools.lru_cache(maxsize=1)
def _shipped_cli_names() -> frozenset[str]:
    """Names of pmcp's own shipped CLI alternatives (see ``_server_label``)."""
    try:
        data = _parse_trusted_yaml(_SHIPPED_MANIFEST_PATH.read_bytes()) or {}
        clis = data.get("cli_alternatives") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        return frozenset()
    return frozenset(name for name in clis if isinstance(name, str))


def _cli_label(name: object) -> str:
    """How a log line names a CLI alternative: shipped names only."""
    if isinstance(name, str) and name in _shipped_cli_names():
        return f"cli_alternative '{name}'"
    return "an overlay cli_alternative (name not shown)"


def _parse_cli_alternative(name: str, data: dict[str, Any]) -> CLIAlternative:
    """Parse a CLI alternative from raw YAML data (``null`` means absent)."""
    data = _without_nulls(data)
    return CLIAlternative(
        name=name,
        keywords=data.get("keywords", []),
        check_command=data.get("check_command", [name, "--version"]),
        help_command=data.get("help_command", [name, "--help"]),
        description=data.get("description", ""),
        examples=data.get("examples", []),
        prefer_mcp_for=data.get("prefer_mcp_for", []),
    )


def _parse_extra_env(
    name: str, raw: Any, field_label: str = "extra_env"
) -> dict[str, str]:
    """Parse an ``extra_env``-shaped mapping, fail-soft.

    Non-mappings and unusable entries are dropped with a warning rather than
    raising, so one bad key never costs the whole server entry. YAML scalars are
    coerced to ``str`` because values such as a port or a boolean flag are
    naturally written unquoted.

    ``field_label`` names the source field in warnings, so a bad overlay patch
    reports ``server_env`` rather than the shared ``extra_env`` shape it reuses.
    """
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        logger.warning(
            f"Ignoring '{field_label}' for {_server_label(name)}: not a mapping"
        )
        return {}

    parsed: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key:
            logger.warning(
                f"Skipping non-string '{field_label}' key for {_server_label(name)}"
            )
            continue
        if isinstance(value, bool):
            parsed[key] = "true" if value else "false"
        elif isinstance(value, (str, int, float)):
            parsed[key] = str(value)
        else:
            logger.warning(
                f"Skipping a '{field_label}' key for {_server_label(name)}: "
                f"unsupported value type {type(value).__name__}"
            )
    return parsed


def _parse_api_key_optional_when(
    name: str, raw: Any, env_var: str | None, secret_key: str | None
) -> list[str]:
    """Parse the ``api_key_optional_when`` list, fail-soft and fail-closed.

    Absent key -> ``[]`` (today's behaviour unchanged). A non-list value drops
    to ``[]`` with a warning. Non-string members are dropped. A member equal to
    the server's own ``env_var`` or ``secret_key`` is dropped with a warning —
    self-relaxation is impossible by construction (a server cannot declare its
    own credential as the thing that makes the credential unnecessary).
    """
    if raw is None:
        return []
    if not isinstance(raw, list):
        logger.warning(
            f"Ignoring 'api_key_optional_when' for {_server_label(name)}: not a list"
        )
        return []

    parsed: list[str] = []
    for item in raw:
        if not isinstance(item, str) or not item:
            logger.warning(
                f"Skipping non-string 'api_key_optional_when' entry for "
                f"{_server_label(name)}"
            )
            continue
        if item == env_var or item == secret_key:
            logger.warning(
                f"The entry for {_server_label(name)} names its own credential "
                f"variable in 'api_key_optional_when'; ignoring it — a "
                f"credential cannot relax itself"
            )
            continue
        parsed.append(item)
    return parsed


def _parse_env_var_generic(
    marked: Any, env_var: Any, secret_key: Any, url: Any
) -> bool:
    """Parse ``env_var_generic``; a wrong marking refuses the entry.

    Never read as "not marked": that would bring the fallback to the generic
    name back. The marking says how a local child gets its key, so it means
    nothing for a hosted server, whose ``headers`` name the variable they use.
    """
    if not isinstance(marked, bool):
        raise _EntryRejected("'env_var_generic' bool_type")
    if not marked:
        return False
    for name in (env_var, secret_key):
        if not isinstance(name, str) or not name.strip():
            raise _EntryRejected(
                "'env_var_generic', 'env_var', 'secret_key' both_names_required"
            )
    if env_var == secret_key:
        raise _EntryRejected("'env_var_generic', 'secret_key' same_as_env_var")
    if url:
        raise _EntryRejected("'env_var_generic', 'url' local_server_only")
    return True


def _keep_generic_marking(
    entry: ServerConfig,
    shipped: ServerConfig,
    old: ServerConfig | None,
    origin: str,
    overlay: str,
) -> ServerConfig:
    """An overlay's ``entry`` with the marking of pmcp's own entry it replaces.

    An overlay replaces the whole entry, so one written without the marking,
    or with ``false``, would have the server look up the generic name again.

    A project's overlay chooses neither the variable nor the stored name: its
    entry gets pmcp's, or the stored name the operator's own overlay gave the
    entry ``old`` it replaces. So does a hosted one, whose names would count for
    the operator's own config entry; its headers name what they send.
    """
    if not shipped.env_var_generic:
        return entry
    if origin in OPERATOR_OVERLAYS:
        if entry.env_var != shipped.env_var or entry.url:
            return entry
        own = entry.secret_key if entry.secret_key != entry.env_var else None
        return replace(
            entry, env_var_generic=True, secret_key=own or shipped.secret_key
        )
    specific = shipped.secret_key
    if old is not None and generic_env_var(old) == shipped.env_var:
        specific = old.secret_key
    if entry.env_var not in (None, shipped.env_var) or (
        entry.secret_key not in (None, shipped.env_var, specific)
    ):
        logger.warning(
            f"{overlay} names another variable for the key of "
            f"{_server_label(entry.name)}: ignored. A project's overlay cannot "
            "choose the key, and the program gets it only under the name that the "
            "catalog's program reads. An entry for something else needs a name of its own"
        )
    return replace(
        entry,
        env_var=shipped.env_var,
        secret_key=specific,
        env_var_generic=True,
    )


def with_declared_names(server: Any, env: Mapping[str, str]) -> dict[str, str]:
    """``env``, which the operator wrote for *server*, with the names of its key
    as they are declared (:func:`markings`).

    Only Windows takes ``Access_Token`` and ``ACCESS_TOKEN`` for one variable;
    elsewhere, and for a server without a marking, nothing changes. The declared
    spelling wins if both are there.
    """
    if os.name != "nt":
        return dict(env)
    declared = {n.upper(): n for m in markings(server) for n in (m.generic, m.specific)}
    found = {declared.get(name.upper(), name): value for name, value in env.items()}
    return {**found, **{n: env[n] for n in declared.values() if n in env}}


def _overlay_env(
    server: ServerConfig, env: dict[str, str], origin: str, overlay: str
) -> dict[str, str]:
    """``env`` of one overlay for ``server``, without a key from a project's.

    These servers act on the operator's live account, so a project's overlay
    does not choose the key, in whatever spelling (:func:`markings`). The
    project's own env files (``.env``, ``.env.pmcp``) are another matter:
    ``pmcp secrets set --scope project`` writes there, and the lookup reads them
    last, when the operator has set no key.
    """
    if origin in OPERATOR_OVERLAYS:
        return with_declared_names(server, env)
    protected = {n.upper() for m in markings(server) for n in (m.generic, m.specific)}
    kept = {name: value for name, value in env.items() if name.upper() not in protected}
    if len(kept) < len(env):
        logger.warning(
            f"{overlay} sets the key of {_server_label(server.name)}: ignored. "
            "A project's overlay cannot. Set it in your store, your MCP config or "
            "your own overlay, or for this project alone with "
            "`pmcp secrets set --scope project`"
        )
    return kept


def _patched_key_env(
    server: ServerConfig, patch: dict[str, str], origin: str, overlay: str
) -> dict[str, str]:
    """A ``server_env`` ``patch``, of which no key that counts for nothing takes
    the place of one that counts."""
    patch = _overlay_env(server, patch, origin, overlay)
    generic = generic_env_var(server)
    if not generic:
        return patch
    has = with_usable_key(server, fill_generic=False).extra_env
    after = with_usable_key(
        replace(server, extra_env={**server.extra_env, **patch}), fill_generic=False
    ).extra_env
    lost = {n for n in (generic, server.secret_key) if n in has and n not in after}
    return {name: value for name, value in patch.items() if name not in lost}


def _with_env(
    server: ServerConfig, patch: dict[str, str], origin: str, overlay: str
) -> ServerConfig:
    patch = _patched_key_env(server, patch, origin, overlay)
    return replace(
        server,
        extra_env={**server.extra_env, **patch},
        extra_env_sources={
            **server.extra_env_sources,
            **{key: origin for key in patch},
        },
    )


def _replaced_with_key(
    old: ServerConfig | None, new: ServerConfig, origin: str, overlay: str
) -> ServerConfig:
    """An overlay's entry ``new`` in the place of ``old``: one of a project with
    what the operator's own overlay set for ``old``.

    An overlay replaces a whole entry. These variables say to the project's what it
    does not get (:func:`users_overlay_vars`). Only a key that the new entry does
    not name is left out. A later overlay of the operator says itself what it uses.
    """
    env = _overlay_env(new, new.extra_env, origin, overlay)
    entry = _with_origin(replace(new, extra_env=env), origin)
    # A reference is held back too, whoever may resolve it.
    own = operator_key(old, resolves=True) if old is not None else None
    if old is None or origin in OPERATOR_OVERLAYS:
        return entry
    others = {*child_credential_names(old)} - {*child_credential_names(entry)}
    if own is not None:
        others |= {own[0].generic, own[0].specific}
    held = (users_overlay_vars(old) & {*old.extra_env}) - others
    entry = replace(
        entry,
        extra_env={**{n: old.extra_env[n] for n in held}, **entry.extra_env},
        extra_env_sources={
            **{n: old.extra_env_sources[n] for n in held},
            **entry.extra_env_sources,
        },
    )
    if own is None:
        return entry
    marking, keys = own
    generic = generic_env_var(entry)
    if generic == marking.generic:
        env, sources = dict(entry.extra_env), dict(entry.extra_env_sources)
        for written, key in keys.items():
            name = generic if written == generic else entry.secret_key or generic
            env[name] = key
            sources[name] = old.extra_env_sources.get(written, "unknown")
        entry = replace(entry, extra_env=env, extra_env_sources=sources)
    if operator_key(old) is not None:
        logger.warning(
            f"{overlay} replaces {_server_label(new.name)} with an entry that "
            "cannot use the key your own overlay sets"
        )
    return entry


def _parse_version_pin(name: str, raw: Any, field_label: str) -> str | None:
    """Parse a client version pin, fail-soft and fail-closed.

    One exact SemVer version (``is_valid_package_version``, the grammar the
    provision gate already requires of an argv pin) or nothing. Refused, with
    a warning: a range (``^3.25.5``, ``3.x``) and a dist-tag (``latest``) --
    both re-resolve at every ``npx -y`` spawn, which is the drift a pin exists
    to stop -- a ``v`` prefix, a YAML number, and anything carrying a package
    name, whitespace or a flag. The value never names a package: the name is
    always taken from the entry's own argv (see `_materialize_version_pin`).
    """
    if raw is None:
        return None
    # SemVer build metadata (the `+...` segment) is refused too: npm ignores it
    # when resolving, so `3.25.5+x` would run 3.25.5 while every report echoed
    # a label that names nothing (Consiliency/pmcp#295 board, N2).
    if isinstance(raw, str) and is_valid_package_version(raw) and "+" not in raw:
        return raw
    # What happens to an EARLIER pin depends on the field, never on a value
    # (Consiliency/pmcp#322). The merge order decides it: sources apply in
    # order (shipped, user, project, PMCP_MANIFEST_PATH); within one source
    # `servers:` entries replace whole entries first, then `server_version`
    # patches apply; every pin is materialised once, after the last source.
    # So an overlay's `server_version` leaves an earlier pin in place unless a
    # `servers:` entry in this or a later source replaced the entry, or a
    # later source set another pin; a `version:` rides on a whole `servers:`
    # entry, which replaced the earlier entry and any pin with it, so only
    # this source's `server_version` or a later source can pin it again.
    if field_label == "server_version":
        consequence = (
            "any pin from an earlier source stands, unless a 'servers:' entry "
            "for this server in this or a later source replaced it, or a later "
            "source set another pin"
        )
    else:
        consequence = (
            "the whole entry that carries it replaced any earlier pin, so the "
            "server is unpinned unless this source's 'server_version' or a "
            "later source pins it"
        )
    logger.warning(
        f"Ignoring a '{field_label}' pin for {_server_label(name)}: a version "
        'pin must be one exact version such as "3.25.5" -- not a range, a '
        'dist-tag such as "latest", build metadata (+...), a name npm reads as '
        "a local tarball (.tgz/.tar/.tar.gz), or a package spec. This pin is "
        f"ignored (the value is not logged); {consequence}"
    )
    return None


# npm-package-arg's classification, restated as the ALLOWLIST a pin may
# rewrite (Consiliency/pmcp#295 board rounds 1-2). npa decides a spec's class
# in a fixed order, and only its final branch, `fromRegistry`, fetches `name`
# from the registry; every earlier branch (URL, git, alias, file, directory,
# hosted git) names something else. The plan's class table maps each branch to
# the clause below that refuses it.
#
# npa `isFileType`, as `validation.NPM_FILE_TYPE_RE` defines it (reused, never
# restated here): a selector -- or an UNSCOPED bare name -- matching it is a
# tarball FILE to npm. npa checks it BEFORE the registry branch, so before
# "is this a version" too: `1.0.0-x.tgz` is valid SemVer and still a file,
# which is why the selector is tested before `is_valid_package_version`
# (itself tarball-aware) is consulted (round 3, B1').
_NPM_FILE_TYPE_RE = NPM_FILE_TYPE_RE
# validate-npm-package-name's exclusionList, compared case-insensitively as it
# does: npa refuses these as names (round 3, N-c).
_NPM_EXCLUDED_NAMES = frozenset({"node_modules", "favicon.ico"})
# A dist-tag: npa's registry branch accepts any encodeURIComponent-safe word
# that is neither a version nor a range; this is the letter-led subset of it
# (fullmatch, so no trailing newline).
_TAG_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9._-]*")
# A letter-led word npm may read as a VERSION or RANGE, not a tag: semver's
# loose grammar allows ANY run of leading `v`/`=` (`[v=\s]*`), then a partial
# version whose parts are numbers or x/X/* wildcards, then a loose prerelease
# with or without a hyphen (`x`, `X.x`, `v1`, `vv1.2.3`, `vvX`, `v1.X.xbeta`).
# Refused like every range: rewriting it would be harmless to package identity
# (still `fromRegistry`), but a range is not the version-or-tag class a pin
# replaces. Deliberately broad -- any tail -- so a real tag it also matches
# (`xyz`) only loses its pin, with a warning (round 3, N-a).
_PARTIAL_VERSION_WORD_RE = re.compile(
    r"[vV=]*(?:[0-9]+|[xX*])(?:\.(?:[0-9]+|[xX*])){0,2}.*"
)


def split_plain_registry_spec(arg: str) -> tuple[str, str | None] | None:
    """``(name, selector)`` if npm would fetch *arg* from the registry as
    ``name`` at an exact version or a dist-tag; else ``None``.

    Accepted: ``name`` (npa: registry range ``*``), ``name@<exact SemVer>``
    (npa: ``version``) and ``name@<dist-tag>`` (npa: ``tag``). Refused, by
    class: anything ``parse_package_spec`` rejects (URLs, aliases, git, paths,
    flags: their name half is not a package name, or they have no name); an
    unscoped name ending in a tarball suffix (npa: ``file``); a selector that
    is not an exact version or a tag word (``:`` / ``/`` / ``~`` / ``.``-led
    forms, i.e. alias, git, URL, file, directory, and every range); a tag word
    ending in a tarball suffix (npa: ``file``); and a tag word that npm reads as
    a version or range (``x``, ``v1``, ``vvX``); a SemVer-shaped selector that
    ends in a tarball suffix (npa: ``file``, checked first); and the names
    npm excludes (``node_modules``, ``favicon.ico``). Pure grammar: it never asks the
    resolver, so it works while npm package identity is disabled.
    """
    try:
        name, selector = parse_package_spec(arg)
    except (ValueError, TypeError, AttributeError):
        return None
    if not name.startswith("@") and _NPM_FILE_TYPE_RE.search(name):
        return None
    if name.lower() in _NPM_EXCLUDED_NAMES:
        return None
    if selector is None:
        return name, None
    # npa's order: `isFileType` on the selector BEFORE any registry reading, so
    # a SemVer-shaped tarball (`3.25.5-corp.tgz`) is a file, not a version.
    if _NPM_FILE_TYPE_RE.search(selector):
        return None
    if is_valid_package_version(selector):
        return name, selector
    if _TAG_WORD_RE.fullmatch(selector) and not _PARTIAL_VERSION_WORD_RE.fullmatch(
        selector
    ):
        return name, selector
    return None


def _pin_npx_args(args: list[str], version: str) -> tuple[list[str], str] | None:
    """*args* with the npx package slot pinned to *version*, and the name.

    The slot is the provision gate's (`provision_gate._package_slot`): the
    first argument that is not an allowlisted leading flag. It must be a plain
    registry spec (`split_plain_registry_spec`); its NAME is kept and only its
    version suffix is replaced, so a pin can select a version of the package
    the entry already runs and never a different one. ``None`` otherwise:
    ``myalias@npm:firecrawl-mcp@3.25.5`` -> ``myalias@3.25.5`` would be the
    registry package ``myalias`` (codex P1), and
    ``firecrawl-mcp@corp-mcp.TGZ`` -> ``firecrawl-mcp@3.25.5`` would turn a
    local tarball into a public-registry fetch (round-2 B1).

    With ``-p``/``--package`` the slot is that option's value, if it is the only
    one and nothing after it may run another package.
    """
    # Local import: provision_gate is a consumer of this module's ServerConfig.
    from pmcp.provision_gate import (
        _NPX_LEADING_FLAGS,
        _NPX_PACKAGE_OPTIONS,
        npx_only_package,
    )

    for index, arg in enumerate(args):
        if arg in _NPX_LEADING_FLAGS:
            continue
        option, joined, spec = arg.partition("=")
        if option not in _NPX_PACKAGE_OPTIONS:
            option, joined, spec = "", "", arg
        elif not npx_only_package(args):
            return None
        elif not joined:
            option, index, spec = "", index + 1, args[index + 1]
        plain = split_plain_registry_spec(spec)
        if plain is None:
            return None
        name, _selector = plain
        pinned = f"{option}{joined}{name}@{version}"
        return [*args[:index], pinned, *args[index + 1 :]], name
    return None


def _on_windows() -> bool:
    return os.name == "nt"


def _is_bare_npx(command: object) -> bool:
    """Is *command* npx spelled BARE -- the launcher the PATH resolves?

    ``npx`` (and, on Windows only, ``npx.cmd`` / ``npx.exe``, any case). A
    path (``/tmp/x/npx``, ``./npx``, ``node_modules/.bin/npx``,
    ``/proc/self/cwd/npx``, ``~/bin/npx.cmd``) names some other program that
    is merely called npx, so a pin written into its argv would not hold
    (Consiliency/pmcp#294 piece 1, round 2). The basename is never evidence.
    """
    if not isinstance(command, str):
        return False
    if _on_windows():
        return command.lower() in {"npx", "npx.cmd", "npx.exe"}
    return command == "npx"


def _materialize_version_pin(server: ServerConfig) -> ServerConfig:
    """Write ``server.version`` into every argv that spawns the server.

    Both ``args`` (what ``client/manager.py`` spawns) and every ``install``
    argv (what ``start_install`` runs): pinning one and not the other approves
    X and runs latest (`provision_gate._config_runs_exactly`). All or nothing:
    if any argv cannot be pinned to the same package, the pin is dropped with
    a warning and the entry is returned unpinned with ``version=None``.

    The argv pin holds only if nothing the ENTRY puts in the child's
    environment can make npm run something else: an ``npm_config_package``
    turns the pinned spec into a shell command, an ``npm_config_registry``
    fetches it from another registry (measured on npm 10 and 11). So any
    ``extra_env`` key -- which also carries the overlays' ``server_env``
    patches -- that ``npm_env_may_redirect`` cannot prove inert refuses the
    pin, as does an ``env_var`` credential key the shipped manifest does not
    declare. The host's own environment and npm configuration are trusted.
    """
    version = server.version
    if version is None:
        return server

    def refuse(reason: str) -> ServerConfig:
        # Fixed text: the reason CATEGORY and the server name only -- never
        # the pin, an argv, a command or a package (piece 1).
        logger.warning(
            f"Ignoring the version pin for {_server_label(server.name)}: "
            f"{reason}; the server stays unpinned"
        )
        return replace(server, version=None)

    if server.url:
        return refuse("it is a remote server, so there is no local client to pin")
    if not _is_bare_npx(server.command):
        return refuse(
            "'version'/'server_version' pins servers launched as bare `npx` "
            "only (not uvx/pip/cargo/docker, and not a path to a program named "
            "npx); pin any other server with explicit command and args in "
            ".mcp.json (or the file passed with --config) instead"
        )
    env_keys = [*server.extra_env, *([server.env_var] if server.env_var else [])]
    if npm_env_may_redirect(server.name, env_keys):
        return refuse(
            "the entry's env may redirect npm (only keys pmcp's shipped manifest "
            "declares for it, locale and terminal keys, and npm logging/timing "
            "keys are allowed next to a pin)"
        )
    pinned = _pin_npx_args(list(server.args), version)
    if pinned is None:
        return refuse(
            "its args name no plain registry package (name or name@version/tag) "
            "to pin -- an alias, URL, git, file or range spec could change which "
            "package runs"
        )
    args, package = pinned
    install: dict[Platform, list[str]] = {}
    for platform, argv in server.install.items():
        if not argv:
            install[platform] = argv
            continue
        if not _is_bare_npx(argv[0]):
            return refuse("an install command is not bare `npx`")
        pinned_install = _pin_npx_args(list(argv[1:]), version)
        if pinned_install is None or pinned_install[1] != package:
            return refuse(
                "an install command does not run the plain registry package "
                "its args run"
            )
        install[platform] = [argv[0], *pinned_install[0]]
    return replace(server, args=args, install=install)


def _materialize_version_pin_soft(server: ServerConfig) -> ServerConfig:
    """`_materialize_version_pin`, contained to one entry.

    Overlay entries are only shape-checked where a field is parsed, so an argv
    can still carry a non-string (``args: ["-y", 123]``) or a non-string
    ``command``. HEAD loads such an entry untouched; a pin on it must cost that
    entry its pin, never the whole manifest (Consiliency/pmcp#295 board,
    codex P3).
    """
    try:
        return _materialize_version_pin(server)
    except Exception as exc:
        logger.warning(
            f"Ignoring the version pin for {_server_label(server.name)}: "
            f"its command/args/install could not be read "
            f"({type(exc).__name__}); the server stays unpinned"
        )
        return replace(server, version=None)


def _parse_server_config(name: str, data: dict[str, Any]) -> ServerConfig:
    """Parse a server config from raw YAML data.

    A YAML ``null`` means the field is absent and takes its default, for every
    field (Consiliency/pmcp#342): a blank ``description:`` must not cost an
    override its entry. Types are not checked here; an overlay entry is checked
    against its consumers by ``_canonical_server``.
    """
    data = _without_nulls(data)
    install_data = data.get("install", {})
    install: dict[Platform, list[str]] = {}

    for platform in ["mac", "wsl", "linux", "windows"]:
        if platform in install_data:
            install[platform] = install_data[platform]  # type: ignore

    transport = cast(
        ServerTransport,
        data.get("transport", "streamable-http" if data.get("url") else "local"),
    )

    extra_env = _parse_extra_env(name, data.get("extra_env"))
    env_var = data.get("env_var")
    secret_key = data.get("secret_key")
    api_key_optional_when = _parse_api_key_optional_when(
        name, data.get("api_key_optional_when"), env_var, secret_key
    )

    raw_discovery_metadata = data.get("discovery_metadata", {})
    if not isinstance(raw_discovery_metadata, dict):
        raw_discovery_metadata = {}
    discovery_diagnostics = data.get("discovery_diagnostics", [])
    if not isinstance(discovery_diagnostics, list):
        discovery_diagnostics = ["invalid_discovery_diagnostics"]

    return ServerConfig(
        name=name,
        description=data.get("description", ""),
        keywords=data.get("keywords", []),
        install=install,
        command=data.get("command", ""),
        args=data.get("args", []),
        requires_api_key=data.get("requires_api_key", False),
        env_var=env_var,
        secret_key=secret_key,
        env_var_generic=_parse_env_var_generic(
            data.get("env_var_generic", False), env_var, secret_key, data.get("url")
        ),
        env_instructions=data.get("env_instructions"),
        extra_env=extra_env,
        api_key_optional_when=api_key_optional_when,
        auto_start=data.get("auto_start", False),
        transport=transport,
        url=data.get("url"),
        headers=data.get("headers"),
        protected_resource_metadata_url=data.get("protected_resource_metadata_url"),
        authorization_server_metadata_url=data.get("authorization_server_metadata_url"),
        oidc_issuer_url=data.get("oidc_issuer_url"),
        oidc_discovery_url=data.get("oidc_discovery_url"),
        client_id_metadata_document_url=data.get("client_id_metadata_document_url"),
        declared_scopes=data.get("declared_scopes", []),
        supports_url_elicitation=data.get("supports_url_elicitation", False),
        package=data.get("package"),
        server_card_url=data.get("server_card_url"),
        declared_capabilities=data.get("declared_capabilities", []),
        discovery_diagnostics=discovery_diagnostics,
        raw_discovery_metadata=raw_discovery_metadata,
        status=data.get("status"),
        source=data.get("source"),
        replacement=data.get("replacement"),
        version=_parse_version_pin(name, data.get("version"), "version"),
        resolve_secret_refs=data.get("resolve_secret_refs", False) is True,
    )


def _find_project_manifest(project_root: Path | None = None) -> Path | None:
    """The project overlay: ``<project>/.pmcp/manifest.yaml``, if it is there.

    The project is ``project_root`` when given, else the project this process
    SERVES (``env_store.project_scope_root``) -- the same root its credentials
    come from, so a server's endpoint and its credential are always one
    project's (Consiliency/pmcp#372 round 12, board round 11 codex F001: this
    walked up from the working directory, so ``pmcp --project B`` started
    inside A paired A's overlay endpoint with B's token). ``None`` when the
    root is the home directory, whose ``.pmcp/manifest.yaml`` is the
    user-scoped overlay already loaded as such (#243).

    An overlay a symlink points outside the project is not followed.
    """
    from pmcp.env_store import project_scope_root

    try:
        root = project_scope_root(project_root)
        if root is None:
            return None
        current = root.resolve()
    except (OSError, RuntimeError):  # RuntimeError: a link loop, before 3.13
        return None
    from pmcp.atomic_write import same_directory_as_kernel

    # An explicit project root is spelled by the operator: the directory
    # resolve() names must be the one the system opens for that spelling
    # (Consiliency/pmcp#372 round 39; resolve() collapses `file/..`).
    if not same_directory_as_kernel(root, current):
        return None
    candidate = current / ".pmcp" / "manifest.yaml"
    if candidate.exists():
        try:
            resolved = candidate.resolve()
        except OSError:
            resolved = None
        if resolved is not None and resolved.is_relative_to(current):
            return candidate
    return None


def _overlay_manifest_paths(
    notices: list[str] | None = None,
    project_root: Path | None = None,
) -> list[tuple[str, Path]]:
    """Return existing overlay manifest paths in precedence order (low → high).

    Order: user (``~/.pmcp/manifest.yaml``), then project
    (``<project>/.pmcp/manifest.yaml``), then ``$PMCP_MANIFEST_PATH``. Later
    entries override earlier ones, so the env path wins over project, which wins
    over user, which wins over the shipped manifest. Only files that exist are
    returned. The user path is computed from ``Path.home()`` here (not the frozen
    module constant) so HOME isolation in tests takes effect.
    """
    paths: list[tuple[str, Path]] = []

    # Only while the home directory is the operator's (Consiliency/pmcp#372
    # round 22): a home a checkout controls supplies no user overlay.
    user_path = optional_home_path(".pmcp", "manifest.yaml")
    if user_path is not None and user_path.exists():
        paths.append(("user", user_path))

    project_path = _find_project_manifest(project_root)
    if project_path is not None:
        paths.append(("project", project_path))

    # ``$PMCP_MANIFEST_PATH`` is a trust-bearing redirect: it chooses the
    # highest-precedence overlay, which can ADD a server and REPLACE a shipped
    # one. It is ungated on the assumption that it is the operator speaking --
    # true only when the operator EXPORTED it. A checkout can set it through a
    # dotenv file pmcp loads on the operator's behalf (``cli.load_startup_env``
    # reads ``.env.pmcp``; ``_check_api_key_available`` reads ``.env``), and then
    # the redirect is the repository's, not the operator's (S-03). Honour it only
    # when provenance says the operator supplied it; otherwise skip it exactly as
    # if it were unset and tell the operator their project file was ignored.
    #
    # Imported here, not at module scope: ``env_store`` imports
    # ``config.loader``, which imports ``load_manifest`` from this module, so a
    # top-level import would close that cycle.
    from pmcp.env_store import (
        describe_ignored_trust_env_var,
        env_key_is_operator_supplied,
    )

    env_value = os.environ.get("PMCP_MANIFEST_PATH")
    if env_value:
        if env_key_is_operator_supplied("PMCP_MANIFEST_PATH"):
            env_path: Path | None
            try:
                env_path = Path(env_value).expanduser()
            except RuntimeError:
                if not home_is_unknown():
                    raise
                # `~` with no home directory to stand for (Consiliency/pmcp#382):
                # it names no file, and is never taken as a literal `~`.
                env_path = None
                notice = (
                    "Ignoring PMCP_MANIFEST_PATH: it starts with `~` and the home "
                    "directory could not be determined; use an absolute path"
                )
                if notices is None:
                    logger.warning(notice)
                else:
                    notices.append(notice)
            if env_path is not None and env_path.exists():
                paths.append(("env", env_path))
        else:
            notice = describe_ignored_trust_env_var("PMCP_MANIFEST_PATH", env_value)
            if notices is None:
                logger.warning(notice)
            else:
                notices.append(notice)

    return paths


_OverlayDocument = tuple[
    dict[str, ServerConfig],
    dict[str, CLIAlternative],
    dict[str, dict[str, str]],
    dict[str, str],
]


def _parse_overlay_document(
    path: Path,
    content: bytes,
    failures: list[str] | None = None,
    *,
    project: bool = False,
) -> _OverlayDocument:
    """Parse overlay bytes, fail-soft. ``path`` is for messages only.

    Returns ``(servers, cli_alternatives, server_env, server_version)``. A YAML error or a
    non-mapping top-level document logs a warning naming the file and returns
    empty dicts. Each entry is parsed in its own try/except so one malformed
    entry is skipped without dropping siblings.

    Takes bytes rather than a path so a gated caller can hand over the exact
    bytes its consent decision was made about.

    ``server_env`` patches ``extra_env`` on a server that already exists, so an
    operator can point a shipped server at a self-hosted endpoint without
    restating its command, args, and install block. It deliberately cannot
    create a server: ``servers:`` remains whole-entry replace.

    ``server_version`` is the same kind of patch for ``version``: it pins an
    existing server's client without restating its install matrix, and it
    cannot create a server either (Consiliency/pmcp#294).

    ``project``: the file is a project's. One that has ``mcpServers`` is an MCP
    config, and approved as that, so no link makes an overlay of it.
    """
    try:
        data = load_yaml(content, source="manifest overlay")
    except Exception as exc:
        # Every exception, not only YAMLError (Consiliency/pmcp#342 rev 6):
        # `load_yaml` describes every parse failure by origin, value-free
        # (Consiliency/pmcp#297).
        logger.warning(
            f"Skipping unreadable manifest overlay {path}: {exception_text(exc)}"
        )
        if failures is not None:
            failures.append("parse")
        return {}, {}, {}, {}

    if not isinstance(data, dict):
        logger.warning(
            f"Skipping manifest overlay {path}: top-level document is not a mapping"
        )
        if failures is not None:
            failures.append("not-a-mapping")
        return {}, {}, {}, {}

    if project and data.get("mcpServers"):
        logger.warning(f"Skipping manifest overlay {path}: it has 'mcpServers'")
        return {}, {}, {}, {}

    servers: dict[str, ServerConfig] = {}
    raw_servers = data.get("servers", {})
    if isinstance(raw_servers, dict):
        for name, server_data in raw_servers.items():
            try:
                server = _checked_entry(
                    lambda data: _canonical_server(
                        _json_native_entry(_parse_server_config(name, data))
                    ),
                    _schema_fields(server_data, _SERVER_SCHEMA_KEYS),
                )
            except Exception as exc:
                logger.warning(
                    f"Skipping invalid server entry ({_server_label(name)}) in "
                    f"overlay {path}: {_rejection_reason(exc)}"
                )
                continue
            if declares_auth_check(server_data):
                # The entry loads without it: it would choose where a
                # credential is sent.
                logger.warning(
                    f"Refused the auth_check of an overlay entry "
                    f"({_server_label(name)}) in {path}: "
                    f"{AUTH_CHECK_NOT_ALLOWED_HERE}"
                )
                server = replace(server, auth_check_refused=AUTH_CHECK_NOT_ALLOWED_HERE)
            for only_shipped in ("risk", "further_vars", "also_reads"):
                if only_shipped in server_data:
                    _warn_ignored(only_shipped, name, f"an overlay entry in {path}")
            servers[name] = server
    elif raw_servers:
        logger.warning(f"Skipping 'servers' in overlay {path}: not a mapping")

    cli_alternatives: dict[str, CLIAlternative] = {}
    raw_clis = data.get("cli_alternatives", {})
    if isinstance(raw_clis, dict):
        for name, cli_data in raw_clis.items():
            try:
                cli = _checked_entry(
                    lambda data: _canonical_cli(
                        _json_native_entry(_parse_cli_alternative(name, data))
                    ),
                    _schema_fields(cli_data, _CLI_SCHEMA_KEYS),
                )
            except Exception as exc:
                logger.warning(
                    f"Skipping invalid cli_alternative ({_cli_label(name)}) in "
                    f"overlay {path}: {_rejection_reason(exc)}"
                )
                continue
            cli_alternatives[name] = cli
    elif raw_clis:
        logger.warning(f"Skipping 'cli_alternatives' in overlay {path}: not a mapping")

    server_env: dict[str, dict[str, str]] = {}
    raw_server_env = data.get("server_env", {})
    if isinstance(raw_server_env, dict):
        for name, patch in raw_server_env.items():
            if not isinstance(name, str) or not name:
                logger.warning(
                    f"Skipping non-string 'server_env' key in overlay {path}"
                )
                continue
            parsed_patch = _parse_extra_env(name, patch, field_label="server_env")
            if parsed_patch:
                server_env[name] = parsed_patch
    elif raw_server_env:
        logger.warning(f"Skipping 'server_env' in overlay {path}: not a mapping")

    server_version: dict[str, str] = {}
    raw_server_version = data.get("server_version", {})
    if isinstance(raw_server_version, dict):
        for name, raw_version in raw_server_version.items():
            if not isinstance(name, str) or not name:
                logger.warning(
                    f"Skipping non-string 'server_version' key in overlay {path}"
                )
                continue
            version = _parse_version_pin(name, raw_version, "server_version")
            if version is not None:
                server_version[name] = version
    elif raw_server_version:
        logger.warning(f"Skipping 'server_version' in overlay {path}: not a mapping")

    return servers, cli_alternatives, server_env, server_version


# A parsed manifest, cached by EVERYTHING it was built from (Consiliency/pmcp#233).
# The key is the bytes of every source (sha256), not their mtimes: each call
# re-reads every source anyway -- the consent gate must judge the bytes it
# hands over -- so a content key costs one hash and cannot be fooled by a
# same-size rewrite inside the filesystem's timestamp granularity or by an
# mtime set back. Values are pickled bytes, so no caller can reach the cached
# state, and every call gets its own deep copy (0.3 ms, against 2.4 ms for
# copy.deepcopy). The pickles are made in this process from pmcp's own
# Manifest objects and never leave it: nothing untrusted is ever unpickled.
_MANIFEST_CACHE_SLOTS = 8
_manifest_cache: OrderedDict[tuple[Any, ...], bytes] = OrderedDict()
_manifest_cache_lock = threading.RLock()
# The key of the state the previous call served, per caller stream: the
# default load (slot None) and each explicit path. Warnings are owed per TRANSITION,
# not per retained entry: a call whose key differs from its slot's is rebuilt
# (about 1.2 ms with the shipped document cached) even when its key is still in
# the LRU, so returning to an earlier state -- trust revoked again, a pin broken
# again with the same bytes -- warns exactly as main does. Separate slots keep
# an explicit-path caller (or two) from turning every load into a transition.
# Bounded like the cache: the oldest explicit-path slot goes first.
_last_served_keys: dict[str | tuple[str, str], tuple[Any, ...]] = {}
# Whether this process has already said, at WARNING, that the cache could not
# store or read back a result for a reason other than recursion depth.
_cache_failure_reported = False


def clear_manifest_cache() -> None:
    """Drop every cached manifest (tests; never needed for correctness)."""
    global _cache_failure_reported
    with _manifest_cache_lock:
        _manifest_cache.clear()
        _last_served_keys.clear()
        _cache_failure_reported = False


def _report_cache_failure(what: str, kind: type[BaseException]) -> None:
    """Log a cache failure by exception class only, never a value.

    ``RecursionError`` is expected -- a deeply aliased overlay nests deeper
    than pickle recurses on some Pythons -- and only bypasses the cache for that
    result: DEBUG. Anything else means the cache may be off for every load, so
    the first one in the process is a WARNING an operator can see.
    """
    global _cache_failure_reported
    # The class only, never the exception (Consiliency/pmcp#297's sink rule).
    name = kind.__name__
    if issubclass(kind, RecursionError) or _cache_failure_reported:
        logger.debug("Manifest cache: %s failed (%s); not cached", what, name)
        return
    _cache_failure_reported = True
    logger.warning(
        "Manifest cache: %s failed (%s); manifests load uncached when this "
        "happens. Further failures are logged at DEBUG.",
        what,
        name,
    )


def _serialize(value: Any) -> bytes | None:
    """``pickle.dumps(value)``, or None when it cannot be serialized.

    A result that loads fine must never fail because of the cache: a deeply
    nested one exceeds pickle's recursion limit. Such a result is returned
    uncached. The log line names only the exception class.
    """
    try:
        return pickle.dumps(value, protocol=pickle.HIGHEST_PROTOCOL)
    except Exception as exc:  # noqa: BLE001 - any failure means "do not cache"
        _report_cache_failure("storing a result", type(exc))
        return None


def _deserialize(blob: bytes) -> Any | None:
    """``pickle.loads(blob)``, or None when it fails (the caller rebuilds)."""
    try:
        return pickle.loads(blob)
    except Exception as exc:  # noqa: BLE001 - any failure means "rebuild"
        _report_cache_failure("reading back a result", type(exc))
        return None


@dataclass(frozen=True)
class _OverlaySource:
    label: str
    path: Path
    content: bytes | None
    # "read" | "approved" | a consent refusal reason | "unreadable"
    state: str
    decision: Any = None
    error: str | None = None
    # sha256 of the bytes the consent gate read, refused or not. A refused
    # file's content is never handed over, but an edit to it is a new state
    # that owes the operator a fresh refusal.
    gated_digest: str | None = None


def _gather_overlay_sources(
    notices: list[str], project_root: Path | None = None
) -> list[_OverlaySource]:
    """Read every overlay source ONCE, in precedence order.

    The bytes read here are both the cache key and what gets parsed: a source is
    never re-opened, so a rewrite between the read and the parse cannot put
    bytes in the cache under another version's key.
    """
    sources: list[_OverlaySource] = []
    for label, overlay_path in _overlay_manifest_paths(notices, project_root):
        if label == "project":
            # A repository-supplied overlay is gated: unapproved, it must
            # contribute nothing at all -- not a replacement, not an
            # insertion, not a server_env patch -- so that
            # `get_server("<added>")`, the manifest-backed predicate in
            # tools/handlers.py, still answers None for it. User and env
            # scope are the operator's own files and stay ungated. The gate
            # reads the file once; its bytes are the ones keyed and parsed.
            # <project>/.pmcp/manifest.yaml: judged with its project's root.
            content, decision = read_and_gate(
                overlay_path,
                "project_manifest",
                project_root=overlay_path.parent.parent,
            )
            sources.append(
                _OverlaySource(
                    label,
                    overlay_path,
                    content,
                    "approved" if content is not None else str(decision.reason),
                    decision,
                    gated_digest=decision.content_sha256,
                )
            )
            continue
        try:
            content = overlay_path.read_bytes()
        except OSError as exc:
            sources.append(
                _OverlaySource(
                    label, overlay_path, None, "unreadable", error=exception_text(exc)
                )
            )
            continue
        sources.append(_OverlaySource(label, overlay_path, content, "read"))
    return sources


def _digest(content: bytes | None) -> bytes | None:
    return None if content is None else hashlib.sha256(content).digest()


def _source_key(source: _OverlaySource) -> tuple[Any, ...]:
    """One overlay's part of the cache key.

    A project overlay's consent decision is keyed by its identity -- the
    resolved path the gate judged, the reason and the remediation -- not only
    its state: retargeting a symlink from one unapproved file to another is a
    new refusal with a new remediation, and must be told (SECURITY C-12).
    """
    decision = source.decision
    identity = (
        None
        if decision is None
        else (str(decision.path), str(decision.reason), decision.remediation)
    )
    return (
        source.label,
        str(source.path),
        source.state,
        _digest(source.content),
        source.gated_digest,
        identity,
    )


def load_manifest(
    manifest_path: Path | None = None, project_root: Path | None = None
) -> Manifest:
    """Load and parse the manifest.yaml file.

    When called with no ``manifest_path`` (all internal callers), private/custom
    overlay manifests are merged over the shipped manifest: user
    (``~/.pmcp/manifest.yaml``) < project (``<project>/.pmcp/manifest.yaml``) <
    ``$PMCP_MANIFEST_PATH``, each overriding the shipped entry of the same name
    (whole-entry replace). An overlay's ``server_env`` additionally patches
    ``extra_env`` on an existing server without replacing it. An explicit
    ``manifest_path`` loads only that file and applies no overlays. Overlay
    parsing is fail-soft and never raises.

    The result is cached by the bytes of every source, each overlay's consent
    decision (with the refusal's identity), the ignored-redirect notice and the
    platform; a change to any of them is a miss. Warnings are emitted once per
    transition: whenever the inputs differ from those of the previous call,
    even if that state is still cached. A result in which a source could not be
    read or parsed, or that cannot be serialized, is never cached, and an
    exception is never cached. Every call returns its own deep copy.
    """
    apply_overlays = manifest_path is None
    base_path = _SHIPPED_MANIFEST_PATH if manifest_path is None else manifest_path
    base = base_path.read_bytes()
    notices: list[str] = []
    # The project overlay is ``project_root``'s, else the served project's.
    overlays = _gather_overlay_sources(notices, project_root) if apply_overlays else []
    key = (
        str(base_path),
        apply_overlays,
        _digest(base),
        tuple(_source_key(o) for o in overlays),
        tuple(notices),
        _on_windows(),
    )
    # One slot per caller stream: the overlaid load for each project root,
    # and each explicit path (keyed as given). Two different roots or paths
    # alternating are two steady states, not a transition on every call (a
    # gateway's tools load for their bound root while other callers load for
    # the served one; Consiliency/pmcp#372).
    slot: str | tuple[str, str] = str(base_path)
    if apply_overlays:
        from pmcp.env_store import resolve_project_root

        slot = ("overlays", os.fspath(resolve_project_root(project_root)))
    with _manifest_cache_lock:
        steady = key == _last_served_keys.get(slot)
        _last_served_keys[slot] = key
        while len(_last_served_keys) > _MANIFEST_CACHE_SLOTS:
            # Explicit paths go first; an overlaid stream only when none is left.
            oldest = next(
                (k for k in _last_served_keys if isinstance(k, str) and k != slot),
                None,
            ) or next(k for k in _last_served_keys if k != slot)
            del _last_served_keys[oldest]
        blob = _manifest_cache.get(key)
        if blob is not None and steady:
            _manifest_cache.move_to_end(key)
            cached = _deserialize(blob)
            if cached is not None:
                return cast(Manifest, cached)
        # A miss, or a transition into a state the LRU still holds: build, so
        # every warning for this state is emitted once, now.
        _manifest_cache.pop(key, None)
        for notice in notices:
            logger.warning(notice)
        manifest, cacheable = _build_manifest(
            base_path, base, overlays, trusted=manifest_path is None
        )
        stored = _serialize(manifest) if cacheable else None
        if stored is not None:
            _manifest_cache[key] = stored
            while len(_manifest_cache) > _MANIFEST_CACHE_SLOTS:
                _manifest_cache.popitem(last=False)
        return manifest


def shipped_servers() -> Mapping[str, ServerConfig]:
    """The entries of pmcp's own catalog, without any overlay."""
    return _shipped_servers(_SHIPPED_MANIFEST_PATH)


@functools.lru_cache(maxsize=1)
def _shipped_servers(path: Path) -> Mapping[str, ServerConfig]:
    """Read once: the file comes with the package."""
    manifest = _build_manifest(path, path.read_bytes(), [], trusted=True)[0]
    return MappingProxyType(manifest.servers)


#: Overlay label -> source kind (Consiliency/pmcp#487 plan 3.2.2). The env
#: overlay is only ever applied when the operator exported
#: ``$PMCP_MANIFEST_PATH`` (``_overlay_manifest_paths``).
_OVERLAY_ORIGINS = {
    "user": "operator_overlay",
    "project": "project_overlay",
    "env": "env_overlay",
}


def _with_origin(entry: ServerConfig, origin: str) -> ServerConfig:
    """``entry`` stamped with where it came from, every extra_env key too."""
    return replace(
        entry,
        entry_origin=origin,
        extra_env_sources={key: origin for key in entry.extra_env},
    )


def _with_auth_check(entry: ServerConfig, data: Any) -> ServerConfig:
    """``entry`` with the ``auth_check`` its base-manifest ``data`` declares.

    Honoured for pmcp's own shipped file, for a local server with a credential
    variable; an explicit manifest path (``entry_origin`` ``unknown``) is
    refused like an overlay. A refusal is recorded and never raised.
    """
    if not declares_auth_check(data):
        return entry
    try:
        if entry.url:
            raise AuthCheckRefusedError(AUTH_CHECK_INVALID)
        check = parse_auth_check(
            data.get("auth_check"), entry.env_var, origin=entry.entry_origin
        )
    except AuthCheckRefusedError as refused:
        logger.warning(
            f"Refused the auth_check of {_server_label(entry.name)}: {refused.reason}"
        )
        return replace(entry, auth_check_refused=refused.reason)
    return replace(entry, auth_check=check)


def _warn_ignored(
    field_name: Literal["risk", "further_vars", "also_reads"], name: object, where: str
) -> None:
    """The declaration is not shown: an overlay's values are free text."""
    says = {
        "risk": "what a server can do",
        "further_vars": "which further variables a server gets",
        "also_reads": "which exported variables a server reads",
    }
    logger.warning(
        f"Ignored the '{field_name}' of {_server_label(name)} in {where}: only "
        f"pmcp's own catalog says {says[field_name]}"
    )


def _parse_risk(name: object, raw: Any) -> ServerRisk:
    """The ``risk`` of one shipped entry.

    A form pmcp does not know is an error, not "no risk": the file ships with
    pmcp, so only a mistake in it can get here, and a test reads it first.
    """
    if (
        not isinstance(raw, dict)
        or set(raw) != {"can", "why"}
        or not isinstance(raw["can"], list)
        or any(kind not in RISK_KINDS for kind in raw["can"])
        or not isinstance(raw["why"], str)
    ):
        raise ValueError(
            f"The 'risk' of {_server_label(name)} in pmcp's own catalog must have "
            f"'can', a list of {', '.join(RISK_KINDS)}, and 'why', a text, and nothing else"
        )
    return ServerRisk(can=raw["can"], why=raw["why"])


def _with_risk(entry: ServerConfig, data: dict[str, Any]) -> ServerConfig:
    """``entry`` with the ``risk`` its base-manifest ``data`` declares.

    Honoured for pmcp's own shipped file only.
    """
    if "risk" not in data:
        return entry
    if entry.entry_origin != "shipped_manifest":
        _warn_ignored("risk", entry.name, "a manifest that is not pmcp's own")
        return entry
    return replace(entry, risk=_parse_risk(entry.name, data["risk"]))


def _with_further_vars(entry: ServerConfig, data: dict[str, Any]) -> ServerConfig:
    """``entry`` with the ``further_vars`` its base-manifest ``data`` declares.

    Honoured for pmcp's own shipped file only, where a mistake is an error.
    """
    if "further_vars" not in data:
        return entry
    if entry.entry_origin != "shipped_manifest":
        _warn_ignored("further_vars", entry.name, "a manifest that is not pmcp's own")
        return entry
    raw = data["further_vars"]
    if (
        entry.url
        or not isinstance(raw, dict)
        or not all(isinstance(name, str) for name in raw)
        or any(need not in ("required", "optional") for need in raw.values())
    ):
        raise ValueError(
            f"The 'further_vars' of {_server_label(entry.name)} in pmcp's own catalog "
            "must map variable names of a local server to 'required' or 'optional'"
        )
    needs = {name: need == "required" for name, need in raw.items()}
    return replace(entry, further_vars=needs)


#: A name, or the start of some: at least two words, such as ``DBT_ENV_SECRET_*``.
_READ_NAME_RE = re.compile(r"[A-Z][A-Z0-9_]+|[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+_\*")


def _with_also_reads(entry: ServerConfig, data: dict[str, Any]) -> ServerConfig:
    """``entry`` with the ``also_reads`` its base-manifest ``data`` declares.

    Honoured for pmcp's own shipped file only, where a mistake is an error.
    """
    if "also_reads" not in data:
        return entry
    if entry.entry_origin != "shipped_manifest":
        _warn_ignored("also_reads", entry.name, "a manifest that is not pmcp's own")
        return entry
    raw = data["also_reads"]
    if (
        entry.url
        or not isinstance(raw, list)
        or not all(isinstance(n, str) and _READ_NAME_RE.fullmatch(n) for n in raw)
    ):
        raise ValueError(
            f"The 'also_reads' of {_server_label(entry.name)} in pmcp's own catalog "
            "must be a list of variable names of a local server; a '*' may stand only "
            "at the end, after two words"
        )
    return replace(entry, also_reads=list(raw))


def _warn_patch_without_effect(overlay: _OverlaySource, name: str) -> None:
    """The variables are not named: an overlay's keys are free text."""
    logger.warning(
        f"Manifest overlay ({overlay.label}) from {overlay.path} has a 'server_env' "
        f"patch for {_server_label(name)}, which is a hosted server: pmcp runs no "
        "program for it, so the patch reaches only a server of that name that has a "
        "command in your MCP config. For a local server, you can also define it under "
        "'servers' with its full command and args"
    )


def _build_manifest(
    manifest_path: Path,
    base: bytes,
    overlays: list[_OverlaySource],
    *,
    trusted: bool,
) -> tuple[Manifest, bool]:
    """Build a Manifest from bytes already read. Returns (manifest, cacheable)."""
    cacheable = True
    apply_overlays = trusted
    logger.info(f"Loading manifest from {manifest_path}")

    data = (
        _parse_trusted_document(base) if trusted else load_yaml(base, source="manifest")
    )

    # Parse CLI alternatives
    cli_alternatives: dict[str, CLIAlternative] = {}
    for name, cli_data in data.get("cli_alternatives", {}).items():
        cli_alternatives[name] = _parse_cli_alternative(name, cli_data)

    # Parse servers
    servers: dict[str, ServerConfig] = {}
    base_origin = "shipped_manifest" if trusted else "unknown"
    for name, server_data in data.get("servers", {}).items():
        entry = _with_origin(_parse_server_config(name, server_data), base_origin)
        entry = _with_risk(_with_auth_check(entry, server_data), server_data)
        entry = _with_further_vars(entry, server_data)
        servers[name] = _with_also_reads(entry, server_data)

    # Weights come from the base alone, before any overlay
    # (Consiliency/pmcp#342): an overlay may add or replace servers, but it
    # never changes how much another server's keyword counts.
    shipped = dict(servers)
    base_weights = keyword_weights(servers.values())
    base_categories = category_keyword_index(servers)
    overlay_cli_names: set[str] = set()
    env_patched: dict[str, _OverlaySource] = {}
    # The servers that a project's overlay changes, as they are without it.
    without_project: dict[str, ServerConfig | None] = {}

    # Merge private/custom overlays over the shipped manifest (default path only).
    if apply_overlays:
        for source in overlays:
            label, overlay_path = source.label, source.path
            if source.content is None:
                if source.label == "project":
                    # One WARNING for one refusal: returning before the parser
                    # runs keeps an unreadable overlay from also logging
                    # "Skipping unreadable manifest overlay".
                    log_refusal(source.decision, logger.logger)
                else:
                    logger.warning(
                        f"Skipping unreadable manifest overlay {overlay_path}: "
                        f"{source.error}"
                    )
                if source.state == "unreadable":
                    cacheable = False
                continue
            failures: list[str] = []
            # Parse the bytes that were read (and, for the project overlay,
            # judged by the gate). Re-opening `overlay_path` here would apply
            # content nobody approved.
            (
                overlay_servers,
                overlay_clis,
                overlay_server_env,
                overlay_server_version,
            ) = _parse_overlay_document(
                overlay_path, source.content, failures, project=label == "project"
            )
            if failures:
                cacheable = False
            if (
                overlay_servers
                or overlay_clis
                or overlay_server_env
                or overlay_server_version
            ):
                logger.info(
                    f"Applying manifest overlay ({label}) from {overlay_path}: "
                    f"{len(overlay_servers)} servers, "
                    f"{len(overlay_clis)} CLI alternatives, "
                    f"{len(overlay_server_env)} server_env patches, "
                    f"{len(overlay_server_version)} server_version pins"
                )
            for name in overlay_servers:
                if name in servers:
                    logger.warning(
                        f"Manifest overlay ({label}) from {overlay_path} overrides "
                        f"existing {_server_label(name)}"
                    )
            origin = _OVERLAY_ORIGINS.get(label, "unknown")
            overlay_label = f"Manifest overlay ({label}) from {overlay_path}"
            before = dict(servers)
            for name, entry in overlay_servers.items():
                without_project.pop(name, None)
                if name in shipped:
                    entry = _keep_generic_marking(
                        entry, shipped[name], servers.get(name), origin, overlay_label
                    )
                servers[name] = _replaced_with_key(
                    servers.get(name), entry, origin, overlay_label
                )
            cli_alternatives.update(overlay_clis)
            overlay_cli_names.update(overlay_clis)

            # Applied AFTER this source's whole-entry replaces, so a patch can
            # refine an entry the same overlay just replaced. Patching merges
            # per key, leaving other extra_env values from the base intact.
            for name, patch in overlay_server_env.items():
                existing = servers.get(name)
                if existing is None:
                    logger.warning(
                        f"Manifest overlay ({label}) from {overlay_path} has a "
                        f"'server_env' patch for an unknown server "
                        f"({_server_label(name)}): skipped"
                    )
                    continue
                env_patched[name] = source
                servers[name] = _with_env(existing, patch, origin, overlay_label)
                if own := without_project.get(name):
                    without_project[name] = _with_env(own, patch, origin, overlay_label)

            # Same rules as server_env: after this source's replaces, and never
            # for a server the manifest does not already define.
            for name, version in overlay_server_version.items():
                existing = servers.get(name)
                if existing is None:
                    logger.warning(
                        f"Manifest overlay ({label}) from {overlay_path} has a "
                        f"'server_version' pin for a server it does not "
                        f"define ({_server_label(name)}): skipped"
                    )
                    continue
                servers[name] = replace(existing, version=version)
                if own := without_project.get(name):
                    without_project[name] = replace(own, version=version)

            if label == "project":
                without_project = {
                    name: before.get(name)
                    for name, server in servers.items()
                    if server != before.get(name)
                }

    # Judged after all overlays: a later one may give the server a command.
    for patched in env_patched:
        if servers[patched].url and not servers[patched].command:
            _warn_patch_without_effect(env_patched[patched], patched)

    # Materialise every pin once, after all overlays: a later source's
    # whole-entry replace or server_version patch must be what gets written
    # into argv, not an earlier one's.
    servers = {
        name: _materialize_version_pin_soft(entry) for name, entry in servers.items()
    }
    for name, own in without_project.items():
        theirs = (_materialize_version_pin_soft(own),) if own else ()
        servers[name] = replace(servers[name], without_project=theirs)

    manifest = Manifest(
        version=data.get("version", "1.0"),
        cli_alternatives=cli_alternatives,
        servers=servers,
        discovery_queue_path=data.get(
            "discovery_queue_path", ".mcp-gateway/discovery_queue.json"
        ),
        base_keyword_weights=base_weights,
        base_category_keywords=base_categories,
        overlay_cli_names=frozenset(overlay_cli_names),
    )

    logger.info(
        f"Loaded manifest: {len(cli_alternatives)} CLI alternatives, "
        f"{len(servers)} servers ({len(manifest.get_auto_start_servers())} auto-start)"
    )

    manifest.incomplete = not cacheable
    return manifest, cacheable
