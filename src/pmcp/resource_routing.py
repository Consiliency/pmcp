"""Origin-qualified resource routing and blob admission.

Two downstream servers may list the same resource URI, and a downstream
server may list a URI in the gateway's own ``pmcp:`` scheme. This module
decides which form ``resources/list`` gives each entry, resolves a read URI
to exactly one origin, and admits a ``resources/read`` result before any of
its content is forwarded:

- :func:`qualify_resource_uri` / :func:`resolve_resource_uri`: the
  ``pmcp://resource/<server>/<uri>`` form, each segment unpadded base64url of
  the UTF-8 text. The segments stay separate, so no delimiter inside a server
  name or a URI can move the boundary between them.
- :func:`listed_resource_uris`: the URI ``resources/list`` gives each catalog
  entry, decided over the COMPLETE catalog (before policy filtering).
- :func:`drop_files_meta`: removes the whole
  ``_meta["io.modelcontextprotocol/files"]`` entry from protocol metadata.
- :func:`admit_resource_contents`: bounds a read result and scans every blob
  for registered secrets, raising :class:`ResourceReadRefused` with a fixed
  reason. A blob is forwarded byte-identical or the whole response is refused;
  it is never sliced, truncated or rewritten.
- :func:`redact_resource_result`: registered-secret redaction of everything
  in a read result except the admitted blobs.

Nothing here imports ``pmcp.client``: the manager and the server both import
this module.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
import threading
from collections.abc import Collection, Iterable
from dataclasses import dataclass
from typing import Any, Literal, Protocol, get_args

from pmcp import secret_registry

#: The scheme the gateway reserves for URIs it mints itself.
GATEWAY_URI_SCHEME = "pmcp"

#: Prefix of a server-qualified resource URI.
QUALIFIED_RESOURCE_PREFIX = "pmcp://resource/"

#: The gateway-owned guidance resource and its policy ID.
GUIDANCE_RESOURCE_URI = "pmcp://guidance/code-execution"
GUIDANCE_RESOURCE_ID = "pmcp::pmcp://guidance/code-execution"

#: The protocol-metadata key that is always removed (file-transfer targets).
FILES_META_KEY = "io.modelcontextprotocol/files"

# Hard limits of one `resources/read` response. Fixed constants, not settings:
# no environment variable or policy field changes them. The encoded and decoded
# budgets apply to each blob AND to the sum over the response. A transport
# limit (SSE event size, stdout line size) may refuse a blob earlier.
MAX_RESOURCE_CONTENT_ITEMS = 64
MAX_RESOURCE_BLOB_ENCODED_BYTES = 8388608  # 8 MiB of base64 text
MAX_RESOURCE_BLOB_DECODED_BYTES = 6291456  # 6 MiB of decoded bytes
MAX_RESOURCE_BLOB_SCAN_WORK_BYTES = 67108864  # 64 MiB of scan work
MAX_RESOURCE_SECRET_FORMS = 4096
MAX_RESOURCE_SECRET_FORM_BYTES = 1048576  # 1 MiB of UTF-8 patterns

ResourceRefusalReason = Literal[
    "ambiguous_uri",
    "invalid_uri",
    "not_connected",
    "invalid_blob",
    "blob_limit",
    "scan_limit",
    "secret_match",
    "scan_incomplete",
]

RESOURCE_REFUSAL_REASONS: frozenset[str] = frozenset(get_args(ResourceRefusalReason))


class ResourceReadRefused(Exception):
    """A resource read the gateway refuses, with a fixed reason code.

    The public text is the reason code and nothing else: no URI, payload,
    registered value or caller identity. A reason outside the fixed set is a
    programming error and becomes ``scan_incomplete`` (refused, never shown).
    """

    def __init__(self, reason: str) -> None:
        self.reason: str = (
            reason if reason in RESOURCE_REFUSAL_REASONS else "scan_incomplete"
        )
        super().__init__(f"Resource read refused: {self.reason}")


class UnknownResource(ValueError):
    """No origin serves the requested URI (or its named origin is unknown)."""


class _CatalogEntry(Protocol):
    @property
    def server_name(self) -> str: ...

    @property
    def uri(self) -> str: ...


@dataclass(frozen=True)
class ResolvedResource:
    """One read target: an origin and its downstream URI, kept separate.

    ``resource_id`` is the established ``server_name::uri`` policy ID.
    ``listed`` says whether the pair is in the catalog; an unlisted target is
    never cached and carries no guessed metadata.
    """

    server_name: str
    uri: str
    resource_id: str
    listed: bool


_SEGMENT = re.compile(r"[A-Za-z0-9_-]+")

# What a URL parser discards before it reads a scheme: ASCII tab and newlines
# anywhere, C0 controls and spaces at the front. A downstream URI is judged
# reserved after the same normalization, so `" PMCP:..."` or `"pm\tcp:..."` is
# never taken for ordinary legacy data.
_URL_IGNORED = {9: None, 10: None, 13: None}
_URL_LEADING = "".join(chr(code) for code in range(0x21))


def is_reserved_resource_uri(uri: str) -> bool:
    """Whether ``uri`` is in the gateway-reserved ``pmcp:`` scheme
    (case-insensitive)."""
    probe = uri.translate(_URL_IGNORED).lstrip(_URL_LEADING)
    return probe[: len(GATEWAY_URI_SCHEME) + 1].lower() == GATEWAY_URI_SCHEME + ":"


def _encode_segment(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).rstrip(b"=").decode("ascii")


def _decode_segment(segment: str) -> str | None:
    """The text a canonical segment encodes, or ``None``."""
    if _SEGMENT.fullmatch(segment) is None or len(segment) % 4 == 1:
        return None
    try:
        text = base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4)).decode(
            "utf-8"
        )
    except (binascii.Error, ValueError):
        return None
    # Round trip: nonzero trailing bits and any other second spelling of the
    # same text are refused, so one (server, URI) pair has one qualified URI.
    return text if _encode_segment(text) == segment else None


def has_utf8_encoding(text: str) -> bool:
    """Whether ``text`` can be encoded as UTF-8. Text holding a lone surrogate
    cannot (JSON can carry one); it has no qualified form and cannot be
    written to the wire."""
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return True


def qualify_resource_uri(server_name: str, downstream_uri: str) -> str:
    """The server-qualified URI of ``downstream_uri`` served by ``server_name``.

    Raises ``UnicodeEncodeError`` for text that has no UTF-8 encoding (a lone
    surrogate); such a pair has no qualified form. The gateway's own callers
    never let that escape: such a pair is skipped at indexing and in
    :func:`listed_resource_uris`, and refused ``invalid_uri`` by
    :func:`resolve_resource_uri` and :func:`content_resource_uri`.
    """
    return (
        f"{QUALIFIED_RESOURCE_PREFIX}{_encode_segment(server_name)}"
        f"/{_encode_segment(downstream_uri)}"
    )


def resolve_resource_uri(
    uri: str,
    resources: Iterable[_CatalogEntry],
    *,
    known_server_names: Collection[str],
) -> ResolvedResource:
    """Resolve a downstream read URI to exactly one origin.

    ``resources`` is the COMPLETE catalog, before policy filtering: whether a
    URI is ambiguous must not depend on what the caller may see.

    - A URI under ``pmcp://resource/`` resolves only by canonical decoding. Its
      origin must be in ``known_server_names``; the downstream URI need not be
      listed (catalog membership is not authorization -- the caller checks
      policy on the returned ``resource_id``).
    - Any other URI in the ``pmcp:`` scheme, in any case, is ``invalid_uri``.
      The exact gateway-owned guidance URI is the caller's to handle BEFORE
      calling this; it never names a downstream resource.
    - A URI that has no UTF-8 encoding (a lone surrogate) is ``invalid_uri``
      before any lookup, whatever the catalog holds: it has no qualified form
      and could not be written back to the caller.
    - Anything else is a legacy unqualified URI: it resolves only when exactly
      one origin lists it. More than one is ``ambiguous_uri`` -- never the
      first match.

    Raises :class:`ResourceReadRefused` (``invalid_uri``, ``ambiguous_uri``)
    or :class:`UnknownResource`.
    """
    if not isinstance(uri, str) or not has_utf8_encoding(uri):
        raise ResourceReadRefused("invalid_uri")
    if uri.startswith(QUALIFIED_RESOURCE_PREFIX):
        segments = uri[len(QUALIFIED_RESOURCE_PREFIX) :].split("/")
        if len(segments) != 2:
            raise ResourceReadRefused("invalid_uri")
        server_name = _decode_segment(segments[0])
        downstream_uri = _decode_segment(segments[1])
        if server_name is None or downstream_uri is None:
            raise ResourceReadRefused("invalid_uri")
        if server_name not in known_server_names:
            raise UnknownResource("Unknown resource")
        listed = any(
            entry.server_name == server_name and entry.uri == downstream_uri
            for entry in resources
        )
        return ResolvedResource(
            server_name=server_name,
            uri=downstream_uri,
            resource_id=f"{server_name}::{downstream_uri}",
            listed=listed,
        )
    if is_reserved_resource_uri(uri):
        raise ResourceReadRefused("invalid_uri")
    origins = {entry.server_name for entry in resources if entry.uri == uri}
    if not origins:
        raise UnknownResource("Unknown resource")
    if len(origins) > 1:
        raise ResourceReadRefused("ambiguous_uri")
    (server_name,) = origins
    if not has_utf8_encoding(server_name):
        # The one origin has no qualified form, so its content could not be
        # stamped. (Indexing never admits such an entry.)
        raise ResourceReadRefused("invalid_uri")
    return ResolvedResource(
        server_name=server_name,
        uri=uri,
        resource_id=f"{server_name}::{uri}",
        listed=True,
    )


def listed_resource_uris(
    resources: Iterable[_CatalogEntry],
) -> dict[tuple[str, str], str]:
    """The URI ``resources/list`` gives each ``(server_name, uri)`` pair.

    ``resources`` is the complete catalog, before policy filtering. A URI that
    more than one server lists, and every URI in the reserved ``pmcp:`` scheme,
    is given in qualified form; an unambiguous non-reserved URI is unchanged.
    A pair with no qualified form (text without a UTF-8 encoding) is absent.
    """
    entries = list(resources)
    origins: dict[str, set[str]] = {}
    for entry in entries:
        origins.setdefault(entry.uri, set()).add(entry.server_name)
    listed: dict[tuple[str, str], str] = {}
    for entry in entries:
        key = (entry.server_name, entry.uri)
        try:
            qualified = qualify_resource_uri(entry.server_name, entry.uri)
        except UnicodeEncodeError:
            continue
        if len(origins[entry.uri]) > 1 or is_reserved_resource_uri(entry.uri):
            listed[key] = qualified
        else:
            listed[key] = entry.uri
    return listed


def content_resource_uri(
    server_name: str,
    downstream_uri: str,
    listed: dict[tuple[str, str], str],
) -> str:
    """The URI a returned content item carries, for the connection that served
    it: the form ``resources/list`` gives that pair, else qualified with the
    serving connection. What the server claims about origin is never read.

    Raises :class:`ResourceReadRefused` (``invalid_uri``) for a pair that has
    no qualified form -- a server name or a URI without a UTF-8 encoding --
    never ``UnicodeEncodeError``.
    """
    known = listed.get((server_name, downstream_uri))
    if known is not None:
        return known
    try:
        return qualify_resource_uri(server_name, downstream_uri)
    except UnicodeEncodeError:
        raise ResourceReadRefused("invalid_uri") from None


# --- protocol metadata --------------------------------------------------------

#: Containers nested deeper than this are dropped, not walked.
_MAX_META_DEPTH = 64


def drop_files_meta(value: Any) -> tuple[Any, int]:
    """``value`` without any ``_meta["io.modelcontextprotocol/files"]`` entry.

    Walks mappings and lists only: a string is opaque and is never parsed as
    JSON. The whole entry is removed, not its individual transfer values, and
    every other metadata entry is kept. A ``_meta`` entry nested too deep to
    walk is removed whole as well -- never forwarded cut short. Returns the
    sanitized value and how many entries were dropped. ``value`` itself is
    not modified.
    """
    counts = [0, 0]  # entries dropped, subtrees cut at the depth bound
    return _drop_files(value, 0, counts), counts[0]


def _drop_files(value: Any, depth: int, counts: list[int]) -> Any:
    if isinstance(value, dict):
        if depth > _MAX_META_DEPTH:
            counts[1] += 1
            return None
        result: dict[Any, Any] = {}
        for key, item in value.items():
            if key == "_meta" and isinstance(item, dict):
                result[key] = _drop_files_from_meta(item, depth + 1, counts)
            else:
                result[key] = _drop_files(item, depth + 1, counts)
        return result
    if isinstance(value, list):
        if depth > _MAX_META_DEPTH:
            counts[1] += 1
            return None
        return [_drop_files(item, depth + 1, counts) for item in value]
    return value


def _drop_files_from_meta(
    meta: dict[Any, Any], depth: int, counts: list[int]
) -> dict[Any, Any]:
    kept: dict[Any, Any] = {}
    for key, item in meta.items():
        if key == FILES_META_KEY:
            counts[0] += 1
            continue
        cut_before = counts[1]
        cleaned = _drop_files(item, depth + 1, counts)
        if counts[1] != cut_before:
            counts[0] += 1
            continue
        kept[key] = cleaned
    return kept


def _is_walkable_meta(value: Any, depth: int) -> bool:
    """Whether ``value`` can be read to its leaves within the walk bound and
    holds no Files key under any key, at any level. Mappings and sequences
    only: a string is opaque and is never parsed."""
    if isinstance(value, dict):
        if depth > _MAX_META_DEPTH:
            return False
        for key, item in value.items():
            if key == FILES_META_KEY or not _is_walkable_meta(item, depth + 1):
                return False
        return True
    if isinstance(value, (list, tuple)):
        if depth > _MAX_META_DEPTH:
            return False
        return all(_is_walkable_meta(item, depth + 1) for item in value)
    return True


def safe_resource_meta(meta: Any) -> dict[str, Any] | None:
    """The entries of a resource ``_meta`` that can be forwarded structurally.

    An entry is forwarded exactly as given or it is withheld whole: a host
    reads security metadata as a capability, so neither a rewritten nor a
    cut-short value may stand in for the real one. Withheld are:

    - the Files entry, and any entry holding the Files key under any key at
      any level;
    - an entry nested past the walk bound (``_MAX_META_DEPTH`` containers
      below the entry's key) -- it is not forwarded unread;
    - an entry that is not plain JSON data, including a ``NaN`` or an
      infinity (JSON has no spelling for them), or whose key is not a string;
    - an entry a registered secret occurs in, in a value or in a key.

    This relies on no earlier pass. Returns ``None`` when nothing is left;
    ``meta`` itself is not modified.
    """
    if not isinstance(meta, dict):
        return None
    kept: dict[str, Any] = {}
    for key, item in meta.items():
        if not isinstance(key, str) or key == FILES_META_KEY:
            continue
        # Bounded first: nothing below reads deeper than this walk allowed.
        if not _is_walkable_meta(item, 1):
            continue
        entry = {key: item}
        try:
            json.dumps(entry, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            continue
        if secret_registry.redact_registered_in(entry) != entry:
            continue
        kept[key] = item
    return kept or None


def with_safe_meta(entry: Any) -> Any:
    """``entry`` with its ``_meta`` replaced by :func:`safe_resource_meta`
    (the key is removed when nothing is left). Non-mappings pass unchanged."""
    if not isinstance(entry, dict) or "_meta" not in entry:
        return entry
    safe = safe_resource_meta(entry["_meta"])
    rest = {key: item for key, item in entry.items() if key != "_meta"}
    if safe is not None:
        rest["_meta"] = safe
    return rest


# --- read admission -----------------------------------------------------------


def _blob_strings(result: Any) -> list[str]:
    """Shape, count and length checks of a read result, before anything is
    allocated, encoded or decoded. Returns the blob strings, in order."""
    if not isinstance(result, dict):
        raise ResourceReadRefused("invalid_blob")
    contents = result.get("contents", [])
    if not isinstance(contents, list):
        raise ResourceReadRefused("invalid_blob")
    if len(contents) > MAX_RESOURCE_CONTENT_ITEMS:
        raise ResourceReadRefused("blob_limit")
    blobs: list[str] = []
    encoded_total = 0
    decoded_total = 0
    for item in contents:
        if not isinstance(item, dict):
            raise ResourceReadRefused("invalid_blob")
        has_text = "text" in item
        if "blob" not in item:
            if has_text and not isinstance(item["text"], str):
                raise ResourceReadRefused("invalid_blob")
            continue
        blob = item["blob"]
        if has_text or not isinstance(blob, str):
            raise ResourceReadRefused("invalid_blob")
        encoded = len(blob)
        encoded_total += encoded
        if (
            encoded > MAX_RESOURCE_BLOB_ENCODED_BYTES
            or encoded_total > MAX_RESOURCE_BLOB_ENCODED_BYTES
        ):
            raise ResourceReadRefused("blob_limit")
        if encoded % 4:
            raise ResourceReadRefused("invalid_blob")
        decoded = _decoded_length(blob)
        decoded_total += decoded
        if (
            decoded > MAX_RESOURCE_BLOB_DECODED_BYTES
            or decoded_total > MAX_RESOURCE_BLOB_DECODED_BYTES
        ):
            raise ResourceReadRefused("blob_limit")
        blobs.append(blob)
    return blobs


def _decoded_length(blob: str) -> int:
    """Decoded size of padded base64 whose length is a multiple of four."""
    padding = 2 if blob.endswith("==") else 1 if blob.endswith("=") else 0
    return len(blob) // 4 * 3 - padding


def _decode_and_scan(
    blobs: list[str],
    work_limit: int,
    max_forms: int,
    max_form_bytes: int,
    cancel: threading.Event,
) -> str | None:
    """Strictly decode every blob, then scan both representations. Runs on the
    registry's scan worker. Returns a refusal reason, or ``None`` when clean."""
    payloads: list[bytes] = []
    for blob in blobs:
        if cancel.is_set():
            return "scan_incomplete"
        if not blob.isascii():
            return "invalid_blob"
        raw = blob.encode("ascii")
        try:
            decoded = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            return "invalid_blob"
        # Canonical only: the standard alphabet, full padding, zero pad bits.
        if len(decoded) != _decoded_length(blob) or base64.b64encode(decoded) != raw:
            return "invalid_blob"
        payloads.append(raw)
        payloads.append(decoded)
    scan = secret_registry.scan_registered_bytes(
        payloads,
        work_limit=work_limit,
        max_forms=max_forms,
        max_form_bytes=max_form_bytes,
        cancel=cancel,
    )
    if scan.verdict == secret_registry.SCAN_CLEAN:
        return None
    if scan.verdict == secret_registry.SCAN_MATCH:
        return "secret_match"
    if scan.verdict == secret_registry.SCAN_LIMIT:
        return "scan_limit"
    return "scan_incomplete"


async def admit_resource_contents(
    result: Any,
    *,
    work_limit: int = MAX_RESOURCE_BLOB_SCAN_WORK_BYTES,
    max_forms: int = MAX_RESOURCE_SECRET_FORMS,
    max_form_bytes: int = MAX_RESOURCE_SECRET_FORM_BYTES,
) -> None:
    """Admit a ``resources/read`` result, or raise :class:`ResourceReadRefused`.

    Run on the downstream result BEFORE any whole-result scan or redaction.
    The container shape, the item count and every encoded length are checked
    first; only then is a blob decoded (strict, canonical, padded standard
    base64) and its raw base64 text and decoded bytes scanned for the UTF-8
    encodings of the registered secret forms. Decoding and scanning run on the
    registry's single scan worker, never on the event loop.

    The response is atomic: one unsafe blob refuses all of it. Text items are
    not scanned here -- they are redacted by :func:`redact_resource_result`.
    A secret a server re-encodes or compresses is out of scope.
    """
    blobs = _blob_strings(result)
    if not blobs:
        return

    def job(cancel: threading.Event) -> str | None:
        return _decode_and_scan(blobs, work_limit, max_forms, max_form_bytes, cancel)

    reason = await secret_registry.run_scan_job(job)
    if reason is not None:
        raise ResourceReadRefused(reason)


def redact_resource_result(result: Any) -> Any:
    """Registered-secret redaction of a read result, blobs excepted.

    Every admitted blob is held out and put back unchanged: accepted base64 is
    never rewritten. The result's own ``_meta`` and each item's ``_meta`` are
    reduced to their safe entries first (:func:`safe_resource_meta`): a
    tainted entry is withheld whole, never rewritten. Everything else -- text,
    URIs, MIME types, the metadata that is left -- gets the unconditional
    exact-value redaction. Call :func:`admit_resource_contents` first: this is
    not a blob check.
    """
    if not isinstance(result, dict):
        return secret_registry.redact_registered_in(result)
    contents = result.get("contents")
    if not isinstance(contents, list):
        return secret_registry.redact_registered_in(with_safe_meta(result))
    held: dict[int, str] = {}
    stripped_items: list[Any] = []
    for index, item in enumerate(contents):
        if isinstance(item, dict) and isinstance(item.get("blob"), str):
            held[index] = item["blob"]
            item = {key: value for key, value in item.items() if key != "blob"}
        stripped_items.append(with_safe_meta(item))
    stripped = with_safe_meta(
        {key: value for key, value in result.items() if key != "contents"}
    )
    redacted = secret_registry.redact_registered_in(stripped)
    redacted_items = secret_registry.redact_registered_in(stripped_items)
    if not isinstance(redacted, dict) or not isinstance(redacted_items, list):
        raise ResourceReadRefused("scan_incomplete")
    items: list[Any] = []
    for index, item in enumerate(redacted_items):
        if index in held:
            if not isinstance(item, dict):
                raise ResourceReadRefused("scan_incomplete")
            item = {**item, "blob": held[index]}
        items.append(item)
    return {**redacted, "contents": items}
