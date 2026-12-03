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
from urllib.parse import urlsplit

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

_BLOCK_KEYS = frozenset({"origin", "revision", "route_allowlist", "credential_ref"})
_REQUIRED_KEYS = frozenset({"origin", "revision", "route_allowlist"})
_CREDENTIAL_REF = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_PRINTABLE_ASCII = re.compile(r"[!-~]+")
_DEFAULT_PORTS = {"http": 80, "https": 443}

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


def _canonical_origin(value: str) -> str | None:
    """``scheme://host[:port]`` of ``value``, or ``None`` when it has none.

    ``https`` for any host, ``http`` for a loopback host only. Userinfo and
    fragments refuse. Default ports are omitted, so one origin has exactly one
    spelling.
    """
    if _PRINTABLE_ASCII.fullmatch(value) is None:
        return None
    try:
        parts = urlsplit(value)
        port = parts.port
    except ValueError:
        return None
    scheme = parts.scheme
    host = parts.hostname
    if scheme not in _DEFAULT_PORTS or not host:
        return None
    if parts.username is not None or parts.password is not None or parts.fragment:
        return None
    if "%" in host:
        return None
    if scheme == "http" and not _is_loopback(host):
        return None
    rendered_host = f"[{host}]" if ":" in host else host
    if port is None or port == _DEFAULT_PORTS[scheme]:
        return f"{scheme}://{rendered_host}"
    return f"{scheme}://{rendered_host}:{port}"


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _origin_refusal(origin: Any, endpoint: str) -> str | None:
    if not isinstance(origin, str):
        return BAD_ORIGIN
    expected = _canonical_origin(endpoint)
    if expected is None or _canonical_origin(origin) != origin:
        return BAD_ORIGIN
    # The origin names only an origin: no path, query or trailing slash.
    if origin != expected:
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


def modern_claim_refusals(configs: Iterable[ResolvedServerConfig]) -> list[str]:
    """The fixed refusal reasons of the effective configs' opt-in claims.

    Empty when no claim refuses. ``second_peer`` is listed once when more
    than one entry claims an opt-in, valid or not.
    """
    claims = [
        config
        for config in configs
        if config.modern_definition is not None or config.modern_refusal is not None
    ]
    reasons = sorted(
        {config.modern_refusal for config in claims if config.modern_refusal}
    )
    if len(claims) > 1:
        reasons.append(SECOND_PEER)
    return reasons


def effective_modern_peer(
    configs: Iterable[ResolvedServerConfig],
) -> ModernPeerConfig | None:
    """The single effective operator definition, or ``None``.

    ``configs`` is the loader's effective set (one entry per name, project
    first). Exactly one claim, and it valid, selects that definition. No
    claim selects none. A second claim refuses every claim atomically, and a
    refused claim selects none.
    """
    configs = list(configs)
    reasons = modern_claim_refusals(configs)
    if reasons:
        logger.warning("Modern downstream peer not enabled: %s", ", ".join(reasons))
        return None
    for config in configs:
        if config.modern_definition is not None:
            return config.modern_definition
    return None
