"""Resource origin routing and blob fidelity (v14 REPAIR packet R8, C10).

Every handler-level test enters the real ``GatewayServer._handle_list_resources``
/ ``_handle_read_resource`` and the real ``ClientManager`` index and read
paths. The one stand-in is ``ClientManager._send_request``: the boundary at
which a request would leave for a downstream server, replaced by a recorder
so a test can assert exactly which origin was dispatched to, and with what.

Cases marked ``slow`` build a maximum-size matcher or scan a maximum-size
blob. The default selection (``-m 'not live and not slow'``) leaves them out;
they run on the designated test host only (``-m slow``).
"""

from __future__ import annotations

import asyncio
import base64
import gc
import json
import logging
import random
import sys
import threading
import tracemalloc
from array import array
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from mcp.server.connection import Connection
from mcp.server.context import ServerRequestContext
from mcp.server.session import ServerSession
from mcp.types import (
    BlobResourceContents,
    ReadResourceRequestParams,
    TextResourceContents,
)

import pmcp.client.manager as manager_module
from pmcp import resource_routing as routing
from pmcp import secret_registry as registry
from pmcp.client.manager import ClientManager, ManagedClient, _parse_resource_entries
from pmcp.client.result_guard import FILES_META_KEY, sanitize_files_metadata
from pmcp.resource_routing import (
    GUIDANCE_RESOURCE_URI,
    MAX_RESOURCE_BLOB_DECODED_BYTES,
    MAX_RESOURCE_BLOB_ENCODED_BYTES,
    MAX_RESOURCE_BLOB_SCAN_WORK_BYTES,
    MAX_RESOURCE_CONTENT_ITEMS,
    MAX_RESOURCE_SECRET_FORM_BYTES,
    MAX_RESOURCE_SECRET_FORMS,
    ResourceReadRefused,
    UnknownResource,
    admit_resource_contents,
    content_resource_uri,
    listed_resource_uris,
    qualify_resource_uri,
    redact_resource_result,
    resolve_resource_uri,
    safe_resource_meta,
)
from pmcp.policy.policy import PolicyManager
from pmcp.server import GatewayServer, _described_errors
from pmcp.types import (
    GatewayPolicy,
    ResourceInfo,
    ServerPolicy,
    ServerStatus,
    ServerStatusEnum,
)

_PROTOCOL_VERSION = "2025-11-25"

#: Synthetic values only: nothing here is, or is shaped like, a real credential.
SECRET = "registered-synthetic-value-0001"
UNICODE_SECRET = "régistered-sÿnthetic-válue-✓"
ESCAPED_SECRET = 'registered "quoted"\nvalue\\0001'
#: A registered value that is itself canonical padded base64 text.
BASE64_SHAPED_SECRET = "UkVHSVNURVJFRFZBTFVFMDAx"

LIMITS = {
    "work_limit": MAX_RESOURCE_BLOB_SCAN_WORK_BYTES,
    "max_forms": MAX_RESOURCE_SECRET_FORMS,
    "max_form_bytes": MAX_RESOURCE_SECRET_FORM_BYTES,
}


def _make_ctx() -> ServerRequestContext[Any, Any]:
    connection = Connection.from_envelope(_PROTOCOL_VERSION, None, None)
    session = ServerSession(MagicMock(), connection)
    return ServerRequestContext(
        session=session,
        lifespan_context={},
        protocol_version=_PROTOCOL_VERSION,
        method="test",
    )


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _blob_item(data: bytes, **extra: Any) -> dict[str, Any]:
    return {"uri": "file:///blob.bin", "blob": _b64(data), **extra}


class Gateway:
    """A real gateway server over a real manager, with recorded dispatch."""

    #: Every way the manager could bring a server up. A resource read must
    #: reach none of them.
    CONNECT_ENTRY_POINTS = (
        "ensure_connected",
        "connect_server",
        "restart_server",
        "_connect_with_retry",
        "_reconnect_loop",
    )

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        listings: dict[str, list[dict[str, Any]]],
        *,
        policy: dict[str, Any] | None = None,
    ) -> None:
        policy_file = tmp_path / "policy.yaml"
        policy_file.write_text(json.dumps(policy or {}))
        self.server = GatewayServer(project_root=tmp_path, policy_path=policy_file)
        self.manager: ClientManager = self.server._client_manager
        #: (server, method, downstream uri) for every dispatched request.
        self.calls: list[tuple[str, str, str]] = []
        #: (server, downstream uri) -> the result that server returns.
        self.replies: dict[tuple[str, str], Any] = {}
        #: Names of connect/start entry points that were reached.
        self.connects: list[str] = []
        for name, listing in listings.items():
            self.add_server(name, listing)
        monkeypatch.setattr(self.manager, "_send_request", self._send)
        for attr in self.CONNECT_ENTRY_POINTS:
            monkeypatch.setattr(self.manager, attr, self._forbidden(attr))
        monkeypatch.setattr(
            self.manager,
            "_schedule_reconnect",
            lambda *a, **k: self.connects.append("_schedule_reconnect"),
        )
        monkeypatch.setattr(
            self.server._gateway_tools, "provision", self._forbidden("provision")
        )

    def add_server(
        self,
        name: str,
        listing: list[dict[str, Any]],
        *,
        status: ServerStatusEnum = ServerStatusEnum.ONLINE,
        transport: bool = True,
    ) -> None:
        server_status = ServerStatus(
            name=name,
            status=status,
            tool_count=0,
            protocol_version=_PROTOCOL_VERSION,
        )
        # The result guard's audit observation names the server from its
        # config, as a real connection's config does.
        config = MagicMock()
        config.name = name
        self.manager._clients[name] = ManagedClient(
            config=config,
            process=MagicMock() if transport else None,
            status=server_status,
        )
        self.manager._servers[name] = server_status
        # The real initial-discovery index path.
        self.manager._index_resources(name, listing)

    def _forbidden(self, name: str) -> Any:
        async def reached(*args: Any, **kwargs: Any) -> Any:
            self.connects.append(name)
            raise AssertionError(f"a resource read reached {name}")

        return reached

    async def _send(
        self,
        managed: ManagedClient,
        method: str,
        params: dict[str, Any],
        tool_id: str = "",
        timeout_ms: int = 30000,
    ) -> Any:
        name = managed.status.name
        uri = params["uri"]
        self.calls.append((name, method, uri))
        default = {"contents": [{"uri": uri, "text": f"text served by {name}"}]}
        return self.replies.get((name, uri), default)

    async def list(self) -> list[Any]:
        result = await self.server._handle_list_resources(_make_ctx(), None)
        return list(result.resources)

    async def list_uris(self) -> list[str]:
        return [resource.uri for resource in await self.list()]

    async def read(self, uri: str) -> list[Any]:
        result = await self.server._handle_read_resource(
            _make_ctx(), ReadResourceRequestParams(uri=uri)
        )
        return list(result.contents)

    async def refused(self, uri: str) -> ResourceReadRefused:
        with pytest.raises(ResourceReadRefused) as caught:
            await self.read(uri)
        return caught.value

    async def read_as_registered(self, uri: str) -> list[Any]:
        """A read through the wrapper the server registers its request
        handlers under, so what escapes is what the SDK would put on the wire."""
        handler = _described_errors(self.server._handle_read_resource)
        result = await handler(_make_ctx(), ReadResourceRequestParams(uri=uri))
        return list(result.contents)

    async def list_as_registered(self) -> list[Any]:
        handler = _described_errors(self.server._handle_list_resources)
        return list((await handler(_make_ctx(), None)).resources)


def _entry(uri: str, **extra: Any) -> dict[str, Any]:
    return {"uri": uri, "name": uri.rsplit("/", 1)[-1] or "entry", **extra}


def _inject_forms(forms: set[str]) -> None:
    """Put forms straight into the registry, as one registration would.

    ``register_secret_value`` recompiles its redaction pattern on every call,
    which makes registering thousands of values to reach a bound needlessly
    slow; the byte scanner reads only ``_values`` and ``_generation``.
    """
    import re

    with registry._lock:
        registry._values.update(forms)
        registry._generation += 1
        registry._pattern = re.compile("|".join(re.escape(f) for f in forms))


@pytest.fixture
def scans(monkeypatch: pytest.MonkeyPatch) -> list[registry.RegisteredByteScan]:
    """Every byte scan's accounting, in order."""
    seen: list[registry.RegisteredByteScan] = []
    real = registry.scan_registered_bytes

    def recording(*args: Any, **kwargs: Any) -> registry.RegisteredByteScan:
        result = real(*args, **kwargs)
        seen.append(result)
        return result

    monkeypatch.setattr(registry, "scan_registered_bytes", recording)
    return seen


@pytest.fixture
def whole_scan_trap(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Replace the unrestricted whole-result scanner with a trap that fails
    the moment it is handed a blob, on every path that calls it."""
    seen: list[Any] = []
    real = registry.redact_registered_in

    def holds_blob(value: Any) -> bool:
        if isinstance(value, dict):
            return "blob" in value or any(holds_blob(v) for v in value.values())
        if isinstance(value, list):
            return any(holds_blob(v) for v in value)
        return False

    def trap(value: Any) -> Any:
        assert not holds_blob(value), "the whole-result scanner was handed a blob"
        seen.append(value)
        return real(value)

    monkeypatch.setattr(registry, "redact_registered_in", trap)
    monkeypatch.setattr(manager_module, "redact_registered_in", trap)
    import pmcp.server as server_module

    monkeypatch.setattr(server_module, "redact_registered_in", trap)
    return seen


@pytest.fixture
def admissions(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Results that entered the manager's admission path."""
    seen: list[Any] = []
    real = manager_module.admit_resource_contents

    async def recording(result: Any, **kwargs: Any) -> None:
        seen.append(result)
        await real(result, **kwargs)

    monkeypatch.setattr(manager_module, "admit_resource_contents", recording)
    return seen


# --- qualification ------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (("a/b", "c"), ("a", "b/c")),
        (("a::b", "c"), ("a", "b::c")),
        (("a", "x/y"), ("a/x", "y")),
        (("srv", "file:///a b"), ("srv", "file:///a%20b")),
        (("sérvér", "file:///ü"), ("server", "file:///u")),
    ],
)
def test_qualified_uri_round_trip_is_canonical(
    first: tuple[str, str], second: tuple[str, str]
) -> None:
    """Segments stay separate: no delimiter in a name or URI moves the
    boundary, and each pair has exactly one qualified spelling."""
    known = {first[0], second[0]}
    one = qualify_resource_uri(*first)
    two = qualify_resource_uri(*second)
    assert one != two
    assert one.startswith("pmcp://resource/") and "=" not in one
    for pair, qualified in ((first, one), (second, two)):
        resolved = resolve_resource_uri(qualified, [], known_server_names=known)
        assert (resolved.server_name, resolved.uri) == pair
        assert resolved.resource_id == f"{pair[0]}::{pair[1]}"
        assert resolved.listed is False


def _malformed_qualifications() -> list[str]:
    server = qualify_resource_uri("A", "file:///a.txt").split("/")[3]
    uri = qualify_resource_uri("A", "file:///a.txt").split("/")[4]
    return [
        "pmcp://resource/",
        f"pmcp://resource/{server}",
        f"pmcp://resource/{server}/",
        f"pmcp://resource//{uri}",
        f"pmcp://resource/{server}/{uri}/extra",
        f"pmcp://resource/{server}/{uri}=",
        f"pmcp://resource/{server}=/{uri}",
        f"pmcp://resource/{server}/{uri}?x=1",
        f"pmcp://resource/{server}/{uri}#frag",
        # "QQ" is the canonical encoding of "A"; "QR" decodes to the same byte
        # with nonzero trailing bits.
        f"pmcp://resource/QR/{uri}",
        # A length no base64 text has, and bytes that are not UTF-8.
        f"pmcp://resource/QQQQQ/{uri}",
        f"pmcp://resource/_w/{uri}",
        f"pmcp://resource/{server}/Zm9v+g",
        f"pmcp://resource/{server}/Zm 9v",
        # The reserved scheme in any other spelling or path.
        f"PMCP://resource/{server}/{uri}",
        f"Pmcp://Resource/{server}/{uri}",
        f"pmcp://RESOURCE/{server}/{uri}",
        f" pmcp://resource/{server}/{uri}",
        f"pm\tcp://resource/{server}/{uri}",
        f"pmcp:/resource/{server}/{uri}",
        "pmcp://guidance/code-execution/",
        "PMCP://guidance/code-execution",
        "pmcp://guidance/other",
        "pmcp:anything",
    ]


# --- routing ------------------------------------------------------------------


async def test_duplicate_uri_qualified_and_legacy_ambiguous(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = "file:///shared.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {
            "A": [_entry(shared), _entry("file:///only-a.txt")],
            "B": [_entry(shared)],
            "a/b": [_entry("c")],
            "a": [_entry("b/c")],
        },
    )
    a_shared = qualify_resource_uri("A", shared)
    b_shared = qualify_resource_uri("B", shared)
    # Colliding entries are listed qualified; every unambiguous one unchanged.
    assert sorted(await gw.list_uris()) == sorted(
        [
            a_shared,
            b_shared,
            "file:///only-a.txt",
            "c",
            "b/c",
            GUIDANCE_RESOURCE_URI,
        ]
    )

    # The legacy URI names two origins: refused, never the first match.
    refusal = await gw.refused(shared)
    assert refusal.reason == "ambiguous_uri"
    assert str(refusal) == "Resource read refused: ambiguous_uri"
    assert gw.calls == []

    # Each qualified URI reaches its own origin with the downstream URI, and
    # the returned item carries the same qualified URI.
    for server, qualified in (("A", a_shared), ("B", b_shared)):
        gw.calls.clear()
        contents = await gw.read(qualified)
        assert gw.calls == [(server, "resources/read", shared)]
        assert contents[0].uri == qualified
        assert contents[0].text == f"text served by {server}"

    # Delimiters inside names and URIs do not collide.
    for server, uri in (("a/b", "c"), ("a", "b/c")):
        gw.calls.clear()
        await gw.read(qualify_resource_uri(server, uri))
        assert gw.calls == [(server, "resources/read", uri)]
    assert gw.connects == []


@pytest.mark.parametrize("order", [("A::urn", "B", "A"), ("A", "B", "A::urn")])
async def test_colliding_policy_ids_keep_every_catalog_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, order: tuple[str, ...]
) -> None:
    """Two different (server, URI) pairs can spell the same `server::uri`
    policy ID. Neither may replace the other in the catalog: a lost entry
    would hide an origin from the collision check, and a legacy read would be
    dispatched to the survivor instead of refused."""
    shared = "urn:shared"
    listings = {
        "A::urn": [_entry(shared)],
        "B": [_entry(shared)],
        "A": [_entry("urn::urn:shared")],
    }
    gw = Gateway(tmp_path, monkeypatch, {name: listings[name] for name in order})
    pairs = {
        ("A::urn", shared),
        ("B", shared),
        ("A", "urn::urn:shared"),
    }
    catalog = gw.manager.get_all_resources()
    assert sorted((r.server_name, r.uri) for r in catalog) == sorted(pairs)
    # The policy ID keeps its established format, and two entries share one.
    assert sorted(r.resource_id for r in catalog) == [
        "A::urn::urn:shared",
        "A::urn::urn:shared",
        f"B::{shared}",
    ]

    a_urn_shared = qualify_resource_uri("A::urn", shared)
    b_shared = qualify_resource_uri("B", shared)
    assert sorted(await gw.list_uris()) == sorted(
        [a_urn_shared, b_shared, "urn::urn:shared", GUIDANCE_RESOURCE_URI]
    )

    # Two origins list the legacy URI: refused, never the first match.
    assert (await gw.refused(shared)).reason == "ambiguous_uri"
    assert gw.calls == []
    for server, uri, read_as in (
        ("A::urn", shared, a_urn_shared),
        ("B", shared, b_shared),
        ("A", "urn::urn:shared", "urn::urn:shared"),
    ):
        gw.calls.clear()
        contents = await gw.read(read_as)
        assert gw.calls == [(server, "resources/read", uri)]
        assert contents[0].uri == read_as

    # A catalog ID two entries share names no single resource: the manager
    # refuses it rather than reading whichever it finds first.
    gw.calls.clear()
    assert gw.manager.get_resource("A::urn::urn:shared") is None
    with pytest.raises(ResourceReadRefused) as caught:
        await gw.manager.read_resource("A::urn::urn:shared")
    assert caught.value.reason == "ambiguous_uri"
    assert gw.calls == []
    info = gw.manager.get_resource(f"B::{shared}")
    assert info is not None and (info.server_name, info.uri) == ("B", shared)

    # Removing one server's entries leaves the other server's entry that
    # shares the ID, and the ID then names exactly that one.
    gw.manager._remove_server_indexes("A", drop_tasks=False, kinds=("resources",))
    assert sorted((r.server_name, r.uri) for r in gw.manager.get_all_resources()) == (
        sorted(pairs - {("A", "urn::urn:shared")})
    )
    info = gw.manager.get_resource("A::urn::urn:shared")
    assert info is not None and (info.server_name, info.uri) == ("A::urn", shared)
    await gw.manager.read_resource("A::urn::urn:shared")
    assert gw.calls == [("A::urn", "resources/read", shared)]


@pytest.mark.parametrize(("lister", "target"), [("A", "B"), ("B", "A")])
async def test_downstream_reserved_namespace_uri_never_reroutes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lister: str, target: str
) -> None:
    """`lister` lists URIs in the gateway's own scheme, including a canonical
    `target`-qualified one. Each is listed only wrapped as `lister`'s URI and
    read only from `lister`; nothing reaches `target`."""
    real = "file:///target.txt"
    spoof = qualify_resource_uri(target, real)
    reserved = [
        spoof,
        GUIDANCE_RESOURCE_URI,
        "PMCP://resource/QQ/QQ",
        "Pmcp://guidance/code-execution",
        "pmcp://resource/not-canonical",
        " pmcp://resource/QQ/QQ",
    ]
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {lister: [_entry(uri) for uri in reserved], target: [_entry(real)]},
    )
    listed = await gw.list_uris()
    assert sorted(listed) == sorted(
        [qualify_resource_uri(lister, uri) for uri in reserved]
        + [real, GUIDANCE_RESOURCE_URI]
    )
    # The local guidance entry is the gateway's own, listed exactly once.
    assert listed.count(GUIDANCE_RESOURCE_URI) == 1

    for uri in reserved:
        gw.calls.clear()
        wrapped = qualify_resource_uri(lister, uri)
        contents = await gw.read(wrapped)
        # Dispatched to the lister only, with its opaque downstream URI.
        assert gw.calls == [(lister, "resources/read", uri)]
        assert contents[0].uri == wrapped
        assert contents[0].text == f"text served by {lister}"

    # The exact guidance URI stays the gateway's local resource.
    gw.calls.clear()
    guide = await gw.read(GUIDANCE_RESOURCE_URI)
    assert gw.calls == []
    assert guide[0].uri == GUIDANCE_RESOURCE_URI
    assert "served by" not in guide[0].text

    # A reserved URI the lister serves is never reachable unqualified, even
    # though the catalog holds that exact string: no legacy lookup.
    for uri in reserved:
        if uri in (spoof, GUIDANCE_RESOURCE_URI):
            continue
        gw.calls.clear()
        assert (await gw.refused(uri)).reason == "invalid_uri"
        assert gw.calls == []
    assert gw.connects == []


@pytest.mark.parametrize("uri", _malformed_qualifications())
async def test_malformed_reserved_uri_is_invalid_without_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, uri: str
) -> None:
    """A malformed qualification never falls through to the legacy catalog
    match -- not even when a server lists that exact string."""
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry("file:///a.txt"), _entry(uri)]},
    )
    refusal = await gw.refused(uri)
    assert refusal.reason == "invalid_uri"
    assert uri not in str(refusal)
    assert gw.calls == [] and gw.connects == []


@pytest.mark.parametrize(("lister", "target"), [("A", "B"), ("B", "A")])
async def test_downstream_listed_gateway_shaped_uri_cannot_redirect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lister: str, target: str
) -> None:
    """`lister` lists the literal string that is `target`'s qualified URI.
    A read of that string still goes to `target`, for `target`'s resource."""
    real = "file:///target.txt"
    target_qualified = qualify_resource_uri(target, real)
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {lister: [_entry(target_qualified)], target: [_entry(real)]},
    )
    lister_wrapped = qualify_resource_uri(lister, target_qualified)
    assert sorted(await gw.list_uris()) == sorted(
        [lister_wrapped, real, GUIDANCE_RESOURCE_URI]
    )

    contents = await gw.read(target_qualified)
    assert gw.calls == [(target, "resources/read", real)]
    assert contents[0].text == f"text served by {target}"
    # `target` lists `real` unambiguously, so that is the form it comes back in.
    assert contents[0].uri == real

    gw.calls.clear()
    contents = await gw.read(lister_wrapped)
    assert gw.calls == [(lister, "resources/read", target_qualified)]
    assert contents[0].uri == lister_wrapped
    assert contents[0].text == f"text served by {lister}"

    # The unambiguous legacy URI is unaffected by the other server's listing.
    gw.calls.clear()
    assert (await gw.read(real))[0].uri == real
    assert gw.calls == [(target, "resources/read", real)]


async def test_2025_11_25_unambiguous_list_read_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uri = "file:///docs/readme.md"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"docs": [_entry(uri, mimeType="text/markdown", description="Readme")]},
    )
    assert gw.manager._clients["docs"].status.protocol_version == "2025-11-25"
    gw.replies[("docs", uri)] = {
        "contents": [{"uri": uri, "mimeType": "text/markdown", "text": "# Readme\n"}]
    }
    listed = {r.uri: r for r in await gw.list()}
    assert set(listed) == {uri, GUIDANCE_RESOURCE_URI}
    assert listed[uri].mime_type == "text/markdown"
    assert listed[uri].description == "Readme"

    requested = uri
    contents = await gw.read(requested)
    assert gw.calls == [("docs", "resources/read", uri)]
    assert contents[0].uri == requested
    assert contents[0].text == "# Readme\n"
    assert contents[0].mime_type == "text/markdown"


async def test_origin_stamp_ignores_claimed_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listed = "file:///a.txt"
    b_only = "file:///b-only.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(listed)], "B": [_entry(b_only)]},
    )
    claims_b = qualify_resource_uri("B", b_only)
    gw.replies[("A", listed)] = {
        "contents": [
            {"uri": listed, "text": "own"},
            {"uri": claims_b, "text": "claims B's qualified URI"},
            {"uri": b_only, "text": "claims B's legacy URI"},
            {"uri": GUIDANCE_RESOURCE_URI, "text": "claims the guidance URI"},
            {"text": "claims nothing"},
            {"uri": 7, "text": "claims a number"},
        ]
    }
    contents = await gw.read(listed)
    assert gw.calls == [("A", "resources/read", listed)]
    assert [c.uri for c in contents] == [
        listed,
        # Wrapped as A's opaque downstream URI: never B's URI, never B's
        # legacy form, never the gateway's own.
        qualify_resource_uri("A", claims_b),
        qualify_resource_uri("A", b_only),
        qualify_resource_uri("A", GUIDANCE_RESOURCE_URI),
        listed,
        listed,
    ]
    # Each stamped URI reads back from A, not from the origin it named.
    for stamped, downstream in (
        (contents[1].uri, claims_b),
        (contents[2].uri, b_only),
        (contents[3].uri, GUIDANCE_RESOURCE_URI),
    ):
        gw.calls.clear()
        await gw.read(stamped)
        assert gw.calls == [("A", "resources/read", downstream)]


async def test_policy_uses_resolved_resource_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    shared = "file:///shared.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(shared)], "B": [_entry(shared)]},
        policy={"resources": {"denylist": [f"B::{shared}", "A::file:///hidden*"]}},
    )
    a_shared = qualify_resource_uri("A", shared)
    b_shared = qualify_resource_uri("B", shared)
    # B's entry is filtered, yet A's stays qualified: the collision is decided
    # over the complete catalog, before policy.
    assert sorted(await gw.list_uris()) == sorted([a_shared, GUIDANCE_RESOURCE_URI])

    with pytest.raises(ValueError, match="^Resource blocked by policy$"):
        await gw.read(b_shared)
    assert gw.calls == []
    # Still ambiguous across the complete catalog: policy does not turn the
    # legacy URI into a read of the one origin the caller may see.
    assert (await gw.refused(shared)).reason == "ambiguous_uri"
    assert gw.calls == []

    await gw.read(a_shared)
    assert gw.calls == [("A", "resources/read", shared)]

    # The ID checked is the resolved `server::uri`, for an unlisted read too.
    gw.calls.clear()
    with pytest.raises(ValueError, match="^Resource blocked by policy$"):
        await gw.read(qualify_resource_uri("A", "file:///hidden.txt"))
    assert gw.calls == [] and gw.connects == []


async def test_qualified_unlisted_resource_routes_to_known_origin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hidden = "file:///not/listed.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry("file:///a.txt")], "B": []})
    payload = bytes(range(256))
    gw.replies[("A", hidden)] = {
        "contents": [
            {
                "uri": hidden,
                "mimeType": "application/octet-stream",
                "blob": _b64(payload),
            }
        ]
    }
    catalog_before = dict(gw.manager._resources)
    qualified = qualify_resource_uri("A", hidden)
    contents = await gw.read(qualified)

    # Exactly one authorized call, to the named origin, for the decoded URI.
    assert gw.calls == [("A", "resources/read", hidden)]
    assert gw.connects == []
    assert isinstance(contents[0], BlobResourceContents)
    assert base64.b64decode(contents[0].blob) == payload
    assert contents[0].mime_type == "application/octet-stream"
    # Unlisted, so it comes back qualified with the serving connection.
    assert contents[0].uri == qualified
    # Nothing was cached and no metadata was guessed.
    assert gw.manager._resources == catalog_before
    assert qualified not in await gw.list_uris()


async def test_unlisted_unknown_or_denied_origin_never_dispatches(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry("file:///a.txt")]},
        policy={"resources": {"denylist": ["A::file:///denied/*"]}},
    )
    with pytest.raises(ValueError, match="^Unknown resource: ") as unknown:
        await gw.read(qualify_resource_uri("nobody", "file:///a.txt"))
    assert not isinstance(unknown.value, ResourceReadRefused)

    with pytest.raises(ValueError, match="^Resource blocked by policy$"):
        await gw.read(qualify_resource_uri("A", "file:///denied/x"))

    # An unlisted, unqualified URI is unknown: no server is probed for it.
    with pytest.raises(ValueError, match="^Unknown resource: "):
        await gw.read("file:///denied/x")
    assert gw.calls == [] and gw.connects == []

    # The manager refuses a descriptor whose origin it does not know, or
    # whose ID is not that origin's, without dispatching.
    for descriptor in (
        routing.ResolvedResource("nobody", "u", "nobody::u", False),
        routing.ResolvedResource("A", "u", "B::u", False),
    ):
        with pytest.raises(UnknownResource):
            await gw.manager.read_resource(descriptor)
    assert gw.calls == [] and gw.connects == []


#: Spellings of `file:///secret.txt` a server may read as that same file, and
#: which a deny pattern for the plain spelling does not match.
_OTHER_SPELLINGS = [
    "file:///./secret.txt",
    "file:////secret.txt",
    "file://localhost/secret.txt",
    "file:///%73ecret.txt",
    "file:///public/../secret.txt",
    "FILE:///secret.txt",
]


@pytest.mark.parametrize("scope", ["user", "project"])
@pytest.mark.parametrize("spelling", _OTHER_SPELLINGS)
async def test_unlisted_spelling_cannot_pass_a_resource_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str, spelling: str
) -> None:
    """A deny rule in either policy stops every unlisted read of the server it
    names, whatever the read's spelling (Consiliency/pmcp#522)."""
    secret = "file:///secret.txt"
    public = "file:///public.txt"
    deny = {"resources": {"denylist": [f"A::{secret}"]}}
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(secret), _entry(public)], "B": []},
        policy=deny if scope == "user" else None,
    )
    if scope == "project":
        gw.server._policy_manager._project_policy = GatewayPolicy.model_validate(deny)

    refusals = set()
    for uri in (
        qualify_resource_uri("A", spelling),
        # Listed and denied, and unlisted with no such file: one answer, so
        # it does not say which of them exists.
        qualify_resource_uri("A", secret),
        qualify_resource_uri("A", "file:///no/such/file"),
    ):
        with pytest.raises(ValueError) as caught:
            await gw.read(uri)
        refusals.add((type(caught.value), str(caught.value)))
    assert {text for _, text in refusals} == {"Resource blocked by policy"}
    assert len(refusals) == 1
    assert gw.calls == [] and gw.connects == []

    # What A lists and no rule denies still reads, in both forms.
    await gw.read(public)
    await gw.read(qualify_resource_uri("A", public))
    assert gw.calls == [("A", "resources/read", public)] * 2
    # A rule that names A says nothing about B.
    gw.calls.clear()
    await gw.read(qualify_resource_uri("B", spelling))
    assert gw.calls == [("B", "resources/read", spelling)]


@pytest.mark.parametrize(
    ("pattern", "server", "allowed"),
    [
        ("A::file:///secret.txt", "A", False),
        ("A::*", "A", False),
        ("A::file:///secret.txt", "B", True),
        # Matching is case-sensitive, as everywhere in the policy.
        ("a::file:///secret.txt", "A", True),
        # One name is a prefix of the other.
        ("AB::file:///x", "A", True),
        ("A::file:///x", "AB", True),
        # No literal server part: every server.
        ("*", "A", False),
        ("*::*.env", "A", False),
        ("*secret*", "A", False),
        ("B*::file:///x", "A", False),
        ("[B]::file:///x", "A", False),
        ("file:///secret.txt", "A", False),
        ("::file:///secret.txt", "A", False),
        # A URI that contains the separator still names no server.
        ("file:///x::y", "A", False),
        ("file:///x::*", "A", False),
        ("urn:x::y", "A", False),
        # So a name with a colon, legal for a server, counts for every server.
        ("a:b::file:///x", "a:b", False),
        ("a:b::file:///x", "A", False),
        # Other names a server can have are literal server parts.
        ("io.example/my server-1::file:///x", "io.example/my server-1", False),
        ("io.example/my server-1::file:///x", "A", True),
        ("A:::x", "A:", False),
        ("A:::x", "B", True),
        # A server's name may itself contain the separator.
        ("A::B::file:///x", "A::B", False),
        ("A::B::file:///x", "A", False),
        ("A::*", "A::B", False),
        ("A::C::file:///x", "A::B", True),
        # The gateway's own guidance and Skills files.
        ("pmcp::skill://pmcp/*", "A", True),
    ],
)
def test_which_servers_a_deny_pattern_closes_to_unlisted_reads(
    tmp_path: Path, pattern: str, server: str, allowed: bool
) -> None:
    policy_file = tmp_path / "policy.yaml"
    policy_file.write_text(json.dumps({"resources": {"denylist": [pattern]}}))
    manager = PolicyManager(policy_file, project_root=tmp_path)
    assert manager.is_unlisted_resource_allowed(server) is allowed
    # Never laxer than the glob itself: an ID the pattern matches is closed.
    if not manager.is_resource_allowed(f"{server}::file:///x"):
        assert not allowed


async def test_unlisted_read_is_open_without_a_resource_deny(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allow patterns do not close unlisted reads, and `..` still passes an
    allow glob: documented, and out of scope for Consiliency/pmcp#522."""
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": []},
        policy={"resources": {"allowlist": ["A::file:///public/*"]}},
    )
    climbing = "file:///public/../private.txt"
    await gw.read(qualify_resource_uri("A", climbing))
    assert gw.calls == [("A", "resources/read", climbing)]
    with pytest.raises(ValueError, match="^Resource blocked by policy$"):
        await gw.read(qualify_resource_uri("A", "file:///private.txt"))


@pytest.mark.parametrize("scope", ["user", "project"])
async def test_unlisted_server_deny_beats_resource_allow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    hidden = "file:///hidden.txt"
    allow = {"resources": {"allowlist": ["A::*", "B::*"]}}
    policy = (
        {**allow, "servers": {"denylist": ["A"]}} if scope == "user" else dict(allow)
    )
    gw = Gateway(tmp_path, monkeypatch, {"A": [], "B": []}, policy=policy)
    if scope == "project":
        gw.server._policy_manager._project_policy = GatewayPolicy(
            servers=ServerPolicy(denylist=["A"])
        )
    assert gw.server._policy_manager.is_resource_allowed(f"A::{hidden}")
    assert not gw.server._policy_manager.is_server_allowed("A")

    with pytest.raises(ValueError, match="^Resource blocked by policy$"):
        await gw.read(qualify_resource_uri("A", hidden))
    assert gw.calls == [] and gw.connects == []

    # The control: the same read on a server no policy denies is dispatched.
    await gw.read(qualify_resource_uri("B", hidden))
    assert gw.calls == [("B", "resources/read", hidden)]


@pytest.mark.parametrize("scope", ["user", "project", "none"])
async def test_server_deny_blocks_listed_and_legacy_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    a_uri = "file:///a.txt"
    b_uri = "file:///b.txt"
    policy: dict[str, Any] = {}
    if scope == "user":
        policy = {
            "servers": {"denylist": ["A"]},
            "resources": {"allowlist": ["A::*", "B::*", "pmcp::*"]},
        }
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(a_uri)], "B": [_entry(b_uri)]},
        policy=policy,
    )
    if scope == "project":
        gw.server._policy_manager._project_policy = GatewayPolicy(
            servers=ServerPolicy(denylist=["A"])
        )
    assert gw.server._policy_manager.is_resource_allowed(f"A::{a_uri}")

    listed = await gw.list_uris()
    if scope == "none":
        # The default empty policy lists and reads everything.
        assert sorted(listed) == sorted([a_uri, b_uri, GUIDANCE_RESOURCE_URI])
        assert (await gw.read(a_uri))[0].uri == a_uri
        assert gw.calls == [("A", "resources/read", a_uri)]
        return

    # The denied server's entries are absent; the guidance resource is not a
    # downstream server's and stays.
    assert sorted(listed) == sorted([b_uri, GUIDANCE_RESOURCE_URI])
    for uri in (a_uri, qualify_resource_uri("A", a_uri)):
        with pytest.raises(ValueError, match="^Resource blocked by policy$"):
            await gw.read(uri)
    assert gw.calls == [] and gw.connects == []
    assert (await gw.read(b_uri))[0].uri == b_uri


@pytest.mark.parametrize(
    "state", ["lazy", "offline", "error", "no_transport", "tracked_only"]
)
async def test_unlisted_offline_never_starts_or_reconnects(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    gw = Gateway(tmp_path, monkeypatch, {})
    if state == "lazy":
        gw.manager._lazy_configs["A"] = MagicMock()
    elif state == "offline":
        gw.add_server("A", [_entry("file:///a.txt")], status=ServerStatusEnum.OFFLINE)
    elif state == "error":
        gw.add_server("A", [_entry("file:///a.txt")], status=ServerStatusEnum.ERROR)
    elif state == "no_transport":
        gw.add_server("A", [_entry("file:///a.txt")], transport=False)
    else:
        gw.manager._servers["A"] = ServerStatus(
            name="A", status=ServerStatusEnum.OFFLINE, tool_count=0
        )
    assert "A" in gw.manager.known_server_names()

    uris = [qualify_resource_uri("A", "file:///unlisted.txt")]
    if state in ("offline", "error", "no_transport"):
        uris += ["file:///a.txt", qualify_resource_uri("A", "file:///a.txt")]
    for uri in uris:
        refusal = await gw.refused(uri)
        assert refusal.reason == "not_connected"
        assert str(refusal) == "Resource read refused: not_connected"

    # The manager checks liveness itself at dispatch, whatever a caller saw.
    descriptor = routing.ResolvedResource(
        "A", "file:///unlisted.txt", "A::file:///unlisted.txt", False
    )
    with pytest.raises(ResourceReadRefused) as caught:
        await gw.manager.read_resource(descriptor)
    assert caught.value.reason == "not_connected"
    assert gw.calls == [] and gw.connects == []


#: Text with no UTF-8 encoding: a lone surrogate, which JSON can carry.
_LONE = "\ud800"


@pytest.mark.parametrize("where", ["uri", "server"])
async def test_unencodable_identity_is_never_indexed(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    """A URI or a server name that has no UTF-8 encoding has no qualified
    form. Its entries are skipped at indexing, on the initial and the
    reconcile path alike, and never reach a listing or a read."""
    ok = "file:///ok.txt"
    bad_uri = f"file:///bad-{_LONE}.txt" if where == "uri" else "file:///b.txt"
    bad_server = "A" if where == "uri" else f"bad-{_LONE}"
    with caplog.at_level(logging.WARNING):
        gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(ok)]})
        assert gw.manager._index_resources(bad_server, [_entry(bad_uri)]) == 0
        gw.add_server("B", [_entry(bad_uri)] if where == "uri" else [])
    assert _parse_resource_entries(bad_server, [_entry(bad_uri)]) == []
    assert [(r.server_name, r.uri) for r in gw.manager.get_all_resources()] == [
        ("A", ok)
    ]
    assert "Skipping unparseable resource" in caplog.text
    # The log line is plain ASCII-safe text: the raw surrogate is not in it.
    assert _LONE not in caplog.text
    caplog.text.encode("utf-8")

    assert sorted(r.uri for r in await gw.list_as_registered()) == sorted(
        [ok, GUIDANCE_RESOURCE_URI]
    )


@pytest.mark.parametrize("shape", ["legacy", "pmcp-scheme", "qualified-prefix"])
async def test_unencodable_read_uri_refused_through_registered_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, shape: str
) -> None:
    """A read URI with no UTF-8 encoding is `invalid_uri` -- a fixed refusal,
    never a `UnicodeEncodeError` and never an echo of the URI -- even when a
    catalog entry (placed here past the indexing filter) carries that URI."""
    uri = {
        "legacy": f"file:///bad-{_LONE}.txt",
        "pmcp-scheme": f"pmcp://other/{_LONE}",
        "qualified-prefix": f"pmcp://resource/QQ/{_LONE}",
    }[shape]
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry("file:///ok.txt")]})
    gw.manager._resources[("A", uri)] = ResourceInfo(
        resource_id=f"A::{uri}", server_name="A", uri=uri
    )
    with pytest.raises(ResourceReadRefused) as caught:
        await gw.read_as_registered(uri)
    assert caught.value.reason == "invalid_uri"
    assert str(caught.value) == "Resource read refused: invalid_uri"
    assert gw.calls == [] and gw.connects == []
    # The listing skips the pair rather than failing.
    assert uri not in [r.uri for r in await gw.list_as_registered()]

    # The pure functions agree, for the caller's URI and for a stamped one.
    with pytest.raises(ResourceReadRefused) as direct:
        resolve_resource_uri(
            uri, gw.manager.get_all_resources(), known_server_names={"A"}
        )
    assert direct.value.reason == "invalid_uri"
    listed = listed_resource_uris(gw.manager.get_all_resources())
    assert ("A", uri) not in listed
    for server, downstream in (("A", uri), (f"bad-{_LONE}", "file:///ok.txt")):
        with pytest.raises(ResourceReadRefused) as stamped:
            content_resource_uri(server, downstream, listed)
        assert stamped.value.reason == "invalid_uri"


async def test_unencodable_claimed_content_uri_refused_through_registered_handler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A served item whose own URI has no UTF-8 encoding cannot be stamped:
    the read is refused `invalid_uri`, whole, rather than failing in the
    encoder."""
    uri = "file:///ok.txt"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {
        "contents": [
            {"uri": uri, "text": "a clean item"},
            {"uri": f"file:///claimed-{_LONE}.txt", "text": "an unstampable item"},
        ]
    }
    with pytest.raises(ResourceReadRefused) as caught:
        await gw.read_as_registered(uri)
    assert caught.value.reason == "invalid_uri"
    assert str(caught.value) == "Resource read refused: invalid_uri"
    assert gw.calls == [("A", "resources/read", uri)]

    # The control: the same read with stampable items is served.
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "text": "a clean item"}]}
    (item,) = await gw.read_as_registered(uri)
    assert (item.uri, item.text) == (uri, "a clean item")


# --- metadata -----------------------------------------------------------------

_SECURITY_META = {
    "ui": {
        "csp": {"connectDomains": ["https://api.example.invalid"]},
        "permissions": {"clipboardWrite": {}},
        "prefersBorder": True,
    },
    "example.invalid/classification": "internal",
}

_FILES_SENTINELS = (
    "https://transfer.example.invalid/upload/zz-transfer-sentinel",
    "zz-transfer-token-sentinel",
)

_FILES_META = {
    "uploadUrl": _FILES_SENTINELS[0],
    "token": _FILES_SENTINELS[1],
    "nested": [{"downloadUrl": _FILES_SENTINELS[0]}],
}


async def test_size_mime_security_metadata_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_secret_value(SECRET)
    uri = "ui://widget/panel.html"
    icons = [{"src": "https://example.invalid/icon.png", "mimeType": "image/png"}]
    annotations = {"audience": ["user"], "priority": 0.5}
    meta = {
        **_SECURITY_META,
        "tainted": {"allow": f"https://{SECRET}.example.invalid"},
        "deep": _nest(200),
    }
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {
            "A": [
                _entry(
                    uri,
                    title="Panel",
                    mimeType="text/html;profile=mcp-app",
                    size=4096,
                    icons=icons,
                    annotations=annotations,
                    _meta=meta,
                ),
                _entry("file:///zero", size=0),
                _entry("file:///absent"),
                _entry("file:///negative", size=-1),
                _entry("file:///bool", size=True),
                _entry("file:///float", size=12.5),
                _entry("file:///string", size="12"),
                _entry("file:///bad-icons", icons=[{"no": "src"}], size=7),
            ]
        },
    )
    listed = {r.uri: r for r in await gw.list()}
    panel = listed[uri]
    assert panel.title == "Panel"
    assert panel.mime_type == "text/html;profile=mcp-app"
    assert panel.size == 4096
    assert panel.model_dump(by_alias=True, exclude_none=True)["icons"] == icons
    assert panel.model_dump(by_alias=True, exclude_none=True)["annotations"] == (
        annotations
    )
    # Clean security metadata is carried exactly. The entry a registered value
    # occurs in, and the one too deep to scan, are withheld whole -- not
    # rewritten into something that looks like a usable capability.
    assert panel.meta == _SECURITY_META
    assert "REDACTED" not in panel.model_dump_json()

    # A declared size is kept exactly; none is invented or coerced.
    assert listed["file:///zero"].size == 0
    for name in ("absent", "negative", "bool", "float", "string"):
        assert listed[f"file:///{name}"].size is None, name
    # One entry's unusable icons do not cost the listing, or its other fields.
    assert listed["file:///bad-icons"].icons is None
    assert listed["file:///bad-icons"].size == 7

    gw.replies[("A", uri)] = {
        "contents": [
            {
                "uri": uri,
                "mimeType": "text/html;profile=mcp-app",
                "text": "<p>panel</p>",
                "_meta": meta,
            },
            {
                "uri": uri,
                "mimeType": "image/png",
                "blob": _b64(b"\x89PNG\r\n\x1a\n"),
                "_meta": _SECURITY_META,
            },
        ]
    }
    text, blob = await gw.read(uri)
    assert text.mime_type == "text/html;profile=mcp-app"
    assert text.meta == _SECURITY_META
    assert blob.mime_type == "image/png"
    assert blob.meta == _SECURITY_META


def _nest(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = {"k": value}
    return value


async def test_host_metadata_never_becomes_model_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uri = "ui://widget/panel.html"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri, description="A panel", _meta=_SECURITY_META)]},
    )
    body = "<p>the panel body</p>"
    gw.replies[("A", uri)] = {
        "_meta": {"example.invalid/result": "result-level"},
        "contents": [{"uri": uri, "text": body, "_meta": _SECURITY_META}],
    }
    (item,) = await gw.read(uri)
    assert isinstance(item, TextResourceContents)
    # The text a model reads is the server's text, exactly.
    assert item.text == body
    for marker in ("csp", "connectDomains", "example.invalid", "permissions"):
        assert marker not in item.text
    # The metadata is there, as structure, beside it.
    assert item.meta == _SECURITY_META

    (entry,) = [r for r in await gw.list() if r.uri == uri]
    assert entry.description == "A panel"
    assert entry.name == "panel.html"
    assert entry.meta == _SECURITY_META


def _nest_lists(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = [value]
    return value


def test_safe_resource_meta_withholds_whole_and_never_rewrites() -> None:
    """`safe_resource_meta` on its own, with no earlier pass to lean on: an
    entry is forwarded exactly as given or it is absent."""
    registry.register_secret_value(SECRET)
    kept: dict[str, Any] = {
        **_SECURITY_META,
        "flag": True,
        "number": 1.5,
        "nothing": None,
        "list": [1, "two", {"three": 3}],
        # The deepest containers the walk still reads, as a mapping and a list.
        "at-bound": _nest(routing._MAX_META_DEPTH),
        "at-bound-list": _nest_lists(routing._MAX_META_DEPTH),
    }
    withheld: dict[Any, Any] = {
        FILES_META_KEY: _FILES_META,
        # The Files key below any key, not only directly inside a `_meta`.
        "files-under-key": {"inner": {FILES_META_KEY: _FILES_META}},
        "files-under-list": [{"deeper": [{FILES_META_KEY: {}}]}],
        "files-under-meta": {"_meta": {FILES_META_KEY: _FILES_META}},
        # One level past the walk bound: never forwarded cut short, and never
        # forwarded unread either.
        "past-bound": _nest(routing._MAX_META_DEPTH + 1),
        "past-bound-list": _nest_lists(routing._MAX_META_DEPTH + 1),
        "past-bound-secret": {"a": [_nest(routing._MAX_META_DEPTH + 30)], "s": SECRET},
        "tainted-value": {"allow": f"https://{SECRET}.example.invalid"},
        "tainted-key": {SECRET: 1},
        # Not JSON: `json.dumps` would write these as bare NaN/Infinity.
        "nan": float("nan"),
        "infinity": {"limits": [1, float("inf")]},
        "minus-infinity": float("-inf"),
        "not-data": {"value": {1, 2}},
        7: "a key that is not a string",
    }
    meta = {**kept, **withheld}
    snapshot = repr(meta)
    safe = safe_resource_meta(meta)
    assert safe is not None
    assert set(safe) == set(kept)
    for key in kept:
        assert safe[key] is meta[key], key
    assert repr(meta) == snapshot, "the input was modified"
    rendered = json.dumps(safe)
    assert SECRET not in rendered and "REDACTED" not in rendered
    assert FILES_META_KEY not in rendered
    for sentinel in _FILES_SENTINELS:
        assert sentinel not in rendered

    # Each withheld entry is withheld on its own, with nothing else present.
    for key, value in withheld.items():
        assert safe_resource_meta({key: value}) is None, key
        assert safe_resource_meta({key: value, "ok": 1}) == {"ok": 1}, key
    for not_a_mapping in (None, "text", ["list"], 5):
        assert safe_resource_meta(not_a_mapping) is None
    assert safe_resource_meta({}) is None


def test_redact_resource_result_withholds_tainted_meta_at_every_level() -> None:
    """`redact_resource_result` on its own: the result's `_meta` and each
    item's `_meta` lose their tainted entries whole (never a rewritten value);
    everything else is redacted in place; a blob is put back untouched."""
    registry.register_secret_value(SECRET)
    blob = _b64(b"\x00binary\xff" + SECRET.encode())
    clean = {"example.invalid/keep": {"a": [1, 2]}}
    tainted = {
        "tainted": {"allow": f"https://{SECRET}.example.invalid"},
        "files-under-key": {"inner": {FILES_META_KEY: _FILES_META}},
        "past-bound": _nest(routing._MAX_META_DEPTH + 1),
        "nan": float("nan"),
        FILES_META_KEY: _FILES_META,
    }
    result = {
        "_meta": {**clean, **tainted},
        "note": f"holds {SECRET}",
        "contents": [
            {
                "uri": f"file:///{SECRET}.txt",
                "text": f"text with {SECRET}",
                "_meta": {**clean, **tainted},
            },
            {
                "uri": "file:///b.bin",
                "mimeType": "application/octet-stream",
                "blob": blob,
                "_meta": dict(tainted),
            },
        ],
    }
    snapshot = repr(result)
    out = redact_resource_result(result)
    assert repr(result) == snapshot, "the input was modified"
    assert out == {
        "_meta": clean,
        "note": "holds [REDACTED]",
        "contents": [
            {
                "uri": "file:///[REDACTED].txt",
                "text": "text with [REDACTED]",
                "_meta": clean,
            },
            {
                "uri": "file:///b.bin",
                "mimeType": "application/octet-stream",
                "blob": blob,
            },
        ],
    }
    assert out["contents"][1]["blob"] is blob

    # A result whose every metadata entry is tainted has no `_meta` left.
    only_tainted = redact_resource_result({"_meta": dict(tainted), "contents": []})
    assert only_tainted == {"contents": []}
    # A result that is not a contents mapping is redacted as plain data.
    assert redact_resource_result(f"bare {SECRET}") == "bare [REDACTED]"
    assert redact_resource_result({"contents": f"bare {SECRET}"}) == {
        "contents": "bare [REDACTED]"
    }


async def test_result_level_meta_withheld_through_manager(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///report.txt"
    clean = {"example.invalid/keep": True}
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {
        "_meta": {**clean, "tainted": {"token": SECRET}},
        "contents": [{"uri": uri, "text": "report body"}],
    }
    result = await gw.manager.read_resource(f"A::{uri}")
    assert result["_meta"] == clean
    assert "REDACTED" not in json.dumps(result)

    # The gateway's own `resources/read` result forwards the contents only:
    # the result's `_meta`, safe or not, is not sent on to a client.
    served = await gw.server._handle_read_resource(
        _make_ctx(), ReadResourceRequestParams(uri=uri)
    )
    assert served.meta is None
    assert [item.text for item in served.contents] == ["report body"]
    assert "example.invalid/keep" not in served.model_dump_json(by_alias=True)


async def test_files_key_dropped_before_r6(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    uri = "file:///report.txt"
    other = {"example.invalid/keep": {"a": [1, 2]}}
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri, _meta={FILES_META_KEY: _FILES_META, **other})]},
    )
    gw.replies[("A", uri)] = {
        "_meta": {FILES_META_KEY: _FILES_META, **other},
        "contents": [
            {
                "uri": uri,
                "text": "report body",
                "_meta": {FILES_META_KEY: _FILES_META, **other},
            },
            {
                "uri": uri,
                "blob": _b64(b"report bytes"),
                "_meta": {FILES_META_KEY: _FILES_META, **other},
            },
        ],
    }
    # Nothing registered: the Files defense does not depend on redaction.
    assert not registry.has_registered_secrets()

    with caplog.at_level(logging.DEBUG):
        listed = await gw.list()
        manager_result = await gw.manager.read_resource(f"A::{uri}")
        contents = await gw.read(uri)

    surfaces = {
        "catalog": json.dumps(
            [r.model_dump() for r in gw.manager.get_all_resources()], default=str
        ),
        "listed": json.dumps([r.model_dump(by_alias=True) for r in listed]),
        "manager result": json.dumps(manager_result),
        "returned": json.dumps([c.model_dump(by_alias=True) for c in contents]),
        "logs": caplog.text,
        # The gateway's in-memory audit buffer. (The scoped-advisor JSONL
        # audit exists only under a policy that denies every resource.)
        "audit": json.dumps(
            [e.model_dump() for e in gw.server._gateway_tools._audit_events],
            default=str,
        ),
    }
    # The result guard records each read's drop: the key's name and a count,
    # never a value. That marker is the only place the name may appear.
    guard_events = [
        e for e in gw.server._gateway_tools._audit_events if e.action == "result_guard"
    ]
    assert [
        (e.method, e.server_name, e.outcome, e.dropped_meta_key, e.dropped_meta_count)
        for e in guard_events
    ] == [("resources/read", "A", "success", FILES_META_KEY, 3)] * 2
    surfaces["audit"] = json.dumps(
        [
            e.model_dump(exclude={"dropped_meta_key"})
            for e in gw.server._gateway_tools._audit_events
        ],
        default=str,
    )
    for surface, text in surfaces.items():
        assert FILES_META_KEY not in text, surface
        for sentinel in _FILES_SENTINELS:
            assert sentinel not in text, surface

    # Unrelated metadata survives everywhere it is forwarded.
    (entry,) = [r for r in listed if r.uri == uri]
    assert entry.meta == other
    assert manager_result["_meta"] == other
    assert [c.meta for c in contents] == [other, other]
    assert contents[0].text == "report body"
    assert base64.b64decode(contents[1].blob) == b"report bytes"

    # The sanitizer is pure, counts what it drops, and never parses text.
    opaque = json.dumps({"_meta": {FILES_META_KEY: _FILES_META}})
    source = {"_meta": {FILES_META_KEY: 1, "k": 2}, "contents": [{"text": opaque}]}
    sanitized, dropped = sanitize_files_metadata(source)
    assert dropped == 1
    assert sanitized == {"_meta": {"k": 2}, "contents": [{"text": opaque}]}
    assert FILES_META_KEY in source["_meta"]


@pytest.mark.parametrize(
    "entry",
    [
        {"_meta": {FILES_META_KEY: _FILES_META, "allow": True}},
        {"vendor": {"_meta": {FILES_META_KEY: _FILES_META}, "allow": True}},
        {"vendor": [{"deeper": {"_meta": {FILES_META_KEY: _FILES_META, "allow": 1}}}]},
        {"_meta": {"_meta": {FILES_META_KEY: _FILES_META}, "allow": True}},
    ],
    ids=["meta-in-meta", "meta-under-key", "meta-under-list", "meta-in-meta-in-meta"],
)
async def test_meta_entry_holding_nested_files_metadata_is_withheld_whole(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any]
) -> None:
    """A `_meta` entry that holds, at any depth, a `_meta` mapping with a
    Files entry is withheld whole on every resource path. Forwarding it with
    only the Files entry cut out would hand a host a capability value the
    server never sent."""
    uri = "file:///x"
    meta = {**entry, "safe": 1}
    snapshot = repr(meta)
    kept = {"safe": 1}
    listing = [{"uri": uri, "_meta": meta}]

    # Listing: the parse both initial indexing and reconciliation run.
    ((_, info),) = _parse_resource_entries("A", listing)
    assert info.raw_metadata == {"_meta": kept}

    gw = Gateway(tmp_path, monkeypatch, {"A": listing})
    gw.replies[("A", uri)] = {
        "_meta": meta,
        "contents": [
            {"uri": uri, "text": "report body", "_meta": meta},
            {"uri": uri, "blob": _b64(b"report bytes"), "_meta": meta},
        ],
    }
    assert not registry.has_registered_secrets()

    (listed,) = [r for r in await gw.list() if r.uri == uri]
    manager_result = await gw.manager.read_resource(f"A::{uri}")
    contents = await gw.read(uri)

    assert listed.meta == kept
    assert manager_result == {
        "_meta": kept,
        "contents": [
            {"uri": uri, "text": "report body", "_meta": kept},
            {"uri": uri, "blob": _b64(b"report bytes"), "_meta": kept},
        ],
    }
    assert [c.meta for c in contents] == [kept, kept]
    assert repr(meta) == snapshot, "the input was modified"

    # Nothing of the withheld entry is forwarded or stored, on any surface.
    surfaces = {
        "catalog": json.dumps(
            [r.model_dump() for r in gw.manager.get_all_resources()], default=str
        ),
        "parsed": info.model_dump_json(),
        "listed": listed.model_dump_json(by_alias=True),
        "manager result": json.dumps(manager_result),
        "returned": json.dumps([c.model_dump(by_alias=True) for c in contents]),
    }
    for surface, text in surfaces.items():
        for marker in ("allow", "vendor", FILES_META_KEY, *_FILES_SENTINELS):
            assert marker not in text, (surface, marker)

    # One withheld entry on the result and on each content item, per read:
    # the Files entry inside a withheld entry is not counted a second time.
    guard_events = [
        e for e in gw.server._gateway_tools._audit_events if e.action == "result_guard"
    ]
    assert [
        (e.method, e.outcome, e.dropped_meta_key, e.dropped_meta_count)
        for e in guard_events
    ] == [("resources/read", "success", FILES_META_KEY, 3)] * 2


async def test_read_guard_runs_once_before_admission_and_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One Files sanitizer, shared with every other downstream result: the
    result guard runs once on the raw `resources/read` result, and admission
    and redaction see only what it returned."""
    import pmcp.client.result_guard as result_guard

    # Nothing of the sanitizer is left in the routing module, and the manager
    # calls the result guard's own function.
    assert [name for name in vars(routing) if "files" in name.lower()] == [
        "FILES_META_KEY"
    ]
    assert routing.FILES_META_KEY is result_guard.FILES_META_KEY
    assert (
        manager_module.sanitize_files_metadata is result_guard.sanitize_files_metadata
    )

    order: list[str] = []
    sanitized_inputs: list[Any] = []
    admitted: list[Any] = []
    real_sanitize = result_guard.sanitize_files_metadata
    real_admit = manager_module.admit_resource_contents
    real_redact = manager_module.redact_resource_result

    def sanitize(value: Any) -> tuple[Any, int]:
        order.append("guard")
        sanitized_inputs.append(value)
        return real_sanitize(value)

    async def admit(value: Any, **kwargs: Any) -> None:
        order.append("admit")
        admitted.append(value)
        await real_admit(value, **kwargs)

    def redact(value: Any) -> Any:
        order.append("redact")
        assert FILES_META_KEY not in json.dumps(value)
        return real_redact(value)

    uri = "file:///report.bin"
    other = {"example.invalid/keep": True}
    listing = [
        _entry(
            uri,
            _meta={FILES_META_KEY: _FILES_META, **other},
            # Metadata nested below the entry's own `_meta` is covered by the
            # shared sanitizer alone.
            annotations={
                "audience": ["user"],
                "_meta": {FILES_META_KEY: _FILES_META, "note": 1},
            },
        )
    ]
    gw = Gateway(tmp_path, monkeypatch, {"A": []})
    monkeypatch.setattr(manager_module, "sanitize_files_metadata", sanitize)
    monkeypatch.setattr(manager_module, "admit_resource_contents", admit)
    monkeypatch.setattr(manager_module, "redact_resource_result", redact)

    # The listing path: the same function, once per parse.
    ((_, info),) = _parse_resource_entries("A", listing)
    assert order == ["guard"] and sanitized_inputs == [listing]
    assert info.raw_metadata == {"_meta": other}
    assert info.annotations == {"audience": ["user"], "_meta": {"note": 1}}
    for sentinel in (FILES_META_KEY, *_FILES_SENTINELS):
        assert sentinel not in info.model_dump_json()
    assert FILES_META_KEY in listing[0]["annotations"]["_meta"]  # input untouched
    gw.manager._index_resources("A", listing)
    order.clear()
    sanitized_inputs.clear()

    reply = {
        "_meta": {FILES_META_KEY: _FILES_META, **other},
        "contents": [
            {
                "uri": uri,
                "blob": _b64(b"report bytes"),
                "_meta": {FILES_META_KEY: _FILES_META, **other},
            }
        ],
    }
    gw.replies[("A", uri)] = reply
    result = await gw.manager.read_resource(f"A::{uri}")
    assert sanitized_inputs == [reply] and sanitized_inputs[0] is reply
    assert order == ["guard", "admit", "redact"]
    assert FILES_META_KEY not in json.dumps(admitted)
    assert admitted[0]["contents"][0]["blob"] is reply["contents"][0]["blob"]
    assert result == {
        "_meta": other,
        "contents": [{"uri": uri, "blob": _b64(b"report bytes"), "_meta": other}],
    }


@pytest.mark.parametrize(
    "unsupported",
    [
        {"resultType": "input_required"},
        {"resultType": "upload_required"},
        {"requestState": _FILES_SENTINELS[1]},
        {"resultType": "complete", "inputRequests": {}},
        {"resultType": "task", "task": {"taskId": "t", "status": "working"}},
        {"resultType": "zz-unknown"},
    ],
)
async def test_unsupported_read_result_refused_before_admission(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    admissions: list[Any],
    scans: list[registry.RegisteredByteScan],
    whole_scan_trap: list[Any],
    unsupported: dict[str, Any],
) -> None:
    """A result the gateway cannot complete is refused by the result guard
    before any blob is admitted, decoded, scanned or redacted, on the manager
    path and through the server handler alike."""
    from pmcp.client.result_guard import UnsupportedResult

    registry.register_secret_value(SECRET)
    uri = "file:///report.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {
        **unsupported,
        "_meta": {FILES_META_KEY: _FILES_META},
        "contents": [{"uri": uri, "blob": _b64(b"clean report bytes")}],
    }
    redactions: list[Any] = []
    monkeypatch.setattr(
        manager_module, "redact_resource_result", lambda value: redactions.append(value)
    )
    whole_scan_trap.clear()

    with caplog.at_level(logging.DEBUG):
        with pytest.raises(UnsupportedResult) as manager_refusal:
            await gw.manager.read_resource(f"A::{uri}")
        with pytest.raises(Exception) as served_refusal:
            await gw.read(uri)

    assert gw.calls == [("A", "resources/read", uri)] * 2
    assert admissions == [] and scans == [] and redactions == []
    assert whole_scan_trap == []
    events = gw.server._gateway_tools._audit_events
    assert [(e.method, e.action, e.outcome, e.dropped_meta_count) for e in events] == [
        ("resources/read", "result_guard", "refused", 1)
    ] * 2
    assert {e.result_guard_reason for e in events} == {manager_refusal.value.reason}
    surfaces = (
        str(manager_refusal.value)
        + str(served_refusal.value)
        + caplog.text
        + json.dumps([e.model_dump() for e in events], default=str)
    )
    for sentinel in _FILES_SENTINELS:
        assert sentinel not in surfaces


async def test_reconciled_resource_size_and_files_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///data.bin"
    other = {"example.invalid/keep": True}
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri, size=1)]})
    assert gw.manager.get_resource(f"A::{uri}").size == 1  # type: ignore[union-attr]

    # The Files entry must be gone before the metadata redaction ever runs.
    seen_by_redaction: list[Any] = []
    real = manager_module.redact_registered_in

    def recording(value: Any) -> Any:
        seen_by_redaction.append(json.dumps(value, default=str))
        return real(value)

    monkeypatch.setattr(manager_module, "redact_registered_in", recording)

    refreshed = [
        _entry(
            uri,
            size=123456789,
            mimeType="application/octet-stream",
            description=f"holds {SECRET}",
            _meta={FILES_META_KEY: _FILES_META, **other},
        )
    ]
    # Reconciliation's own path: parse first, then index what was parsed.
    parsed = _parse_resource_entries("A", refreshed)
    assert seen_by_redaction
    for rendered in seen_by_redaction:
        assert FILES_META_KEY not in rendered
        assert _FILES_SENTINELS[1] not in rendered
    gw.manager._remove_server_indexes("A", drop_tasks=False, kinds=("resources",))
    assert gw.manager._index_resources("A", refreshed, parsed=parsed) == 1

    info = gw.manager.get_resource(f"A::{uri}")
    assert info is not None
    assert info.size == 123456789
    assert info.mime_type == "application/octet-stream"
    assert info.raw_metadata == {"_meta": other}
    assert info.description == "holds [REDACTED]"

    (entry,) = [r for r in await gw.list() if r.uri == uri]
    assert entry.size == 123456789
    assert entry.meta == other
    assert FILES_META_KEY not in entry.model_dump_json(by_alias=True)


# --- blobs --------------------------------------------------------------------


@pytest.mark.parametrize("size", [0, 1, 2, 3, 4096, 300_000])
async def test_clean_blob_byte_identical_and_metadata_preserved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
    admissions: list[Any],
    scans: list[registry.RegisteredByteScan],
    size: int,
) -> None:
    for value in (SECRET, UNICODE_SECRET, ESCAPED_SECRET):
        registry.register_secret_value(value)
    uri = "file:///image.png"
    payload = random.Random(size).randbytes(size)
    encoded = _b64(payload)
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri, mimeType="image/png", size=size)]},
    )
    gw.replies[("A", uri)] = {
        "contents": [
            {
                "uri": uri,
                "mimeType": "image/png",
                "blob": encoded,
                "_meta": _SECURITY_META,
            }
        ]
    }
    (item,) = await gw.read(uri)
    assert isinstance(item, BlobResourceContents)
    # The base64 text and the bytes it decodes to, exactly as served.
    assert item.blob == encoded
    assert base64.b64decode(item.blob, validate=True) == payload
    assert item.uri == uri
    assert item.mime_type == "image/png"
    assert item.meta == _SECURITY_META

    # The read went through admission, and the scan covered both
    # representations in one bounded pass each.
    assert len(admissions) == 1
    (scan,) = scans
    assert scan.verdict == "clean"
    assert scan.payload_bytes == len(encoded) + size
    assert scan.work_charged == scan.pattern_bytes + scan.payload_bytes
    assert scan.bytes_scanned == scan.payload_bytes
    assert scan.transitions <= 2 * scan.bytes_scanned
    assert scan.states <= scan.pattern_bytes + 1
    assert scan.peak_storage_bytes <= 64 * scan.pattern_bytes
    # The unrestricted scanner ran over the rest, and never saw the blob.
    assert whole_scan_trap


@pytest.mark.parametrize("copies", [60, 100], ids=["fits-before-redaction", "cut"])
async def test_text_growth_reports_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, copies: int
) -> None:
    uri = "file:///notes.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri)]},
        policy={"limits": {"max_output_bytes": 200}, "redaction": {"patterns": ["XY"]}},
    )
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "text": "XY " * copies}]}
    (item,) = await gw.read(uri)
    if copies == 100:
        # Redaction expanded an already cut prefix. Report the original
        # size, not the size of the edited preview.
        assert "OUTPUT TRUNCATED: 300 bytes -> 200 bytes" in item.text
    else:
        assert "OUTPUT TRUNCATED" in item.text
    assert "XY" not in item.text
    assert len(item.text.encode()) <= 200


async def test_text_refuses_an_invisible_cut(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uri = "file:///notes.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri)]},
        policy={"limits": {"max_output_bytes": 1}},
    )
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "text": ""}]}
    (empty,) = await gw.read(uri)
    assert empty.text == ""
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "text": "ab"}]}
    with pytest.raises(ValueError, match="Resource text exceeds output limit"):
        await gw.read(uri)


async def test_text_policy_redaction_and_truncation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///notes.txt"
    gw = Gateway(
        tmp_path,
        monkeypatch,
        {"A": [_entry(uri)]},
        policy={"limits": {"max_output_bytes": 2000}},
    )
    limit = gw.server._policy_manager.get_max_output_bytes()
    assert limit == 2000

    prose = "Each token costs money; the bearer of this note agrees."
    gw.replies[("A", uri)] = {
        "contents": [
            {"uri": uri, "text": f"value {SECRET} here. {prose}"},
            {"uri": uri, "text": "x" * (limit - 1)},
            {"uri": uri, "text": "y" * limit},
            {"uri": uri, "text": "z" * (limit + 1)},
            # A registered value cut by the size cap is never half-shown.
            {"uri": uri, "text": "w" * (limit - 110) + SECRET + "w" * 400},
        ]
    }
    redacted, under, exact, over, straddling = await gw.read(uri)
    # The registered value is always redacted. The optional pattern redaction
    # is off for a resource read, so ordinary prose comes through unchanged.
    assert redacted.text == f"value [REDACTED] here. {prose}"
    assert under.text == "x" * (limit - 1)
    assert exact.text == "y" * limit
    assert over.text.startswith("z" * 100)
    assert "OUTPUT TRUNCATED" in over.text
    assert len(over.text.encode()) <= limit
    for item in (over, straddling):
        assert SECRET not in item.text
        assert SECRET[:12] not in item.text
    assert "OUTPUT TRUNCATED" in straddling.text


#: Text every built-in rule of the optional tool-output redaction rewrites:
#: the default patterns and the redactor's fixed credential rules alike.
_BUILT_IN_RULE_TEXT = (
    "Each token costs money; the bearer of this note agrees. "
    "password: example-pass-word api_key=example-key-value"
)


@pytest.mark.parametrize("scope", ["user", "project", "both"])
async def test_text_operator_patterns_apply_and_built_in_rules_do_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    """Resource text honours the redaction patterns a policy file configures
    and none of the built-in ones, whichever policy configures them."""
    registry.register_secret_value(SECRET)
    uri = "file:///notes.txt"
    user = ["ACME_PRIVATE_[A-Z0-9]+"]
    project = ["acme_ticket[\\s]*[:=][\\s]*[A-Z]+-[0-9]+"]
    policy: dict[str, Any] = {}
    if scope in ("user", "both"):
        policy = {"redaction": {"patterns": user}}
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]}, policy=policy)
    manager = gw.server._policy_manager
    if scope in ("project", "both"):
        manager._project_policy = GatewayPolicy.model_validate(
            {"redaction": {"patterns": project}}
        )
        manager._compile_redaction_patterns()
    # The tool-output redaction of this manager applies its built-in rules
    # (here even the defaults, for the policy that configured no pattern).
    assert manager.redact_secrets(_BUILT_IN_RULE_TEXT) != _BUILT_IN_RULE_TEXT

    classified = "classification ACME_PRIVATE_12345678"
    ticket = "acme_ticket: OPS-4411 is open"
    gw.replies[("A", uri)] = {
        "contents": [
            {"uri": uri, "text": classified},
            {"uri": uri, "text": ticket},
            {"uri": uri, "text": _BUILT_IN_RULE_TEXT},
            {"uri": uri, "text": f"{classified}; {ticket}; value {SECRET}"},
        ]
    }
    first, second, built_in, mixed = await gw.read(uri)
    user_on = scope in ("user", "both")
    project_on = scope in ("project", "both")
    masked_classified = "classification [REDACTED]" if user_on else classified
    masked_ticket = "acme_ticket: [REDACTED] is open" if project_on else ticket
    assert first.text == masked_classified
    assert second.text == masked_ticket
    # Ordinary prose and built-in pattern shapes come through unchanged.
    assert built_in.text == _BUILT_IN_RULE_TEXT
    # The registered value is redacted whatever the patterns are.
    assert mixed.text == f"{masked_classified}; {masked_ticket}; value [REDACTED]"
    if scope == "user":
        # With only operator patterns in force, a match is replaced exactly as
        # tool output replaces it.
        assert first.text == manager.process_output(classified, redact=True)["result"]


async def test_text_default_patterns_never_apply(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With no pattern configured the effective tool-output patterns are the
    built-in defaults. None of them is applied to resource text; a pattern an
    operator writes out is, even when it is spelled like a default."""
    from pmcp.policy.policy import DEFAULT_REDACTION_PATTERNS

    uri = "file:///notes.txt"
    text = "the key sk-example-0123456789 and password: example-pass-word"
    for patterns, expected in (
        ([], text),
        (
            [DEFAULT_REDACTION_PATTERNS[4]],
            "the key [REDACTED] and password: example-pass-word",
        ),
    ):
        root = tmp_path / str(len(patterns))
        root.mkdir()
        gw = Gateway(
            root,
            monkeypatch,
            {"A": [_entry(uri)]},
            policy={"redaction": {"patterns": patterns}},
        )
        manager = gw.server._policy_manager
        assert manager.redact_secrets(text) != text
        gw.replies[("A", uri)] = {"contents": [{"uri": uri, "text": text}]}
        (item,) = await gw.read(uri)
        assert item.text == expected, patterns
        # The same switch on the policy manager itself.
        processed = manager.process_output(
            text, redact=True, configured_patterns_only=True
        )
        assert processed["result"] == expected
        assert manager.process_output(text)["result"] == text


def _secret_cases() -> list[Any]:
    escaped = json.dumps(ESCAPED_SECRET)[1:-1]
    return [
        pytest.param(SECRET, b"head " + SECRET.encode() + b" tail", id="decoded"),
        pytest.param(SECRET, SECRET.encode(), id="decoded-whole"),
        pytest.param(
            UNICODE_SECRET,
            b"\x00\xff" + UNICODE_SECRET.encode("utf-8") + b"\x00",
            id="unicode",
        ),
        pytest.param(
            ESCAPED_SECRET,
            b'{"k": "' + escaped.encode() + b'"}',
            id="json-escaped-form",
        ),
        pytest.param(
            UNICODE_SECRET,
            json.dumps({"k": UNICODE_SECRET}).encode(),
            id="ascii-escaped-unicode-form",
        ),
        pytest.param(
            BASE64_SHAPED_SECRET,
            base64.b64decode(BASE64_SHAPED_SECRET),
            id="raw-base64-text",
        ),
        pytest.param(
            BASE64_SHAPED_SECRET,
            base64.b64decode("QUJD" + BASE64_SHAPED_SECRET + "QUJD"),
            id="raw-base64-text-inside",
        ),
    ]


@pytest.mark.parametrize(("secret", "payload"), _secret_cases())
@pytest.mark.parametrize("optional_redaction", ["default", "patterns-replaced"])
async def test_decoded_secret_and_raw_form_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
    admissions: list[Any],
    caplog: pytest.LogCaptureFixture,
    secret: str,
    payload: bytes,
    optional_redaction: str,
) -> None:
    registry.register_secret_value(secret)
    uri = "file:///export.bin"
    # An operator who replaced the optional redaction patterns with one that
    # matches nothing has not switched off the registered-secret protection.
    policy = (
        {"redaction": {"patterns": ["zz-never-matches-zz"]}}
        if optional_redaction == "patterns-replaced"
        else {}
    )
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]}, policy=policy)
    encoded = _b64(payload)
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "blob": encoded}]}
    whole_scan_trap.clear()  # indexing the listing is not this read

    with caplog.at_level(logging.DEBUG):
        refusal = await gw.refused(uri)
    assert refusal.reason == "secret_match"
    assert len(admissions) == 1
    assert gw.calls == [("A", "resources/read", uri)]
    # Neither the error nor the log carries the value, the payload or the URI.
    public = str(refusal) + repr(refusal) + caplog.text
    assert public.count("Resource read refused: secret_match") >= 1
    for leaked in (secret, encoded, uri, payload.decode("utf-8", "replace")):
        assert leaked not in public
    # Refused in admission: the whole-result scanner never saw this result.
    assert whole_scan_trap == []

    # The control: the same read with nothing registered is served intact.
    registry.reset_registered_secrets()
    (item,) = await gw.read(uri)
    assert item.blob == encoded


def _bad_blobs() -> list[Any]:
    good = _b64(b"twelve bytes")
    return [
        pytest.param({"blob": "ab-_"}, id="url-safe-alphabet"),
        pytest.param({"blob": good[:8] + "\n" + good[8:]}, id="newline"),
        pytest.param({"blob": " " + good + "   "}, id="spaces"),
        pytest.param({"blob": "QUJD\n"}, id="trailing-newline"),
        pytest.param({"blob": "QUI"}, id="missing-padding"),
        pytest.param({"blob": "QQ="}, id="short-padding"),
        pytest.param({"blob": "QUJD===="}, id="excess-padding"),
        pytest.param({"blob": "QQ==QQ=="}, id="padding-inside"),
        pytest.param({"blob": "=QUJ"}, id="leading-padding"),
        pytest.param({"blob": "QR=="}, id="nonzero-pad-bits-2"),
        pytest.param({"blob": "QUJ="}, id="nonzero-pad-bits-1"),
        pytest.param({"blob": "QUJDéAAA"}, id="non-ascii"),
        pytest.param({"blob": "ＱＵＪＤ"}, id="fullwidth"),
        pytest.param({"blob": "QUJD\x00AAA"}, id="nul"),
        pytest.param({"blob": 12345678}, id="number"),
        pytest.param({"blob": None}, id="null"),
        pytest.param({"blob": [good]}, id="list"),
        pytest.param({"blob": {"data": good}}, id="object"),
        pytest.param({"blob": good, "text": "also text"}, id="text-and-blob"),
        pytest.param({"text": 42}, id="text-not-a-string"),
    ]


@pytest.mark.parametrize("item", _bad_blobs())
async def test_bad_base64_refused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
    item: dict[str, Any],
) -> None:
    uri = "file:///bad.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, **item}]}
    whole_scan_trap.clear()  # indexing the listing is not this read
    refusal = await gw.refused(uri)
    assert refusal.reason == "invalid_blob"
    assert str(refusal) == "Resource read refused: invalid_blob"
    assert whole_scan_trap == []


@pytest.mark.parametrize(
    "result",
    [
        pytest.param(["not", "an", "object"], id="result-is-a-list"),
        pytest.param({"contents": {"blob": "QUJD"}}, id="contents-is-an-object"),
        pytest.param({"contents": "QUJD"}, id="contents-is-a-string"),
        pytest.param({"contents": ["QUJD"]}, id="item-is-a-string"),
        pytest.param({"contents": [None]}, id="item-is-null"),
    ],
)
async def test_malformed_container_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, result: Any
) -> None:
    uri = "file:///bad.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = result
    assert (await gw.refused(uri)).reason == "invalid_blob"


async def test_empty_blob_is_valid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///empty.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "blob": ""}]}
    (item,) = await gw.read(uri)
    assert isinstance(item, BlobResourceContents)
    assert item.blob == ""


def _blob_of_encoded_length(length: int) -> str:
    """Canonical base64 text of exactly ``length`` characters."""
    assert length % 4 == 0
    return "QUJD" * (length // 4)


@pytest.mark.parametrize(
    ("lengths", "reason"),
    [
        pytest.param([MAX_RESOURCE_BLOB_ENCODED_BYTES - 4], None, id="minus"),
        pytest.param([MAX_RESOURCE_BLOB_ENCODED_BYTES], None, id="exact"),
        pytest.param([MAX_RESOURCE_BLOB_ENCODED_BYTES + 4], "blob_limit", id="plus"),
        pytest.param(
            [MAX_RESOURCE_BLOB_ENCODED_BYTES // 2] * 2, None, id="aggregate-exact"
        ),
        pytest.param(
            [MAX_RESOURCE_BLOB_ENCODED_BYTES // 2, 4, 4194304],
            "blob_limit",
            id="aggregate-plus",
        ),
    ],
)
async def test_oversize_refused_before_whole_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
    lengths: list[int],
    reason: str | None,
) -> None:
    """A refused response is refused on its declared lengths alone, with a
    secret registered: nothing is decoded or scanned first. (The admitted
    maximum-size cases register nothing, so they cost one decode and no
    scan here; their scan is the `slow` budget tests'.)"""
    uri = "file:///large.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    if reason is not None:
        registry.register_secret_value(SECRET)
        assert registry.has_registered_secrets()
    blobs = [_blob_of_encoded_length(length) for length in lengths]
    gw.replies[("A", uri)] = {
        "contents": [{"uri": uri, "blob": blob} for blob in blobs]
    }
    jobs: list[Any] = []
    real_job = registry.run_scan_job

    async def recording(job: Any) -> Any:
        jobs.append(job)
        return await real_job(job)

    monkeypatch.setattr(registry, "run_scan_job", recording)
    whole_scan_trap.clear()  # indexing the listing is not this read

    if reason is None:
        contents = await gw.read(uri)
        assert [c.blob for c in contents] == blobs
        assert sum(len(b) for b in blobs) <= MAX_RESOURCE_BLOB_ENCODED_BYTES
        assert len(jobs) == 1
        return
    refusal = await gw.refused(uri)
    assert refusal.reason == reason
    # Refused on its declared length alone: nothing was decoded or scanned,
    # by the bounded scanner or the unrestricted one.
    assert jobs == []
    assert whole_scan_trap == []


async def test_item_count_and_decoded_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    uri = "file:///many.txt"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})

    def items(count: int) -> dict[str, Any]:
        return {"contents": [{"uri": uri, "text": str(i)} for i in range(count)]}

    gw.replies[("A", uri)] = items(MAX_RESOURCE_CONTENT_ITEMS)
    assert len(await gw.read(uri)) == MAX_RESOURCE_CONTENT_ITEMS
    gw.replies[("A", uri)] = items(MAX_RESOURCE_CONTENT_ITEMS + 1)
    assert (await gw.refused(uri)).reason == "blob_limit"

    # The decoded bound is checked from the encoded length, before decoding:
    # per item and over the response. (At the shipped constants the encoded
    # bound is reached first, so the decoded one is lowered here.)
    monkeypatch.setattr(routing, "MAX_RESOURCE_BLOB_DECODED_BYTES", 9)

    def decodes(_job: Any) -> Any:
        raise AssertionError("an over-limit blob reached the decode step")

    for sizes, admitted in (
        ([8], True),
        ([9], True),
        ([10], False),
        ([3, 3, 3], True),
        ([3, 3, 4], False),
    ):
        result = {"contents": [_blob_item(b"z" * size) for size in sizes]}
        if admitted:
            await admit_resource_contents(result)
            continue
        monkeypatch.setattr(registry, "run_scan_job", decodes)
        with pytest.raises(ResourceReadRefused) as caught:
            await admit_resource_contents(result)
        assert caught.value.reason == "blob_limit"
        monkeypatch.undo()
        monkeypatch.setattr(routing, "MAX_RESOURCE_BLOB_DECODED_BYTES", 9)
    assert MAX_RESOURCE_BLOB_DECODED_BYTES == 6291456


async def test_scan_exhaustion_refused_before_whole_scan(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
    scans: list[registry.RegisteredByteScan],
) -> None:
    uri = "file:///export.bin"
    payload = b"clean payload bytes " * 10
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {"contents": [_blob_item(payload)]}
    passes: list[int] = []
    real_pass = registry._scan_payload

    def counting(matcher: Any, data: bytes, *rest: Any) -> bool:
        passes.append(len(data))
        return real_pass(matcher, data, *rest)

    monkeypatch.setattr(registry, "_scan_payload", counting)

    # (a) Registry-bound exhaustion, at the shipped limits, through the real
    # handlers: one form too many, then one pattern byte too many. A real
    # registration is present throughout, so the unrestricted scanner has
    # something to look for -- and is still never handed the blob.
    def register_real_secret() -> int:
        registry.reset_registered_secrets()
        registry.register_secret_value(SECRET)
        assert registry._values == {SECRET}
        return len(SECRET.encode())

    register_real_secret()
    _inject_forms({f"form-{i:08d}" for i in range(MAX_RESOURCE_SECRET_FORMS - 1)})
    assert len(registry._values) == MAX_RESOURCE_SECRET_FORMS
    assert (await gw.read(uri))[0].blob == _b64(payload)
    assert whole_scan_trap, "the unrestricted scanner never ran"
    passes.clear()
    _inject_forms({"form-one-too-many"})
    assert (await gw.refused(uri)).reason == "scan_limit"
    assert scans[-1].verdict == "limit"

    room = MAX_RESOURCE_SECRET_FORM_BYTES - register_real_secret()
    _inject_forms({"p" * room})
    assert (await gw.read(uri))[0].blob == _b64(payload)
    assert scans[-1].pattern_bytes == MAX_RESOURCE_SECRET_FORM_BYTES
    passes.clear()
    room = MAX_RESOURCE_SECRET_FORM_BYTES - register_real_secret()
    _inject_forms({"p" * (room - 8), "q" * 9})
    assert (await gw.refused(uri)).reason == "scan_limit"
    # A multi-byte form is over the byte bound by its UTF-8 size, though its
    # length in code points is under it.
    register_real_secret()
    _inject_forms({"é" * (MAX_RESOURCE_SECRET_FORM_BYTES // 2 + 1)})
    assert (await gw.refused(uri)).reason == "scan_limit"
    # The registered value in the blob itself changes nothing: the registry
    # bound refuses before the blob is looked at.
    gw.replies[("A", uri)] = {"contents": [_blob_item(payload + SECRET.encode())]}
    assert (await gw.refused(uri)).reason == "scan_limit"
    gw.replies[("A", uri)] = {"contents": [_blob_item(payload)]}
    # Refused before any payload byte was scanned. (The whole-result trap
    # fails the read itself if the unrestricted scanner is handed a blob.)
    assert passes == []

    # (b) The work budget, lowered: the default 64 MiB exceeds the 15 MiB the
    # largest admissible response can cost, so it is reached only by argument.
    registry.reset_registered_secrets()
    registry.register_secret_value(SECRET)
    result = {"contents": [_blob_item(payload)]}
    pattern_bytes = sum(len(f.encode()) for f in registry._values)
    cost = pattern_bytes + len(_b64(payload)) + len(payload)
    passes.clear()
    await admit_resource_contents(result, work_limit=cost + 1)
    await admit_resource_contents(result, work_limit=cost)
    assert scans[-1].verdict == "clean" and scans[-1].work_charged == cost
    assert len(passes) == 4
    passes.clear()
    with pytest.raises(ResourceReadRefused) as caught:
        await admit_resource_contents(result, work_limit=cost - 1)
    assert caught.value.reason == "scan_limit"
    assert scans[-1].verdict == "limit"
    assert passes == []


@pytest.mark.parametrize(
    "failure", ["storage-bound", "build-raises", "no-utf8-form", "scan-raises"]
)
async def test_incomplete_scan_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    """A scan that cannot be completed refuses `scan_incomplete` -- a
    different reason from an exhausted work, form or byte limit."""
    uri = "file:///export.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    gw.replies[("A", uri)] = {"contents": [_blob_item(b"clean payload")]}
    registry.register_secret_value(SECRET)
    if failure == "storage-bound":
        monkeypatch.setattr(registry, "_MATCHER_BYTES_PER_PATTERN_BYTE", 8)
    elif failure == "build-raises":

        def no_memory(*args: Any, **kwargs: Any) -> Any:
            raise MemoryError

        monkeypatch.setattr(registry, "_build_matcher", no_memory)
    elif failure == "no-utf8-form":
        _inject_forms({"lone-surrogate-\ud800-form"})
    else:

        def broken(*args: Any, **kwargs: Any) -> bool:
            raise RuntimeError("matcher failed")

        monkeypatch.setattr(registry, "_scan_payload", broken)
    refusal = await gw.refused(uri)
    assert refusal.reason == "scan_incomplete"
    assert str(refusal) == "Resource read refused: scan_incomplete"


async def test_mixed_response_atomic_refusal(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    whole_scan_trap: list[Any],
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///bundle"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    clean_text = {"uri": uri, "text": "a clean text part"}
    clean_blob = _blob_item(b"a clean binary part")
    unsafe = {
        "secret_match": _blob_item(b"prefix " + SECRET.encode()),
        "invalid_blob": {"uri": uri, "blob": "not base64!"},
        "blob_limit": {
            "uri": uri,
            "blob": _blob_of_encoded_length(MAX_RESOURCE_BLOB_ENCODED_BYTES + 4),
        },
    }
    whole_scan_trap.clear()  # indexing the listing is not this read
    for reason, bad in unsafe.items():
        for position in range(3):
            parts = [clean_text, clean_blob]
            parts.insert(position, bad)
            gw.replies[("A", uri)] = {"contents": parts}
            refusal = await gw.refused(uri)
            # One unsafe blob refuses the response: no part is delivered.
            assert refusal.reason == reason, (reason, position)
            assert refusal.args == (f"Resource read refused: {reason}",)
    assert whole_scan_trap == []

    # The control: the clean parts alone are delivered, in order.
    gw.replies[("A", uri)] = {"contents": [clean_text, clean_blob]}
    text, blob = await gw.read(uri)
    assert text.text == "a clean text part"
    assert base64.b64decode(blob.blob) == b"a clean binary part"


# --- the byte scanner ---------------------------------------------------------


def test_scan_matches_brute_force() -> None:
    """The automaton agrees with a per-form substring search on small
    alphabets, where overlaps, shared prefixes and failure links abound."""
    rng = random.Random(8)
    for alphabet, count in (("ab", 12), ("abc", 40), ("aé✓", 25)):
        registry.reset_registered_secrets()
        forms = {
            "".join(rng.choice(alphabet) for _ in range(rng.randint(8, 12)))
            for _ in range(count)
        }
        _inject_forms(forms)
        patterns = [form.encode() for form in registry._values]
        for _ in range(1500):
            text = "".join(rng.choice(alphabet) for _ in range(rng.randint(0, 48)))
            data = text.encode()
            expected = any(pattern in data for pattern in patterns)
            scan = registry.scan_registered_bytes([data], **LIMITS)
            assert (scan.verdict == "match") is expected, (alphabet, text)
            assert scan.verdict in ("match", "clean")
            assert scan.transitions <= 2 * max(scan.bytes_scanned, 1)
            assert scan.states <= scan.pattern_bytes + 1
            assert scan.peak_storage_bytes <= 64 * scan.pattern_bytes
            assert scan.storage_bytes <= scan.peak_storage_bytes


def test_registry_bounds_and_concurrent_registration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    payload = [b"some clean payload bytes" * 4]

    # Form-count and pattern-byte bounds: minus, exact, plus.
    _inject_forms({"form-aaaa", "form-bbbb", "form-cccc"})
    pattern_bytes = 27
    for max_forms, verdict in ((4, "clean"), (3, "clean"), (2, "limit")):
        scan = registry.scan_registered_bytes(
            payload, work_limit=1 << 20, max_forms=max_forms, max_form_bytes=1 << 20
        )
        assert scan.verdict == verdict, max_forms
    for max_bytes, verdict in (
        (pattern_bytes + 1, "clean"),
        (pattern_bytes, "clean"),
        (pattern_bytes - 1, "limit"),
    ):
        scan = registry.scan_registered_bytes(
            payload, work_limit=1 << 20, max_forms=8, max_form_bytes=max_bytes
        )
        assert scan.verdict == verdict, max_bytes
        assert scan.compiled == 0, "a cached matcher is reused across limits"

    # Generation bookkeeping: only a real change of the registered set moves
    # it, so only a real change invalidates the compiled matcher.
    registry.reset_registered_secrets()
    generation = registry._generation
    registry.reset_registered_secrets()
    assert registry._generation == generation, "a no-op reset changed it"
    registry.register_secret_value("short")
    assert registry._generation == generation
    registry.register_secret_value(SECRET)
    assert registry._generation == generation + 1
    registry.register_secret_value(SECRET)
    assert registry._generation == generation + 1, "re-registration changed it"

    first = registry.scan_registered_bytes(payload, **LIMITS)
    assert (first.verdict, first.compiled, first.attempts) == ("clean", 1, 1)

    # Mid-scan events, injected at a scan checkpoint (on the scanning thread):
    # the registry lock is free there, so registration never waits on a scan.
    events: list[Any] = []

    def at_checkpoint() -> None:
        acquired = registry._lock.acquire(blocking=False)
        assert acquired, "the registry lock was held during a scan"
        registry._lock.release()
        if events:
            events.pop(0)()

    monkeypatch.setattr(registry, "_scan_checkpoint_hook", at_checkpoint)

    # Re-registering a known value mid-scan: no recompile, no refusal.
    events[:] = [lambda: registry.register_secret_value(SECRET)]
    scan = registry.scan_registered_bytes(payload, **LIMITS)
    assert (scan.verdict, scan.compiled, scan.attempts) == ("clean", 0, 1)

    # One real change mid-scan: one retry on a fresh snapshot, which succeeds.
    events[:] = [lambda: registry.register_secret_value("a-second-registered-value")]
    scan = registry.scan_registered_bytes(payload, **LIMITS)
    assert (scan.verdict, scan.compiled, scan.attempts) == ("clean", 1, 2)
    assert scan.work_charged == 2 * len(payload[0]) + first.pattern_bytes + (
        scan.pattern_bytes
    )

    # The retry scans with the value registered meanwhile: a registration
    # that lands before the verdict is accepted is honoured.
    late = "a-late-registered-value"
    events[:] = [lambda: registry.register_secret_value(late)]
    scan = registry.scan_registered_bytes([b"xx " + late.encode()], **LIMITS)
    assert (scan.verdict, scan.attempts) == ("match", 2)

    # A second change during the one retry: refused, never retried forever.
    events[:] = [
        lambda: registry.register_secret_value("a-third-registered-value"),
        lambda: registry.register_secret_value("a-fourth-registered-value"),
        lambda: registry.register_secret_value("a-fifth-registered-value"),
    ]
    scan = registry.scan_registered_bytes(payload, **LIMITS)
    assert (scan.verdict, scan.attempts) == ("incomplete", 2)
    assert len(events) == 1, "the scan was retried more than once"

    # Emptying the registry mid-scan is a change too; the retry sees nothing
    # registered and takes the no-matcher path.
    events[:] = [registry.reset_registered_secrets]
    scan = registry.scan_registered_bytes(payload, **LIMITS)
    assert (scan.verdict, scan.attempts, scan.states) == ("clean", 2, 0)
    assert registry._matcher_cache is None

    # Registration from another thread while a scan is parked at a checkpoint.
    registry.register_secret_value(SECRET)
    parked = threading.Event()
    registered = threading.Event()

    def park() -> None:
        parked.set()
        assert registered.wait(30)

    def register_elsewhere() -> None:
        assert parked.wait(30)
        registry.register_secret_value("registered-from-another-thread")
        registered.set()

    events[:] = [park]
    other = threading.Thread(target=register_elsewhere)
    other.start()
    scan = registry.scan_registered_bytes(payload, **LIMITS)
    other.join(30)
    assert not other.is_alive()
    assert (scan.verdict, scan.attempts) == ("clean", 2)


def _flat_storage(values: Any) -> int:
    """Bytes the flat arrays among ``values`` really occupy, each with its
    fixed object header."""
    return sum(
        sys.getsizeof(value)
        for value in values
        if isinstance(value, (array, bytearray, bytes))
    )


class _BuildProbe(threading.Event):
    """A cancellation flag that, each time the matcher build looks at it,
    measures the flat arrays live in the build's frame."""

    def __init__(self) -> None:
        super().__init__()
        self.live: list[int] = []

    def is_set(self) -> bool:
        frame = sys._getframe(1)
        if frame.f_code.co_name == "_build_matcher":
            self.live.append(_flat_storage(list(frame.f_locals.values())))
        return False


@pytest.mark.parametrize(
    ("first", "others"),
    [
        # One value: a single byte leaves the root, so there is no root table.
        pytest.param(registry._MIN_LENGTH, 0, id="minimum-registrable"),
        pytest.param(9, 0, id="minimum-plus-one"),
        pytest.param(254, 0, id="one-byte-indexes"),
        pytest.param(255, 0, id="two-byte-indexes"),
        pytest.param(65534, 0, id="two-byte-indexes-last"),
        pytest.param(65535, 0, id="four-byte-indexes"),
        # Several values with different first bytes: the root table is kept.
        pytest.param(8, 1, id="minimum-two-values"),
        pytest.param(8, 5, id="six-minimum-values"),
        pytest.param(4096, 3, id="two-byte-indexes-with-table"),
        pytest.param(65535, 2, id="four-byte-indexes-with-table"),
    ],
)
def test_matcher_storage_with_fixed_headers_fits_ceiling(
    first: int, others: int
) -> None:
    """The storage ceiling holds for what the matcher's flat arrays really
    occupy, object headers included, while it is built and once it is kept --
    down to the smallest value, and the smallest values, that can be
    registered at all."""
    value = "abcdefgh" + "z" * (first - 8)
    values = {value, *(f"{index}-other-" for index in range(others))}
    for registered in values:
        assert len(registered) >= registry._MIN_LENGTH
        registry.register_secret_value(registered)
    assert registry._values == values
    pattern_bytes = sum(len(registered) for registered in values)
    budget = 64 * pattern_bytes
    probe = _BuildProbe()
    clean = b"abcdefg" + b"zabcdefg" * 3 + b"0-other"
    scan = registry.scan_registered_bytes([clean], cancel=probe, **LIMITS)
    assert (scan.verdict, scan.compiled) == ("clean", 1)
    assert scan.pattern_bytes == pattern_bytes
    assert scan.states == pattern_bytes + 1

    matcher = registry._matcher_cache
    assert matcher is not None
    assert (matcher.skip is None) is (others == 0)
    resident = _flat_storage(getattr(matcher, name) for name in matcher.__slots__)
    assert probe.live, "the build never reached a checkpoint"
    measured_peak = max(*probe.live, resident)
    # What is reported is what is really held, and all of it is in budget.
    assert resident == scan.storage_bytes
    assert measured_peak <= scan.peak_storage_bytes
    assert scan.storage_bytes <= scan.peak_storage_bytes <= budget

    # The compact matcher still matches: at the end, across a failure link.
    for registered in sorted(values):
        hit = registry.scan_registered_bytes(
            [b"abcdefg" + registered.encode()], **LIMITS
        )
        assert (hit.verdict, hit.compiled) == ("match", 0), registered
        near = registry.scan_registered_bytes(
            [registered.encode()[:-1] + b"y"], **LIMITS
        )
        assert near.verdict == "clean", registered


def _traced_build(patterns: list[bytes]) -> tuple[Any, int, int]:
    """Build a matcher under a line trace of the registry module.

    Returns the matcher, the most flat-array storage that was live at any
    traced line, and how many of those lines ran once the matcher object
    existed. What is live is what the build's frames can reach: their locals,
    and the slots of a matcher among them -- the constructor's ``self``
    included, so its own allocations are counted while the build's arrays are
    still held by the caller's frame.
    """
    live: list[int] = []
    finalizing: list[int] = []

    def trace(frame: Any, event: str, arg: Any) -> Any:
        if frame.f_code.co_filename != registry.__file__:
            return None
        held: dict[int, int] = {}
        matchers = 0
        current = frame
        while current is not None and current.f_code.co_filename == registry.__file__:
            for value in list(current.f_locals.values()):
                if isinstance(value, registry._ByteMatcher):
                    matchers += 1
                    value = [getattr(value, name, None) for name in value.__slots__]
                else:
                    value = [value]
                for item in value:
                    if isinstance(item, (array, bytearray)):
                        held[id(item)] = sys.getsizeof(item)
            if current.f_code.co_name == "_build_matcher":
                break
            current = current.f_back
        live.append(sum(held.values()))
        if matchers:
            finalizing.append(live[-1])
        return trace

    # Coverage may own the trace function: it gets it back afterwards.
    previous = sys.gettrace()
    sys.settrace(trace)
    try:
        matcher = registry._build_matcher(
            patterns, sum(len(pattern) for pattern in patterns), 1, None
        )
    finally:
        sys.settrace(previous)
    assert live, "the build was never traced"
    return matcher, max(live), len(finalizing)


@pytest.mark.parametrize(
    "patterns",
    [
        # The tightest build there is: any array beyond the planned ones shows.
        pytest.param([b"abcdefgh"], id="minimum-registrable"),
        pytest.param([b"abcdefgh", b"abcdefgi"], id="two-values-one-root"),
        pytest.param([b"abcdefgh", b"0-other-", b"1-other-"], id="with-root-table"),
        pytest.param([b"abcdefgh" + b"z" * 247], id="two-byte-indexes"),
    ],
)
def test_matcher_reported_peak_covers_construction_through_finalization(
    patterns: list[bytes],
) -> None:
    """The reported peak covers every flat array live at any line of the
    build, fixed headers included -- the lines after its last checkpoint too,
    where the matcher object is made and takes over the arrays."""
    pattern_bytes = sum(len(pattern) for pattern in patterns)
    matcher, measured_peak, finalizing = _traced_build(patterns)
    assert matcher is not None
    assert finalizing, "the trace never saw the matcher being finalized"
    resident = _flat_storage(getattr(matcher, name) for name in matcher.__slots__)
    assert resident == matcher.storage_bytes
    assert resident <= measured_peak
    assert measured_peak <= matcher.peak_storage_bytes <= 64 * pattern_bytes
    assert registry._scan_payload(matcher, b"--" + patterns[-1], None, [0, 0])
    assert not registry._scan_payload(matcher, patterns[-1][:-1], None, [0, 0])


def test_matcher_below_the_storage_floor_is_incomplete(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A build whose real storage would pass the ceiling is refused before
    anything is allocated: never a matcher over its bound, never `clean`."""
    registry.register_secret_value("abcdefgh")
    allocated: list[int] = []
    real_array = registry.array

    def recording_array(*args: Any) -> Any:
        allocated.append(1)
        return real_array(*args)

    monkeypatch.setattr(registry, "array", recording_array)
    # One byte per pattern byte less than the smallest matcher needs.
    needed = registry.scan_registered_bytes([b"clean"], **LIMITS).peak_storage_bytes
    assert allocated, "the control build allocated no array"
    registry._matcher_cache = None
    allocated.clear()
    monkeypatch.setattr(registry, "_MATCHER_BYTES_PER_PATTERN_BYTE", (needed - 1) // 8)
    scan = registry.scan_registered_bytes([b"clean"], **LIMITS)
    assert (scan.verdict, scan.compiled) == ("incomplete", 0)
    assert allocated == []
    assert registry._matcher_cache is None


def test_rebuild_releases_previous_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the registered set changes, the old matcher is gone before the new
    one is built: two generations are never resident together."""

    def resident() -> list[tuple[int, int]]:
        gc.collect()
        return [
            (obj.generation, obj.pattern_bytes)
            for obj in gc.get_objects()
            if isinstance(obj, registry._ByteMatcher)
        ]

    registry.register_secret_value("X" * 4096)
    first = registry.scan_registered_bytes([b"clean"], **LIMITS)
    assert (first.verdict, first.compiled) == ("clean", 1)
    old_generation = registry._generation
    assert resident() == [(old_generation, 4096)]

    held_at_build: list[list[tuple[int, int]]] = []
    real_build = registry._build_matcher

    def observed(*args: Any) -> Any:
        held_at_build.append(resident())
        return real_build(*args)

    monkeypatch.setattr(registry, "_build_matcher", observed)

    # A registration, then a reset to a smaller set: each rebuild starts with
    # no matcher alive.
    registry.register_secret_value("abcdefgh")
    scan = registry.scan_registered_bytes([b"clean"], **LIMITS)
    assert (scan.verdict, scan.compiled) == ("clean", 1)
    registry.reset_registered_secrets()
    registry.register_secret_value("abcdefgh")
    scan = registry.scan_registered_bytes([b"clean"], **LIMITS)
    assert (scan.verdict, scan.compiled, scan.pattern_bytes) == ("clean", 1, 8)
    assert held_at_build == [[], []]
    assert resident() == [(registry._generation, 8)]

    # The retry after a mid-scan change releases the first attempt's matcher
    # (current when the scan began) before it builds the second.
    held_at_build.clear()
    events = [lambda: registry.register_secret_value("a-second-registered-value")]

    def at_checkpoint() -> None:
        if events:
            events.pop(0)()

    monkeypatch.setattr(registry, "_scan_checkpoint_hook", at_checkpoint)
    scan = registry.scan_registered_bytes([b"clean"], **LIMITS)
    assert (scan.verdict, scan.compiled, scan.attempts) == ("clean", 1, 2)
    assert held_at_build == [[]]


async def _heartbeat(ticks: list[int], stop: asyncio.Event) -> None:
    while not stop.is_set():
        ticks[0] += 1
        await asyncio.sleep(0)


def _budget_forms(count: int, total_bytes: int) -> set[str]:
    """`count` distinct ASCII forms of `total_bytes` bytes in all, whose first
    bytes cover the base64 alphabet (so the scan cannot skip its way through)."""
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
    rng = random.Random(count)
    length, extra = divmod(total_bytes, count)
    forms: set[str] = set()
    for index in range(count):
        size = length + (1 if index < extra else 0)
        head = alphabet[index % 64] + f"{index:07d}"
        body = "".join(rng.choice(alphabet) for _ in range(size - len(head) - 1))
        # No form occurs in base64 text or in the payload: `~` is in neither.
        forms.add(head + body + "~")
    assert len(forms) == count
    assert sum(len(form) for form in forms) == total_bytes
    return forms


def _check_budget(forms: int, pattern_bytes: int, encoded_bytes: int) -> None:
    _inject_forms(_budget_forms(forms, pattern_bytes))
    encoded = _blob_of_encoded_length(encoded_bytes).encode()
    decoded = base64.b64decode(encoded)
    scan = registry.scan_registered_bytes([encoded, decoded], **LIMITS)
    assert scan.verdict == "clean"
    assert scan.compiled == 1 and scan.attempts == 1
    assert scan.pattern_bytes == pattern_bytes
    assert scan.payload_bytes == len(encoded) + len(decoded)
    # Pattern bytes once, each representation once: independent of how the
    # pattern bytes are split among forms.
    assert scan.work_charged == pattern_bytes + len(encoded) + len(decoded)
    assert scan.work_charged <= MAX_RESOURCE_BLOB_SCAN_WORK_BYTES
    assert scan.bytes_scanned == scan.payload_bytes
    assert scan.transitions <= 2 * scan.bytes_scanned
    assert scan.states <= pattern_bytes + 1
    assert scan.storage_bytes <= scan.peak_storage_bytes <= 64 * pattern_bytes


@pytest.mark.parametrize(
    ("forms", "pattern_bytes", "encoded_bytes"),
    [
        pytest.param(64, 4096, 65536, id="small"),
        pytest.param(
            MAX_RESOURCE_SECRET_FORMS,
            MAX_RESOURCE_SECRET_FORM_BYTES,
            MAX_RESOURCE_BLOB_ENCODED_BYTES,
            id="maximum",
            marks=pytest.mark.slow,
        ),
    ],
)
def test_maximum_blob_with_maximum_forms_fits_scan_budget(
    forms: int, pattern_bytes: int, encoded_bytes: int
) -> None:
    _check_budget(forms, pattern_bytes, encoded_bytes)
    if encoded_bytes == MAX_RESOURCE_BLOB_ENCODED_BYTES:
        # 1 MiB of patterns + 8 MiB encoded + 6 MiB decoded.
        assert pattern_bytes + encoded_bytes + MAX_RESOURCE_BLOB_DECODED_BYTES == (
            15 * 1048576
        )


def _lower_registry_bounds(
    monkeypatch: pytest.MonkeyPatch, max_forms: int, max_form_bytes: int
) -> None:
    """Admit the manager's reads under lowered registry bounds. The shipped
    bounds are fixed constants, taken by admission as its defaults; a test
    reaches them at a small size only by argument."""
    real = manager_module.admit_resource_contents

    async def lowered(result: Any) -> None:
        await real(result, max_forms=max_forms, max_form_bytes=max_form_bytes)

    monkeypatch.setattr(manager_module, "admit_resource_contents", lowered)


@pytest.mark.parametrize(
    ("forms", "pattern_bytes", "encoded_bytes", "at_bounds"),
    [
        pytest.param(64, 16384, 1048576, False, id="small"),
        # The maximum case at lowered bounds: the same sequence, with the
        # registered set at exactly both registry bounds, at a size the
        # default selection can run.
        pytest.param(64, 16384, 1048576, True, id="at-lowered-bounds"),
        pytest.param(
            MAX_RESOURCE_SECRET_FORMS,
            MAX_RESOURCE_SECRET_FORM_BYTES,
            MAX_RESOURCE_BLOB_ENCODED_BYTES,
            True,
            id="maximum",
            marks=pytest.mark.slow,
        ),
    ],
)
async def test_scan_off_loop_and_matcher_reused(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scans: list[registry.RegisteredByteScan],
    forms: int,
    pattern_bytes: int,
    encoded_bytes: int,
    at_bounds: bool,
) -> None:
    uri = "file:///large.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    shipped = (MAX_RESOURCE_SECRET_FORMS, MAX_RESOURCE_SECRET_FORM_BYTES)
    if at_bounds and (forms, pattern_bytes) != shipped:
        _lower_registry_bounds(monkeypatch, forms, pattern_bytes)
    encoded = _blob_of_encoded_length(encoded_bytes)
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "blob": encoded}]}
    # `forms` and `pattern_bytes` are the registered set at its largest, after
    # the registration below has added SECRET's forms: the injected set leaves
    # exactly that much room. A set injected at both bounds would be put over
    # them by that registration, and the read after it rightly refused
    # (`scan_limit`).
    added = registry._forms(SECRET)
    injected_bytes = pattern_bytes - sum(len(form.encode()) for form in added)
    _inject_forms(_budget_forms(forms - len(added), injected_bytes))

    # Trace the flat-array storage of every matcher build, construction
    # arrays included, at its peak.
    builds: list[tuple[int, int]] = []
    real_build = registry._build_matcher

    def traced(patterns: list[bytes], size: int, *rest: Any) -> Any:
        tracemalloc.start()
        try:
            base = tracemalloc.get_traced_memory()[0]
            tracemalloc.reset_peak()
            matcher = real_build(patterns, size, *rest)
            builds.append((size, tracemalloc.get_traced_memory()[1] - base))
        finally:
            tracemalloc.stop()
        return matcher

    monkeypatch.setattr(registry, "_build_matcher", traced)

    # Progress rendezvous, no clock: each scan checkpoint (on the worker)
    # waits until the event loop has ticked again. A scan running on the loop
    # thread could never be released.
    loop = asyncio.get_running_loop()
    loop_thread = threading.get_ident()
    ticks = [0]
    scan_threads: set[str] = set()
    checkpoints = [0]

    def at_checkpoint() -> None:
        assert threading.get_ident() != loop_thread, "the scan ran on the loop"
        scan_threads.add(threading.current_thread().name)
        checkpoints[0] += 1
        seen = ticks[0]
        advanced = threading.Event()

        async def wait_for_tick() -> None:
            while ticks[0] <= seen:
                await asyncio.sleep(0)
            advanced.set()

        asyncio.run_coroutine_threadsafe(wait_for_tick(), loop)
        assert advanced.wait(120), "the event loop stopped ticking during a scan"

    monkeypatch.setattr(registry, "_scan_checkpoint_hook", at_checkpoint)
    stop = asyncio.Event()
    beat = asyncio.create_task(_heartbeat(ticks, stop))
    try:
        (item,) = await gw.read(uri)
        assert item.blob == encoded
        assert checkpoints[0] >= 2
        assert ticks[0] >= checkpoints[0]
        first = scans[-1]
        assert (first.verdict, first.compiled) == ("clean", 1)
        assert first.pattern_bytes == injected_bytes
        assert first.states <= injected_bytes + 1
        assert first.storage_bytes <= first.peak_storage_bytes <= 64 * injected_bytes
        assert len(builds) == 1
        # The traced peak of the build is within the same bound.
        assert builds[0][0] == injected_bytes
        assert builds[0][1] <= 64 * injected_bytes, builds

        # Generation unchanged: concurrent readers share the one matcher.
        await asyncio.gather(gw.read(uri), gw.read(uri), gw.read(uri))
        assert [scan.compiled for scan in scans[1:]] == [0, 0, 0]
        assert {scan.states for scan in scans} == {first.states}
        # Re-registering a known value, and a reset of nothing, change nothing.
        _inject_noop()
        await gw.read(uri)
        assert scans[-1].compiled == 0 and len(builds) == 1

        # A registration that changes the set invalidates it, once. The set
        # is now `forms` forms of `pattern_bytes` bytes -- in the maximum
        # case, exactly both registry bounds -- and is still admitted, with
        # the loop ticking through the scan and the rebuild inside its bound.
        registry.register_secret_value(SECRET)
        assert len(registry._values) == forms
        before = checkpoints[0]
        await gw.read(uri)
        await gw.read(uri)
        assert [scan.compiled for scan in scans[-2:]] == [1, 0]
        assert {scan.pattern_bytes for scan in scans[-2:]} == {pattern_bytes}
        assert checkpoints[0] >= before + 4
        assert ticks[0] >= checkpoints[0]
        rebuilt = scans[-2]
        assert rebuilt.states <= pattern_bytes + 1
        assert rebuilt.storage_bytes <= rebuilt.peak_storage_bytes <= 64 * pattern_bytes
        assert len(builds) == 2
        assert builds[1][0] == pattern_bytes
        assert builds[1][1] <= 64 * pattern_bytes, builds

        if at_bounds:
            # At the bounds, one form more is over them: the read is refused,
            # not served by the previous generation's matcher, and nothing is
            # built for it.
            _inject_forms({"one-form-too-many"})
            assert (await gw.refused(uri)).reason == "scan_limit"
            assert (scans[-1].verdict, scans[-1].compiled) == ("limit", 0)
            assert scans[-1].bytes_scanned == 0
            assert len(builds) == 2

        # So does a reset that removes something; with nothing registered
        # there is no matcher at all.
        registry.reset_registered_secrets()
        await gw.read(uri)
        assert (scans[-1].compiled, scans[-1].states) == (0, 0)
        assert registry._matcher_cache is None
        assert len(builds) == 2
    finally:
        stop.set()
        await beat
    # One dedicated worker, never the default executor's threads.
    assert len(scan_threads) == 1
    assert next(iter(scan_threads)).startswith("pmcp-secret-scan")


def _inject_noop() -> None:
    """Registrations and a reset that change nothing, through the public
    entry points: a known value again, one too short to register, and (when
    nothing is registered) a reset of nothing."""
    generation = registry._generation
    known = sorted(registry._values)
    for value in known[:3]:
        registry.register_secret_value(value)
    registry.register_secret_value("short")
    if not known:
        registry.reset_registered_secrets()
    assert sorted(registry._values) == known
    assert registry._generation == generation


async def test_scan_cancellation_releases_worker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scans: list[registry.RegisteredByteScan],
) -> None:
    registry.register_secret_value(SECRET)
    uri = "file:///large.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    # Several checkpoints' worth of payload.
    encoded = _blob_of_encoded_length(4 * registry._SCAN_CHECKPOINT_BYTES)
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "blob": encoded}]}

    parked = threading.Event()
    release = threading.Event()
    checkpoints: list[str] = []

    def at_checkpoint() -> None:
        checkpoints.append(threading.current_thread().name)
        if len(checkpoints) == 1:
            parked.set()
            assert release.wait(120)

    monkeypatch.setattr(registry, "_scan_checkpoint_hook", at_checkpoint)
    loop = asyncio.get_running_loop()

    read = asyncio.create_task(gw.read(uri))
    assert await loop.run_in_executor(None, parked.wait, 120)
    read.cancel()
    with pytest.raises(asyncio.CancelledError):
        await read
    # The caller is free; the worker is not. It is still inside the scan, so
    # work queued behind it has not started.
    probe = registry._get_scan_executor().submit(threading.get_ident)
    await asyncio.sleep(0)
    assert not probe.done()
    assert len(checkpoints) == 1

    release.set()
    worker = await asyncio.wrap_future(probe)
    # The scan stopped at that checkpoint: it saw the flag and went no further.
    assert len(checkpoints) == 1
    assert scans[-1].verdict == "incomplete"
    assert scans[-1].bytes_scanned == 0
    assert worker != threading.get_ident()

    # The slot is free again and the next read is served, on the same worker.
    monkeypatch.setattr(registry, "_scan_checkpoint_hook", None)
    (item,) = await gw.read(uri)
    assert item.blob == encoded
    assert scans[-1].verdict == "clean"
    again = registry._get_scan_executor().submit(threading.get_ident)
    assert await asyncio.wrap_future(again) == worker
    assert {name.split("_")[0] for name in checkpoints} == {"pmcp-secret-scan"}

    # A read cancelled while still queued behind another never runs at all.
    release.clear()
    parked.clear()
    checkpoints.clear()
    monkeypatch.setattr(registry, "_scan_checkpoint_hook", at_checkpoint)
    blocker = asyncio.create_task(gw.read(uri))
    assert await loop.run_in_executor(None, parked.wait, 120)
    before = len(scans)
    queued = asyncio.create_task(gw.read(uri))
    for _ in range(5):
        await asyncio.sleep(0)
    queued.cancel()
    with pytest.raises(asyncio.CancelledError):
        await queued
    release.set()
    (item,) = await blocker
    assert item.blob == encoded
    assert len(scans) == before + 1


def test_resource_info_carries_size() -> None:
    info = ResourceInfo(resource_id="A::u", server_name="A", uri="u", size=5)
    assert info.size == 5
    assert ResourceInfo(resource_id="A::u", server_name="A", uri="u").size is None
