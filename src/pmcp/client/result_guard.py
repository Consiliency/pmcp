"""Fail closed on unsupported protocol results without retaining their values."""

from dataclasses import dataclass
from typing import Any, Literal

from pmcp.types import GuardReason as GuardReason

SUPPORTED_PROTOCOL_VERSIONS = (
    "2025-11-25",
    "2025-06-18",
    "2025-03-26",
    "2024-11-05",
)
FILES_META_KEY: Literal["io.modelcontextprotocol/files"] = (
    "io.modelcontextprotocol/files"
)
GuardMethod = Literal[
    "tools/call",
    "resources/read",
    "prompts/get",
    "tasks/result",
    "tasks/get",
    "tasks/list",
    "tasks/cancel",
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


def sanitize_files_metadata(value: Any) -> tuple[Any, int]:
    """Copy protocol containers, dropping the disabled Files extension as a key.

    Text remains opaque. Every other metadata entry and value is preserved,
    except nesting beyond 200 levels, replaced by the same fail-closed marker
    as ``redact_registered_in``. Discarded subtrees are not traversed or counted.
    """
    return _sanitize_files_metadata(value, 0)


def _sanitize_files_metadata(value: Any, depth: int) -> tuple[Any, int]:
    if depth > 200:
        return "[REDACTED]", 0
    count = 0
    if isinstance(value, dict):
        clean = {}
        for key, item in value.items():
            if key == "_meta" and isinstance(item, dict) and FILES_META_KEY in item:
                item = {k: v for k, v in item.items() if k != FILES_META_KEY}
                count += 1
            clean[key], dropped = _sanitize_files_metadata(item, depth + 1)
            count += dropped
        return clean, count
    if isinstance(value, list):
        clean_list = []
        for item in value:
            cleaned, dropped = _sanitize_files_metadata(item, depth + 1)
            clean_list.append(cleaned)
            count += dropped
        return clean_list, count
    return value, 0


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
