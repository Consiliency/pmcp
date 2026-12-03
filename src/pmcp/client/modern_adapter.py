"""The modern downstream HTTP adapter (v14 MODERN, M1).

One operator-opted-in streamable HTTP peer (``ModernPeerConfig``, M2) is
reached through this adapter behind ``ClientManager``'s dispatch boundary; the
contract is ``specs/mcp-downstream-adapter.md``. The adapter speaks the
``2026-07-28`` base revision directly over a request-scoped
``httpx2.AsyncClient`` and a bounded PMCP SSE decoder. It never uses an SDK
client session, never sends ``initialize`` and never falls back to the legacy
handshake.

Hygiene, per request: a fresh client (fresh pool, empty cookie jar, no
environment proxies or ``.netrc``), automatic redirects disabled (any 3xx
refuses ``redirect_refused`` without contacting its target), no MCP session
state, no ``notifications/cancelled``, no resume, no retry. A loopback-named
origin must actually connect to a loopback address; the check runs on the
connected socket, before a request byte is written.

Every refusal is an :class:`AdapterRefused` carrying one reason from the
closed set :data:`ADAPTER_REASONS` and the fixed message
:data:`ADAPTER_MESSAGE`; no peer text, URL, header or parameter value is ever
kept in an exception, a log record or a result diagnostic.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import itertools
import json
import logging
import re
import time
from collections.abc import AsyncIterator, Callable, Iterable
from dataclasses import dataclass, field
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from typing import Any

import anyio
import httpx2

from pmcp.client.result_guard import sanitize_files_metadata
from pmcp.types import ModernPeerConfig

logger = logging.getLogger(__name__)

__all__ = [
    "ADAPTER_MESSAGE",
    "ADAPTER_REASONS",
    "AdapterLimits",
    "AdapterRefused",
    "DEFAULT_LIMITS",
    "ModernAdapter",
    "ModernPeerError",
    "admit_result",
    "admit_tool_schema",
    "encode_header_value",
    "parse_bounded_json",
]

#: The one base revision this adapter speaks.
MODERN_REVISION = "2026-07-28"

#: The fixed message of every adapter refusal.
ADAPTER_MESSAGE = "Adapter request refused"

#: The closed adapter reason set (``specs/mcp-downstream-adapter.md``).
ADAPTER_REASONS: frozenset[str] = frozenset(
    {
        "unqualified_route",
        "access_denied",
        "unavailable",
        "schema_unsupported",
        "budget_exceeded",
        "header_mismatch",
        "redirect_refused",
        "malformed_peer",
        "unsupported_result",
        "request_timeout",
        "request_cancelled",
        "outcome_uncertain",
    }
)

#: JSON-RPC code of an adapter refusal on the upstream wire.
ADAPTER_ERROR_CODE = -31004

_META_VERSION = "io.modelcontextprotocol/protocolVersion"
_META_CLIENT_INFO = "io.modelcontextprotocol/clientInfo"
_META_CLIENT_CAPS = "io.modelcontextprotocol/clientCapabilities"

#: Discovery and listing methods, each with the list key its result carries.
_LIST_KEYS = {
    "tools/list": "tools",
    "resources/list": "resources",
    "prompts/list": "prompts",
}
#: Ordinary operations, each with the key its complete envelope requires and
#: the parameter its ``Mcp-Name`` mirrors.
_OPERATIONS = {
    "tools/call": ("content", "name"),
    "resources/read": ("contents", "uri"),
    "prompts/get": ("messages", "name"),
}
#: The listing each allowed route needs.
ROUTE_LISTINGS = {
    "tools/call": "tools/list",
    "resources/read": "resources/list",
    "prompts/get": "prompts/list",
}
#: Markers that contradict ``resultType: complete``.
_CONTRADICTORY = ("requestState", "inputRequests", "task", "taskId", "task_id")

_SCHEMA_2020 = "https://json-schema.org/draft/2020-12/schema"
_SCHEMA_DRAFT7 = (
    "http://json-schema.org/draft-07/schema#",
    "http://json-schema.org/draft-07/schema",
)


class AdapterRefused(Exception):
    """A typed adapter refusal: one closed reason, a fixed message, no values."""

    def __init__(self, reason: str) -> None:
        if reason not in ADAPTER_REASONS:  # pragma: no cover - programming error
            reason = "unavailable"
        self.reason = reason
        self.code = ADAPTER_ERROR_CODE
        super().__init__(f"{ADAPTER_MESSAGE} ({reason})")


class ModernPeerError(Exception):
    """A valid downstream JSON-RPC error: its code kept, its text dropped."""

    def __init__(self, code: int) -> None:
        self.code = code
        super().__init__(f"Downstream peer returned JSON-RPC error {code}")


@dataclass(frozen=True)
class AdapterLimits:
    """Modern ingestion bounds. Production defaults are the contract's."""

    json_bytes: int = 1 << 20
    event_bytes: int = 1 << 20
    response_bytes: int = 4 << 20
    json_depth: int = 64
    json_nodes: int = 65_536
    inflight: int = 32
    schema_bytes: int = 256 << 10
    schema_depth: int = 64
    schema_nodes: int = 16_384
    ref_edges: int = 256
    catalog_entries: int = 256
    catalog_pages: int = 32
    catalog_bytes: int = 4 << 20
    header_fields: int = 32
    header_name_bytes: int = 128
    header_value_bytes: int = 2048
    header_total: int = 8192
    #: Control (discovery/listing) request ceiling, seconds.
    control_seconds: float = 30.0


DEFAULT_LIMITS = AdapterLimits()


def _installed_version() -> str:
    try:
        return _dist_version("pmcp")
    except PackageNotFoundError:  # pragma: no cover - source checkout without metadata
        return "0"


# --- Bounded JSON --------------------------------------------------------

_STRING = re.compile(rb'"(?:[^"\\]|\\.)*"', re.DOTALL)
_BRACKETS = re.compile(rb"[\[\]{}]")


def _max_depth(raw: bytes) -> int:
    """Container nesting depth of JSON text, from its bytes, without parsing.

    Strings are blanked first so a bracket inside one is not counted."""
    depth = deepest = 0
    for match in _BRACKETS.finditer(_STRING.sub(b'""', raw)):
        if match.group() in (b"[", b"{"):
            depth += 1
            deepest = max(deepest, depth)
        else:
            depth -= 1
    return deepest


def _reject_constant(_name: str) -> Any:
    raise ValueError("non-finite")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate member")
        result[key] = value
    return result


def _count_nodes(value: Any, limit: int) -> int:
    count = 0
    stack = [value]
    while stack:
        item = stack.pop()
        count += 1
        if count > limit:
            return count
        if isinstance(item, dict):
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return count


def parse_bounded_json(
    raw: bytes,
    *,
    max_bytes: int,
    max_depth: int,
    max_nodes: int,
) -> Any:
    """Parse one JSON text under the modern bounds.

    Bytes are checked before decoding, depth before parsing, nodes after.
    Over a bound: ``budget_exceeded``. Invalid UTF-8/JSON, a duplicate object
    member or a non-finite number: ``malformed_peer``. No parser text is kept.
    """
    if len(raw) > max_bytes:
        raise AdapterRefused("budget_exceeded")
    if _max_depth(raw) > max_depth:
        raise AdapterRefused("budget_exceeded")
    try:
        text = raw.decode("utf-8")
        value = json.loads(
            text, object_pairs_hook=_no_duplicates, parse_constant=_reject_constant
        )
    except (ValueError, RecursionError):
        raise AdapterRefused("malformed_peer") from None
    if _count_nodes(value, max_nodes) > max_nodes:
        raise AdapterRefused("budget_exceeded")
    return value


# --- Bounded SSE ---------------------------------------------------------

_EOL = re.compile(rb"[\r\n]")


async def decode_sse(
    chunks: AsyncIterator[bytes], *, event_bytes: int, response_bytes: int
) -> AsyncIterator[bytes]:
    """Yield the ``data`` payload of each SSE event, bounded.

    The cumulative byte count is checked on every chunk and each event's
    accumulated bytes (its data and the line being read) before the event is
    dispatched. Fields other than ``data`` are ignored: there is no resume, so
    ``id``/``retry`` mean nothing here.
    """
    total = 0
    buffer = b""
    data: list[bytes] = []
    event_size = 0
    async for chunk in chunks:
        total += len(chunk)
        if total > response_bytes:
            raise AdapterRefused("budget_exceeded")
        buffer += chunk
        while True:
            found = _EOL.search(buffer)
            cut = found.start() if found is not None else -1
            if cut < 0:
                if event_size + len(buffer) > event_bytes:
                    raise AdapterRefused("budget_exceeded")
                break
            line = buffer[:cut]
            skip = 2 if buffer[cut : cut + 2] == b"\r\n" else 1
            if buffer[cut : cut + 1] == b"\r" and cut + 1 == len(buffer):
                # A trailing CR may be the first half of CRLF: wait for more.
                break
            buffer = buffer[cut + skip :]
            if not line:
                if data:
                    yield b"\n".join(data)
                data, event_size = [], 0
                continue
            event_size += len(line) + 1
            if event_size > event_bytes:
                raise AdapterRefused("budget_exceeded")
            name, _, value = line.partition(b":")
            if value.startswith(b" "):
                value = value[1:]
            if name == b"data":
                data.append(value)
    if data:
        yield b"\n".join(data)


# --- Header values -------------------------------------------------------

_SENTINEL_OPEN = "=?base64?"
_SENTINEL_CLOSE = "?="


def encode_header_value(value: str) -> str:
    """The wire form of one mirrored value.

    Plain printable ASCII without edge whitespace passes as itself. Anything
    else -- non-ASCII, controls, CR/LF, leading/trailing whitespace -- and a
    literal value that resembles the (case-sensitive) sentinel is sent as
    ``=?base64?<base64 of UTF-8>?=``."""
    plain = (
        value != ""
        and all(0x20 <= ord(char) <= 0x7E for char in value)
        and value == value.strip(" \t")
        and not (value.startswith(_SENTINEL_OPEN) and value.endswith(_SENTINEL_CLOSE))
    )
    if plain:
        return value
    encoded = base64.b64encode(value.encode("utf-8")).decode("ascii")
    return f"{_SENTINEL_OPEN}{encoded}{_SENTINEL_CLOSE}"


def check_generated_headers(
    mirrors: dict[str, str], limits: AdapterLimits = DEFAULT_LIMITS
) -> None:
    """Bound the generated ``Mcp-Name``/``Mcp-Param-*`` fields before dispatch.

    Bytes before counts: each name, each value, the aggregate (names
    included), then the ``Mcp-Param-*`` count. Never truncates."""
    total = 0
    params = 0
    for name, value in mirrors.items():
        name_bytes = len(name.encode("utf-8"))
        value_bytes = len(value.encode("utf-8"))
        if name_bytes > limits.header_name_bytes:
            raise AdapterRefused("budget_exceeded")
        if value_bytes > limits.header_value_bytes:
            raise AdapterRefused("budget_exceeded")
        total += name_bytes + value_bytes
        if total > limits.header_total:
            raise AdapterRefused("budget_exceeded")
        if name.lower().startswith("mcp-param-"):
            params += 1
    if params > limits.header_fields:
        raise AdapterRefused("budget_exceeded")


# --- Result admission ----------------------------------------------------


def admit_envelope(message: Any, request_id: int) -> dict[str, Any]:
    """The ``result`` of a JSON-RPC response to ``request_id``.

    A wrong ID, a bad envelope or both/neither of ``result``/``error`` is
    ``malformed_peer``. A valid error becomes :class:`ModernPeerError` with
    its code alone."""
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        raise AdapterRefused("malformed_peer")
    if message.get("id") != request_id or type(message.get("id")) is not int:
        raise AdapterRefused("malformed_peer")
    has_result = "result" in message
    has_error = "error" in message
    if has_result == has_error:
        raise AdapterRefused("malformed_peer")
    if has_error:
        error = message["error"]
        if (
            not isinstance(error, dict)
            or type(error.get("code")) is not int
            or not isinstance(error.get("message"), str)
        ):
            raise AdapterRefused("malformed_peer")
        raise ModernPeerError(error["code"])
    result = message["result"]
    if not isinstance(result, dict):
        raise AdapterRefused("malformed_peer")
    return result


def admit_result(method: str, result: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """Admit one modern result of ``method``; ``(sanitized result, drops)``.

    The Files metadata key is dropped first, so no refusal or success path
    sees it. Then an explicit ``resultType`` is required: ``complete`` must
    carry the method's envelope and no contradictory marker, anything else
    (missing, unknown, ``input_required``, upload, task, state-only) refuses
    ``unsupported_result``."""
    clean, dropped = sanitize_files_metadata(result)
    tag = clean.get("resultType")
    if tag != "complete":
        raise AdapterRefused("unsupported_result")
    if any(marker in clean for marker in _CONTRADICTORY):
        raise AdapterRefused("malformed_peer")
    if method in _OPERATIONS:
        key = _OPERATIONS[method][0]
        if not isinstance(clean.get(key), list):
            raise AdapterRefused("malformed_peer")
    elif method in _LIST_KEYS:
        if not isinstance(clean.get(_LIST_KEYS[method]), list):
            raise AdapterRefused("malformed_peer")
        cursor = clean.get("nextCursor")
        if cursor is not None and not isinstance(cursor, str):
            raise AdapterRefused("malformed_peer")
    elif method == "server/discover":
        versions = clean.get("supportedVersions")
        if (
            not isinstance(versions, list)
            or not all(isinstance(item, str) for item in versions)
            or not isinstance(clean.get("capabilities"), dict)
        ):
            raise AdapterRefused("malformed_peer")
    return clean, dropped


# --- Schema admission ----------------------------------------------------


def _pointer_target(document: Any, pointer: str) -> bool:
    """Does the same-document JSON pointer ``pointer`` (after ``#``) resolve?"""
    if pointer == "":
        return True
    if not pointer.startswith("/"):
        return False
    node = document
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return False
    return True


def admit_tool_schema(
    schema: Any, limits: AdapterLimits = DEFAULT_LIMITS
) -> str | None:
    """``None`` when a tool input schema is admitted, else the fixed reason.

    Bounds first (bytes, depth, nodes), then dialect (absent = 2020-12;
    explicit 2020-12 and draft-07 only), then the structure against the
    metaschema bundled with ``jsonschema`` (offline: the schema's own
    references are never resolved, nothing is fetched), then references:
    same-document JSON pointers only, no ``$id`` rebasing, no
    dynamic/recursive references, acyclic and at most ``ref_edges`` edges.
    ``x-mcp-header`` annotations refuse the tool in this slice: mirrored
    parameters are not yet admitted. Other unknown annotations are inert.
    """
    if not isinstance(schema, dict):
        return "schema_unsupported"
    try:
        raw = json.dumps(schema, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        return "schema_unsupported"
    if len(raw) > limits.schema_bytes:
        return "budget_exceeded"
    if _max_depth(raw) > limits.schema_depth:
        return "budget_exceeded"
    if _count_nodes(schema, limits.schema_nodes) > limits.schema_nodes:
        return "budget_exceeded"
    dialect = schema.get("$schema", _SCHEMA_2020)
    from jsonschema import Draft7Validator, Draft202012Validator
    from jsonschema.exceptions import SchemaError

    if dialect == _SCHEMA_2020:
        validator: Any = Draft202012Validator
    elif dialect in _SCHEMA_DRAFT7:
        validator = Draft7Validator
    else:
        return "schema_unsupported"
    try:
        validator.check_schema(schema)
    except SchemaError:
        return "schema_unsupported"
    except Exception:
        return "schema_unsupported"
    edges: dict[str, list[str]] = {}
    edge_count = 0
    stack: list[tuple[Any, str]] = [(schema, "")]
    while stack:
        node, path = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key in (
                    "$dynamicRef",
                    "$recursiveRef",
                    "$dynamicAnchor",
                    "$recursiveAnchor",
                ):
                    return "schema_unsupported"
                if key == "$id" or key == "x-mcp-header":
                    return "schema_unsupported"
                if key == "$ref":
                    if not isinstance(value, str) or not value.startswith("#"):
                        return "schema_unsupported"
                    target = value[1:]
                    if not _pointer_target(schema, target):
                        return "schema_unsupported"
                    edge_count += 1
                    if edge_count > limits.ref_edges:
                        return "budget_exceeded"
                    edges.setdefault(path, []).append(target)
                escaped = str(key).replace("~", "~0").replace("/", "~1")
                stack.append((value, f"{path}/{escaped}"))
        elif isinstance(node, list):
            for index, value in enumerate(node):
                stack.append((value, f"{path}/{index}"))
    if _has_ref_cycle(edges):
        return "schema_unsupported"
    return None


def _has_ref_cycle(edges: dict[str, list[str]]) -> bool:
    """A reference cycle: a ref whose target (or a schema inside it) refers,
    directly or transitively, back to a location containing the ref."""
    sources = list(edges)

    def inside(location: str, target: str) -> bool:
        return location == target or location.startswith(target + "/") or target == ""

    for start in sources:
        seen: set[str] = set()
        stack = list(edges[start])
        while stack:
            target = stack.pop()
            if target in seen:
                continue
            seen.add(target)
            if inside(start, target):
                return True
            for source in sources:
                if inside(source, target):
                    stack.extend(edges[source])
    return False


# --- The adapter ---------------------------------------------------------


def _loopback_named(origin: str) -> bool:
    host = origin.split("://", 1)[1]
    if host.startswith("["):
        host = host[: host.index("]") + 1]
    else:
        host = host.rsplit(":", 1)[0] if ":" in host else host
    if host in ("localhost", "[::1]"):
        return True
    try:
        return ipaddress.IPv4Address(host).is_loopback
    except ValueError:
        return False


class _NotLoopback(Exception):
    """The connected peer address of a loopback origin is not loopback."""


@dataclass
class ModernDescriptor:
    """What a valid ``server/discover`` installed (immutable per adapter)."""

    revision: str
    capabilities: dict[str, Any]


@dataclass
class ModernPending:
    """One in-flight request: its own ID, owner task and stamps."""

    request_id: int
    task: asyncio.Task[Any] | None
    method: str
    label: str
    started_at: float
    timeout_s: float


@dataclass
class ModernAdapter:
    """One opted-in peer's request plumbing. Built per effective definition."""

    config: ModernPeerConfig
    credential: str | None = field(default=None, repr=False)
    limits: AdapterLimits = DEFAULT_LIMITS
    #: Called with the Files drop count of each admitted envelope.
    drop_sink: Callable[[str, int], None] | None = None
    clock: Callable[[], float] = time.time

    def __post_init__(self) -> None:
        self._ids = itertools.count(1)
        self._pending: dict[int, ModernPending] = {}
        self._disabled = False
        self.descriptor: ModernDescriptor | None = None
        self._loopback = _loopback_named(self.config.origin)

    # -- lifecycle --

    @property
    def disabled(self) -> bool:
        return self._disabled

    def pending_count(self) -> int:
        return len(self._pending)

    def pending_entries(self) -> list[ModernPending]:
        return list(self._pending.values())

    async def disable(self) -> int:
        """Refuse new calls, cancel and drain every pending request, and drop
        the descriptor. Returns how many pending requests were cancelled.
        Nothing is replayed; no durable custody is touched."""
        self._disabled = True
        self.descriptor = None
        tasks = [
            entry.task
            for entry in self._pending.values()
            if entry.task is not None and not entry.task.done()
        ]
        current = asyncio.current_task()
        tasks = [task for task in tasks if task is not current]
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        return len(tasks)

    # -- wire --

    def _meta(self) -> dict[str, Any]:
        return {
            _META_VERSION: MODERN_REVISION,
            _META_CLIENT_INFO: {"name": "pmcp", "version": _installed_version()},
            # The enabled extension ledger starts empty: nothing is consumed.
            _META_CLIENT_CAPS: {},
        }

    def _headers(self, method: str, name: str | None) -> dict[str, str]:
        mirrors: dict[str, str] = {}
        if name is not None:
            mirrors["Mcp-Name"] = encode_header_value(name)
        check_generated_headers(mirrors, self.limits)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": MODERN_REVISION,
            "Mcp-Method": method,
            **mirrors,
        }
        if self.credential:
            headers["Authorization"] = f"Bearer {self.credential}"
        return headers

    async def _trace(self, name: str, info: dict[str, Any]) -> None:
        if name != "connection.connect_tcp.complete" or not self._loopback:
            return
        stream = info.get("return_value")
        address = None
        if stream is not None:
            peer = stream.get_extra_info("server_addr")
            if isinstance(peer, tuple) and peer:
                address = peer[0]
        try:
            loopback = (
                address is not None
                and ipaddress.ip_address(str(address).split("%", 1)[0]).is_loopback
            )
        except ValueError:
            loopback = False
        if not loopback:
            if stream is not None:
                await stream.aclose()
            raise _NotLoopback()

    async def _exchange(
        self, method: str, params: dict[str, Any], name: str | None, request_id: int
    ) -> dict[str, Any]:
        """One POST: its own client, response context and cleanup, all in
        this task. Returns the admitted ``result``."""
        body = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": {**params, "_meta": self._meta()},
        }
        content = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = self._headers(method, name)
        dispatched = False
        # Refusals for transport failures are raised after the ``except``
        # block, so no transport exception (and none of its text) rides
        # along as the refusal's context.
        reason: str | None = None
        try:
            async with httpx2.AsyncClient(
                follow_redirects=False,
                timeout=None,
                limits=httpx2.Limits(max_connections=1, max_keepalive_connections=0),
            ) as client:
                request = client.build_request(
                    "POST",
                    self.config.endpoint,
                    content=content,
                    headers=headers,
                    extensions={"trace": self._trace},
                )
                response = await client.send(request, stream=True)
                dispatched = True
                try:
                    return await self._read_response(response, request_id)
                finally:
                    await response.aclose()
        except (AdapterRefused, ModernPeerError):
            raise
        except _NotLoopback:
            reason = "unavailable"
        except httpx2.TransportError as exc:
            if (
                isinstance(exc.__context__, _NotLoopback)
                or isinstance(exc.__cause__, _NotLoopback)
                or (
                    not dispatched
                    and isinstance(exc, (httpx2.ConnectError, httpx2.ConnectTimeout))
                )
            ):
                reason = "unavailable"
            else:
                reason = "outcome_uncertain"
        raise AdapterRefused(reason or "outcome_uncertain")

    async def _read_response(
        self, response: httpx2.Response, request_id: int
    ) -> dict[str, Any]:
        if 300 <= response.status_code < 400:
            raise AdapterRefused("redirect_refused")
        content_type = response.headers.get("content-type", "").split(";", 1)[0]
        content_type = content_type.strip().lower()
        limits = self.limits
        if content_type == "text/event-stream" and response.status_code == 200:
            async for data in decode_sse(
                response.aiter_raw(),
                event_bytes=limits.event_bytes,
                response_bytes=limits.response_bytes,
            ):
                message = parse_bounded_json(
                    data,
                    max_bytes=limits.event_bytes,
                    max_depth=limits.json_depth,
                    max_nodes=limits.json_nodes,
                )
                if isinstance(message, dict) and "id" not in message:
                    # A notification: never attributed to this request here.
                    continue
                return admit_envelope(message, request_id)
            raise AdapterRefused("outcome_uncertain")
        if content_type != "application/json":
            raise AdapterRefused(
                "unavailable" if response.status_code >= 400 else "malformed_peer"
            )
        raw = b""
        cap = min(limits.json_bytes, limits.response_bytes)
        async for chunk in response.aiter_raw():
            raw += chunk
            if len(raw) > cap:
                raise AdapterRefused("budget_exceeded")
        message = parse_bounded_json(
            raw,
            max_bytes=cap,
            max_depth=limits.json_depth,
            max_nodes=limits.json_nodes,
        )
        return admit_envelope(message, request_id)

    async def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        name: str | None,
        timeout_s: float,
        label: str = "",
    ) -> dict[str, Any]:
        """Admit, dispatch once and classify one request."""
        if self._disabled:
            raise AdapterRefused("unqualified_route")
        if len(self._pending) >= self.limits.inflight:
            raise AdapterRefused("budget_exceeded")
        request_id = next(self._ids)
        self._pending[request_id] = ModernPending(
            request_id,
            asyncio.current_task(),
            method,
            label,
            self.clock(),
            timeout_s,
        )
        timed_out = False
        try:
            with anyio.fail_after(timeout_s):
                result = await self._exchange(method, params, name, request_id)
        except TimeoutError:
            timed_out = True
        finally:
            # Released on success, refusal, write failure, timeout and
            # cancellation alike.
            self._pending.pop(request_id, None)
        if timed_out:
            raise AdapterRefused("request_timeout")
        if self._disabled:
            # A late response after the peer was disabled is discarded.
            raise AdapterRefused("unqualified_route")
        clean, dropped = admit_result(method, result)
        if dropped and self.drop_sink is not None:
            self.drop_sink(method, dropped)
        return clean

    # -- discovery and catalog --

    async def discover(self) -> ModernDescriptor:
        """``server/discover`` once; install the descriptor on a valid answer.

        No retry, no fallback to ``initialize``, no other era probe."""
        result = await self._request(
            "server/discover", {}, name=None, timeout_s=self.limits.control_seconds
        )
        if MODERN_REVISION not in result["supportedVersions"]:
            raise AdapterRefused("unqualified_route")
        descriptor = ModernDescriptor(MODERN_REVISION, result["capabilities"])
        if self._disabled:
            raise AdapterRefused("unqualified_route")
        self.descriptor = descriptor
        return descriptor

    async def list_catalog(self, method: str) -> list[dict[str, Any]]:
        """Every page of one listing, or a refusal: a repeated cursor, too many
        pages, entries or bytes publishes nothing."""
        if self.descriptor is None:
            raise AdapterRefused("unavailable")
        key = _LIST_KEYS[method]
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        total_bytes = 0
        for _page in range(self.limits.catalog_pages):
            params: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
            result = await self._request(
                method, params, name=None, timeout_s=self.limits.control_seconds
            )
            items = result[key]
            total_bytes += len(json.dumps(items, separators=(",", ":")).encode())
            if total_bytes > self.limits.catalog_bytes:
                raise AdapterRefused("budget_exceeded")
            for item in items:
                if not isinstance(item, dict):
                    raise AdapterRefused("malformed_peer")
                entries.append(item)
                if len(entries) > self.limits.catalog_entries:
                    raise AdapterRefused("budget_exceeded")
            cursor = result.get("nextCursor")
            if cursor is None:
                return entries
            if cursor in seen:
                raise AdapterRefused("malformed_peer")
            seen.add(cursor)
        raise AdapterRefused("budget_exceeded")

    # -- ordinary operations --

    async def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_s: float,
        label: str = "",
    ) -> dict[str, Any]:
        """One ordinary operation on an allowed route."""
        if self._disabled:
            raise AdapterRefused("unqualified_route")
        if method not in _OPERATIONS or method not in self.config.route_allowlist:
            raise AdapterRefused("unqualified_route")
        if self.descriptor is None:
            raise AdapterRefused("unavailable")
        name = params.get(_OPERATIONS[method][1])
        if not isinstance(name, str):
            raise AdapterRefused("malformed_peer")
        return await self._request(
            method, params, name=name, timeout_s=timeout_s, label=label
        )


def allowed_listings(routes: Iterable[str]) -> list[str]:
    """The listings an allowlist needs, in a fixed order."""
    return [
        ROUTE_LISTINGS[route] for route in sorted(routes) if route in ROUTE_LISTINGS
    ]
