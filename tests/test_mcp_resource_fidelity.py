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
import json
import logging
import random
import threading
import tracemalloc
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
from pmcp.resource_routing import (
    FILES_META_KEY,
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
    drop_files_meta,
    qualify_resource_uri,
    resolve_resource_uri,
)
from pmcp.server import GatewayServer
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
        self.manager._clients[name] = ManagedClient(
            config=MagicMock(),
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
    sanitized, dropped = drop_files_meta(source)
    assert dropped == 1
    assert sanitized == {"_meta": {"k": 2}, "contents": [{"text": opaque}]}
    assert FILES_META_KEY in source["_meta"]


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
    """No secret is registered, so an admitted maximum-size blob costs one
    decode and no scan; the refused ones cost neither."""
    uri = "file:///large.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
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
    # handlers: one form too many, then one pattern byte too many.
    _inject_forms({f"form-{i:08d}" for i in range(MAX_RESOURCE_SECRET_FORMS)})
    assert (await gw.read(uri))[0].blob == _b64(payload)
    passes.clear()
    _inject_forms({"form-one-too-many"})
    assert (await gw.refused(uri)).reason == "scan_limit"
    assert scans[-1].verdict == "limit"

    registry.reset_registered_secrets()
    _inject_forms({"p" * MAX_RESOURCE_SECRET_FORM_BYTES})
    assert (await gw.read(uri))[0].blob == _b64(payload)
    passes.clear()
    registry.reset_registered_secrets()
    _inject_forms({"p" * (MAX_RESOURCE_SECRET_FORM_BYTES - 8), "q" * 9})
    assert (await gw.refused(uri)).reason == "scan_limit"
    # A multi-byte form is over the byte bound by its UTF-8 size, though its
    # length in code points is under it.
    registry.reset_registered_secrets()
    _inject_forms({"é" * (MAX_RESOURCE_SECRET_FORM_BYTES // 2 + 1)})
    assert (await gw.refused(uri)).reason == "scan_limit"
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


@pytest.mark.parametrize(
    ("forms", "pattern_bytes", "encoded_bytes"),
    [
        pytest.param(64, 16384, 1048576, id="small"),
        pytest.param(
            MAX_RESOURCE_SECRET_FORMS,
            MAX_RESOURCE_SECRET_FORM_BYTES,
            MAX_RESOURCE_BLOB_ENCODED_BYTES,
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
) -> None:
    uri = "file:///large.bin"
    gw = Gateway(tmp_path, monkeypatch, {"A": [_entry(uri)]})
    encoded = _blob_of_encoded_length(encoded_bytes)
    gw.replies[("A", uri)] = {"contents": [{"uri": uri, "blob": encoded}]}
    _inject_forms(_budget_forms(forms, pattern_bytes))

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
        assert first.pattern_bytes == pattern_bytes
        assert first.states <= pattern_bytes + 1
        assert first.storage_bytes <= first.peak_storage_bytes <= 64 * pattern_bytes
        assert len(builds) == 1
        # The traced peak of the build is within the same bound.
        assert builds[0][0] == pattern_bytes
        assert builds[0][1] <= 64 * pattern_bytes, builds

        # Generation unchanged: concurrent readers share the one matcher.
        await asyncio.gather(gw.read(uri), gw.read(uri), gw.read(uri))
        assert [scan.compiled for scan in scans[1:]] == [0, 0, 0]
        assert {scan.states for scan in scans} == {first.states}
        # Re-registering a known value, and a reset of nothing, change nothing.
        _inject_noop()
        await gw.read(uri)
        assert scans[-1].compiled == 0 and len(builds) == 1

        # A registration that changes the set invalidates it, once.
        registry.register_secret_value(SECRET)
        await gw.read(uri)
        await gw.read(uri)
        assert [scan.compiled for scan in scans[-2:]] == [1, 0]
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
    known = next(iter(registry._values))
    generation = registry._generation
    with registry._lock:
        registry._values.update({known})
    registry.register_secret_value("short")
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
