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

from pmcp.client.modern_partitions import (
    RequestLocal,
    Unauthenticated,
    current_principal,
)
from pmcp.client.request_handles import next_request_handle
from pmcp.client.result_guard import sanitize_files_metadata
from pmcp.types import ModernPeerConfig

logger = logging.getLogger(__name__)

__all__ = [
    "ADAPTER_ERROR_CODE",
    "ADAPTER_MESSAGE",
    "DOWNSTREAM_PEER_ERROR_MESSAGE",
    "ADAPTER_REASONS",
    "AdapterLimits",
    "AdapterRefused",
    "DEFAULT_LIMITS",
    "ModernAdapter",
    "ModernCatalog",
    "ModernInternalError",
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

#: JSON-RPC code of an adapter refusal (header_mismatch uses -32020).
ADAPTER_ERROR_CODE = -31004
#: The fixed message of a valid downstream JSON-RPC error relayed upstream
#: under its own code (the peer's message is never kept).
DOWNSTREAM_PEER_ERROR_MESSAGE = "Downstream request failed"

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
        self.code = -32020 if reason == "header_mismatch" else ADAPTER_ERROR_CODE
        super().__init__(f"{ADAPTER_MESSAGE} ({reason})")


class ModernInternalError(Exception):
    """An unexpected fault on the modern route: answered upstream as the
    value-free JSON-RPC internal error. Fixed text; the cause is dropped."""

    def __init__(self, *_ignored: object) -> None:
        super().__init__("Modern downstream adapter internal error")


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
    #: Of those, at most this many for one caller: the shared pool is not a
    #: channel one caller can fill to starve or observe the others.
    inflight_per_caller: int = 8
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
    #: Aggregate ceiling of one build (discovery and every listing page),
    #: seconds: a black-holed peer never holds startup or a refresh longer.
    build_seconds: float = 30.0


DEFAULT_LIMITS = AdapterLimits()


def _installed_version() -> str:
    try:
        return _dist_version("pmcp")
    except PackageNotFoundError:  # pragma: no cover - source checkout without metadata
        return "0"


# --- Bounded JSON --------------------------------------------------------

#: The bytes the structural scan stops at; every other byte is skipped by the
#: regex engine, so the scan does constant work per byte of input.
_STRUCTURAL = re.compile(rb'["\\\[\]{},]')
_JSON_SPACE = b" \t\r\n"


def _scan_json(raw: bytes, *, max_depth: int, max_nodes: int) -> None:
    """Bound container depth and value count from the bytes, in one pass.

    Linear: each structural byte (quote, backslash, bracket, brace, comma) is
    visited once, string and escape state are tracked as the scan goes, and
    the gaps between structural bytes are inspected at most once. Nodes are
    counted the way the parsed value would be: the root, plus every member of
    every container (object keys are not nodes). Refuses ``budget_exceeded``
    the moment either bound is passed, before anything is decoded or
    allocated. Malformed text is left to the parser.
    """
    nodes = 1
    # Per open container: its open offset and whether a structural byte other
    # than its own close was seen inside it.
    stack: list[list[int]] = []
    in_string = False
    skip_to = -1
    for match in _STRUCTURAL.finditer(raw):
        pos = match.start()
        if pos < skip_to:
            continue
        byte = raw[pos]
        if in_string:
            if byte == 0x5C:  # backslash: the next byte is escaped
                skip_to = pos + 2
            elif byte == 0x22:
                in_string = False
            continue
        if stack:
            stack[-1][1] = 1 if byte not in (0x5D, 0x7D) else stack[-1][1]
        if byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):
            if len(stack) >= max_depth:
                raise AdapterRefused("budget_exceeded")
            stack.append([pos, 0])
        elif byte in (0x5D, 0x7D):
            if not stack:
                return
            opened, seen = stack.pop()
            if seen or raw[opened + 1 : pos].strip(_JSON_SPACE):
                nodes += 1
                if nodes > max_nodes:
                    raise AdapterRefused("budget_exceeded")
            if stack:
                stack[-1][1] = 1
        elif byte == 0x2C:
            nodes += 1
            if nodes > max_nodes:
                raise AdapterRefused("budget_exceeded")


def _reject_constant(_name: str) -> Any:
    raise ValueError("non-finite")


def _finite_float(text: str) -> float:
    value = float(text)
    if value in (float("inf"), float("-inf")) or value != value:
        raise ValueError("non-finite")
    return value


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate member")
        result[key] = value
    return result


def parse_bounded_json(
    raw: bytes,
    *,
    max_bytes: int,
    max_depth: int,
    max_nodes: int,
) -> Any:
    """Parse one JSON text under the modern bounds.

    Bytes are checked first, then depth and value count in one linear scan
    of the bytes, all before decoding or parsing. Over a bound:
    ``budget_exceeded``. Invalid UTF-8/JSON, a duplicate object member or a
    non-finite number (``NaN``, ``Infinity`` or an overflowing literal such
    as ``1e999``): ``malformed_peer``. No parser text is kept: the refusal is
    raised outside the handler, so no parser exception rides along as its
    context.
    """
    if len(raw) > max_bytes:
        raise AdapterRefused("budget_exceeded")
    _scan_json(raw, max_depth=max_depth, max_nodes=max_nodes)
    malformed = False
    value: Any = None
    try:
        text = raw.decode("utf-8")
        value = json.loads(
            text,
            object_pairs_hook=_no_duplicates,
            parse_constant=_reject_constant,
            parse_float=_finite_float,
        )
    except (ValueError, RecursionError):
        malformed = True
    if malformed:
        raise AdapterRefused("malformed_peer")
    return value


# --- Bounded SSE ---------------------------------------------------------

_EOL = re.compile(rb"[\r\n]")


async def decode_sse(
    chunks: AsyncIterator[bytes], *, event_bytes: int, response_bytes: int
) -> AsyncIterator[bytes]:
    """Yield the ``data`` payload of each complete SSE event, bounded.

    Linear: bytes accumulate in one ``bytearray`` and the line-end search
    resumes where the last one stopped, across chunks, so a line split over
    many chunks is scanned once; consumed bytes are dropped once per chunk. The cumulative byte count is checked on every chunk and each
    event's bytes (its lines and the line being read) as they arrive.
    Fields other than ``data`` are ignored: there is no resume, so
    ``id``/``retry`` mean nothing here. An event is dispatched only at its
    terminating blank line: a stream that ends inside an event (pending data
    lines or a partial line) is ``malformed_peer``, never dispatched.
    """
    total = 0
    buffer = bytearray()
    start = 0  # where the current line begins
    scan = 0  # where the next line-end search resumes
    data: list[bytes] = []
    event_size = 0
    async for chunk in chunks:
        total += len(chunk)
        if total > response_bytes:
            raise AdapterRefused("budget_exceeded")
        if start:
            del buffer[:start]
            scan -= start
            start = 0
        buffer += chunk
        while True:
            found = _EOL.search(buffer, max(start, scan))
            if found is None:
                # Every byte up to here holds no line end: never searched
                # again, however many chunks the line spans.
                scan = len(buffer)
                if event_size + len(buffer) - start > event_bytes:
                    raise AdapterRefused("budget_exceeded")
                break
            cut = found.start()
            if buffer[cut] == 0x0D and cut + 1 == len(buffer):
                # A trailing CR may be the first half of CRLF: resume at it
                # when more bytes arrive.
                scan = cut
                break
            skip = 2 if buffer[cut : cut + 2] == b"\r\n" else 1
            line = bytes(buffer[start:cut])
            start = cut + skip
            scan = start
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
    if bytes(buffer[start:]) == b"\r":
        # The stream ended right after a lone-CR blank line, held back only
        # in case an LF followed: it terminates the pending event.
        if data:
            yield b"\n".join(data)
        return
    if data or buffer[start:].strip(b"\r\n"):
        raise AdapterRefused("malformed_peer")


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
    try:
        raw = value.encode("utf-8")
    except UnicodeError:
        raise AdapterRefused("header_mismatch") from None
    encoded = base64.b64encode(raw).decode("ascii")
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


def decode_mirror_value(raw: bytes) -> str:
    """Decode a bounded routing mirror without retaining invalid wire data."""
    if any(byte < 0x20 or byte > 0x7E for byte in raw):
        raise AdapterRefused("header_mismatch")
    try:
        text = raw.decode("ascii")
        if text.startswith(_SENTINEL_OPEN) and text.endswith(_SENTINEL_CLOSE):
            payload = text[len(_SENTINEL_OPEN) : -len(_SENTINEL_CLOSE)]
            decoded = base64.b64decode(payload, validate=True)
            if base64.b64encode(decoded).decode("ascii") != payload:
                raise AdapterRefused("header_mismatch")
            return decoded.decode("utf-8")
        return text
    except (ValueError, UnicodeError):
        raise AdapterRefused("header_mismatch") from None


def validate_incoming_mirrors(
    headers: list[tuple[bytes, bytes]],
    limits: AdapterLimits,
    *,
    method: str,
    name: str,
    version: str,
) -> None:
    """Raw budgets precede decoding; the admitted routes declare no param mirrors."""
    total = count = 0
    routing: dict[bytes, list[bytes]] = {}
    for field_name, value in headers:
        is_param = field_name[:10].lower() == b"mcp-param-"
        folded = field_name.lower() if len(field_name) <= 20 else b""
        if folded == b"mcp-name" or is_param:
            if (
                len(field_name) > limits.header_name_bytes
                or len(value) > limits.header_value_bytes
            ):
                raise AdapterRefused("budget_exceeded")
            total += len(field_name) + len(value)
            if total > limits.header_total:
                raise AdapterRefused("budget_exceeded")
            count += is_param
        if folded in (b"mcp-name", b"mcp-method", b"mcp-protocol-version"):
            values = routing.setdefault(folded, [])
            if len(values) < 2:  # two suffice to prove a duplicate
                values.append(value)
    if count > limits.header_fields:
        raise AdapterRefused("budget_exceeded")
    if count or any(
        len(routing.get(key, [])) != 1
        for key in (b"mcp-name", b"mcp-method", b"mcp-protocol-version")
    ):
        raise AdapterRefused("header_mismatch")
    if (
        routing[b"mcp-method"][0] != method.encode("ascii")
        or routing[b"mcp-protocol-version"][0] != version.encode("ascii")
        or decode_mirror_value(routing[b"mcp-name"][0]) != name
    ):
        raise AdapterRefused("header_mismatch")


# --- Result admission ----------------------------------------------------


#: Codes a downstream error may not be relayed under: PMCP's own refusals
#: (-31001..-31004), the protocol's header/version errors (-32020..-32022)
#: and JSON-RPC's reserved errors (-32700, -32600..-32603).
_RESERVED_PEER_CODES = frozenset(
    {*range(-31004, -31000), *range(-32022, -32019), -32700, *range(-32603, -32599)}
)


def relayable_peer_code(code: int) -> bool:
    """A downstream JSON-RPC error code PMCP may relay as its own: a signed
    32-bit integer outside the reserved codes."""
    return -(2**31) <= code < 2**31 and code not in _RESERVED_PEER_CODES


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
        code = error["code"]
        if not relayable_peer_code(code):
            # Out of range, or a code PMCP or the protocol reserves: relaying
            # it would let the peer speak for the gateway.
            raise AdapterRefused("malformed_peer")
        raise ModernPeerError(code)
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


_ARRAY_INDEX = re.compile(r"0|[1-9][0-9]*")

#: Keywords whose value is one schema.
_SCHEMA_ONE = frozenset(
    {
        "additionalItems",
        "additionalProperties",
        "contains",
        "contentSchema",
        "else",
        "if",
        "items",
        "not",
        "propertyNames",
        "then",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
#: Keywords whose value is a list of schemas.
_SCHEMA_LIST = frozenset({"allOf", "anyOf", "oneOf", "prefixItems", "items"})
#: Keywords whose value maps names to schemas (the names are data).
_SCHEMA_MAP = frozenset(
    {
        "$defs",
        "definitions",
        "dependentSchemas",
        "patternProperties",
        "properties",
        "dependencies",
    }
)
_FORBIDDEN = frozenset(
    {
        "$id",
        "$anchor",
        "$dynamicRef",
        "$recursiveRef",
        "$dynamicAnchor",
        "$recursiveAnchor",
        "id",
        "extends",
    }
)

_HEADER_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+", re.ASCII)
_SAFE_INTEGER = 9007199254740991


def _header_annotations(
    schema: dict[str, Any],
    limits: AdapterLimits = DEFAULT_LIMITS,
) -> list[tuple[tuple[str, ...], str, str]]:
    """Inspect every schema position, including unvisited branches, for mirrors.

    Only properties-only paths to primitive leaves are extractable. An
    annotation reached by a reference is refused even if the referenced leaf
    also has a properties-only spelling. Unknown keywords and instance data
    stay inert unless explicitly referenced as a schema.
    """
    fields: list[tuple[tuple[str, ...], str, str]] = []
    references: dict[str, list[str]] = {}
    suffixes: set[str] = set()
    visited: set[tuple[str, bool]] = set()
    stack: list[tuple[Any, str, tuple[str, ...] | None]] = [(schema, "", ())]
    while stack:
        node, location, path = stack.pop()
        position = (location, path is None)
        if position in visited:
            continue
        visited.add(position)
        if isinstance(node, bool):
            continue
        if not isinstance(node, dict) or _FORBIDDEN.intersection(node):
            raise AdapterRefused("schema_unsupported")
        # A subschema cannot select a different dialect and thereby change
        # the meaning of references or the set of schema-bearing keywords.
        if location and "$schema" in node:
            raise AdapterRefused("schema_unsupported")
        if "$ref" in node:
            ref = node["$ref"]
            if not isinstance(ref, str) or not ref.startswith("#"):
                raise AdapterRefused("schema_unsupported")
            target = ref[1:]
            if not _pointer_target(schema, target):
                raise AdapterRefused("schema_unsupported")
            references[location] = [target]
            if len(references) > limits.ref_edges:
                raise AdapterRefused("budget_exceeded")
            resolved: Any = schema
            if target:
                for token in target[1:].split("/"):
                    token = token.replace("~1", "/").replace("~0", "~")
                    resolved = (
                        resolved[int(token)]
                        if isinstance(resolved, list)
                        else resolved[token]
                    )
            # Follow as a graph, never expanding a schema in place. A ref
            # into data (e.g. /default) must also be inspected. A location
            # is visited at most twice: on its properties path and without it.
            stack.append((resolved, target, None))
            path = None
        if "x-mcp-header" in node:
            suffix = node["x-mcp-header"]
            kind = node.get("type")
            if (
                not path
                or not isinstance(suffix, str)
                or _HEADER_TOKEN.fullmatch(suffix) is None
                or suffix.lower() in suffixes
                or kind not in ("string", "boolean", "integer")
                or any(key in node for key in _SCHEMA_ONE | _SCHEMA_LIST | _SCHEMA_MAP)
            ):
                raise AdapterRefused("schema_unsupported")
            suffixes.add(suffix.lower())
            fields.append((path, suffix, kind))
        for key, value in node.items():
            here = f"{location}/{_escape(key)}"
            if key in _SCHEMA_LIST and isinstance(value, list):
                stack.extend(
                    (item, f"{here}/{i}", None) for i, item in enumerate(value)
                )
            elif key in _SCHEMA_ONE:
                stack.append((value, here, None))
            elif key in _SCHEMA_LIST:
                raise AdapterRefused("schema_unsupported")
            elif key in _SCHEMA_MAP:
                if not isinstance(value, dict):
                    raise AdapterRefused("schema_unsupported")
                for name, item in value.items():
                    if key == "dependencies" and isinstance(item, list):
                        continue
                    child = (
                        path + (name,)
                        if key == "properties" and path is not None
                        else None
                    )
                    stack.append((item, f"{here}/{_escape(name)}", child))
    if _has_ref_cycle(references):
        raise AdapterRefused("schema_unsupported")
    return fields


def argument_mirrors(
    schema: dict[str, Any], arguments: Any, limits: AdapterLimits = DEFAULT_LIMITS
) -> dict[str, str]:
    """Build only admitted mirrors, from this invocation's actual arguments."""
    raw: dict[str, str] = {}
    mismatch = False
    for path, suffix, kind in _header_annotations(schema, limits):
        value = arguments
        for key in path:
            if value is None:
                break
            if not isinstance(value, dict):
                mismatch = True
                # No leaf exists here: the parent is not a mirror value.
                value = None
                break
            value = value.get(key)
        if value is None:
            continue
        expected = {"string": str, "boolean": bool, "integer": int}[kind]
        valid = type(value) is expected and (
            kind != "integer"
            or (isinstance(value, int) and -_SAFE_INTEGER <= value <= _SAFE_INTEGER)
        )
        mismatch |= not valid
        # Wrong types still occupy a field for count/name budget admission.
        raw[f"Mcp-Param-{suffix}"] = (
            ("true" if value else "false")
            if kind == "boolean" and valid
            else str(value)
            if valid
            else value
            if isinstance(value, str)
            else ""
        )
    check_raw_headers(raw, limits)
    if mismatch:
        raise AdapterRefused("header_mismatch")
    return {name: encode_header_value(value) for name, value in raw.items()}


def check_raw_headers(mirrors: dict[str, str], limits: AdapterLimits) -> None:
    """Bound raw mirror work before sentinel encoding or semantic refusal."""
    mismatch = False
    total = 0
    for name, value in mirrors.items():
        # UTF-8 cannot be shorter than the number of code points. Bound
        # allocation before encoding even a very large supplied string.
        if (
            len(name) > limits.header_name_bytes
            or len(value) > limits.header_value_bytes
        ):
            raise AdapterRefused("budget_exceeded")
        try:
            size = len(value.encode("utf-8"))
        except UnicodeError:
            mismatch = True
            size = len(value)
        name_size = len(name.encode("ascii"))
        if size > limits.header_value_bytes:
            raise AdapterRefused("budget_exceeded")
        total += name_size + size
    if (
        total > limits.header_total
        or sum(name.lower().startswith("mcp-param-") for name in mirrors)
        > limits.header_fields
    ):
        raise AdapterRefused("budget_exceeded")
    if mismatch:
        raise AdapterRefused("header_mismatch")


def _pointer_target(document: Any, pointer: str) -> bool:
    """Does the same-document RFC 6901 pointer ``pointer`` (after ``#``)
    resolve? Array indices are ASCII decimal without a leading zero."""
    if "%" in pointer:
        return False
    if pointer == "":
        return True
    if not pointer.startswith("/"):
        return False
    node = document
    for token in pointer[1:].split("/"):
        token = token.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict):
            if token not in node:
                return False
            node = node[token]
        elif isinstance(node, list):
            if _ARRAY_INDEX.fullmatch(token) is None or len(token) > 9:
                return False
            index = int(token)
            if index >= len(node):
                return False
            node = node[index]
        else:
            return False
    return True


def _escape(token: str) -> str:
    return token.replace("~", "~0").replace("/", "~1")


def _schema_refusal(schema: dict[str, Any], limits: AdapterLimits) -> str | None:
    """Use the same graph for reference safety and annotation extraction.

    Data stays inert until referenced; every reached schema gets identical
    forbidden-keyword, reference, cycle and annotation checks.
    """
    try:
        _header_annotations(schema, limits)
    except AdapterRefused as refused:
        return refused.reason
    return None


def admit_tool_schema(
    schema: Any, limits: AdapterLimits = DEFAULT_LIMITS
) -> str | None:
    """``None`` when a tool schema is admitted, else the fixed reason.

    Bounds first (bytes, then depth and nodes in one linear scan), then
    dialect (absent = 2020-12; explicit 2020-12 and draft-07 only), then
    the structure against the metaschema bundled with ``jsonschema``
    (offline: the schema's own references are never resolved, nothing is
    fetched), then a keyword-aware walk (:func:`_schema_refusal`). Never
    raises: any unexpected failure is ``schema_unsupported``.
    """
    try:
        return _admit_tool_schema(schema, limits)
    except AdapterRefused as refusal:
        return refusal.reason
    except Exception:
        return "schema_unsupported"


def _admit_tool_schema(schema: Any, limits: AdapterLimits) -> str | None:
    if not isinstance(schema, dict):
        return "schema_unsupported"
    try:
        raw = json.dumps(schema, separators=(",", ":"), allow_nan=False).encode()
    except (ValueError, TypeError, RecursionError):
        return "schema_unsupported"
    if len(raw) > limits.schema_bytes:
        return "budget_exceeded"
    _scan_json(raw, max_depth=limits.schema_depth, max_nodes=limits.schema_nodes)
    dialect = schema.get("$schema", _SCHEMA_2020)
    from jsonschema import Draft7Validator, Draft202012Validator

    if dialect == _SCHEMA_2020:
        validator: Any = Draft202012Validator
    elif dialect in _SCHEMA_DRAFT7:
        validator = Draft7Validator
    else:
        return "schema_unsupported"
    if not validator(validator.META_SCHEMA).is_valid(schema):
        return "schema_unsupported"
    return _schema_refusal(schema, limits)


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


@dataclass(frozen=True)
class ModernCatalog:
    """What one build discovered and admitted; installed only as a whole."""

    tools: list[dict[str, Any]]
    excluded: frozenset[str]
    resources: list[dict[str, Any]]
    prompts: list[dict[str, Any]]
    #: When the catalog goes stale (on :attr:`ModernAdapter.clock`): the
    #: earliest listing page's receipt plus its ``ttlMs``, or ``None``.
    #: Checked on access, never on a timer.
    expires_at: float | None = None
    #: Bytes of the descriptor, every listing and the excluded names.
    size_bytes: int = 0
    #: This build's own discovery descriptor.
    descriptor: ModernDescriptor | None = None


_CLEANUP_SECONDS = 5.0


@dataclass
class ModernPending:
    """One in-flight request: its own ID, owner task and stamps."""

    request_id: int
    task: asyncio.Task[Any] | None
    method: str
    label: str
    started_at: float
    timeout_s: float
    principal: Any = None
    #: The caller itself (a request-local caller's own request), for
    #: per-caller listings; ``principal`` is its accounting share.
    owner: Any = None
    scope: anyio.CancelScope | None = None
    cancel_requested: bool = False
    absolute_deadline: float = float("inf")
    #: What a caller sees it as; never ``request_id``.
    handle: int = field(default_factory=next_request_handle)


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
        self._force_disabled = False
        self._loopback = _loopback_named(self.config.origin)

    # -- lifecycle --

    @property
    def disabled(self) -> bool:
        return self._disabled

    def pending_count(self) -> int:
        return len(self._pending)

    def pending_entries(self) -> list[ModernPending]:
        return list(self._pending.values())

    def cancel_operation(self, task: asyncio.Task[Any]) -> None:
        """Cancel work through its scope so bounded transport cleanup retains custody."""
        for entry in self._pending.values():
            if entry.task is task and entry.scope is not None:
                entry.cancel_requested = True
                entry.scope.cancel()
                return
        # An operation not yet admitted owns no transport.
        task.cancel()

    def retire_now(self) -> list[asyncio.Task[Any]]:
        """Refuse new work and cancel through scopes, preserving bounded cleanup."""
        self._disabled = True
        tasks = [
            entry.task
            for entry in self._pending.values()
            if entry.task is not None and not entry.task.done()
        ]
        for task in tasks:
            self.cancel_operation(task)
        return tasks

    def disable_now(self) -> list[asyncio.Task[Any]]:
        """Synchronously refuse new calls, drop the descriptor and cancel
        every pending request (other than the caller's own task). Returns the
        cancelled tasks so a caller that can await may drain them. Usable
        from a cancellation path, where nothing may be awaited."""
        self._disabled = True
        self._force_disabled = True
        current = asyncio.current_task()
        tasks = [
            entry.task
            for entry in self._pending.values()
            if entry.task is not None
            and not entry.task.done()
            and entry.task is not current
        ]
        for task in tasks:
            task.cancel()
        return tasks

    async def disable(self) -> int:
        """Refuse new calls, cancel and drain every pending request, and drop
        the descriptor. Returns how many pending requests were cancelled.
        Nothing is replayed; no durable custody is touched."""
        tasks = self.disable_now()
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

    def _headers(
        self,
        method: str,
        name: str | None,
        argument_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        mirrors = dict(argument_headers or {})
        if name is not None:
            check_raw_headers({"Mcp-Name": name}, self.limits)
            mirrors["Mcp-Name"] = encode_header_value(name)
        check_generated_headers(mirrors, self.limits)
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            # The adapter reads raw bytes under its byte bounds: no
            # compressed body, so wire bytes and parsed bytes are the same.
            "Accept-Encoding": "identity",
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
        self,
        method: str,
        params: dict[str, Any],
        name: str | None,
        request_id: int,
        argument_headers: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        """One POST: its own client, response context and cleanup, all in
        this task. Returns the admitted ``result``."""
        body: dict[str, Any] = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": {**params, "_meta": self._meta()},
        }
        if method == "tools/call":
            body["params"]["_meta"]["progressToken"] = request_id
        content = json.dumps(body, separators=(",", ":")).encode("utf-8")
        headers = self._headers(method, name, argument_headers)
        dispatched = False
        # Refusals for transport failures are raised after the ``except``
        # block, so no transport exception (and none of its text) rides
        # along as the refusal's context.
        reason: str | None = None
        try:
            client = httpx2.AsyncClient(
                follow_redirects=False,
                # No environment proxy and no ``.netrc``: the request goes to
                # the operator's origin with only the operator's credential.
                trust_env=False,
                timeout=None,
                limits=httpx2.Limits(max_connections=1, max_keepalive_connections=0),
            )
            try:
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
                    if not self._force_disabled:
                        with anyio.move_on_after(
                            _CLEANUP_SECONDS, shield=True
                        ) as cleanup:
                            await response.aclose()
                        if cleanup.cancelled_caught:
                            raise AdapterRefused("request_timeout")
            finally:
                # The creating task closes the client once. Forced disable
                # must not enter another shield after consuming Task.cancel.
                if not self._force_disabled:
                    with anyio.move_on_after(_CLEANUP_SECONDS, shield=True) as cleanup:
                        await client.aclose()
                    if cleanup.cancelled_caught:
                        raise AdapterRefused("request_timeout")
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

    def _sanitize_envelope(self, message: Any, request_id: int) -> Any:
        clean, dropped = sanitize_files_metadata(message)
        entry = self._pending.get(request_id)
        if dropped and self.drop_sink is not None and entry is not None:
            self.drop_sink(entry.method, dropped)
        return clean

    async def _read_response(
        self, response: httpx2.Response, request_id: int
    ) -> dict[str, Any]:
        """Classify one response: status, encoding, media type, then the
        bounded body. Only ``200`` carries a result; any other status is
        refused even with a JSON ``result`` body, and keeps only a valid
        JSON-RPC error's code."""
        status = response.status_code
        if 300 <= status < 400:
            raise AdapterRefused("redirect_refused")
        encoding = response.headers.get("content-encoding", "identity")
        if encoding.strip().lower() not in ("", "identity"):
            raise AdapterRefused("malformed_peer")
        content_type = response.headers.get("content-type", "").split(";", 1)[0]
        content_type = content_type.strip().lower()
        limits = self.limits
        if content_type == "text/event-stream" and status == 200:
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
                message = self._sanitize_envelope(message, request_id)
                if isinstance(message, dict) and "id" not in message:
                    entry = self._pending.get(request_id)
                    params = message.get("params")
                    if (
                        entry is not None
                        and entry.method == "tools/call"
                        and entry.scope is not None
                        and anyio.current_time() < entry.scope.deadline
                        and message.get("jsonrpc") == "2.0"
                        and message.get("method") == "notifications/progress"
                        and isinstance(params, dict)
                        and type(params.get("progressToken")) is int
                        and params["progressToken"] == request_id
                        and type(params.get("progress")) in (int, float)
                    ):
                        entry.scope.deadline = min(
                            anyio.current_time() + entry.timeout_s,
                            entry.absolute_deadline,
                        )
                    continue
                return admit_envelope(message, request_id)
            # The stream ended cleanly without this request's response.
            raise AdapterRefused("outcome_uncertain")
        if content_type != "application/json":
            raise AdapterRefused("unavailable" if status >= 400 else "malformed_peer")
        raw = bytearray()
        cap = min(limits.json_bytes, limits.response_bytes)
        async for chunk in response.aiter_raw():
            raw += chunk
            if len(raw) > cap:
                raise AdapterRefused("budget_exceeded")
        message = parse_bounded_json(
            bytes(raw),
            max_bytes=cap,
            max_depth=limits.json_depth,
            max_nodes=limits.json_nodes,
        )
        message = self._sanitize_envelope(message, request_id)
        result = admit_envelope(message, request_id)
        if status != 200:
            # A result under a non-200 status is not a result.
            raise AdapterRefused("malformed_peer")
        return result

    async def _request(
        self,
        method: str,
        params: dict[str, Any],
        *,
        name: str | None,
        timeout_s: float,
        label: str = "",
        argument_headers: dict[str, str] | None = None,
        absolute_timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """Admit, dispatch once and classify one request."""
        owner: Any = current_principal()
        if self._disabled or isinstance(owner, Unauthenticated):
            # Nothing reaches the peer -- and so the operator's credential
            # is never sent -- on behalf of an unauthenticated caller, whatever
            # path led here (defence in depth behind the route stage).
            raise AdapterRefused("unqualified_route")
        if len(self._pending) >= self.limits.inflight:
            raise AdapterRefused("budget_exceeded")
        principal: Any = owner
        # Every request without a verified caller shares one share of the
        # pool: a fresh request-local identity per request must not escape
        # the per-caller bound (partitions stay per request).
        if isinstance(principal, RequestLocal):
            principal = "request-local"
        mine = sum(
            1 for entry in self._pending.values() if entry.principal == principal
        )
        if mine >= self.limits.inflight_per_caller:
            raise AdapterRefused("budget_exceeded")
        request_id = next(self._ids)
        self._pending[request_id] = ModernPending(
            request_id,
            asyncio.current_task(),
            method,
            label,
            self.clock(),
            timeout_s,
            principal,
            owner,
        )
        timed_out = False
        try:
            entry = self._pending[request_id]
            entry.absolute_deadline = anyio.current_time() + (
                absolute_timeout_s if absolute_timeout_s is not None else timeout_s
            )
            with anyio.fail_after(
                min(timeout_s, entry.absolute_deadline - anyio.current_time())
            ) as scope:
                entry.scope = scope
                result = await self._exchange(
                    method, params, name, request_id, argument_headers
                )
                # A shielded cleanup may finish after the terminal deadline
                # without another cancellation checkpoint. Discard that reply.
                timed_out = anyio.current_time() >= scope.deadline
        except TimeoutError:
            timed_out = True
        finally:
            # Released on success, refusal, write failure, timeout and
            # cancellation alike.
            self._pending.pop(request_id, None)
        if timed_out:
            raise AdapterRefused("request_timeout")
        if entry.cancel_requested:
            raise AdapterRefused("request_cancelled")
        if self._disabled:
            # A late response after the peer was disabled is discarded.
            raise AdapterRefused("unqualified_route")
        clean, dropped = admit_result(method, result)
        if dropped and self.drop_sink is not None:
            # Every envelope kind: discovery and listings count too.
            self.drop_sink(method, dropped)
        return clean

    # -- discovery and catalog --

    async def discover(self) -> ModernDescriptor:
        """``server/discover`` once; the descriptor of a valid answer. It is
        returned, never stored on the adapter: each caller's partition holds
        its own.

        No retry, no fallback to ``initialize``, no other era probe."""
        result = await self._request(
            "server/discover", {}, name=None, timeout_s=self.limits.control_seconds
        )
        if MODERN_REVISION not in result["supportedVersions"]:
            raise AdapterRefused("unqualified_route")
        if self._disabled:
            raise AdapterRefused("unqualified_route")
        return ModernDescriptor(MODERN_REVISION, result["capabilities"])

    async def list_catalog(
        self, method: str
    ) -> tuple[list[dict[str, Any]], float | None, int]:
        """Every page of one listing, or a refusal: a repeated cursor, too many
        pages, entries or bytes publishes nothing.

        Returns the entries, the listing's freshness deadline (on
        :attr:`clock`: each page's receipt plus its ``ttlMs``, the earliest
        page winning, so a long multi-page fetch never widens it) and the
        listing's bytes. Nothing is kept on the adapter."""
        key = _LIST_KEYS[method]
        entries: list[dict[str, Any]] = []
        seen: set[str] = set()
        cursor: str | None = None
        total_bytes = 0
        deadline: float | None = None
        for _page in range(self.limits.catalog_pages):
            params: dict[str, Any] = {} if cursor is None else {"cursor": cursor}
            result = await self._request(
                method, params, name=None, timeout_s=self.limits.control_seconds
            )
            received = self.clock()
            items = result[key]
            ttl = result.get("ttlMs")
            if type(ttl) is int and ttl >= 0:
                expiry = received + ttl / 1000
                deadline = expiry if deadline is None else min(deadline, expiry)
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
                return entries, deadline, total_bytes
            if cursor in seen:
                raise AdapterRefused("malformed_peer")
            seen.add(cursor)
        raise AdapterRefused("budget_exceeded")

    async def build(self) -> ModernCatalog:
        """Discover the peer and read every listing its routes need, under
        one aggregate deadline, and admit each tool's input and output
        schema. Installs nothing: the caller swaps the result in whole.

        Every failure is an :class:`AdapterRefused` with a fixed reason; a
        peer error, an expired deadline and any unexpected exception
        included (no exception text survives). Cancellation propagates."""
        catalog: ModernCatalog | None = None
        reason = "unavailable"
        try:
            with anyio.fail_after(self.limits.build_seconds):
                catalog = await self._build()
        except AdapterRefused as refusal:
            reason = refusal.reason
        except TimeoutError:
            reason = "request_timeout"
        except Exception:
            reason = "unavailable"
        if catalog is None:
            raise AdapterRefused(reason)
        return catalog

    async def _build(self) -> ModernCatalog:
        """One build, all of its state local: concurrent builds for different
        callers share nothing but the adapter's request plumbing."""
        descriptor = await self.discover()
        listings: dict[str, list[dict[str, Any]]] = {}
        deadline: float | None = None
        size = len(json.dumps(descriptor.capabilities, separators=(",", ":")).encode())
        for method in allowed_listings(self.config.route_allowlist):
            entries, expiry, listing_bytes = await self.list_catalog(method)
            listings[method] = entries
            if expiry is not None:
                deadline = expiry if deadline is None else min(deadline, expiry)
            # The byte bound is one partition's total, every listing and the
            # descriptor included, checked as the build goes.
            size += listing_bytes
            if size > self.limits.catalog_bytes:
                raise AdapterRefused("budget_exceeded")
        admitted: list[dict[str, Any]] = []
        excluded: set[str] = set()
        for tool in listings.get("tools/list", []):
            name = tool.get("name")
            if not isinstance(name, str):
                continue
            refused = admit_tool_schema(tool.get("inputSchema"), self.limits)
            if refused is None and "outputSchema" in tool:
                refused = admit_tool_schema(tool["outputSchema"], self.limits)
            if refused is None:
                admitted.append(tool)
            else:
                excluded.add(name)
                size += len(name.encode("utf-8"))
        if size > self.limits.catalog_bytes:
            raise AdapterRefused("budget_exceeded")
        return ModernCatalog(
            tools=admitted,
            excluded=frozenset(excluded),
            resources=listings.get("resources/list", []),
            prompts=listings.get("prompts/list", []),
            expires_at=deadline,
            size_bytes=size,
            descriptor=descriptor,
        )

    # -- ordinary operations --

    async def call(
        self,
        method: str,
        params: dict[str, Any],
        *,
        timeout_s: float,
        label: str = "",
        input_schema: dict[str, Any] | None = None,
        absolute_timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """One ordinary operation on an allowed route."""
        if self._disabled:
            raise AdapterRefused("unqualified_route")
        if method not in _OPERATIONS or method not in self.config.route_allowlist:
            raise AdapterRefused("unqualified_route")
        name = params.get(_OPERATIONS[method][1])
        if not isinstance(name, str):
            raise AdapterRefused("malformed_peer")
        mirrors = (
            argument_mirrors(input_schema, params.get("arguments"), self.limits)
            if method == "tools/call" and input_schema is not None
            else None
        )
        return await self._request(
            method,
            params,
            name=name,
            timeout_s=timeout_s,
            label=label,
            argument_headers=mirrors,
            absolute_timeout_s=absolute_timeout_s,
        )


def allowed_listings(routes: Iterable[str]) -> list[str]:
    """The listings an allowlist needs, in a fixed order."""
    return [
        ROUTE_LISTINGS[route] for route in sorted(routes) if route in ROUTE_LISTINGS
    ]
