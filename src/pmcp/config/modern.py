"""The operator's modern downstream peer definition (v14 MODERN, M2).

One operator definition may opt one streamable HTTP server entry in to the
modern downstream adapter (``specs/mcp-downstream-adapter.md``). The opt-in is
a ``modern`` block on that entry in an operator source -- user-scope config or
the ``-c``/``PMCP_CONFIG`` file::

    "mcpServers": {
      "peer": {
        "type": "http",
        "url": "https://peer.example/mcp",
        "modern": {
          "origin": "https://peer.example",
          "revision": "2026-07-28",
          "route_allowlist": ["tools/call"],
          "credential_ref": "PEER_TOKEN"
        }
      }
    }

Defaults select no peer and write no state. A project file, a manifest, a
peer or an incoming request cannot opt in: the loader parses the block only
from an operator source, and a project entry of the same name shadows the
operator's entry and so removes the opt-in. A refused block still counts as an
opt-in claim, and more than one claim refuses them all, so an invalid or second
definition never leaves another one enabled.

The effective result is ``ModernPeerConfig | None``. ``gateway.refresh``
compares it with the last delivered value and, on an accepted refresh,
delivers a change to the client manager's ``on_modern_config_changed(previous,
current)``; removal and shadowing deliver ``current=None``.

Every diagnostic here is a fixed reason code: no origin, URL, route or
reference value is logged or returned.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import logging
import re
from collections.abc import Iterable
from typing import Any, Protocol

from pmcp.types import ModernPeerConfig, ResolvedServerConfig

logger = logging.getLogger(__name__)

__all__ = [
    "MODERN_BASE_REVISION",
    "MODERN_ROUTES",
    "ModernConfigConsumer",
    "ModernPeerConfig",
    "effective_modern_peer",
    "modern_claim_refusals",
    "parse_modern_definition",
    "operator_claim_names",
    "raw_modern_claim_names",
]

#: The one base revision a modern definition may name.
MODERN_BASE_REVISION = "2026-07-28"

#: Routes an operator may allow. Each route covers its own ordinary operation
#: and the catalog listing it needs (``tools/list`` for ``tools/call``, ...).
MODERN_ROUTES: frozenset[str] = frozenset(
    {"tools/call", "resources/read", "prompts/get"}
)

#: Server entry types that are streamable HTTP. ``remote`` (auto-detected),
#: ``sse`` and local entries are ineligible: modern stdio stays disabled.
_ELIGIBLE_TYPES = frozenset({"http", "streamable-http"})
_OPERATOR_SOURCES = frozenset({"user", "custom"})

_BLOCK_KEYS = frozenset({"origin", "revision", "route_allowlist", "credential_ref"})
_REQUIRED_KEYS = frozenset({"origin", "revision", "route_allowlist"})
_CREDENTIAL_REF = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_PRINTABLE_ASCII = re.compile(r"[!-~]+")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_LDH_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")

#: Fixed refusal reasons (no value is ever attached).
MALFORMED = "malformed_definition"
INELIGIBLE_TRANSPORT = "ineligible_transport"
BAD_ORIGIN = "bad_origin"
BAD_REVISION = "bad_revision"
BAD_ROUTE_ALLOWLIST = "bad_route_allowlist"
BAD_CREDENTIAL_REF = "bad_credential_ref"
SECOND_PEER = "second_peer"


class ModernConfigConsumer(Protocol):
    """The client manager's side of IF-M2 (implemented by SL-1)."""

    async def on_modern_config_changed(
        self,
        previous: ModernPeerConfig | None,
        current: ModernPeerConfig | None,
    ) -> None: ...


def _canonical_host(host: str) -> bool:
    """A host in its one canonical spelling: lowercase LDH labels (no empty
    label, so no trailing dot), or a dotted-quad IPv4 address exactly as
    ``ipaddress`` renders it. Anything else -- placeholders such as
    ``${VAR}``, underscores, legacy numeric forms -- is refused, not
    rewritten."""
    if not host or len(host) > 253 or host != host.lower():
        return False
    labels = host.split(".")
    if labels[-1][:1].isdigit():
        try:
            return str(ipaddress.IPv4Address(host)) == host
        except ValueError:
            return False
    return labels[-1][:1].isalpha() and all(
        _LDH_LABEL.fullmatch(label) for label in labels
    )


def _split_url(value: str) -> tuple[str, str, int | None, str] | None:
    """``(scheme, host, port, rest)`` of an absolute ``http``/``https`` URL
    spelled canonically, or ``None``.

    Parsed by hand rather than with ``urlsplit``, which lowercases hosts and
    accepts spellings other parsers read differently. Printable ASCII only;
    no backslash, fragment or userinfo. A bracketed host must be IPv6 in the
    compressed lowercase form ``ipaddress`` renders, without a zone. A port
    is plain decimal from 1 to 65535. ``rest`` is the path and query.
    """
    if _PRINTABLE_ASCII.fullmatch(value) is None or "\\" in value or "#" in value:
        return None
    scheme, separator, remainder = value.partition("://")
    if not separator or scheme not in _DEFAULT_PORTS:
        return None
    cut = min(
        (index for index in (remainder.find("/"), remainder.find("?")) if index >= 0),
        default=len(remainder),
    )
    authority, rest = remainder[:cut], remainder[cut:]
    if "@" in authority:
        return None
    port_text: str | None
    if authority.startswith("["):
        close = authority.find("]")
        if close < 0:
            return None
        host, after = authority[: close + 1], authority[close + 1 :]
        inner = host[1:-1]
        if "%" in inner:
            return None
        try:
            if str(ipaddress.IPv6Address(inner)) != inner:
                return None
        except ValueError:
            return None
        if after and not after.startswith(":"):
            return None
        port_text = after[1:] if after else None
    else:
        host, colon, port_text_raw = authority.partition(":")
        port_text = port_text_raw if colon else None
        if not _canonical_host(host):
            return None
    port: int | None = None
    if port_text is not None:
        # Length first: int() of an oversize decimal string raises.
        if not 1 <= len(port_text) <= 5 or not port_text.isdigit():
            return None
        if port_text != str(int(port_text)):
            return None
        port = int(port_text)
        if not 1 <= port <= 65535:
            return None
    return scheme, host, port, rest


def _canonical_origin(value: str) -> str | None:
    """``scheme://host[:port]`` of ``value``, or ``None`` when it has none.

    ``https`` for any host, ``http`` for a loopback host only. Default ports
    are omitted, so one origin has exactly one spelling.
    """
    parts = _split_url(value)
    if parts is None:
        return None
    scheme, host, port, _rest = parts
    if scheme == "http" and not _is_loopback(host):
        return None
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{host}"
    return f"{scheme}://{host}:{port}"


def _is_loopback(host: str) -> bool:
    """``localhost``, ``127.0.0.0/8`` or ``[::1]``. IPv6 forms embedding an
    IPv4 address (``[::ffff:127.0.0.1]``) are not loopback here: whether
    ``ipaddress`` calls them loopback varies by Python release."""
    if host in ("localhost", "[::1]"):
        return True
    try:
        return ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        return False


def _origin_refusal(origin: Any, endpoint: str) -> str | None:
    if not isinstance(origin, str):
        return BAD_ORIGIN
    expected = _canonical_origin(endpoint)
    # The origin names only an origin, in its one spelling: no path, query,
    # trailing slash or default port -- and the endpoint's.
    if expected is None or _canonical_origin(origin) != origin or origin != expected:
        return BAD_ORIGIN
    return None


def _route_allowlist(value: Any) -> frozenset[str] | None:
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(route, str) and route in MODERN_ROUTES for route in value):
        return None
    routes = frozenset(value)
    if len(routes) != len(value):
        return None
    return routes


def _definition_id(fields: dict[str, Any]) -> str:
    canonical = json.dumps(fields, sort_keys=True, separators=(",", ":"))
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def parse_modern_definition(
    name: str, source: str, config: object
) -> ModernPeerConfig | str:
    """Parse one operator entry's ``modern`` block.

    ``config`` is the entry's parsed config model, ``source`` its operator
    source (``user`` or ``custom``). Returns the frozen definition or a fixed
    refusal reason.
    """
    block = getattr(config, "modern", None)
    if not isinstance(block, dict):
        return MALFORMED
    keys = set(block)
    if not keys <= _BLOCK_KEYS or not _REQUIRED_KEYS <= keys:
        return MALFORMED
    if getattr(config, "type", None) not in _ELIGIBLE_TYPES:
        return INELIGIBLE_TRANSPORT
    endpoint = getattr(config, "url", None)
    if not isinstance(endpoint, str):
        return BAD_ORIGIN
    origin = block["origin"]
    refusal = _origin_refusal(origin, endpoint)
    if refusal is not None:
        return refusal
    revision = block["revision"]
    if not isinstance(revision, str) or revision != MODERN_BASE_REVISION:
        return BAD_REVISION
    routes = _route_allowlist(block["route_allowlist"])
    if routes is None:
        return BAD_ROUTE_ALLOWLIST
    credential_ref = block.get("credential_ref")
    if credential_ref is not None and (
        not isinstance(credential_ref, str)
        or _CREDENTIAL_REF.fullmatch(credential_ref) is None
    ):
        return BAD_CREDENTIAL_REF
    definition_id = _definition_id(
        {
            "version": 1,
            "server_name": name,
            "source": source,
            "endpoint": endpoint,
            "origin": origin,
            "revision": revision,
            "route_allowlist": sorted(routes),
            "credential_ref": credential_ref,
        }
    )
    return ModernPeerConfig(
        origin=origin,
        revision=revision,
        route_allowlist=routes,
        credential_ref=credential_ref,
        definition_id=definition_id,
        server_name=name,
        endpoint=endpoint,
    )


def operator_claim_names(content: bytes) -> list[str] | None:
    """Names of the entries carrying a ``modern`` key in one operator config
    file's bytes, or ``None`` when the file is malformed for claim purposes:
    not strict JSON, a duplicate object key at any depth (a later duplicate
    could hide or replace an opt-in), a non-object root or a non-object
    ``mcpServers``. A malformed operator file counts as a claim, so it fails
    closed. No parser message is kept."""
    duplicate = False

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        nonlocal duplicate
        if len({key for key, _ in items}) != len(items):
            duplicate = True
        return dict(items)

    try:
        data = json.loads(content, object_pairs_hook=pairs)
    except Exception:
        return None
    if duplicate or not isinstance(data, dict):
        return None
    if "mcpServers" in data and not isinstance(data["mcpServers"], dict):
        return None
    return raw_modern_claim_names(data)


def raw_modern_claim_names(data: object) -> list[str]:
    """Names of the entries in a parsed operator config document that carry a
    ``modern`` key, whatever its value and whether or not the entry itself is
    valid. Read from the raw document, before entry coercion or validation can
    drop an entry, so a dropped entry still counts as an opt-in claim."""
    if not isinstance(data, dict):
        return []
    servers = data.get("mcpServers")
    if not isinstance(servers, dict):
        return []
    return [
        name
        for name, entry in servers.items()
        if isinstance(name, str) and isinstance(entry, dict) and "modern" in entry
    ]


def _claim(config: ResolvedServerConfig) -> ModernPeerConfig | str | None:
    """This entry's opt-in claim: ``None`` for no claim, else the verified
    definition or a fixed refusal reason.

    Only an operator-source entry can claim. A definition counts only if it
    is exactly what the entry's own ``modern`` block yields, so a definition
    set on a config any other way (another name, another source, a plain
    mapping coerced by validation) refuses.
    """
    if config.source not in _OPERATOR_SOURCES:
        return None
    if config.modern_refusal is not None:
        return config.modern_refusal
    definition = config.modern_definition
    if definition is None:
        return None
    if parse_modern_definition(config.name, config.source, config.config) != definition:
        return MALFORMED
    return definition


def modern_claim_refusals(configs: Iterable[ResolvedServerConfig]) -> list[str]:
    """The fixed refusal reasons of the effective configs' opt-in claims.

    Empty when no claim refuses. ``second_peer`` is listed once when more
    than one entry claims an opt-in, valid or not. (The loader also counts
    claims whose entries it dropped, and marks the survivors ``second_peer``.)
    """
    claims = [claim for claim in map(_claim, configs) if claim is not None]
    reasons = sorted({claim for claim in claims if isinstance(claim, str)})
    if len(claims) > 1 and SECOND_PEER not in reasons:
        reasons.append(SECOND_PEER)
    return reasons


def effective_modern_peer(
    configs: Iterable[ResolvedServerConfig],
) -> ModernPeerConfig | None:
    """The single effective operator definition, or ``None``.

    ``configs`` is the loader's effective set (one entry per name, project
    first). Exactly one verified claim selects that definition. No claim
    selects none. A second claim refuses every claim atomically, and a
    refused claim selects none.
    """
    configs = list(configs)
    reasons = modern_claim_refusals(configs)
    if reasons:
        logger.warning("Modern downstream peer not enabled: %s", ", ".join(reasons))
        return None
    for claim in map(_claim, configs):
        if isinstance(claim, ModernPeerConfig):
            return claim
    return None
