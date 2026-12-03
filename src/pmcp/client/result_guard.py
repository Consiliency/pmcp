"""Fail closed on unsupported protocol results without retaining their values."""

from dataclasses import dataclass
from typing import Any, Literal

from pmcp.types import FILES_META_KEY as FILES_META_KEY
from pmcp.types import GuardReason as GuardReason

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
GuardMethod = Literal[
    "tools/call",
    "resources/read",
    "prompts/get",
    "tasks/result",
    "tasks/get",
    "tasks/list",
    "tasks/cancel",
    # The modern adapter's discovery and listings (v14 MODERN M1): their
    # Files-key drops are observed too.
    "server/discover",
    "tools/list",
    "resources/list",
    "prompts/list",
]


class UnsupportedProtocolVersion(Exception):
    """A terminal negotiation refusal; no peer-controlled values are retained."""

    def __init__(self) -> None:
        super().__init__(
            "UnsupportedProtocolVersion: downstream protocol is unsupported"
        )


class UnsupportedResult(Exception):
    """A result cannot be completed by this gateway; never replay its request."""

    def __init__(self, reason: GuardReason) -> None:
        self.reason = reason
        super().__init__(f"UnsupportedResult: {reason}")


@dataclass(frozen=True)
class ResultGuardObservation:
    method: GuardMethod
    protocol_version: str | None
    dropped_meta_count: int
    server_name: str | None = None
    result_guard_reason: GuardReason | None = None
    dropped_meta_key: Literal["io.modelcontextprotocol/files"] | None = None


#: Containers nested deeper than this are not walked (the bound of
#: ``redact_registered_in``).
_MAX_WALK_DEPTH = 200


def sanitize_files_metadata(value: Any) -> tuple[Any, int]:
    """Copy protocol containers, dropping the disabled Files extension as a key.

    The one Files-key sanitizer: downstream results, task payloads and
    ``resources/list`` entries all pass through it. Returns the sanitized copy
    and the number of metadata entries it dropped; ``value`` is not modified.

    Mappings and lists are walked; text remains opaque and is never parsed as
    JSON. The whole ``_meta["io.modelcontextprotocol/files"]`` entry is
    removed, not its individual transfer values. Every other entry of a
    ``_meta`` mapping is forwarded exactly as given or withheld whole, never
    rewritten: a host reads metadata as a capability, so a changed value must
    not stand in for the real one. An entry is withheld, and counted once
    (whatever was dropped inside it is not counted again), when

    - a ``_meta`` mapping at any level below it held a Files entry, or
      withheld an entry of its own; or
    - it holds nesting beyond 200 levels, which is never walked and never
      forwarded unread.

    A ``_meta`` mapping that is not itself inside a ``_meta`` entry (a
    result's, a content item's, one under ``annotations``) keeps its place and
    its other entries. Outside ``_meta``, nesting beyond 200 levels is
    replaced by the same marker as ``redact_registered_in``, and is not
    counted.
    """
    counts = [0, 0]  # metadata entries dropped; subtrees cut at the bound
    return _sanitize_files_metadata(value, 0, counts, False), counts[0]


def _sanitize_files_metadata(
    value: Any, depth: int, counts: list[int], is_meta: bool
) -> Any:
    """``is_meta``: ``value`` is the mapping under a ``_meta`` key, so each of
    its entries is forwarded whole or not at all. One frame per level."""
    if depth > _MAX_WALK_DEPTH:
        counts[1] += 1
        return "[REDACTED]"
    if isinstance(value, dict):
        clean: dict[Any, Any] = {}
        for key, item in value.items():
            if is_meta and key == FILES_META_KEY:
                counts[0] += 1
                continue
            dropped_before, cut_before = counts
            cleaned = _sanitize_files_metadata(
                item, depth + 1, counts, key == "_meta" and isinstance(item, dict)
            )
            if is_meta and (counts[0] != dropped_before or counts[1] != cut_before):
                # A `_meta` mapping under this entry lost an entry, or
                # something under it was past the bound: `cleaned` is not the
                # value the server sent. The entry is one drop, however many
                # were made inside it.
                counts[0] = dropped_before + 1
                continue
            clean[key] = cleaned
        return clean
    if isinstance(value, list):
        clean_list: list[Any] = []
        for item in value:
            clean_list.append(_sanitize_files_metadata(item, depth + 1, counts, False))
        return clean_list
    return value


def require_complete_result(
    result: Any,
    *,
    method: GuardMethod,
    protocol_version: str | None,
    task_requested: bool = False,
    task_supported: bool = False,
) -> Any:
    """Sanitize disabled Files metadata, then require a complete result."""
    result, _ = sanitize_files_metadata(result)
    return _classify_complete_result(
        result,
        method=method,
        protocol_version=protocol_version,
        task_requested=task_requested,
        task_supported=task_supported,
    )


def _classify_complete_result(
    result: Any,
    *,
    method: GuardMethod,
    protocol_version: str | None,
    task_requested: bool = False,
    task_supported: bool = False,
) -> Any:
    """Classify the protocol envelope, leaving ordinary legacy data opaque."""
    if protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
        raise UnsupportedResult("unsupported_protocol")
    if not isinstance(result, dict):
        return result
    if (
        "requestState" in result
        or "inputRequests" in result
        or result.get("resultType")
        in (
            "input_required",
            "upload_required",
        )
    ):
        raise UnsupportedResult("interaction_required")
    if "resultType" not in result:
        if (
            task_requested
            and not task_supported
            and any(key in result for key in ("task", "taskId", "task_id"))
        ):
            raise UnsupportedResult("unsupported_task")
        return result
    tag = result["resultType"]
    if tag == "complete":
        if task_requested and any(
            key in result for key in ("task", "taskId", "task_id")
        ):
            raise UnsupportedResult("unsupported_task")
        return result
    if tag == "task":
        # This discriminator belongs to the modern tasks extension. Legacy
        # requested tasks have no tag and keep their existing parser below.
        raise UnsupportedResult("unsupported_task")
    raise UnsupportedResult("unknown_result_type")
