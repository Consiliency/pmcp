"""MCP Registry cache and parser."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from collections import deque
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import aiohttp

from pmcp.atomic_write import atomic_write
from pmcp.manifest.package_identity import NPM_REGISTRY_URL
from pmcp.parsing import load_json
from pmcp.validation import normalized_pypi_name

logger = logging.getLogger(__name__)

DEFAULT_REGISTRY_ENDPOINT = "https://registry.modelcontextprotocol.io/v0/servers"
REGISTRY_CACHE_TTL_SECONDS = 300.0
REGISTRY_ALLOW_PRIVATE_ENV = "PMCP_REGISTRY_ALLOW_PRIVATE"
REGISTRY_PRIVATE_ENDPOINT_ENV = "PMCP_REGISTRY_PRIVATE_ENDPOINT"
#: How many pages one read takes, and so how many words one search can have.
REGISTRY_MAX_PAGES = 5
_IN_PROCESS_CACHE: dict[tuple[Any, ...], tuple[float, "RegistryCache"]] = {}
_IN_PROCESS_TASKS: dict[tuple[Any, ...], "asyncio.Task[RegistryCache]"] = {}


@dataclass
class RegistryPackage:
    """Package metadata from a registry server entry."""

    identifier: str
    registry_type: str | None = None
    transport: str | None = None
    runtime_hint: str | None = None
    env_vars: list[str] = field(default_factory=list)
    url: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    registry_base_url: str | None = None


@dataclass
class RegistryRemote:
    """Remote transport metadata from a registry server entry."""

    transport: str | None = None
    url: str | None = None
    headers: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class RegistryServerMeta:
    """Outer registry metadata for server status and latest-version hints."""

    status: str | None = None
    is_latest: bool | None = None
    raw: dict[str, Any] = field(default_factory=dict)


@dataclass
class RegistryServerEntry:
    """Normalized MCP Registry server metadata."""

    name: str
    description: str
    packages: list[RegistryPackage] = field(default_factory=list)
    remotes: list[RegistryRemote] = field(default_factory=list)
    registry_meta: RegistryServerMeta = field(default_factory=RegistryServerMeta)
    server_card_url: str | None = None
    declared_capabilities: list[str] = field(default_factory=list)
    protected_resource_metadata_url: str | None = None
    authorization_server_metadata_url: str | None = None
    declared_scopes: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    diagnostics: list[str] = field(default_factory=list)


@dataclass
class RegistryCache:
    """A deterministic cache of MCP Registry server metadata."""

    schema_version: str
    source_endpoint: str
    fetched_at: str
    servers: list[RegistryServerEntry] = field(default_factory=list)
    diagnostics: list[str] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
    last_synced_at: str | None = None


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _string_list(value: Any) -> list[str]:
    if isinstance(value, list):
        return [str(item).strip() for item in value if str(item).strip()]
    if isinstance(value, str) and value.strip():
        return [value.strip()]
    return []


def default_registry_cache_path() -> Path:
    """Return PMCP's stable registry cache path, independent of Path.cwd()."""
    cache_home = os.environ.get("XDG_CACHE_HOME")
    # Home-scoped (Consiliency/pmcp#372 round 22): refused while a checkout
    # controls the home directory.
    from pmcp.home_identity import home_path

    base = Path(cache_home).expanduser() if cache_home else home_path(".cache")
    return base / "pmcp" / "registry-cache.json"


def registry_private_enabled(config_value: bool | None = None) -> bool:
    """Opt-in flag (default OFF) for private registries + draft-schema tolerance.

    Aimed at developers debugging their own private MCP servers against PMCP.
    With it off, PMCP uses only the public registry and the GA-shaped behavior.

    Two sources, since roadmap v9's PRIVREG criterion specified "env var +
    config field" and only the env var was built (Consiliency/pmcp#139).
    `config_value` is the `allowPrivateRegistry` config field, or ``None`` when
    no config file states a preference.

    The env var wins **only when explicitly set**. Absence is not a preference:
    reading an unset env var as ``false`` would silently override a config file
    that said ``true``, which is the whole point of adding the field.
    """
    raw = os.environ.get(REGISTRY_ALLOW_PRIVATE_ENV)
    if raw is not None and raw.strip():
        return raw.strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    return bool(config_value)


def _is_loopback_endpoint_host(hostname: str) -> bool:
    if hostname.lower() == "localhost":
        return True
    try:
        return ip_address(hostname).is_loopback
    except ValueError:
        return False


def _private_endpoint_allowed(endpoint: str) -> bool:
    """Validate a private registry endpoint before trusting it.

    Requires ``https://`` (``http://`` only for loopback dev hosts) and rejects
    link-local / metadata hosts such as 169.254.169.254 even over TLS.
    """
    try:
        parsed = urlparse(endpoint)
        hostname = parsed.hostname
    except ValueError:
        return False
    if not parsed.scheme or not parsed.netloc or not hostname:
        return False
    try:
        address = ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and (
        address.is_link_local or address.is_multicast or address.is_unspecified
    ):
        return False
    if parsed.scheme == "https":
        return True
    return parsed.scheme == "http" and _is_loopback_endpoint_host(hostname)


def effective_registry_endpoint(
    default: str = DEFAULT_REGISTRY_ENDPOINT,
    config_value: bool | None = None,
) -> str:
    """Return the configured private registry endpoint only when opt-in is on.

    Flag off (default): the configured private endpoint is ignored and the
    public registry endpoint is used. When on, the endpoint must be a valid
    https:// (or loopback http://) URL that does not target a link-local or
    metadata host; otherwise it is rejected and the public endpoint is used.
    """
    if registry_private_enabled(config_value):
        private = os.environ.get(REGISTRY_PRIVATE_ENDPOINT_ENV, "").strip()
        if private:
            if _private_endpoint_allowed(private):
                return private
            logger.warning(
                "Ignoring %s: private registry endpoint must be https:// "
                "(or http://localhost) and must not target a link-local or "
                "metadata host.",
                REGISTRY_PRIVATE_ENDPOINT_ENV,
            )
    return default


#: The diagnostic of a read that was not made: see `private_registry_unusable`.
REGISTRY_PRIVATE_UNUSABLE = "registry_private_endpoint_unusable"


def private_registry_unusable(endpoint: str, config_value: bool | None = None) -> bool:
    """Is a private registry switched on, but *endpoint*, the one
    ``effective_registry_endpoint`` chose, not the private one? The public
    registry is then not to be asked in its place."""
    private = os.environ.get(REGISTRY_PRIVATE_ENDPOINT_ENV, "").strip()
    return registry_private_enabled(config_value) and endpoint != private


def _first_str(mapping: dict[str, Any], *keys: str) -> str | None:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _registry_base_url(data: dict[str, Any]) -> str | None:
    """The address of the package's registry, or ``None`` where none is given.

    One that is empty or not text is kept as a text that is no address, so that
    it never counts as npmjs.org. ``null`` is how the cache writes an absent one.
    """
    keys = ("registryBaseUrl", "registry_base_url")
    given = [data[key] for key in keys if data.get(key) is not None]
    if any(not isinstance(value, str) or not value.strip() for value in given):
        return "<no address>"
    return _first_str(data, *keys)


def _parse_package(data: Any) -> RegistryPackage | None:
    if not isinstance(data, dict):
        return None
    identifier = _first_str(data, "identifier", "package", "name")
    if not identifier:
        return None
    transport_data = data.get("transport")
    transport = None
    url = _first_str(data, "url", "remoteUrl", "remote_url")
    if isinstance(transport_data, dict):
        transport = _first_str(transport_data, "type")
        url = url or _first_str(transport_data, "url")
    elif isinstance(transport_data, str):
        transport = transport_data
    env_vars = _string_list(data.get("env_vars") or data.get("envVars"))
    for item in data.get("environmentVariables", []) or []:
        if isinstance(item, dict):
            name = _first_str(item, "name")
            if name and name not in env_vars:
                env_vars.append(name)
    return RegistryPackage(
        identifier=identifier,
        # The older schemas call it the registry's name.
        registry_type=_first_str(
            data, "registryType", "registry_type", "registryName", "registry_name"
        ),
        transport=transport,
        runtime_hint=_first_str(data, "runtimeHint", "runtime_hint", "runtime"),
        env_vars=env_vars,
        url=url,
        raw=dict(data),
        registry_base_url=_registry_base_url(data),
    )


def _parse_header_placeholders(value: Any) -> list[str]:
    headers: list[str] = []
    candidate: str | None
    if isinstance(value, dict):
        items: Any = value.items()
    elif isinstance(value, list):
        items = enumerate(value)
    else:
        return headers
    for key, item in items:
        if isinstance(item, str):
            candidate = item.strip()
            if candidate.startswith("${") and candidate.endswith("}"):
                candidate = candidate[2:-1].strip()
            elif not candidate.isidentifier():
                candidate = str(key).strip()
        elif isinstance(item, dict):
            candidate = _first_str(
                item,
                "env",
                "envVar",
                "env_var",
                "name",
                "placeholder",
            )
        else:
            candidate = str(key).strip()
        if candidate and candidate not in headers:
            headers.append(candidate)
    return headers


def _parse_remote(data: Any) -> RegistryRemote | None:
    if not isinstance(data, dict):
        return None
    transport_data = data.get("transport")
    transport = None
    url = _first_str(data, "url", "remoteUrl", "remote_url")
    if isinstance(transport_data, dict):
        transport = _first_str(transport_data, "type")
        url = url or _first_str(transport_data, "url")
    elif isinstance(transport_data, str):
        transport = transport_data
    if not transport and not url:
        return None
    headers = _parse_header_placeholders(
        data.get("headers")
        or data.get("headerPlaceholders")
        or data.get("header_placeholders")
    )
    return RegistryRemote(
        transport=transport,
        url=url,
        headers=headers,
        raw=dict(data),
    )


def _parse_meta(entry: dict[str, Any], server: dict[str, Any]) -> RegistryServerMeta:
    raw_meta = entry.get("_meta")
    meta = raw_meta if isinstance(raw_meta, dict) else {}
    official = meta.get("official") or entry.get("official") or server.get("official")
    official_meta = official if isinstance(official, dict) else {}
    is_latest = official_meta.get("isLatest")
    if not isinstance(is_latest, bool):
        direct = meta.get("isLatest") or server.get("isLatest")
        is_latest = direct if isinstance(direct, bool) else None
    return RegistryServerMeta(
        status=_first_str(meta, "status") or _first_str(server, "status"),
        is_latest=is_latest,
        raw=dict(meta),
    )


def _entry_payload(entry: Any) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    if not isinstance(entry, dict):
        return None, {}
    server = entry.get("server")
    if isinstance(server, dict):
        return server, entry
    return entry, entry


def _parse_entry(entry: Any) -> RegistryServerEntry | None:
    server, raw = _entry_payload(entry)
    if server is None:
        return None
    name = _first_str(server, "name", "id", "displayName", "display_name")
    if not name:
        return None
    packages = [
        package
        for package in (_parse_package(pkg) for pkg in server.get("packages", []) or [])
        if package is not None
    ]
    remotes = [
        remote
        for remote in (_parse_remote(item) for item in server.get("remotes", []) or [])
        if remote is not None
    ]
    diagnostics: list[str] = ["registry_metadata_read_only"]
    if not packages and not remotes:
        diagnostics.append("registry_entry_without_package")
    raw_auth = server.get("auth")
    auth: dict[str, Any] = raw_auth if isinstance(raw_auth, dict) else {}
    return RegistryServerEntry(
        name=name,
        description=_first_str(server, "description") or "",
        packages=packages,
        remotes=remotes,
        registry_meta=_parse_meta(raw, server),
        server_card_url=_first_str(server, "serverCardUrl", "server_card_url"),
        declared_capabilities=_string_list(server.get("capabilities")),
        protected_resource_metadata_url=_first_str(
            server,
            "protectedResourceMetadataUrl",
            "protected_resource_metadata_url",
        )
        or _first_str(
            auth, "protectedResourceMetadataUrl", "protected_resource_metadata_url"
        ),
        authorization_server_metadata_url=_first_str(
            server,
            "authorizationServerMetadataUrl",
            "authorization_server_metadata_url",
        )
        or _first_str(
            auth,
            "authorizationServerMetadataUrl",
            "authorization_server_metadata_url",
        ),
        declared_scopes=_string_list(
            server.get("scopes") or server.get("declared_scopes")
        ),
        raw=dict(raw),
        diagnostics=diagnostics,
    )


def _parse_cache_payload(payload: Any, endpoint: str) -> RegistryCache:
    diagnostics: list[str] = []
    if not isinstance(payload, dict):
        return RegistryCache(
            schema_version="registry-cache.v1",
            source_endpoint=endpoint,
            fetched_at=_now_iso(),
            diagnostics=["registry_payload_not_object"],
        )
    raw_servers = payload.get("servers", [])
    if not isinstance(raw_servers, list):
        raw_servers = []
        diagnostics.append("registry_servers_not_list")
    servers = []
    for item in raw_servers:
        parsed = _parse_entry(item)
        if parsed is None:
            diagnostics.append("registry_entry_skipped")
            continue
        servers.append(parsed)
    return RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint=endpoint,
        fetched_at=_now_iso(),
        servers=servers,
        diagnostics=diagnostics,
        raw=dict(payload),
    )


#: The kind of an npm package that another server than npmjs.org has. pmcp asks
#: npmjs.org alone, where the same name can be another package.
OTHER_NPM = "npm on another server"


def package_registry(package: RegistryPackage | None) -> str | None:
    """The kind of registry that has a package (``npm``, ``pypi``, ``oci``),
    in lower case, or ``None`` where the MCP Registry does not say."""
    if package is None or not package.registry_type:
        return None
    kind = package.registry_type.lower()
    base_url = (package.registry_base_url or NPM_REGISTRY_URL).rstrip("/").lower()
    return OTHER_NPM if kind == "npm" and base_url != NPM_REGISTRY_URL else kind


def main_package(entry: RegistryServerEntry) -> RegistryPackage | None:
    """The package to show for a server: its first npm package, since only npm
    packages can be registered, or else its first one."""
    npm = (pkg for pkg in entry.packages if package_registry(pkg) == "npm")
    return next(npm, entry.packages[0] if entry.packages else None)


def lists_package(listed: RegistryPackage, name: str) -> bool:
    """Is *name* a listed package? By PyPI's naming rules for a PyPI package;
    for any other in either case of letters, which the caller tells apart."""
    if package_registry(listed) == "pypi":
        return normalized_pypi_name(listed.identifier) == normalized_pypi_name(name)
    return listed.identifier.lower() == name.lower()


def _server_identity(entry: RegistryServerEntry) -> str:
    if entry.packages:
        # All of them: two servers can share their first package only, and two
        # registries can each have a package of one name.
        return " ".join(
            sorted({f"{package_registry(p)}:{p.identifier}" for p in entry.packages})
        )
    if entry.remotes and entry.remotes[0].url:
        return entry.remotes[0].url or entry.name
    return entry.name


def _dedupe_latest(servers: list[RegistryServerEntry]) -> list[RegistryServerEntry]:
    deduped: dict[str, RegistryServerEntry] = {}
    for entry in servers:
        key = _server_identity(entry)
        existing = deduped.get(key)
        if existing is None:
            deduped[key] = entry
            continue
        if entry.registry_meta.is_latest and not existing.registry_meta.is_latest:
            deduped[key] = entry
    return list(deduped.values())


async def _read_body_capped(
    resp: aiohttp.ClientResponse, max_bytes: int
) -> bytes | None:
    """Read a response body while enforcing ``max_bytes`` during the read.

    Returns None (without ever buffering the whole body) when the advertised
    or streamed size exceeds the cap, so a multi-GB response cannot OOM us.
    """
    content_length = resp.content_length
    if content_length is not None and content_length > max_bytes:
        return None
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.content.iter_chunked(65536):
        total += len(chunk)
        if total > max_bytes:
            return None
        chunks.append(chunk)
    return b"".join(chunks)


_WORD = r"[^\W_]+(?:['\u2019-][^\W_]+)*"
#: Text between two spaces that is an ordinary word, or some with commas between
#: them, in ordinary punctuation.
_ORDINARY = re.compile(
    rf"[(\"'\u201c\u2018]*({_WORD}(?:,{_WORD})*)[.,;!?)\"'\u201d\u2019]*"
)
_SENDABLE = re.compile(r"(?=.*[a-z])[a-z0-9-]{3,}")
#: Words that say nothing about a server, or that most names contain.
_COMMON_WORDS = frozenset(
    "a an and at by can find for from get how i in into is it mcp me my need of on "
    "or server servers some that the this to tool tools use using want we with".split()
)


def _too_long(word: str) -> bool:
    """Longer than ordinary words are, as keys and ids mostly are."""
    return len(word) > (12 if any(char.isdigit() for char in word) else 32)


def registry_search_words(query: str) -> tuple[tuple[str, ...], bool]:
    """The words of *query* to search the MCP Registry for, at most
    ``REGISTRY_MAX_PAGES``, in lower case; and whether others were left out.

    The registry's ``search`` finds the names that contain one text of at least
    3 characters. A whole phrase is in no name, so each word is a search of its
    own. Only ordinary words are taken: letters, digits and inner hyphens. The
    first thing that is none, such as a path, an assignment, an address or a
    key, ends the reading, for where it ends is not certain.
    """
    words: list[str] = []
    left_out = False
    for piece in query.split():
        ordinary = _ORDINARY.fullmatch(piece)
        found = ordinary[1].lower().split(",") if ordinary else []
        if not found or any(map(_too_long, found)):
            left_out = True
            break
        words += found
    telling = dict.fromkeys(word for word in words if word not in _COMMON_WORDS)
    sendable = [word for word in telling if _SENDABLE.fullmatch(word)]
    taken = tuple(sendable[:REGISTRY_MAX_PAGES])
    return taken, left_out or len(taken) < len(telling)


def registry_was_cut(cache: RegistryCache) -> bool:
    """Did a page or size limit end the read before the registry's list did?"""
    return not {"registry_page_cap", "registry_response_size_cap"}.isdisjoint(
        cache.diagnostics
    )


def _with_query(endpoint: str, params: dict[str, str]) -> str:
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

    split = urlsplit(endpoint)
    query = dict(parse_qsl(split.query, keep_blank_values=True))
    query.update(params)
    return urlunsplit(split._replace(query=urlencode(query)))


async def _fetch_registry_servers_uncached(
    endpoint: str,
    *,
    timeout: float,
    max_pages: int,
    max_response_bytes: int,
    updated_since: str | None = None,
    allow_draft_schema: bool = False,
    search: tuple[str, ...] = (),
) -> RegistryCache:
    diagnostics: list[str] = []
    servers: list[RegistryServerEntry] = []
    query_params = {"version": "latest"}
    if updated_since:
        query_params["updated_since"] = updated_since
    # Each search and the cursor of its next page. They take turns, so that a
    # word many names contain does not use up the pages of the others.
    waiting: deque[dict[str, str]] = deque(
        [{"search": word} for word in search] or [{}]
    )
    try:
        timeout_config = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(
            timeout=timeout_config, raise_for_status=True
        ) as session:
            for _ in range(max_pages):
                if not waiting:
                    break
                asked = waiting.popleft()
                url = _with_query(endpoint, {**query_params, **asked})
                # A redirect could carry the search words to another host.
                async with session.get(url, allow_redirects=not search) as resp:
                    body = await _read_body_capped(resp, max_response_bytes)
                if body is None:
                    diagnostics.append("registry_response_size_cap")
                    continue
                payload = load_json(body, source="registry response", encoding="utf-8")
                if not isinstance(payload, dict) or not isinstance(
                    payload.get("servers", ""), (list, type(None))
                ):
                    # Not an empty list, which can be written as null.
                    raise ValueError("no server list")
                cache = _parse_cache_payload(payload, endpoint)
                servers.extend(cache.servers)
                diagnostics.extend(cache.diagnostics)
                metadata = (
                    payload.get("metadata") if isinstance(payload, dict) else None
                )
                next_value = (
                    metadata.get("nextCursor") if isinstance(metadata, dict) else None
                )
                if isinstance(next_value, str) and next_value:
                    waiting.append({**asked, "cursor": next_value})
            if waiting:
                diagnostics.append("registry_page_cap")
    except Exception as exc:
        logger.info("MCP Registry fetch failed: %s", type(exc).__name__)
        failure = f"registry_fetch_failed:{type(exc).__name__}"
        if not search:
            return RegistryCache(
                schema_version="registry-cache.v1",
                source_endpoint=endpoint,
                fetched_at=_now_iso(),
                diagnostics=[failure],
            )
        # What was found for the other words still counts.
        diagnostics.append(failure)
    if allow_draft_schema:
        # Debugging mode: surface all versions, including draft/non-latest entries.
        latest_servers = list(servers)
        diagnostics.append("registry_draft_schema_allowed")
    else:
        latest_servers = [
            entry for entry in servers if entry.registry_meta.is_latest is not False
        ]
    return RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint=endpoint,
        fetched_at=_now_iso(),
        # In draft mode, surface every version; otherwise dedupe to the latest.
        servers=latest_servers
        if allow_draft_schema
        else _dedupe_latest(latest_servers),
        diagnostics=diagnostics,
        last_synced_at=_now_iso(),
    )


def registry_fetch_failed(cache: RegistryCache) -> bool:
    """A fetch failed if it surfaced a fetch-failure diagnostic."""
    return any(d.startswith("registry_fetch_failed") for d in cache.diagnostics)


async def _fetch_with_fallback(
    endpoint: str,
    *,
    timeout: float,
    max_pages: int,
    max_response_bytes: int,
    updated_since: str | None,
    fallback_cache: RegistryCache | None,
    allow_draft_schema: bool = False,
    search: tuple[str, ...] = (),
) -> RegistryCache:
    """Try an incremental fetch, fall back to full, then to the prior cache."""
    cache = await _fetch_registry_servers_uncached(
        endpoint,
        timeout=timeout,
        max_pages=max_pages,
        max_response_bytes=max_response_bytes,
        updated_since=updated_since,
        allow_draft_schema=allow_draft_schema,
        search=search,
    )
    if updated_since and registry_fetch_failed(cache):
        # Incremental attempt failed; degrade to a full fetch.
        cache = await _fetch_registry_servers_uncached(
            endpoint,
            timeout=timeout,
            max_pages=max_pages,
            max_response_bytes=max_response_bytes,
            allow_draft_schema=allow_draft_schema,
            search=search,
        )
    if registry_fetch_failed(cache) and fallback_cache is not None:
        # Full fetch also failed; keep the previously-cached servers. Return a
        # copy so the caller-owned fallback object is never mutated.
        return replace(
            fallback_cache,
            diagnostics=list(fallback_cache.diagnostics)
            + ["registry_fetch_degraded_to_cache"],
        )
    return cache


async def fetch_registry_servers(
    endpoint: str = DEFAULT_REGISTRY_ENDPOINT,
    *,
    timeout: float = 5.0,
    max_pages: int = REGISTRY_MAX_PAGES,
    max_response_bytes: int = 2_000_000,
    use_in_process_cache: bool = True,
    updated_since: str | None = None,
    fallback_cache: RegistryCache | None = None,
    allow_draft_schema: bool = False,
    search: tuple[str, ...] = (),
) -> RegistryCache:
    """Fetch and parse the MCP Registry without leaking network errors.

    With ``updated_since`` (an RFC3339 timestamp) the request adds
    ``updated_since`` alongside ``version=latest`` for an incremental delta
    fetch. A failed incremental attempt degrades to a full fetch, and a failed
    full fetch degrades to ``fallback_cache`` rather than crashing.

    ``allow_draft_schema`` (opt-in debugging mode) surfaces all versions,
    including draft/non-latest entries, instead of filtering to the latest.

    ``search`` sends each of its words (``registry_search_words``) to the
    registry and reads the servers whose names contain one of them; together
    they take at most ``max_pages`` pages. A search is not kept in memory.
    """
    key = (
        endpoint,
        timeout,
        max_pages,
        max_response_bytes,
        updated_since,
        allow_draft_schema,
    )
    now = time.monotonic()
    if use_in_process_cache and not search:
        cached = _IN_PROCESS_CACHE.get(key)
        if cached is not None and now - cached[0] < REGISTRY_CACHE_TTL_SECONDS:
            return cached[1]
        task = _IN_PROCESS_TASKS.get(key)
        if task is not None:
            return await task
        task = asyncio.create_task(
            _fetch_with_fallback(
                endpoint,
                timeout=timeout,
                max_pages=max_pages,
                max_response_bytes=max_response_bytes,
                updated_since=updated_since,
                fallback_cache=fallback_cache,
                allow_draft_schema=allow_draft_schema,
            )
        )
        _IN_PROCESS_TASKS[key] = task
        try:
            cache = await task
        finally:
            _IN_PROCESS_TASKS.pop(key, None)
        # Don't cache a failed/degraded fetch — a transient blip must not block
        # recovery for the full TTL window.
        degraded = "registry_fetch_degraded_to_cache" in cache.diagnostics
        if not registry_fetch_failed(cache) and not degraded:
            _IN_PROCESS_CACHE[key] = (time.monotonic(), cache)
        return cache
    return await _fetch_with_fallback(
        endpoint,
        timeout=timeout,
        max_pages=max_pages,
        max_response_bytes=max_response_bytes,
        updated_since=updated_since,
        fallback_cache=fallback_cache,
        allow_draft_schema=allow_draft_schema,
        search=search,
    )


def clear_in_process_cache() -> None:
    """Drop the in-process registry cache and any in-flight fetch. **Tests only.**

    ``_IN_PROCESS_CACHE`` is keyed by the whole fetch shape -- endpoint, timeout,
    max_pages, max_response_bytes, updated_since, allow_draft_schema -- and held
    for ``REGISTRY_CACHE_TTL_SECONDS`` (300 s). In one pytest process that is
    longer than the whole session, so a payload the first test cached for
    ``DEFAULT_REGISTRY_ENDPOINT`` is what every later test receives, and a test
    that asserts on a fetch it believes it performed is really asserting on an
    earlier test's fixture. ``_IN_PROCESS_TASKS`` is worse: it holds live
    ``asyncio.Task`` objects whose event loop pytest-asyncio has already closed.

    Production never calls this -- the cache is process-wide on purpose. It is a
    test seam in the voice of ``env_store.reset_dotenv_keys``.

    Synchronous, and deliberately awaits nothing: it is called from an autouse
    fixture with no running loop. A task whose loop is closed raises
    ``RuntimeError`` from ``cancel()`` (only once it has actually started and is
    parked on a waiter), which is caught here rather than escaping into teardown.
    """
    for task in _IN_PROCESS_TASKS.values():
        if not task.done():
            try:
                task.cancel()
            except RuntimeError:
                # Its loop is already closed; the task dies with the loop.
                pass
    _IN_PROCESS_TASKS.clear()
    _IN_PROCESS_CACHE.clear()


def _cache_path(cache_path: Path | None) -> Path | None:
    """The cache's location, or ``None`` when it has none: the home directory
    is unknown or not the operator's (Consiliency/pmcp#382). There is no cache
    then, to read or to write; no other directory is used instead."""
    from pmcp.home_identity import HomeInsideCheckoutError

    if cache_path is not None:
        return cache_path
    try:
        return default_registry_cache_path()
    except (HomeInsideCheckoutError, RuntimeError):
        # RuntimeError: pathlib, for a `~` in $XDG_CACHE_HOME it cannot expand.
        return None


def load_registry_cache(cache_path: Path | None = None) -> RegistryCache | None:
    """Load a deterministic registry cache, returning None on failure."""
    path = _cache_path(cache_path)
    if path is None:
        return None
    try:
        payload = load_json(path.read_text(), source="registry cache")
    except Exception:
        return None
    if not isinstance(payload, dict):
        return None
    cache = _parse_cache_payload(payload, str(payload.get("source_endpoint", "")))
    cache.schema_version = str(payload.get("schema_version", "registry-cache.v1"))
    cache.fetched_at = str(payload.get("fetched_at", cache.fetched_at))
    cache.diagnostics = _string_list(payload.get("diagnostics")) + cache.diagnostics
    last_synced = payload.get("last_synced_at")
    cache.last_synced_at = last_synced if isinstance(last_synced, str) else None
    return cache


def save_registry_cache(cache: RegistryCache, cache_path: Path | None = None) -> None:
    """Save registry cache JSON atomically with owner-only (0600) permissions.

    The payload is written to a temp file beside the cache then atomically
    ``os.replace``d into place, so a crash mid-write cannot corrupt the cache. A
    symlinked cache file is written through to its target, not replaced
    (``pmcp.atomic_write``). Nothing is written while the cache has no location
    (:func:`_cache_path`).
    """
    path = _cache_path(cache_path)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(asdict(cache), indent=2, sort_keys=True) + "\n"
    # confine_to=None: $XDG_CACHE_HOME or ~/.cache, or a path the library
    # caller passed explicitly -- never derived from a checkout.
    atomic_write(
        path,
        payload.encode("utf-8"),
        confine_to=None,
        mode=0o600,
        prefix=f".{path.name}.",
        suffix=".tmp",
    )
