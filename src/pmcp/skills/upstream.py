"""S0: packaged first-party Skills and their upstream route.

The contract is ``specs/mcp-skills.md``. This module holds everything S0
needs and nothing the gateway runs by default:

- the packaged, digest-pinned manifest (``builtin/manifest.json``) and its
  reader, which checks the installed distribution/version and the operator's
  manifest pin at startup and validates every static entry before
  publication. File bodies stay lazy: they are read, bounded, screened and
  verified byte-for-byte on each ``resources/read``;
- a YAML 1.2 core-schema frontmatter loader. PyYAML's ``safe_load`` resolves
  YAML 1.1 scalars (``on`` is a boolean there) and lets a duplicate key win
  silently, so it is not used;
- the request classifier that claims ``skill://`` URIs for the first-party
  authority before any resource lookup, and the refusal envelope with the
  contract's total order of reasons;
- :class:`FirstPartyRoute`, the handlers ``skills/list`` and ``skills/get``,
  the declaration and the claimed-read path the gateway server calls.

Nothing here imports the gateway server, the client manager or the config
loader: they import this module.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import importlib.metadata
import json
import logging
import math
import re
import sys
import threading
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from importlib import resources as importlib_resources
from time import monotonic
from typing import Any, Literal

# importlib.abc.Traversable was deprecated in 3.12 and removed in 3.14; its
# home since 3.11 is importlib.resources.abc.
if sys.version_info >= (3, 11):
    from importlib.resources.abc import Traversable
else:  # pragma: no cover - Python 3.10
    from importlib.abc import Traversable

import yaml
from yaml import events as yaml_events

from pmcp import secret_registry
from pmcp.resource_routing import (
    MAX_RESOURCE_BLOB_DECODED_BYTES,
    MAX_RESOURCE_BLOB_ENCODED_BYTES,
    MAX_RESOURCE_BLOB_SCAN_WORK_BYTES,
    MAX_RESOURCE_SECRET_FORM_BYTES,
    MAX_RESOURCE_SECRET_FORMS,
    QUALIFIED_RESOURCE_PREFIX,
    decode_qualified_resource_uri,
)
from pmcp.types import FILES_META_KEY
from pmcp.waits import bounded_wait

logger = logging.getLogger(__name__)

# --- wire constants -----------------------------------------------------------

#: The SEP-2640 extension identifier (ext-skills c040fe23, beta binding).
SKILLS_EXTENSION = "io.modelcontextprotocol/skills"
#: The one base revision whose modern HTTP route is qualified.
QUALIFIED_PROTOCOL_VERSION = "2026-07-28"
SKILLS_LIST_METHOD = "skills/list"
SKILLS_GET_METHOD = "skills/get"
#: The reserved first-party ID set is exactly this.
FIRST_PARTY_IDS: frozenset[str] = frozenset({"pmcp"})
FIRST_PARTY_AUTHORITY = "pmcp"
FIRST_PARTY_PREFIX = "skill://pmcp/"
ENTRY_FILE = "SKILL.md"
ENTRY_MIME_TYPE = "text/markdown"

#: The PMCP application code for a gateway admission decision.
SKILLS_REFUSED_CODE = -31001
SKILLS_REFUSED_MESSAGE = "Skills request refused"
INVALID_PARAMS_CODE = -32602
INVALID_PARAMS_MESSAGE = "Invalid params"

#: The fixed reasons, in the contract's total order: leftmost applicable wins.
REASON_ORDER: tuple[str, ...] = (
    "unqualified_route",
    "access_denied",
    "unavailable",
    "invalid_cursor",
    "invalid_content",
    "ambiguous_uri",
    "approval_changed",
    "not_a_skill",
    "unlisted_file",
    "budget_exceeded",
    "dynamic_entry",
    "unsafe_metadata",
    "secret_match",
    "size_mismatch",
    "digest_mismatch",
    "frontmatter_mismatch",
)
_RANK = {reason: index for index, reason in enumerate(REASON_ORDER)}
#: Only these use ``-32602``; every other table reason is ``-31001``.
INVALID_PARAMS_REASONS: frozenset[str] = frozenset(
    {"not_a_skill", "unlisted_file", "invalid_cursor"}
)
#: R8 resource refusal -> Skills reason, on a Skills read.
R8_REASON_MAP: Mapping[str, str] = {
    "invalid_uri": "invalid_content",
    "invalid_blob": "invalid_content",
    "blob_limit": "budget_exceeded",
    "scan_limit": "budget_exceeded",
    "not_connected": "unavailable",
    "scan_incomplete": "unavailable",
    "ambiguous_uri": "ambiguous_uri",
    "secret_match": "secret_match",
}
#: Detections that mean the held approval no longer describes the content.
_LATCHING_REASONS = frozenset(
    {"unsafe_metadata", "size_mismatch", "digest_mismatch", "frontmatter_mismatch"}
)

MiB = 1024 * 1024


@dataclass(frozen=True)
class SkillsLimits:
    """The contract's limits. Tests inject lower ones; production uses these."""

    max_files_per_skill: int = 512
    max_skill_bytes: int = 16 * MiB
    max_file_bytes: int = MAX_RESOURCE_BLOB_DECODED_BYTES  # 6 MiB raw
    max_blob_encoded_bytes: int = MAX_RESOURCE_BLOB_ENCODED_BYTES  # 8 MiB
    max_depth: int = 64
    max_entry_json_bytes: int = 1 * MiB
    max_page_bytes: int = 4 * MiB
    max_candidates: int = 128
    #: A PMCP-local read bound for the packaged manifest, not a contract
    #: limit: room for 128 candidates at the 1 MiB entry bound plus their
    #: approval-only fields, so the 4 MiB page bound stays reachable.
    max_manifest_bytes: int = 160 * MiB
    scan_work_bytes: int = MAX_RESOURCE_BLOB_SCAN_WORK_BYTES
    max_secret_forms: int = MAX_RESOURCE_SECRET_FORMS
    max_secret_form_bytes: int = MAX_RESOURCE_SECRET_FORM_BYTES

    #: Local YAML parser limits, applied to the frontmatter alone.
    max_yaml_bytes: int = 1 * MiB
    max_yaml_seconds: float = 2.0


DEFAULT_LIMITS = SkillsLimits()


class SkillsRefusal(Exception):
    """A refusal with one fixed reason. Never carries a URI or a value.

    ``drift`` is set when the detections behind the refusal include a change
    of the approved content (size, digest or frontmatter), whichever reason
    won the total order: the owning entry's approval is invalidated either
    way.
    """

    def __init__(self, reason: str, *, drift: bool = False) -> None:
        if reason not in _RANK:
            reason = "unavailable"
        self.reason = reason
        self.drift = drift
        super().__init__(reason)


def first_reason(reasons: Iterable[str]) -> str | None:
    """The leftmost applicable reason in the contract's total order."""
    ranked = min((_RANK[r] for r in reasons if r in _RANK), default=None)
    return None if ranked is None else REASON_ORDER[ranked]


def map_r8_refusal(reason: str) -> str:
    """The Skills reason for an R8 resource refusal on a Skills read. An
    unknown R8 reason is ``unavailable`` (refused, never served)."""
    return R8_REASON_MAP.get(reason, "unavailable")


def internal_error() -> Any:
    """``-32603`` with the base message and no ``data``."""
    from mcp.shared.exceptions import MCPError

    return MCPError(-32603, "Internal error")


def refusal_error(reason: str) -> Any:
    """The JSON-RPC error for ``reason``: fixed message, ``data`` holding
    exactly one string field ``reason``."""
    from mcp.shared.exceptions import MCPError

    if reason in INVALID_PARAMS_REASONS:
        return MCPError(INVALID_PARAMS_CODE, INVALID_PARAMS_MESSAGE, {"reason": reason})
    return MCPError(SKILLS_REFUSED_CODE, SKILLS_REFUSED_MESSAGE, {"reason": reason})


# --- YAML 1.2 core-schema frontmatter ----------------------------------------


class UnsafeYaml(Exception):
    """The frontmatter cannot be loaded under the profile. Carries no text."""


class _Core12Resolver(yaml.resolver.BaseResolver):
    """Plain-scalar resolution of the YAML 1.2 core schema, and nothing else
    (no 1.1 booleans, sexagesimals, timestamps, merge or value keys)."""


# ``\A``/``\Z``, not ``^``/``$``: ``$`` also matches before a final newline.
_CORE_NULL = re.compile(r"\A(?:~|null|Null|NULL|)\Z")
_CORE_BOOL = re.compile(r"\A(?:true|True|TRUE|false|False|FALSE)\Z")
_CORE_INT = re.compile(r"\A(?:[-+]?[0-9]+|0o[0-7]+|0x[0-9a-fA-F]+)\Z")
_CORE_FLOAT = re.compile(
    r"\A(?:[-+]?(?:\.[0-9]+|[0-9]+(?:\.[0-9]*)?)(?:[eE][-+]?[0-9]+)?"
    r"|[-+]?(?:\.inf|\.Inf|\.INF)|\.nan|\.NaN|\.NAN)\Z"
)
_Core12Resolver.add_implicit_resolver(
    "tag:yaml.org,2002:null", _CORE_NULL, ["~", "n", "N", ""]
)
_Core12Resolver.add_implicit_resolver(
    "tag:yaml.org,2002:bool", _CORE_BOOL, list("tTfF")
)
_Core12Resolver.add_implicit_resolver(
    "tag:yaml.org,2002:int", _CORE_INT, list("-+0123456789")
)
_Core12Resolver.add_implicit_resolver(
    "tag:yaml.org,2002:float", _CORE_FLOAT, list("-+0123456789.")
)


# Cap the magnitude before int() allocates or converts the scalar. Even its
# decimal JSON spelling fits below Python's minimum configurable digit limit.
_MAX_YAML_INTEGER_BITS = 1024
_MAX_YAML_INTEGER = (1 << _MAX_YAML_INTEGER_BITS) - 1
_MAX_INTEGER_DIGITS = {
    8: format(_MAX_YAML_INTEGER, "o"),
    10: str(_MAX_YAML_INTEGER),
    16: format(_MAX_YAML_INTEGER, "x"),
}


class _Core12Constructor(yaml.constructor.BaseConstructor):
    """Builds JSON values only; any other tag is refused."""

    def construct_mapping(  # type: ignore[override]
        self, node: Any, deep: bool = False
    ) -> dict[str, Any]:
        if not isinstance(node, yaml.MappingNode):
            raise UnsafeYaml()
        mapping: dict[str, Any] = {}
        for key_node, value_node in node.value:
            if (
                not isinstance(key_node, yaml.ScalarNode)
                or key_node.tag != "tag:yaml.org,2002:str"
            ):
                raise UnsafeYaml()  # non-string key
            key = key_node.value
            if key in mapping:
                raise UnsafeYaml()  # duplicate key
            mapping[key] = self.construct_object(value_node, deep=True)
        return mapping

    def _construct_str(self, node: Any) -> str:
        return str(self.construct_scalar(node))

    def _construct_null(self, node: Any) -> None:
        return None

    def _construct_bool(self, node: Any) -> bool:
        return str(node.value).lower() == "true"

    def _construct_int(self, node: Any) -> int:
        text = str(node.value)
        if text.startswith("0o"):
            base, digits = 8, text[2:]
        elif text.startswith("0x"):
            base, digits = 16, text[2:]
        else:
            base, digits = 10, text.lstrip("+-")
        digits = digits.lstrip("0") or "0"
        maximum = _MAX_INTEGER_DIGITS[base]
        if len(digits) > len(maximum) or (
            len(digits) == len(maximum) and digits.lower() > maximum
        ):
            raise SkillsRefusal("budget_exceeded")
        magnitude = int(digits, base)
        return -magnitude if text.startswith("-") else magnitude

    def _construct_float(self, node: Any) -> float:
        value = float(str(node.value).lower().replace(".inf", "inf"))
        if not math.isfinite(value):
            raise UnsafeYaml()  # non-finite numbers have no JSON spelling
        return value

    def _construct_seq(self, node: Any) -> list[Any]:
        return [self.construct_object(child, deep=True) for child in node.value]

    def _construct_map(self, node: Any) -> dict[str, Any]:
        return self.construct_mapping(node, deep=True)

    def _construct_other(self, node: Any) -> Any:
        raise UnsafeYaml()


_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:str", _Core12Constructor._construct_str
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:null", _Core12Constructor._construct_null
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:bool", _Core12Constructor._construct_bool
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:int", _Core12Constructor._construct_int
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:float", _Core12Constructor._construct_float
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:seq", _Core12Constructor._construct_seq
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    "tag:yaml.org,2002:map", _Core12Constructor._construct_map
)
_Core12Constructor.add_constructor(  # type: ignore[type-var]
    None,  # type: ignore[arg-type]
    _Core12Constructor._construct_other,
)


class Core12Loader(
    yaml.reader.Reader,
    yaml.scanner.Scanner,
    yaml.parser.Parser,
    yaml.composer.Composer,
    _Core12Constructor,
    _Core12Resolver,
):
    """Pure-Python PyYAML pipeline with the YAML 1.2 core schema."""

    def __init__(
        self,
        stream: str,
        max_depth: int,
        deadline: float,
        cancel: threading.Event | None,
    ) -> None:
        self.max_depth = max_depth
        self.deadline = deadline
        self.cancel = cancel
        self.depth = -1  # root container is depth zero
        self.saw_document = False
        yaml.reader.Reader.__init__(self, stream)
        yaml.scanner.Scanner.__init__(self)
        yaml.parser.Parser.__init__(self)
        yaml.composer.Composer.__init__(self)
        _Core12Constructor.__init__(self)
        _Core12Resolver.__init__(self)

    def check_budget(self) -> None:
        if monotonic() >= self.deadline or (
            self.cancel is not None and self.cancel.is_set()
        ):
            raise SkillsRefusal("budget_exceeded")

    def get_event(self) -> yaml_events.Event:
        """Screen each event as the composer consumes it, before expansion."""
        self.check_budget()
        event = super().get_event()
        if isinstance(event, yaml_events.DocumentStartEvent):
            if self.saw_document or event.version is not None or event.tags:
                raise UnsafeYaml()
            self.saw_document = True
        elif isinstance(event, yaml_events.StreamEndEvent) and not self.saw_document:
            raise UnsafeYaml()
        elif isinstance(event, yaml_events.NodeEvent):
            if event.anchor is not None or getattr(event, "tag", None) is not None:
                raise UnsafeYaml()  # includes aliases (which always name an anchor)
            if isinstance(event, yaml_events.CollectionStartEvent):
                self.depth += 1
                if self.depth > self.max_depth:
                    raise UnsafeYaml()
        elif isinstance(event, yaml_events.CollectionEndEvent):
            self.depth -= 1
        return event


#: NEL, LINE SEPARATOR and PARAGRAPH SEPARATOR are line breaks in YAML 1.1
#: (and to PyYAML's scanner) but ordinary characters in YAML 1.2. A host
#: parsing the same bytes under 1.2 would see different structure, so a
#: document containing any of them is refused rather than interpreted.
_YAML11_BREAKS = ("\u0085", "\u2028", "\u2029")


def load_yaml_core12(
    text: str,
    *,
    max_depth: int = DEFAULT_LIMITS.max_depth,
    max_bytes: int = DEFAULT_LIMITS.max_yaml_bytes,
    deadline: float | None = None,
    cancel: threading.Event | None = None,
) -> Any:
    """Load one bounded YAML 1.2 core document. Profile violations raise
    UnsafeYaml. A byte, time or integer limit raises budget_exceeded."""
    if deadline is None:
        deadline = monotonic() + DEFAULT_LIMITS.max_yaml_seconds
    try:
        # Avoid encoding an unbounded string just to measure it.
        if len(text) > max_bytes or len(text.encode("utf-8")) > max_bytes:
            raise SkillsRefusal("budget_exceeded")
        if any(char in text for char in _YAML11_BREAKS):
            raise UnsafeYaml()
        loader = Core12Loader(text, max_depth, deadline, cancel)
        try:
            result = loader.get_single_data()
            loader.check_budget()  # includes construction after the final event
            return result
        finally:
            loader.dispose()
    except (yaml.YAMLError, ValueError, RecursionError, TypeError):
        raise UnsafeYaml() from None


_FRONTMATTER_OPEN = re.compile(r"\A---[ \t]*\r?\n")
_FRONTMATTER_CLOSE = re.compile(r"^---[ \t]*\r?$", re.MULTILINE)


def split_frontmatter(text: str) -> str:
    """The leading frontmatter document of a ``SKILL.md``, as text."""
    opened = _FRONTMATTER_OPEN.match(text)
    if opened is None:
        raise UnsafeYaml()
    closed = _FRONTMATTER_CLOSE.search(text, opened.end())
    if closed is None:
        raise UnsafeYaml()
    return text[opened.end() : closed.start()]


async def _parse_entry_frontmatter(text: str, limits: SkillsLimits) -> Any:
    deadline = monotonic() + limits.max_yaml_seconds

    def parse(cancel: threading.Event) -> Any:
        return load_yaml_core12(
            split_frontmatter(text),
            max_depth=limits.max_depth,
            max_bytes=limits.max_yaml_bytes,
            deadline=deadline,
            cancel=cancel,
        )

    remaining = deadline - monotonic()
    if remaining <= 0:
        # No time left to queue: refuse before handing the job to the worker.
        raise SkillsRefusal("budget_exceeded")
    try:
        # Includes time waiting for the shared worker. On timeout a job that has
        # not started is cancelled; a running parse is only signalled and stops
        # at its next composer event, so splitting, encoding, a single long
        # scalar event or construction can keep the worker briefly past the
        # deadline (bounded by max_yaml_bytes).
        return await bounded_wait(secret_registry.run_scan_job(parse), remaining)
    except asyncio.TimeoutError:
        raise SkillsRefusal("budget_exceeded") from None


# --- frontmatter policy -------------------------------------------------------

#: Agent Skills specification at upstream commit 217be548.
_SKILL_NAME = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
_MAX_NAME = 64
_MAX_DESCRIPTION = 1024
_MAX_COMPATIBILITY = 500
_REQUIRED_KEYS = frozenset({"name", "description"})
_OPTIONAL_KEYS = frozenset({"license", "compatibility", "metadata"})


def frontmatter_is_admissible(frontmatter: Any, directory: str) -> bool:
    """The closed pilot key set with Agent Skills types and constraints, and
    ``name`` equal to the final skill directory segment."""
    if not isinstance(frontmatter, dict):
        return False
    keys = set(frontmatter)
    if not _REQUIRED_KEYS <= keys or not keys <= _REQUIRED_KEYS | _OPTIONAL_KEYS:
        return False
    name = frontmatter["name"]
    if (
        not isinstance(name, str)
        or not 1 <= len(name) <= _MAX_NAME
        or _SKILL_NAME.fullmatch(name) is None
        or name != directory
    ):
        return False
    description = frontmatter["description"]
    if (
        not isinstance(description, str)
        or not 1 <= len(description) <= _MAX_DESCRIPTION
    ):
        return False
    if "license" in frontmatter and not isinstance(frontmatter["license"], str):
        return False
    if "compatibility" in frontmatter:
        compatibility = frontmatter["compatibility"]
        if (
            not isinstance(compatibility, str)
            or not 1 <= len(compatibility) <= _MAX_COMPATIBILITY
        ):
            return False
    if "metadata" in frontmatter:
        metadata = frontmatter["metadata"]
        if not isinstance(metadata, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in metadata.items()
        ):
            return False
    return True


def json_equal(left: Any, right: Any) -> bool:
    """Recursive comparison by JSON type and value: object keys order-free,
    arrays in order, a boolean never equal to a number, strings exact."""
    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    if isinstance(left, str) or isinstance(right, str):
        return isinstance(left, str) and isinstance(right, str) and left == right
    if left is None or right is None:
        return left is None and right is None
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            json_equal(a, b) for a, b in zip(left, right)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(
            json_equal(left[key], right[key]) for key in left
        )
    return False


def _json_screen(value: Any, max_depth: int, depth: int = 0) -> str | None:
    """``unsafe_metadata`` for the Files key anywhere, a non-string key, a
    non-JSON value or nesting past ``max_depth`` (outer value at depth zero)."""
    if isinstance(value, dict):
        if depth > max_depth:
            return "unsafe_metadata"
        for key, item in value.items():
            if not isinstance(key, str) or key == FILES_META_KEY:
                return "unsafe_metadata"
            found = _json_screen(item, max_depth, depth + 1)
            if found:
                return found
        return None
    if isinstance(value, list):
        if depth > max_depth:
            return "unsafe_metadata"
        for item in value:
            found = _json_screen(item, max_depth, depth + 1)
            if found:
                return found
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return "unsafe_metadata"
    if value is None or isinstance(value, (str, int, float, bool)):
        return None
    return "unsafe_metadata"


# --- URI classification -------------------------------------------------------

_IGNORED = {9: None, 10: None, 13: None}
_EDGE = "".join(chr(code) for code in range(0x21))
_AUTHORITY_END = re.compile(r"[/?#\\]")
_UNRESERVED_SEGMENT = re.compile(r"\A[A-Za-z0-9._~-]+\Z")
#: The host grammar a ``skill://`` authority must match to be compared at
#: all: ASCII unreserved characters (either case; folding happens after).
#: Anything else -- whitespace, C0/DEL, sub-delimiters, IP literals,
#: non-ASCII -- is malformed and claimed for refusal.
_AUTHORITY_HOST = re.compile(r"\A[A-Za-z0-9._~-]+\Z")
_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def _ascii_lower(text: str) -> str:
    """Lowercase ASCII letters only: ``str.lower`` folds non-ASCII lookalikes
    too (KELVIN SIGN to ``k``), which no URI parser does."""
    return text.translate(_ASCII_LOWER)


@dataclass(frozen=True)
class SkillsClaim:
    """A URI the first-party reservation claims, before any lookup.

    ``canonical`` is set only when the spelling admission compares -- the raw
    URI, or a wrapper's decoded inner URI -- is an exact canonical first-party
    URI (it may still be unpublished). ``inner`` is that decoded inner URI
    when the claim came from a ``pmcp://resource/`` wrapper.
    """

    malformed: bool
    canonical: bool
    inner: str | None = None

    @property
    def wrapped(self) -> bool:
        return self.inner is not None

    def resource_id(self, uri: str) -> str:
        """The policy ID authorization checks: ``pmcp::`` and the published
        spelling (a wrapper is authorized on what it names)."""
        return f"pmcp::{self.inner if self.inner is not None else uri}"


def _reserved_authority(probe: str) -> tuple[bool, bool] | None:
    """For a normalized probe: ``(claimed, malformed)`` of a ``skill://``
    authority, or ``None`` when the URI is not ``skill://`` at all."""
    colon = probe.find(":")
    if colon <= 0 or _ascii_lower(probe[:colon]) != "skill":
        return None
    rest = probe[colon + 1 :]
    if not rest.startswith("//"):
        return None  # `skill:/pmcp/x`, `skill:pmcp/x`: no authority, ordinary
    after = rest[2:]
    end = _AUTHORITY_END.search(after)
    authority = after if end is None else after[: end.start()]
    boundary_backslash = end is not None and end.group() == "\\"
    if (
        not authority
        or "@" in authority
        or ":" in authority
        or "%" in authority
        or boundary_backslash
        or _AUTHORITY_HOST.fullmatch(authority) is None
    ):
        return True, True
    return _ascii_lower(authority) == FIRST_PARTY_AUTHORITY, False


def is_canonical_first_party(uri: str) -> bool:
    """The exact canonical spelling: ``skill://pmcp/`` then nonempty ASCII
    unreserved segments, none ``.`` or ``..``."""
    if not uri.startswith(FIRST_PARTY_PREFIX):
        return False
    segments = uri[len(FIRST_PARTY_PREFIX) :].split("/")
    return len(segments) >= 2 and all(
        _UNRESERVED_SEGMENT.fullmatch(segment) is not None
        and segment not in (".", "..")
        for segment in segments
    )


def classify_skill_uri(uri: Any) -> SkillsClaim | None:
    """Whether the first-party reservation claims ``uri``, on its raw spelling.

    Removes ASCII tab/LF/CR throughout, trims U+0000-U+0020 at both ends and
    folds the scheme and host to ASCII lowercase for the reservation check
    only; the raw spelling is what admission compares. A ``pmcp://resource/``
    wrapper is classified on its canonically decoded inner URI, and is
    canonical only when the wrapper itself is spelled exactly (lowercase
    prefix, nothing ignored or trimmed). Malformed ``skill://`` authorities
    (empty, userinfo, port, percent, a backslash at the authority boundary,
    or any character outside the ASCII unreserved host grammar) are claimed
    for refusal.
    """
    if not isinstance(uri, str):
        return None
    probe = uri.translate(_IGNORED).strip(_EDGE)
    found = _reserved_authority(probe)
    if found is not None:
        claimed, malformed = found
        if not claimed:
            return None
        return SkillsClaim(
            malformed=malformed,
            canonical=not malformed and is_canonical_first_party(uri),
        )
    inner = decode_qualified_resource_uri(probe)
    if inner is None:
        return None
    _server, inner_uri = inner
    inner_claim = classify_skill_uri(inner_uri)
    if inner_claim is None or inner_claim.wrapped:
        return inner_claim
    wrapper_canonical = uri == probe and uri.startswith(QUALIFIED_RESOURCE_PREFIX)
    return SkillsClaim(
        malformed=inner_claim.malformed,
        canonical=inner_claim.canonical and wrapper_canonical,
        inner=inner_uri,
    )


def is_reserved_server_name(name: str) -> bool:
    """A downstream server name that case-folds to a reserved first-party ID."""
    return isinstance(name, str) and name.casefold() in FIRST_PARTY_IDS


# --- the packaged manifest ----------------------------------------------------

ManifestState = Literal["ready", "pin_mismatch", "version_mismatch", "invalid"]
_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_MIME = re.compile(r"^[a-z0-9][a-z0-9!#$&^_.+-]*/[a-z0-9][a-z0-9!#$&^_.+-]*$")
_PIN = re.compile(r"^[0-9a-f]{64}$")
_MANIFEST_KEYS = frozenset({"schema", "distribution", "version", "skills"})
_ENTRY_KEYS = frozenset({"uri", "frontmatter", "resources", "discoverable"})
_FILE_KEYS = frozenset({"uri", "size", "digest", "mimeType", "representation"})
MANIFEST_SCHEMA = "pmcp.skills.first-party.v1"
MANIFEST_NAME = "manifest.json"
DISTRIBUTION = "pmcp"


#: A package-reader node (``importlib.resources`` Traversable, or a path).
_Node = Traversable


def _child(node: _Node, *parts: str) -> _Node:
    """``node`` joined one segment at a time (Python 3.10's Traversable
    ``joinpath`` takes exactly one)."""
    for part in parts:
        node = node.joinpath(part)
    return node


def packaged_root() -> _Node:
    """The installed ``builtin`` directory, through the package reader."""
    return _child(importlib_resources.files("pmcp.skills"), "builtin")


def installed_version() -> str | None:
    try:
        return importlib.metadata.version(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        return None


@dataclass(frozen=True)
class FileRecord:
    uri: str
    relative: tuple[str, ...]
    size: int
    digest: str
    mime_type: str
    representation: Literal["text", "blob"]


@dataclass
class Entry:
    """One approved static entry. ``withheld`` is the reason it is excluded
    before publication, if any."""

    uri: str
    root: str
    name: str
    frontmatter: dict[str, Any]
    files: dict[str, FileRecord]
    discoverable: bool
    withheld: str | None = None
    #: Every file row was parsed. An entry withheld before that (dynamic,
    #: too many files, an oversize row) owns every URI under its root for
    #: refusal purposes, since its member set is not known.
    members_known: bool = False

    def wire(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "frontmatter": self.frontmatter,
            "resources": [
                {"uri": record.uri, "digest": record.digest, "size": record.size}
                for record in self.files.values()
            ],
        }


def _strict_json(data: bytes) -> Any:
    """Parse a manifest: strict UTF-8, no duplicate keys, no NaN/Infinity."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    def constant(_name: str) -> Any:
        raise ValueError("non-finite number")

    return json.loads(
        data.decode("utf-8"), object_pairs_hook=pairs, parse_constant=constant
    )


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _parse_entry(raw: Any, limits: SkillsLimits) -> Entry | str:
    """One manifest entry, or the reason it cannot be identified at all."""
    if not isinstance(raw, dict) or not isinstance(raw.get("uri"), str):
        return "unsafe_metadata"
    uri = raw["uri"]
    if not is_canonical_first_party(uri) or not uri.endswith("/" + ENTRY_FILE):
        return "unsafe_metadata"
    root = uri[: -len(ENTRY_FILE) - 1]
    directory = root.rsplit("/", 1)[-1]
    frontmatter = raw.get("frontmatter")
    entry = Entry(
        uri=uri,
        root=root,
        name=directory,
        frontmatter=frontmatter if isinstance(frontmatter, dict) else {},
        files={},
        discoverable=raw.get("discoverable", True) is True,
    )
    resources = raw.get("resources")
    if resources == "dynamic" or raw.get("dynamic") is not None:
        entry.withheld = "dynamic_entry"
        return entry
    if set(raw) - _ENTRY_KEYS or not isinstance(raw.get("discoverable", True), bool):
        entry.withheld = "unsafe_metadata"
        return entry
    if not isinstance(resources, list):
        entry.withheld = "dynamic_entry" if resources is None else "unsafe_metadata"
        return entry
    if len(resources) > limits.max_files_per_skill:
        entry.withheld = "budget_exceeded"
        return entry
    total = 0
    for row in resources:
        if not isinstance(row, dict) or set(row) != _FILE_KEYS:
            entry.withheld = (
                "dynamic_entry"
                if isinstance(row, dict) and not {"size", "digest"} <= set(row)
                else "unsafe_metadata"
            )
            return entry
        file_uri, size, digest = row["uri"], row["size"], row["digest"]
        mime, representation = row["mimeType"], row["representation"]
        if (
            not isinstance(file_uri, str)
            or not is_canonical_first_party(file_uri)
            or not file_uri.startswith(root + "/")
            or file_uri in entry.files
            or not _is_int(size)
            or size < 0
            or not isinstance(digest, str)
            or _DIGEST.fullmatch(digest) is None
            or not isinstance(mime, str)
            or _MIME.fullmatch(mime) is None
            or representation not in ("text", "blob")
        ):
            entry.withheld = "unsafe_metadata"
            return entry
        if size > limits.max_file_bytes:
            entry.withheld = "budget_exceeded"
            return entry
        total += size
        entry.files[file_uri] = FileRecord(
            uri=file_uri,
            relative=tuple(file_uri[len(FIRST_PARTY_PREFIX) :].split("/")),
            size=size,
            digest=digest,
            mime_type=mime,
            representation=representation,
        )
    entry.members_known = True
    if total > limits.max_skill_bytes:
        entry.withheld = "budget_exceeded"
        return entry
    head = entry.files.get(uri)
    if (
        head is None
        or head.representation != "text"
        or head.mime_type != ENTRY_MIME_TYPE
    ):
        entry.withheld = "unsafe_metadata"  # missing or misdeclared entry file
        return entry
    if _json_screen(
        frontmatter, limits.max_depth
    ) is not None or not frontmatter_is_admissible(frontmatter, directory):
        entry.withheld = "unsafe_metadata"
        return entry
    return entry


@dataclass
class FirstPartyPackage:
    """The packaged manifest as checked at startup."""

    state: ManifestState
    manifest_sha256: str | None
    entries: dict[str, Entry] = field(default_factory=dict)
    #: file URI -> owning entry URI (approved, non-withheld entries only)
    owners: dict[str, str] = field(default_factory=dict)
    #: Every withheld entry in manifest order, duplicates included, so a
    #: member of any of them reports that entry's reason.
    withheld: list[Entry] = field(default_factory=list)
    catalog_reason: str | None = None


def load_package(
    root: _Node,
    *,
    pin: str | None,
    version: str | None,
    limits: SkillsLimits = DEFAULT_LIMITS,
) -> FirstPartyPackage:
    """Check the manifest pin and the installed distribution/version, then
    validate every static entry. File bodies are not read."""
    node = _child(root, MANIFEST_NAME)
    try:
        with node.open("rb") as handle:
            data = handle.read(limits.max_manifest_bytes + 1)
    except OSError:
        return FirstPartyPackage(state="pin_mismatch", manifest_sha256=None)
    digest = hashlib.sha256(data).hexdigest()
    if pin is None or _PIN.fullmatch(pin) is None or digest != pin:
        return FirstPartyPackage(state="pin_mismatch", manifest_sha256=digest)
    package = FirstPartyPackage(state="invalid", manifest_sha256=digest)
    if len(data) > limits.max_manifest_bytes:
        package.catalog_reason = "budget_exceeded"
        return package
    try:
        manifest = _strict_json(data)
    except (ValueError, UnicodeDecodeError, RecursionError):
        package.catalog_reason = "unsafe_metadata"
        return package
    if (
        not isinstance(manifest, dict)
        or set(manifest) != _MANIFEST_KEYS
        or manifest.get("schema") != MANIFEST_SCHEMA
        or not isinstance(manifest.get("skills"), list)
    ):
        package.catalog_reason = "unsafe_metadata"
        return package
    if (
        manifest.get("distribution") != DISTRIBUTION
        or manifest.get("version") != version
    ):
        return FirstPartyPackage(state="version_mismatch", manifest_sha256=digest)
    skills = manifest["skills"]
    if len(skills) > limits.max_candidates:
        package.catalog_reason = "budget_exceeded"
        return package
    entries: list[Entry] = []
    for raw in skills:
        parsed = _parse_entry(raw, limits)
        if isinstance(parsed, str):
            # An entry whose identity cannot be established cannot be
            # isolated: the catalog's integrity is compromised.
            package.catalog_reason = parsed
            return package
        entries.append(parsed)
    # Duplicate, equal or prefix-nested roots: no entry may claim another's
    # files, so every entry involved is withheld. ``ambiguous_uri`` joins any
    # earlier withholding under the total order (it outranks the row-4
    # reasons an entry can already carry).
    for entry in entries:
        for other in entries:
            if entry is other:
                continue
            if entry.root == other.root or other.root.startswith(entry.root + "/"):
                for party in (entry, other):
                    party.withheld = first_reason(
                        {"ambiguous_uri", party.withheld or "ambiguous_uri"}
                    )
    package.state = "ready"
    for entry in entries:
        if entry.withheld is not None:
            package.withheld.append(entry)
        if entry.uri in package.entries:
            continue  # a duplicate is withheld above; keep the first record
        package.entries[entry.uri] = entry
        if entry.withheld is None:
            for file_uri in entry.files:
                package.owners[file_uri] = entry.uri
    return package


def packaged_manifest_sha256(root: _Node | None = None) -> str:
    """SHA-256 of the installed manifest bytes: the value an operator pins
    after reviewing the packaged content."""
    node = _child(root or packaged_root(), MANIFEST_NAME)
    with node.open("rb") as handle:
        return hashlib.sha256(handle.read()).hexdigest()


# --- exact-byte verification --------------------------------------------------


@dataclass(frozen=True)
class VerifiedFile:
    uri: str
    mime_type: str
    text: str | None
    blob: str | None


def _read_bounded(root: _Node, record: FileRecord, limit: int) -> bytes:
    node = _child(root, *record.relative)
    try:
        if not node.is_file():
            raise SkillsRefusal("unavailable")
        with node.open("rb") as handle:
            return bytes(handle.read(limit + 1))
    except OSError:
        raise SkillsRefusal("unavailable") from None


class ScanBudget:
    """The cumulative registered-secret scan work one read or one list/get
    evaluation may charge (contract, Manifest and read decisions 5). Every
    scan in the evaluation draws from it; it is never refilled."""

    def __init__(self, limit: int) -> None:
        self.remaining = limit


def _scan_job(
    payloads: list[bytes], limits: SkillsLimits, budget: ScanBudget
) -> Callable[[threading.Event], str | None]:
    def job(cancel: threading.Event) -> str | None:
        scan = secret_registry.scan_registered_bytes(
            payloads,
            work_limit=budget.remaining,
            max_forms=limits.max_secret_forms,
            max_form_bytes=limits.max_secret_form_bytes,
            cancel=cancel,
        )
        budget.remaining = max(0, budget.remaining - scan.work_charged)
        if scan.verdict == secret_registry.SCAN_CLEAN:
            return None
        if scan.verdict == secret_registry.SCAN_MATCH:
            return "secret_match"
        if scan.verdict == secret_registry.SCAN_LIMIT:
            return "budget_exceeded"
        return "unavailable"

    return job


def _drifted(raw: bytes, record: FileRecord) -> bool:
    """The bytes differ from the approved record in size or digest."""
    return (
        len(raw) != record.size
        or "sha256:" + hashlib.sha256(raw).hexdigest() != record.digest
    )


def admit_blob(blob: str, limits: SkillsLimits) -> bytes:
    """Admit canonical padded standard base64: the encoded bound first (an
    oversize blob is never decoded), then strict decoding with a round trip,
    then the decoded bound."""
    if len(blob) > limits.max_blob_encoded_bytes:
        raise SkillsRefusal("budget_exceeded")
    if not blob.isascii() or len(blob) % 4:
        raise SkillsRefusal("invalid_content")
    try:
        decoded = base64.b64decode(blob, validate=True)
    except (binascii.Error, ValueError):
        raise SkillsRefusal("invalid_content") from None
    if base64.b64encode(decoded).decode("ascii") != blob:
        raise SkillsRefusal("invalid_content")
    if len(decoded) > limits.max_file_bytes:
        raise SkillsRefusal("budget_exceeded")
    return decoded


async def verify_file(
    root: _Node,
    entry: Entry,
    record: FileRecord,
    limits: SkillsLimits,
    budget: ScanBudget | None = None,
) -> VerifiedFile:
    """Read ``record`` within bounds and verify it exactly, or refuse.

    Bounds come first (an oversize file is never decoded); then the
    representation (strict UTF-8 text, or the raw bytes as canonical padded
    base64); then, among the detections, the contract's order picks one:
    ``unsafe_metadata`` (entry frontmatter that does not load or is not
    admissible), ``secret_match``, ``size_mismatch``, ``digest_mismatch``,
    ``frontmatter_mismatch``. Nothing is normalized or rewritten.

    The scan covers the bytes and the read result's metadata (published URI
    and approved MIME type) and draws from ``budget``, the read's shared
    budget. A refusal whose detections show changed content carries
    ``drift`` whatever reason wins, including the refusals decided before
    verification (a file grown past the bound, text no longer UTF-8).
    """
    if budget is None:
        budget = ScanBudget(limits.scan_work_bytes)
    raw = _read_bounded(root, record, limits.max_file_bytes)
    if len(raw) > limits.max_file_bytes:
        # The approved size is within the bound, so this is a size change.
        raise SkillsRefusal("budget_exceeded", drift=True)
    text: str | None = None
    blob: str | None = None
    payloads: list[bytes]
    if record.representation == "text":
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            raise SkillsRefusal(
                "invalid_content", drift=_drifted(raw, record)
            ) from None
        payloads = [raw]
    else:
        encoded = base64.b64encode(raw)
        blob = encoded.decode("ascii")
        try:
            admit_blob(blob, limits)
        except SkillsRefusal as refusal:
            raise SkillsRefusal(refusal.reason, drift=_drifted(raw, record)) from None
        payloads = [encoded, raw]
    payloads += [record.uri.encode("utf-8"), record.mime_type.encode("utf-8")]
    detected: set[str] = set()
    parsed: Any = None
    if record.uri == entry.uri:
        assert text is not None
        try:
            parsed = await _parse_entry_frontmatter(text, limits)
        except SkillsRefusal as refusal:
            raise SkillsRefusal(refusal.reason, drift=_drifted(raw, record)) from None
        except UnsafeYaml:
            detected.add("unsafe_metadata")
        else:
            if _json_screen(parsed, limits.max_depth) is not None or not (
                frontmatter_is_admissible(parsed, entry.name)
            ):
                detected.add("unsafe_metadata")
    scanned = await secret_registry.run_scan_job(_scan_job(payloads, limits, budget))
    if scanned is not None:
        detected.add(scanned)
    if len(raw) != record.size:
        detected.add("size_mismatch")
    if "sha256:" + hashlib.sha256(raw).hexdigest() != record.digest:
        detected.add("digest_mismatch")
    if (
        record.uri == entry.uri
        and "unsafe_metadata" not in detected
        and not json_equal(parsed, entry.frontmatter)
    ):
        detected.add("frontmatter_mismatch")
    reason = first_reason(detected)
    if reason is not None:
        raise SkillsRefusal(reason, drift=bool(detected & _LATCHING_REASONS))
    return VerifiedFile(
        uri=record.uri, mime_type=record.mime_type, text=text, blob=blob
    )


# --- the route ----------------------------------------------------------------

RouteStatus = Literal["published", "disabled_sdk", "not_installed"]

#: The SDK registration and declaration facilities S0 needs. Removing any
#: one disables the route whole.
REQUIRED_SDK_FACILITIES: tuple[str, ...] = (
    "add_request_handler",
    "extensions",
    "server/discover",
)


DISCOVER_METHOD = "server/discover"


def _declaring(handler: Callable[[Any, Any], Any]) -> Callable[[Any, Any], Any]:
    """``server/discover`` that adds the Skills declaration on the qualified
    route and leaves every other route's result unchanged."""

    async def discover(ctx: Any, params: Any) -> Any:
        result = await handler(ctx, params)
        if not is_qualified_route(ctx):
            return result
        # Rebuild through validation rather than ``model_copy(update=...)``,
        # which would skip it (tests/test_task_units.py guards that pattern).
        dumped = result.model_dump(by_alias=True, exclude_unset=True)
        capabilities = dict(dumped.get("capabilities") or {})
        extensions = dict(capabilities.get("extensions") or {})
        extensions[SKILLS_EXTENSION] = {}
        capabilities["extensions"] = extensions
        dumped["capabilities"] = capabilities
        return type(result).model_validate(dumped)

    return discover


def missing_sdk_facility(server: Any) -> str | None:
    """The first required facility ``server`` lacks, or ``None``."""
    if not callable(getattr(server, "add_request_handler", None)):
        return "add_request_handler"
    if not isinstance(getattr(server, "extensions", None), dict):
        return "extensions"
    get_handler = getattr(server, "get_request_handler", None)
    if not callable(get_handler) or get_handler("server/discover") is None:
        return "server/discover"
    return None


def is_qualified_route(ctx: Any) -> bool:
    """Modern streamable HTTP at the qualified revision. Legacy sessions,
    stdio and any other revision are unqualified.

    Both halves are needed: the SDK's stream runner (stdio) also serves the
    modern era when a client opens with a ``2026-07-28`` envelope, and there
    ``ctx.request`` (the HTTP request) is ``None``.
    """
    return (
        getattr(ctx, "protocol_version", None) == QUALIFIED_PROTOCOL_VERSION
        and getattr(ctx, "request", None) is not None
    )


def _params_model() -> tuple[type[Any], type[Any]]:
    from mcp.types import RequestParams
    from pydantic import ConfigDict

    class SkillsListParams(RequestParams):
        model_config = ConfigDict(extra="allow")
        cursor: Any = None

    class SkillsGetParams(RequestParams):
        model_config = ConfigDict(extra="allow")
        uri: Any = None

    return SkillsListParams, SkillsGetParams


@dataclass(frozen=True)
class SkillsStatus:
    """Typed S0 status for diagnostics: no URI, content or value.

    ``not_installed`` until the gateway builds its SDK server and installs
    the route; ``disabled_sdk`` names the missing facility.
    """

    status: RouteStatus
    manifest: ManifestState
    missing_facility: str | None = None


#: How many times one list evaluation may be overtaken by an invalidation
#: before the list is refused rather than chased.
_MAX_EVALUATIONS = 3


class FirstPartyRoute:
    """The S0 upstream route for one gateway process and host entry.

    Built only when the operator switch is on. ``install`` publishes the
    handlers, reservation and declaration together, or none of them when an
    SDK facility is missing. Decisions are in-memory and scoped to this
    object's lifetime; the approval latch is cleared only by a restart.
    """

    def __init__(
        self,
        *,
        pin: str | None,
        is_resource_allowed: Callable[[str], bool],
        require_audit: Callable[[], None],
        record: Callable[[str, str, str | None], None] | None = None,
        root: _Node | None = None,
        version: str | None = None,
        limits: SkillsLimits | None = None,
    ) -> None:
        self._root = root if root is not None else packaged_root()
        self._limits = limits if limits is not None else DEFAULT_LIMITS
        self._is_resource_allowed = is_resource_allowed
        self._require_audit = require_audit
        self._record = record
        self.held = load_package(
            self._root,
            pin=pin,
            version=version if version is not None else installed_version(),
            limits=self._limits,
        )
        self._latched: set[str] = set()
        #: Bumped by every invalidation, so an evaluation that started
        #: before one does not publish what it computed.
        self._generation = 0
        self._published = False
        self._missing: str | None = None

    # -- status ----------------------------------------------------------

    @property
    def published(self) -> bool:
        """Handlers, reservation and declaration are live."""
        return self._published

    def status(self) -> SkillsStatus:
        status: RouteStatus
        if self._published:
            status = "published"
        elif self._missing is not None:
            status = "disabled_sdk"
        else:
            status = "not_installed"
        return SkillsStatus(
            status=status, manifest=self.held.state, missing_facility=self._missing
        )

    # -- installation ----------------------------------------------------

    def install(
        self, server: Any, wrap: Callable[[Any], Any] = lambda handler: handler
    ) -> bool:
        missing = missing_sdk_facility(server)
        if missing is not None:
            self._missing = missing
            self._published = False
            logger.warning(
                "Skills route disabled: the MCP SDK lacks a required facility (%s)",
                missing,
            )
            return False
        list_params, get_params = _params_model()
        discover = server.get_request_handler(DISCOVER_METHOD)
        server.add_request_handler(
            SKILLS_LIST_METHOD, list_params, wrap(self.handle_list)
        )
        server.add_request_handler(SKILLS_GET_METHOD, get_params, wrap(self.handle_get))
        # Not ``server.extensions``: that map is process-wide and every era
        # and transport reads it. The declaration is added per request, on
        # the qualified route only.
        server.add_request_handler(
            DISCOVER_METHOD, discover.params_type, _declaring(discover.handler)
        )
        self._published = True
        logger.info("Skills first-party route published (manifest %s)", self.held.state)
        return True

    # -- shared steps ----------------------------------------------------

    def _note(self, operation: str, outcome: str, reason: str | None) -> None:
        if self._record is None:
            return
        try:
            self._record(operation, outcome, reason)
        except Exception:
            raise SkillsRefusal("unavailable") from None

    def _admit_request(self, ctx: Any, resource_id: str | None) -> None:
        """Route, authorization, then required availability -- before any
        entry state is disclosed."""
        if not is_qualified_route(ctx):
            raise SkillsRefusal("unqualified_route")
        if resource_id is not None and not self._is_resource_allowed(resource_id):
            raise SkillsRefusal("access_denied")
        try:
            self._require_audit()
        except Exception:
            raise SkillsRefusal("unavailable") from None

    def _refuse(self, operation: str, reason: str) -> Any:
        try:
            self._note(operation, "refused", reason)
        except SkillsRefusal:
            pass  # the audit sink is gone; the refusal stands
        return refusal_error(reason)

    def _latch(self, entry_uri: str) -> None:
        """Invalidate ``entry_uri``'s approval until restart, and every
        evaluation in flight."""
        self._latched.add(entry_uri)
        self._generation += 1

    def _latched_owner(self, uri: str) -> bool:
        """``uri`` is an entry or member whose owning entry is latched."""
        owner = self.held.owners.get(uri, uri)
        return owner in self._latched

    def _budget(self) -> ScanBudget:
        return ScanBudget(self._limits.scan_work_bytes)

    async def _screen_entry(
        self, entry: Entry, budget: ScanBudget
    ) -> tuple[dict[str, Any] | None, str | None]:
        """The wire form of ``entry`` once it passes every entry check.

        ``secret_match``, ``unsafe_metadata`` and the entry JSON bound
        withhold this entry alone. A scan stopped by the shared budget or
        unable to complete raises: the whole operation is refused.
        """
        if entry.withheld is not None:
            return None, entry.withheld
        if entry.uri in self._latched:
            return None, "approval_changed"
        wire = entry.wire()
        if _json_screen(wire, self._limits.max_depth) is not None:
            return None, "unsafe_metadata"
        encoded = json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode(
            "utf-8"
        )
        if len(encoded) > self._limits.max_entry_json_bytes:
            return None, "budget_exceeded"
        scanned = await secret_registry.run_scan_job(
            _scan_job([encoded], self._limits, budget)
        )
        if scanned is None:
            return wire, None
        if scanned == "secret_match":
            return None, scanned
        raise SkillsRefusal(scanned)

    async def _listed_entries(self) -> list[tuple[Entry, dict[str, Any]]]:
        """Admitted, discoverable, authorized entries, from one evaluation
        under one shared scan budget. A catalog failure that cannot be
        isolated, or an incomplete or over-budget scan, refuses the whole
        list. An evaluation overtaken by an invalidation is discarded and
        run again; one overtaken every time is refused."""
        held = self.held
        if held.state in ("pin_mismatch", "version_mismatch"):
            return []
        if held.catalog_reason is not None:
            raise SkillsRefusal(held.catalog_reason)
        for _attempt in range(_MAX_EVALUATIONS):
            generation = self._generation
            budget = self._budget()
            listed: list[tuple[Entry, dict[str, Any]]] = []
            for entry in held.entries.values():
                if not entry.discoverable:
                    continue
                if not self._is_resource_allowed(f"pmcp::{entry.uri}"):
                    continue
                wire, reason = await self._screen_entry(entry, budget)
                if wire is None:
                    logger.info("Skills entry withheld from listing: %s", reason)
                    continue
                listed.append((entry, wire))
            if generation == self._generation:
                return listed
        raise SkillsRefusal("unavailable")

    # -- skills/list -----------------------------------------------------

    async def handle_list(self, ctx: Any, params: Any) -> dict[str, Any]:
        try:
            self._admit_request(ctx, None)
            raw = ctx.params if isinstance(ctx.params, Mapping) else {}
            if "cursor" in raw:
                raise SkillsRefusal("invalid_cursor")
            skills = [wire for _entry, wire in await self._listed_entries()]
            result = {
                "resultType": "complete",
                "skills": skills,
                "ttlMs": 0,
                "cacheScope": "private",
            }
            page = json.dumps(result, ensure_ascii=False, separators=(",", ":"))
            if len(page.encode("utf-8")) > self._limits.max_page_bytes:
                raise SkillsRefusal("budget_exceeded")
            self._note(SKILLS_LIST_METHOD, "allowed", None)
            return result
        except SkillsRefusal as refusal:
            raise self._refuse(SKILLS_LIST_METHOD, refusal.reason) from None
        except Exception:
            # An internal fault keeps the base error: no reason, no text.
            logger.warning("Skills request failed internally")
            raise internal_error() from None

    # -- skills/get ------------------------------------------------------

    async def handle_get(self, ctx: Any, params: Any) -> dict[str, Any]:
        try:
            uri = getattr(params, "uri", None)
            claim = classify_skill_uri(uri)
            self._admit_request(
                ctx, claim.resource_id(str(uri)) if claim is not None else None
            )
            if not isinstance(uri, str):
                raise SkillsRefusal("invalid_content")
            if claim is not None and not claim.canonical:
                raise SkillsRefusal("invalid_content")
            held = self.held
            # approval_changed outranks the alias refusal below.
            if claim is not None and held.state in (
                "pin_mismatch",
                "version_mismatch",
            ):
                raise SkillsRefusal("approval_changed")
            if claim is not None and claim.wrapped:
                if claim.inner is not None and self._latched_owner(claim.inner):
                    raise SkillsRefusal("approval_changed")
                raise SkillsRefusal("not_a_skill")  # an alias names no entry
            if claim is not None and held.catalog_reason is not None:
                raise SkillsRefusal(held.catalog_reason)
            entry = held.entries.get(uri) if claim is not None else None
            if entry is not None and entry.uri in self._latched:
                raise SkillsRefusal("approval_changed")
            if entry is None:
                raise SkillsRefusal("not_a_skill")
            wire, reason = await self._screen_entry(entry, self._budget())
            if wire is None:
                raise SkillsRefusal(reason or "unavailable")
            # Invalidated while this evaluation ran: never publish it.
            if entry.uri in self._latched:
                raise SkillsRefusal("approval_changed")
            self._note(SKILLS_GET_METHOD, "allowed", None)
            return {
                "resultType": "complete",
                "skill": wire,
                "ttlMs": 0,
                "cacheScope": "private",
            }
        except SkillsRefusal as refusal:
            raise self._refuse(SKILLS_GET_METHOD, refusal.reason) from None
        except Exception:
            # An internal fault keeps the base error: no reason, no text.
            logger.warning("Skills request failed internally")
            raise internal_error() from None

    # -- resources/read --------------------------------------------------

    def claim(self, uri: Any) -> SkillsClaim | None:
        """The reservation, live only while the route is published."""
        if not self._published:
            return None
        return classify_skill_uri(uri)

    async def read(self, ctx: Any, uri: str, claim: SkillsClaim) -> VerifiedFile:
        """A claimed read: refused, or one verified item under its published
        URI. Never retried through ordinary resource routing."""
        operation = "resources/read"
        try:
            self._admit_request(ctx, claim.resource_id(uri))
            if not claim.canonical:
                raise SkillsRefusal("invalid_content")
            held = self.held
            # approval_changed outranks the alias refusal below.
            if held.state in ("pin_mismatch", "version_mismatch"):
                raise SkillsRefusal("approval_changed")
            if claim.wrapped:
                if claim.inner is not None and self._latched_owner(claim.inner):
                    raise SkillsRefusal("approval_changed")
                # A wrapper cannot select a first-party file: only the exact
                # published URI is served.
                raise SkillsRefusal("unlisted_file")
            if held.catalog_reason is not None:
                raise SkillsRefusal(held.catalog_reason)
            owner_uri = held.owners.get(uri)
            if owner_uri is None:
                withheld = self._withheld_owner(uri)
                raise SkillsRefusal(withheld or "unlisted_file")
            entry = held.entries[owner_uri]
            if owner_uri in self._latched:
                raise SkillsRefusal("approval_changed")
            # The owning entry is screened exactly as get screens it, under
            # the read's one scan budget, before any member byte is served.
            budget = self._budget()
            wire, reason = await self._screen_entry(entry, budget)
            if wire is None:
                raise SkillsRefusal(reason or "unavailable")
            try:
                verified = await verify_file(
                    self._root, entry, entry.files[uri], self._limits, budget
                )
            except SkillsRefusal as refusal:
                if refusal.drift:
                    self._latch(owner_uri)
                raise
            # Invalidated while this read ran: never serve it.
            if owner_uri in self._latched:
                raise SkillsRefusal("approval_changed")
            self._note(operation, "allowed", None)
            return verified
        except SkillsRefusal as refusal:
            raise self._refuse(operation, refusal.reason) from None
        except Exception:
            # An internal fault keeps the base error: no reason, no text.
            logger.warning("Skills request failed internally")
            raise internal_error() from None

    def _withheld_owner(self, uri: str) -> str | None:
        """The withholding reason of the approved-but-withheld entries that
        own ``uri`` (duplicates included), so a member of a known entry gets
        that entry's refusal rather than ``unlisted_file``. An entry withheld
        before its member set was parsed owns every URI under its root."""
        reasons = {
            entry.withheld
            for entry in self.held.withheld
            if entry.withheld is not None
            and (
                uri in entry.files
                or (not entry.members_known and uri.startswith(entry.root + "/"))
            )
        }
        return first_reason(reasons)

    # -- resources/list --------------------------------------------------

    async def inventory(self, ctx: Any) -> list[dict[str, Any]]:
        """Inventory rows for authorized files of admitted, discoverable
        entries -- on the qualified route only."""
        if not self._published or not is_qualified_route(ctx):
            return []
        try:
            entries = await self._listed_entries()
        except SkillsRefusal:
            return []
        rows: list[dict[str, Any]] = []
        for entry, _wire in entries:
            for record in entry.files.values():
                if not self._is_resource_allowed(f"pmcp::{record.uri}"):
                    continue
                is_head = record.uri == entry.uri
                rows.append(
                    {
                        "uri": record.uri,
                        "name": entry.frontmatter["name"]
                        if is_head
                        else record.relative[-1],
                        "description": entry.frontmatter["description"]
                        if is_head
                        else None,
                        "mime_type": record.mime_type,
                        "size": record.size,
                    }
                )
        return rows

    def suppresses_downstream(self, uri: Any) -> bool:
        """A downstream inventory row imitating the reserved authority, bare
        or wrapped, or a malformed skill authority."""
        return self.claim(uri) is not None


def _main() -> None:  # pragma: no cover - operator convenience
    print(packaged_manifest_sha256())


if __name__ == "__main__":  # pragma: no cover
    _main()
