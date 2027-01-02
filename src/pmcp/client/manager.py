"""MCP Client Manager - Manages connections to downstream MCP servers."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack, ExitStack, contextmanager, suppress
import functools
import hmac
import itertools
import json
import logging
import os
from pathlib import Path
import random
import re
from secrets import randbelow
import signal
import string
import time
from collections import OrderedDict, deque
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field
from types import ModuleType
from typing import Any, Iterator, Literal, NamedTuple, TypeVar

import httpx2
import mcp.types as mcp_types
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import SessionMessage
from pydantic import ValidationError

from pmcp import child_output as _child_output
from pmcp.child_output import (
    abandon_pending_spawns,
    spawn_owned,
    detached,
    kill_process_tree_now,
    leader_reserved,
    observe_group,
    process_groups_supported,
    release,
    signal_retained_group,
    trust_group,
    watch_group,
)
from pmcp.argument_errors import (
    answer_for_non_object_result,
    describe_value,
    exception_text,
    jsonrpc_envelope_problem,
    safe_traceback_text,
    install_log_scrubber,
)
import pmcp
from pmcp.client.request_handles import next_request_handle
from pmcp.client.result_guard import (
    FILES_META_KEY,
    SUPPORTED_PROTOCOL_VERSIONS,
    GuardMethod,
    ResultGuardObservation,
    UnsupportedProtocolVersion,
    UnsupportedResult,
    _classify_complete_result,
    sanitize_files_metadata,
)
from pmcp.auth import parse_url_elicitation_error, sanitize_auth_diagnostic
from pmcp.config.loader import (
    failed_start_hint,
    inherited_keys_left_out,
    make_tool_id,
    only_for_npx,
    report_failed_start,
    withheld_at_start,
)
from pmcp.credential_state import (
    CONFIG_CHANGED,
    OUTPUT_INVALID,
    REASONS,
    CredentialUnavailableError,
    with_next_step,
)
from pmcp.env_store import (
    bind_project_root,
    credential_value,
    sanitized_subprocess_env,
)
from pmcp.errors import StdioLineLimitExceeded
from pmcp import auth_check as _auth_check
from pmcp import secret_refs as _secret_refs
from pmcp.secret_refs import SpawnSecrets
from pmcp.secret_registry import (
    redact_registered,
    redact_registered_in,
    register_secret_value,
)
from pmcp.manifest.installer import (
    MissingApiKeyError,
    _operator_safe,
    _render_install_argv,
    spawn_argv,
)
from pmcp.npx_start import NpxStartError, npx_directory
from pmcp.parsing import load_json
from pmcp.remote_auth import (
    MissingRemoteHeaderAuthError,
    build_remote_header_env_lookup,
    collect_remote_header_env_vars,
    resolve_remote_headers,
)
from pmcp.client.sse_limits import (
    LIMIT_KEYWORD,
    SseEventLimitExceeded,
    SseLimitSettingError,
    enforcement_report,
    is_overflow_error_frame,
    is_overflow_exception,
    sent_error_members,
    sse_limit_bytes,
    streamable_limit_kwargs,
)
from pmcp.prompt_content import admit_prompt_result, redact_prompt_result
from pmcp.resource_routing import (
    ResolvedResource,
    ResourceReadRefused,
    UnknownResource,
    admit_resource_contents,
    has_utf8_encoding,
    redact_resource_result,
    with_safe_meta,
)
from pmcp.client.task_registry import (
    TERMINAL_TASK_STATUSES,
    TaskCustody,
    TaskRegistry,
    task_is_terminal,
)
from pmcp.client.modern_partitions import (
    OWNER,
    Principal,
    RequestLocal,
    Unauthenticated,
    current_principal,
    pin_partition,
    pinned_partition,
)
from pmcp.client.modern_adapter import (
    DEFAULT_LIMITS as MODERN_DEFAULT_LIMITS,
    AdapterLimits,
    AdapterRefused,
    ModernAdapter,
    ModernCatalog,
    ModernDescriptor,
    ModernInternalError,
    ModernPeerError,
)
from pmcp.subscriptions import CatalogEventSink
from pmcp.validation import normalized_executable_name
from pmcp.types import (
    LocalMcpServerConfig,
    ModernPeerConfig,
    UNUSABLE_TASK_VALUE,
    task_duration_from_wire,
    task_hint_is_usable,
    task_seconds_to_wire,
    McpTaskInfo,
    McpTaskRecord,
    PromptArgumentInfo,
    PromptInfo,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    RequestState,
    ResourceInfo,
    RiskHint,
    ServerStatus,
    ServerStatusEnum,
    StartupPhase,
    TaskMetadataInput,
    TaskSupportMode,
    ToolInfo,
    TraceContextInfo,
)
from pmcp.waits import bounded_wait

resource_module: ModuleType | None

try:
    import resource as resource_module

    HAS_RESOURCE = True
except ImportError:
    resource_module = None
    HAS_RESOURCE = False

logger = logging.getLogger(__name__)
# The SDK logs rejected frames with a traceback (Consiliency/pmcp#297); every
# record is scrubbed at creation (`install_log_scrubber`).
install_log_scrubber()


def _lazy_log_name(config: ResolvedServerConfig) -> str:
    """A lazily registered server's name in a log line (Consiliency/pmcp#342).

    A manifest-derived server is named only if pmcp ships that name; an
    overlay key may be anything an operator pasted. A ``.mcp.json`` entry is
    the operator's own config and is named as before.
    """
    from pmcp.manifest.loader import entry_log_name

    return entry_log_name(
        config.name, manifest_derived=getattr(config, "source", None) == "manifest"
    )


#: Executables that fetch and run the package they are given at spawn time,
#: by NORMALIZED name (`normalized_executable_name`), so ``UVX.EXE``,
#: ``pnpx.cmd`` and ``C:\\tools\\npx.cmd`` are runners without being listed.
_PACKAGE_RUNNER_EXECUTABLES = frozenset({"npx", "uvx", "pnpx", "bunx"})

# --- exception-group flattening ------------------------------------------------

# How many leaf exceptions to name before summarising the rest. A TaskGroup
# failure carries one cause in practice; the cap exists so a pathological group
# cannot push the useful part past `sanitize_auth_diagnostic`'s truncation.
_MAX_DESCRIBED_LEAVES = 5
_MAX_GROUP_DEPTH = 10


def _iter_leaf_exceptions(
    exc: BaseException, _depth: int = 0
) -> Iterator[BaseException]:
    """Yield the concrete exceptions inside an exception group, recursively.

    An unrelated class that merely has an `exceptions` attribute is no group.
    """
    if _depth < _MAX_GROUP_DEPTH and isinstance(exc, BaseExceptionGroup):
        for item in exc.exceptions:
            yield from _iter_leaf_exceptions(item, _depth + 1)
    else:
        yield exc


def describe_exception(exc: BaseException) -> str:
    """Render an exception for a log line, naming the cause inside a group.

    `str(ExceptionGroup)` is `"unhandled errors in a TaskGroup (1 sub-exception)"`
    -- it names neither the type nor the message of the thing that actually
    failed. Every remote-transport path in this class runs inside an anyio task
    group, so that string is what these call sites logged for *any* failure, and
    a week of CI hangs (Consiliency/pmcp#200) produced exactly it and nothing
    else. See #224.

    The result goes through `sanitize_auth_diagnostic`, which redacts URLs,
    bearer tokens and API keys. That is not optional: flattening *increases* how
    much of an exception's text reaches the log, and these exceptions come from
    an HTTP transport whose messages can carry a URL or an Authorization header.
    Most of these call sites logged the raw exception before this change; all of
    them are redacted now.
    """
    leaves = list(_iter_leaf_exceptions(exc))
    if len(leaves) == 1 and leaves[0] is exc:
        return sanitize_auth_diagnostic(exc)

    shown = leaves[:_MAX_DESCRIBED_LEAVES]
    rendered = "; ".join(
        f"{type(leaf).__name__}: {exception_text(leaf)}"
        if str(leaf)
        else type(leaf).__name__
        for leaf in shown
    )
    if len(leaves) > len(shown):
        rendered += f"; ... and {len(leaves) - len(shown)} more"
    plural = "" if len(leaves) == 1 else "s"
    return sanitize_auth_diagnostic(
        f"{type(exc).__name__}({len(leaves)} sub-exception{plural}): {rendered}"
    )


_TaskT = TypeVar("_TaskT", bound=asyncio.Task[Any])


# --- Cancellation during teardown (Consiliency/pmcp#324) -----------------------
#
# The rule every teardown below follows:
#
# * Waits for a child task the teardown cancelled go through `asyncio.wait`,
#   which never raises the child's outcome. So a `CancelledError` out of any
#   teardown await is the CALLER's -- never ambiguous with the child's -- and
#   nothing in a teardown catches a `CancelledError` in order to absorb it.
# * When the caller is cancelled mid-teardown, the teardown switches to a
#   synchronous path (`ClientManager._abandon_client_io`) that does only what
#   cannot be interrupted: SIGKILL the process tree, cancel the client's tasks
#   without awaiting them, drop it from the registries. Then it re-raises.
#   That path has no `await`, so nothing in it can be cancelled before it
#   runs, hang, or hold a lock across a suspension.
# * The non-cancelled path keeps the graceful behaviour (SIGTERM grace,
#   graceful remote close).


def _retrieve_outcome(task: asyncio.Future[Any]) -> None:
    """Done-callback for a task that was cancelled and is not awaited: mark
    its outcome retrieved (no "exception was never retrieved"), and log a
    genuine failure by type only."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.debug(f"abandoned task ended with {type(exc).__name__}")


def _cancel_without_waiting(task: asyncio.Future[Any] | None) -> None:
    if task is not None and not task.done():
        task.cancel()
        task.add_done_callback(_retrieve_outcome)


# How often an abandoned transport owner is re-cancelled until it ends.
_OWNER_RECANCEL_S = 0.5


def _abandon_owner(
    task: asyncio.Future[Any] | None,
    shutdown: asyncio.Event | None,
    on_done: Callable[[asyncio.Future[Any]], None] = _retrieve_outcome,
) -> None:
    """Abandon a remote transport owner without awaiting it.

    Signal its shutdown and cancel it now (an owner still entering its
    transport ends at once), then cancel it again from loop callbacks -- on
    the next iteration, after the owner has woken from `shutdown.wait()` and
    entered its transport's `__aexit__`, then every `_OWNER_RECANCEL_S` until
    it ends. The immediate cancel alone is consumed while the owner is parked
    on `shutdown.wait()`, and a dead peer's `__aexit__` would then block
    uncancelled (measured). Callbacks only, no task: nothing here
    can be cancelled before it runs or hold its caller (Consiliency/pmcp#324).
    """
    if task is None or task.done():
        return
    if shutdown is not None:
        shutdown.set()
    task.add_done_callback(on_done)
    loop = asyncio.get_running_loop()

    def kick() -> None:
        if not task.done():
            task.cancel()
            loop.call_later(_OWNER_RECANCEL_S, kick)

    task.cancel()  # ends an owner still entering its transport at once
    loop.call_soon(kick)


async def _reap_child(
    task: asyncio.Future[Any] | None, *, timeout: float | None = None
) -> None:
    """Cancel a child task this teardown owns and wait (bounded by
    ``timeout``) for it to end.

    `asyncio.wait` never raises the child's outcome, so the child's own
    ``CancelledError`` is not seen here at all, and a ``CancelledError`` out
    of this await can only be the caller's -- it propagates. This is what
    lets the teardowns below tell the two apart without a private task.
    """
    if task is None:
        return
    if not isinstance(task, asyncio.Future):
        # A test double, not a task: cancel it unless done and move on, as
        # the old `shield` + `except Exception` path effectively did.
        # `asyncio.wait` on such an object would wait forever.
        if not task.done():
            task.cancel()
        return
    if not task.done():
        task.cancel()
        await asyncio.wait({task}, timeout=timeout)
    if task.done():
        _retrieve_outcome(task)
    else:
        task.add_done_callback(_retrieve_outcome)


def _log_abandoned_owner_failure(name: str, task: asyncio.Future[Any]) -> None:
    """Done-callback for a transport owner a cancelled caller escalated and
    did not wait for: log a genuine unwind failure (sanitised traceback, as
    `_close_remote_transport` always has) rather than drop it."""
    if task.cancelled():
        return
    exc = task.exception()
    if exc is None:
        return
    # Formatted and sanitised rather than passed as `exc_info=`: `exc_info`
    # appends the unredacted exception tree after the sanitised message.
    traceback_text = safe_traceback_text(exc)
    logger.warning(
        f"[{name}] remote transport failed to unwind after our caller's "
        f"cancellation: {describe_exception(exc)}\n"
        f"{sanitize_auth_diagnostic(traceback_text, max_length=None)}"
    )


class ValidatedSpawns(NamedTuple):
    """What :meth:`ClientManager.prepare_validated` hands a replacing path."""

    #: The configs to start: each replacement in place of what it superseded.
    configs: list[ResolvedServerConfig]
    #: Their resolutions, by name.
    secrets: dict[str, SpawnSecrets]
    #: Value-free error messages.
    errors: list[str]
    #: Names whose running instance is KEPT and that are not started:
    #: name -> typed reason (a lookup failure, or ``config_changed``).
    held: dict[str, str]
    #: Those of ``held`` that the policy refuses to start, with the refusal.
    refused: dict[str, str]


def _with_overlay(
    secrets: dict[str, SpawnSecrets] | None, name: str
) -> SpawnSecrets | None:
    """The resolution for ``name`` when it resolved something, else ``None``
    (a config without references spawns exactly as before)."""
    return _nonempty(None if secrets is None else secrets.get(name))


def _nonempty(secrets: SpawnSecrets | None) -> SpawnSecrets | None:
    """``secrets`` when it resolved something, else ``None``."""
    return secrets if secrets is not None and secrets.overlay else None


def _live(task: asyncio.Task[None] | None) -> asyncio.Task[None] | None:
    """``task`` while it is still running, else ``None``: a registered start
    that is over is not a start in flight, and is never joined."""
    return task if task is not None and not task.done() else None


def _handshake_error(exc: BaseException) -> str:
    """`last_error` for a failed handshake. A cancellation renders as an
    empty string through `describe_exception`, so name it."""
    if isinstance(exc, asyncio.CancelledError):
        return "Connection cancelled"
    return describe_exception(exc)


# The three catalog kinds, in the order reconciliation fetches and applies them.
# Iterating this rather than three hand-written branches is what keeps
# "each kind is handled independently" true as kinds are added.
CATALOG_KINDS: tuple[str, str, str] = ("tools", "resources", "prompts")

# IF-0-FANOUT-1: the downstream `notifications/*` methods this gateway acts on,
# mapped to the catalog kind whose entries decide whether reconciliation
# publishes. Every method absent from this mapping is a no-op by construction --
# see `ClientManager._handle_downstream_notification`.
DOWNSTREAM_LIST_CHANGED_METHODS: dict[str, str] = {
    "notifications/tools/list_changed": "tools",
    "notifications/resources/list_changed": "resources",
    "notifications/prompts/list_changed": "prompts",
}

# Minimum gap between consecutive reconciles of the same server. The first
# reconcile after a notification is never delayed; only a *re-run* waits. This
# bounds the one pathological case coalescing alone does not: a downstream that
# emits `list_changed` in response to the `tools/list` that reconciliation
# itself issues, which would otherwise drive the re-run loop forever at full
# speed. With the debounce that server costs one reconcile per interval instead
# of a hot spin, and notifications arriving during the wait still collapse into
# the single pending re-run.
_RECONCILE_RERUN_DEBOUNCE_S = 0.25

# Ceiling on `nextCursor` follows for one catalog kind (Consiliency/pmcp#173).
# A downstream that always returns a cursor would otherwise spin the fetch
# forever, and reconciliation runs on every downstream notification, so the
# loop is reachable by a misbehaving peer rather than only at connect.
#
# Exceeding it makes the kind UNREADABLE, not partial -- indexing a truncated
# view is what #173 was about, so the bound must not resolve to "keep what we
# got".
#
# That cuts both ways, which is why this is 500 and not the 50 first written
# here (ah board review). Failing closed on an HONEST server is its own defect:
# page size is the server's choice and 1 is legal, so a catalog of 100 tools --
# `max_tools_per_server`'s own default -- can legitimately need 100 round trips,
# and a 50-page cap would report that server as having no tools at all. The cap
# is a runaway guard, not a catalog-size limit; 500 sequential round trips for
# one kind is already pathological by any honest reading, while leaving real
# small-page servers well inside it.
_MAX_LISTING_PAGES = 500


class OutboundFrameNotJson(ValueError):
    """An outbound frame is not strict JSON (Consiliency/pmcp#298)."""


_OUTBOUND_NOT_JSON = "outbound frame is not strict JSON"


def new_request_id() -> int:
    return randbelow(MAX_REQUEST_ID) + 1


def initialize_params() -> dict[str, Any]:
    return {
        "protocolVersion": PREFERRED_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "pmcp", "version": pmcp.__version__},
    }


def _encode_outbound_frame(payload: dict[str, Any]) -> str:
    """One JSON-RPC frame as strict JSON, or a value-free refusal.

    NaN and +-Infinity are not JSON: stdio would write them as bare literals a
    strict peer cannot parse, and the SDK's HTTP and SSE clients would
    silently send them as ``null``. A value ``json`` cannot encode at all
    (``TypeError``), a cycle (``ValueError``) or runaway nesting
    (``RecursionError``) is refused the same way, on every transport, with a
    message that carries nothing from the frame (Consiliency/pmcp#298).
    """
    try:
        return json.dumps(payload, allow_nan=False)
    except (ValueError, TypeError, RecursionError):
        pass
    # Raised OUTSIDE the handler: `from None` would still leave the json
    # error attached as `__context__`, whose text can carry the value
    # (`...: nan` on 3.12+, a dict key on 3.13).
    raise OutboundFrameNotJson(_OUTBOUND_NOT_JSON)


class DownstreamError(Exception):
    """A JSON-RPC `error` object returned by a downstream MCP server.

    Preserves the `code` and `data` members alongside `message`, which the two
    dispatch paths previously discarded.

    Scoped to the `ClientManager` boundary by design. `gateway.invoke` maps every
    exception to `E302` through `str(e)`, so `str()` here is exactly the
    downstream `message` and nothing about the `gateway.*` error contract
    changes. Surfacing `code`/`data` to MCP clients is a separate contract change
    tracked as a follow-up (EC-FANOUT-7).
    """

    def __init__(
        self, message: str, *, code: int | None = None, data: Any = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.data = data
        #: The HTTP status of the answer, if it was 401 or 403.
        self.status_code: int | None = None


class ConnectionRefused(Exception):
    """A remote server did not let pmcp connect: it answered ``initialize`` with
    HTTP 400, 401 or 403, or with something that is no answer to it.

    The text names the variables of the entry's headers, never a value, and
    nothing of what the server sent. ``advice`` is its part on what to do.
    """

    LOGIN = frozenset({401, 403})
    STATUSES = LOGIN | {400}
    NO_VERSION = "The server's answer to initialize has no protocolVersion."

    def __init__(self, config: RemoteMcpServerConfig, status: int | None) -> None:
        names = collect_remote_header_env_vars(config.headers)
        if names:
            # No colon and no "and" after a name: the redactor would take the
            # next word for the value of a name like `API_KEY`.
            advice = (
                f"Check the key in {', '.join(names)}. It may be wrong, expired or "
                "without the rights this server needs."
            )
        elif status is None:
            advice = (
                "Check the address of its entry, and the login in the entry's "
                "headers or URL if it has one."
            )
        else:
            advice = (
                f"It {'asks' if status == 401 else 'may ask'} for a login. Check the "
                "login in the entry's headers or URL, or add one."
            )
        if status == 400:
            advice += " The request may also lack something else that it needs."
        found = self.NO_VERSION
        if status is not None:
            found = f"The server refused the connection (HTTP {status})."
        self.advice = advice
        self.login_refused = status in self.LOGIN
        super().__init__(f"{found} {advice}")


def _refused_connection(
    config: ResolvedServerConfig, exc: Exception, answered: int | None
) -> ConnectionRefused | None:
    """``exc``, which ended a remote handshake, as a refusal, if it is one.

    ``answered``: the HTTP status of the last answer. The SDK reports it only
    over SSE. A server that sends its sign-in data keeps its own error, which
    `gateway.provision` reads.
    """
    if not isinstance(config.config, RemoteMcpServerConfig):
        return None
    if isinstance(exc, MissingProtocolVersion):
        return ConnectionRefused(config.config, None)
    for leaf in _iter_leaf_exceptions(exc):
        if isinstance(leaf, httpx2.HTTPStatusError):
            answered = leaf.response.status_code
        elif not isinstance(leaf, DownstreamError):
            continue
        elif (
            leaf.code == -32042
            or "www-authenticate" in leaf.message.lower()
            or parse_url_elicitation_error(leaf.message)
        ):
            return None
        if answered in ConnectionRefused.STATUSES:
            return ConnectionRefused(config.config, answered)
    return None


class MissingProtocolVersion(Exception):
    """The answer to ``initialize`` names no protocol version, which MCP
    requires: it is an error in another form, or not from an MCP server."""


#: JSON-RPC's parse-error code. The SDK's HTTP transports synthesise it for a
#: downstream frame their models reject, with `f"Failed to parse ...: {exc}"`
#: -- pydantic's text, rejected value included -- as the message
#: (`mcp/client/streamable_http.py:188,407`); it reaches pmcp as a plain
#: string, where `exception_text` cannot recognise it (Consiliency/pmcp#297).
_PARSE_ERROR = -32700
_PARSE_ERROR_MESSAGE = "downstream sent a response that could not be parsed"
_MALFORMED_ERROR_MESSAGE = "downstream sent a malformed JSON-RPC error"


def _downstream_error(error: Any) -> DownstreamError:
    """Build a `DownstreamError` from a JSON-RPC `error` member.

    A parse error's message is replaced by fixed text, whoever wrote it: the
    SDK's carries the rejected frame, and a downstream's own parse-error
    prose describes our request, not its failure. So is a malformed `error`
    (not an object, or a non-string `message`). Every other error keeps the
    downstream's own message string, returned by design.
    """
    if not isinstance(error, dict):
        return DownstreamError(_MALFORMED_ERROR_MESSAGE)
    code = error.get("code")
    if code == _PARSE_ERROR:
        return DownstreamError(_PARSE_ERROR_MESSAGE, code=code)
    message = error.get("message", "Unknown error")
    if not isinstance(message, str):
        # JSON-RPC requires a string: anything else is a malformed frame,
        # whose content is not the downstream's message (the SDK's transports
        # reject it outright; stdio is parsed without a model).
        return DownstreamError(_MALFORMED_ERROR_MESSAGE, code=code)
    from pmcp.sdk_rejections import (
        MAX_CLASSIFIED_LENGTH,
        classifiable,
        sdk_built_message,
        sdk_message_phrase,
    )

    if not classifiable(message):
        # Too long to classify: its code's phrase, and why the server's own
        # message is not there (Consiliency/pmcp#388 round 2, claude N-B).
        return DownstreamError(
            f"{sdk_message_phrase(code)} (the server's message was not shown: "
            f"over {MAX_CLASSIFIED_LENGTH} characters)",
            code=code,
        )
    if sdk_built_message(message, code):
        # The MCP SDK's client transport answered for the downstream, with
        # text it formats from the response (`Unexpected content type:
        # <type>`): its code's fixed phrase, and no `data` (rev 26).
        return DownstreamError(sdk_message_phrase(code), code=code)
    return DownstreamError(message, code=code, data=error.get("data"))


#: Each task field's wire names, for `_usable_task_raw`.
_TASK_WIRE_KEYS: dict[str, tuple[str, ...]] = {
    "status": ("status",),
    "created_at": ("createdAt", "created_at"),
    "updated_at": ("updatedAt", "updated_at", "lastUpdatedAt", "last_updated_at"),
    "ttl": ("ttl",),
    "poll_interval": ("pollInterval", "poll_interval"),
}


def _usable_task_raw(payload: dict[str, Any]) -> dict[str, Any]:
    """A downstream task payload as `raw`, without the values pmcp found
    unusable (Consiliency/pmcp#297 on Consiliency/pmcp#298's drop rule).

    The model drops an unusable hint and names the field in
    `unusable_fields`; the payload it came from is returned to the caller
    as `raw` by every `gateway.tasks_*` tool, so the rejected value went back
    out there. A `null` is kept (`ttl: null` means unlimited), and so is
    every member pmcp does not read."""
    unusable = {
        key
        for name, keys in _TASK_WIRE_KEYS.items()
        for key in keys
        if key in payload
        and payload[key] is not None
        and not task_hint_is_usable(name, payload[key])
    }
    for key in ("statusMessage", "status_message"):
        if key in payload and not isinstance(payload[key], (str, type(None))):
            unusable.add(key)
    return {key: value for key, value in payload.items() if key not in unusable}


def effective_task_mode(
    tool_info: ToolInfo, task: TaskMetadataInput | dict[str, Any] | None
) -> bool:
    """Whether a call runs as an MCP task (the tool requires it, or it was
    requested and not `enabled: false`): the one derivation for `call_tool`
    and `gateway.invoke` (rev 17). Otherwise the answer is opaque data."""
    support = (tool_info.execution or {}).get("taskSupport")
    return support == "required" or _task_asked_for(task)


def _task_asked_for(task: TaskMetadataInput | dict[str, Any] | None) -> bool:
    """Whether the caller asked for a task. `enabled: false` means no task,
    the same as leaving `task` out."""
    if task is None:
        return False
    enabled = task.get("enabled") if isinstance(task, dict) else task.enabled
    return enabled is not False


def _task_candidate(result: Any) -> dict[str, Any] | None:
    """Where a downstream answer would carry a task: its nested `task`
    object if it has one, else the answer itself (flat)."""
    if not isinstance(result, dict):
        return None
    task = result.get("task")
    return task if isinstance(task, dict) else result


def _names_a_task(result: Any) -> bool:
    """Main's condition for not polling `tasks/get` after `tasks/result`,
    kept exactly. It decides only that poll (rev 15)."""
    return isinstance(result, dict) and (
        isinstance(result.get("task"), dict) or isinstance(result.get("taskId"), str)
    )


def task_answer_of(result: Any) -> tuple[dict[str, Any], McpTaskInfo] | None:
    """The task a downstream answer carries, and its parse -- or None. The
    one recogniser, and it is the parser (rev 15): the candidate is a task
    only if `ClientManager._task_info_from_payload` parses it."""
    payload = _task_candidate(result)
    if payload is None:
        return None
    info = ClientManager._task_info_from_payload(payload)
    if info is None:
        return None
    return payload, info


def _cancel_outcome(
    answered: McpTaskInfo | None, task_id: str
) -> Literal["cancelled", "finished", "unfinished", "unconfirmed"]:
    """What a server's answer to `tasks/cancel` says about the task ``task_id``.
    ``answered`` is the task in it, if any. The one rule, for
    `gateway.tasks_cancel` and for what a forced teardown counts
    (Consiliency/pmcp#349): no task, or another one, confirms nothing."""
    if answered is None or answered.task_id != task_id:
        return "unconfirmed"
    if answered.status == "cancelled":
        return "cancelled"
    return "finished" if answered.status in TERMINAL_TASK_STATUSES else "unfinished"


#: What `cancel_task` says when the server did not confirm. Fixed text: the
#: answer may hold anything.
_CANCEL_NOT_CONFIRMED = {
    "unfinished": (
        "Cancel sent, but the server says the task has not finished. "
        "Check it with gateway.tasks_get."
    ),
    "unconfirmed": (
        "Cancel sent, but the server's answer does not say the task was "
        "cancelled. It may still be running; check it with gateway.tasks_get."
    ),
}


def usable_task_response(result: Any) -> Any:
    """`result` with its task replaced by that task's parse (`raw`, without
    the values pmcp dropped), so a dropped hint is neither returned nor sized
    (Consiliency/pmcp#297). It acts if and only if `task_answer_of` finds a
    task; anything else is returned unchanged, as data."""
    found = task_answer_of(result)
    if found is None:
        return result
    payload, info = found
    if payload is result:
        return dict(info.raw)
    return {**result, "task": dict(info.raw)}


def parse_request_id(request_id: str) -> tuple[str, int] | None:
    """`server_name::local_id` as `gateway.cancel` takes it, where the local id
    is a `PendingRequest.request_id`, or None when the id does not have that
    format (no `::`, or a local id that is not an integer). The handler uses the same parse, so a rejected id is never
    copied into the response or the audit event (rev 13, round-12 B1)."""
    if "::" not in request_id:
        return None
    server_name, local_id_str = request_id.rsplit("::", 1)
    try:
        return server_name, int(local_id_str)
    except ValueError:
        return None


#: The largest request id pmcp sends. Servers built on the official Rust SDK
#: keep ids in 32 bits and answer a larger one with a truncated id, which
#: matches no request; this fits signed and unsigned 32-bit integers.
MAX_REQUEST_ID = 2**31 - 1

#: Value-free text of a refused reserved-name peer (no name is echoed).
RESERVED_NAME_REFUSAL = (
    "Refused: the server name is reserved for first-party Skills while "
    "PMCP_SKILLS_FIRST_PARTY is enabled"
)


def _reserved_name(name: str) -> bool:
    """While the operator's S0 switch is on, a downstream name that
    case-folds to a reserved first-party ID is never admitted (keyed on the
    switch alone, even when the SDK disables the route)."""
    from pmcp.env_store import first_party_skills_switch_on
    from pmcp.skills.upstream import is_reserved_server_name

    return is_reserved_server_name(name) and first_party_skills_switch_on()


#: The gateway's own inbound credential names: a modern definition may not
#: send them downstream.
_GATEWAY_INBOUND_CREDENTIALS = frozenset({"PMCP_AUTH_TOKEN"})
#: Fixed log line of a definition change that was refused or failed.
MODERN_CHANGE_FAILED = "Modern downstream peer definition not applied"
#: Methods whose Files-key drops reach the result-guard sink.
_MODERN_GUARD_METHODS = frozenset(
    {
        "tools/call",
        "resources/read",
        "prompts/get",
        "server/discover",
        "tools/list",
        "resources/list",
        "prompts/list",
    }
)


def _partition_key_bytes(principal: Any, generation: tuple[str, str, str]) -> int:
    """Bytes of a partition's key: its principal and its generation."""
    return len(repr(principal).encode("utf-8")) + len(
        "\x00".join(generation).encode("utf-8")
    )


@dataclass(frozen=True)
class _ModernExclusionKey:
    """Ephemeral per-manager key; neither the key nor raw exclusions enter repr."""

    key: bytes = field(default_factory=lambda: os.urandom(32), repr=False)

    def digest(self, tool_id: str) -> str:
        return hmac.digest(
            self.key, tool_id.encode("utf-8", errors="surrogatepass"), "sha256"
        ).hex()


@dataclass
class _ModernPartition:
    """One caller's view of the modern peer: its catalog, schema exclusions
    and freshness, for one generation (definition, revision, policy)."""

    generation: tuple[str, str, str]
    tools: dict[str, ToolInfo]
    resources: dict[tuple[str, str], ResourceInfo]
    prompts: dict[str, PromptInfo]
    excluded: frozenset[str]
    expires_at: float | None
    size_bytes: int
    descriptor: ModernDescriptor | None


class ModernConfigRefused(Exception):
    """A modern definition change was not applied. Fixed text, no detail.

    Rebuilt from its args (``type(e)(*e.args)``) it stays the same fixed
    text: any argument is ignored."""

    def __init__(self, *_ignored: object) -> None:
        super().__init__(MODERN_CHANGE_FAILED)


def _without_reserved_names(
    configs: list[ResolvedServerConfig],
) -> tuple[list[ResolvedServerConfig], list[str]]:
    """``configs`` without reserved names, and one error per refusal --
    before anything is published, resolved or connected."""
    kept: list[ResolvedServerConfig] = []
    errors: list[str] = []
    for config in configs:
        if _reserved_name(config.name):
            logger.warning(RESERVED_NAME_REFUSAL)
            errors.append(RESERVED_NAME_REFUSAL)
            continue
        kept.append(config)
    return kept, errors


class _ManagerAbandoned(Exception):
    """A connect refused because `ClientManager.abandon_all_now()` ran: the
    gateway is shutting down, and nothing may spawn or register a client
    after it (Consiliency/pmcp#324, codex round 1 on the implementation)."""


# --- Request order (Consiliency/pmcp#359) ---------------------------------------
#
# The lifecycle lock serves its callers one at a time, but which of two requests
# wins is decided by when they were made. Every lifecycle request takes a number
# when it is called. A disconnect, restart, refresh or shutdown raises a floor to
# its own number when it takes effect: when it has the lock, or when it is
# cancelled before that. A start whose number is below the floor is refused.
_LIFECYCLE_REQUESTS = itertools.count(1)

# Not "a later" one: an earlier disconnect that is cancelled only now also ends
# a start that is already running.
_SUPERSEDED = "superseded by another disconnect, restart, refresh or shutdown"


def next_lifecycle_request() -> int:
    """The number of a lifecycle request made now. A caller that makes one
    request through several calls (`gateway.refresh`) takes one number and
    passes it to each."""
    return next(_LIFECYCLE_REQUESTS)


class SupersededEntry(str):
    """The error entry of a request that another one overtook for ``server``.
    A type, so that no caller has to compare the text."""

    server: str


def superseded_message(name: str) -> SupersededEntry:
    entry = SupersededEntry(f"Failed to connect to {name}: {_SUPERSEDED}")
    entry.server = name
    return entry


class _StartSuperseded(Exception):
    """A start refused because a later request outranks it, or ended by a
    teardown of its server."""

    def __init__(self, name: str) -> None:
        super().__init__(_SUPERSEDED)
        self.name = name


class StartRefusal(str):
    """The error entry of a start that the policy refuses. A type, as
    `SupersededEntry` is; ``auth_state`` is what a tool answers with."""

    auth_state: Literal["policy_denied", "unknown"] = "unknown"
    #: What allows a server its user has not turned on (`ServerOff`).
    approve_command: str | None = None


class _StartDenied(Exception):
    """The policy refuses the config that a start was about to use."""

    def __init__(self, refusal: str) -> None:
        super().__init__(refusal)
        self.refusal = refusal


class _ConfigReplaced(CredentialUnavailableError):
    """A start that may not use its config any more: another request withdrew
    the server or gave it a new one."""

    def __init__(self, reason: str = CONFIG_CHANGED) -> None:
        super().__init__(reason)


class _ResolutionStale(Exception):
    """The config that a connect resolved its secrets for is not the published
    one any more. Nothing was started."""


_INTERRUPTED = (
    "a startup request was cancelled by gateway.cancel, or by a forced "
    "refresh or disconnect"
)


class _StartInterrupted(Exception):
    """A start that ended because one of its own requests to the server was
    cancelled -- by `gateway.cancel`, or by a forced refresh or disconnect
    clearing the pending requests. Nothing outranks it."""

    def __init__(self, name: str) -> None:
        super().__init__(_INTERRUPTED)
        self.name = name


class _NullCatalogEventSink:
    """No-op `CatalogEventSink` used when `ClientManager` is constructed with
    no `catalog_events` (IF-0-P3B-2's default). Keeps every pre-P3B
    construction site — `server.py`, `cli.py`, and ~20 test modules — working
    unchanged: nothing publishes, but nothing raises either."""

    def note_tools_changed(self) -> None:
        pass

    def note_resources_changed(self) -> None:
        pass

    def note_prompts_changed(self) -> None:
        pass

    async def flush(self) -> None:
        pass


def _process_groups_supported() -> bool:
    """Whether this platform has POSIX process groups to signal (the one
    rule: :func:`pmcp.child_output.process_groups_supported`). Windows has
    neither `os.killpg` nor `os.getpgid`: there every group path is skipped
    and teardown uses the single-process fallback (codex round 7)."""
    return process_groups_supported()


def _spawned_group_pgid(process: asyncio.subprocess.Process) -> int | None:
    """The group id of a process pmcp spawned with `start_new_session=True`:
    its pid (the spawn contract), or `None` where groups do not exist."""
    return process.pid if _process_groups_supported() else None


def _own_group_pgid(process: asyncio.subprocess.Process | None) -> int | None:
    """The process group an *adopted* downstream leads, read while it is
    still ours (spawned servers take it from the spawn contract instead).

    stdio servers are spawned with ``start_new_session=True``, so the child
    calls ``setsid()`` before ``exec`` and its pgid equals its pid; an adopted
    process may or may not lead a group. Read once, when the client is
    created -- the leader is then alive or an unreaped zombie, and
    ``os.getpgid`` answers for both -- so the group can still be killed
    after asyncio has reaped the leader (codex round 5: a grandchild that
    outlived its leader survived every teardown). ``None`` when the process
    does not lead its own group, so the gateway's own group is never kept.
    """
    if process is None or process.returncode is not None:
        return None
    pid = process.pid
    if not isinstance(pid, int) or not _process_groups_supported():
        return None
    try:
        if os.getpgid(pid) != pid:
            return None
    except (ProcessLookupError, PermissionError, OSError):
        return None
    # Verified while the process is ours: trusted until observed empty
    # (round 8, claude N-A).
    trust_group(process, pid)
    return pid


def _kill_retained_group(group_pgid: int | None, owner: Any = None) -> None:
    """SIGKILL a group whose leader has been reaped, synchronously -- only
    while pmcp still trusts the id (for ``owner``, when given: not observed
    empty since its leader was spawned, round 8, claude N-A), a member
    remains, and no process holds the leader's pid
    (:func:`pmcp.child_output.signal_retained_group`, the one rule shared by
    every kill site, Consiliency/pmcp#388 round 7)."""
    signal_retained_group(group_pgid, owner=owner)


def _kill_process_tree_now(
    process: asyncio.subprocess.Process | None,
    *,
    group_pgid: int | None = None,
) -> None:
    """SIGKILL a downstream process and its group, synchronously.

    The uninterruptible step of a cancelled teardown (Consiliency/pmcp#324):
    no await, so nothing can cancel or skip it. It is
    :func:`pmcp.child_output.kill_process_tree_now`, the one kill rule every
    kill site shares (Consiliency/pmcp#388 round 7): the leader only while
    it is alive or an unreaped zombie -- asked of the kernel, not only
    ``returncode``, since asyncio's watcher thread reaps first without a
    pidfd -- and the group through the retained, checked id once it is reaped.
    """
    kill_process_tree_now(process, group_pgid=group_pgid)
    # And its pipes, now: every teardown that drops a process closes them
    # (round 10, codex F001).
    release(process)


async def _terminate_process_tree(
    process: asyncio.subprocess.Process | None,
    name: str,
    *,
    group_pgid: int | None = None,
) -> None:
    """Terminate a downstream process and its whole process group.

    stdio servers are spawned with ``start_new_session=True``, so the child is a
    process-group leader; signalling the group also reaps grandchildren (e.g. the
    Chrome that ``@playwright/mcp`` launches) that would otherwise orphan to init
    and keep the browser profile's SingletonLock, breaking the next launch.

    Falls back to single-process signals when the process is not a group leader
    (e.g. an adopted install-time process) or the group is already gone, so this
    never accidentally signals an unrelated group such as the gateway's own.
    """
    try:
        if _child_output._windows():
            # Windows first (round 8, codex F002 = gemini F001 = grok F001): the
            # child's Job Object is terminated -- and its handle released --
            # whether or not the leader is still alive; a leader that exited
            # first must not leave its descendants (or the handle) behind. No
            # job: the child alone.
            kill_process_tree_now(process)
            if process is not None and process.returncode is None:
                try:
                    await bounded_wait(process.wait(), timeout=5.0)
                except asyncio.TimeoutError:
                    logger.warning(f"[{name}] Process PID={process.pid} did not exit")
            return
        if process is None or not leader_reserved(process):
            # Already reaped (asked of the kernel, not only `returncode`: round 7,
            # claude N-B): a grandchild may still hold the group (codex round 5).
            # Kill it through the id retained at spawn, never the pid, and only
            # while it is still trusted for this process (round 8, claude N-A).
            _kill_retained_group(group_pgid, owner=process)
            return
        retained_pgid = group_pgid if _process_groups_supported() else None

        def _signal(kill: bool) -> None:
            # Process-group signalling is POSIX-only. On Windows os.getpgid/os.killpg
            # (and signal.SIGKILL) don't exist, so fall back to the cross-platform
            # process.terminate()/kill() — preserving the pre-process-group behavior.
            # (Windows never reaches here: the job is terminated at entry, round 8.)
            # The one kill rule (round 7, claude N-B): the group is signalled
            # directly only while the leader still reserves its id -- an await
            # precedes this call, and the leader may have been reaped in it.
            if not leader_reserved(process):
                _kill_retained_group(group_pgid, owner=process)
                return
            pid = process.pid
            pgid: int | None = None
            if isinstance(pid, int) and hasattr(os, "getpgid"):
                try:
                    pgid = os.getpgid(pid)
                except (ProcessLookupError, PermissionError, OSError):
                    pgid = None
            # Only signal the group if this process leads it; otherwise signalling
            # its group could hit unrelated processes (including the gateway, for an
            # adopted process that was not given its own session).
            if pgid is not None and pgid == pid and hasattr(os, "killpg"):
                try:
                    os.killpg(pgid, signal.SIGKILL if kill else signal.SIGTERM)
                    return
                except (ProcessLookupError, PermissionError):
                    pass
            try:
                if kill:
                    process.kill()
                else:
                    process.terminate()
            except ProcessLookupError:
                pass

        # Cache the process group up front: once the leader exits, os.getpgid(pid)
        # fails, so we could no longer find the group to escalate against. Only set
        # when this process leads its own group (POSIX, start_new_session=True).
        group_pgid = retained_pgid
        pid = process.pid
        if (
            group_pgid is None
            and isinstance(pid, int)
            and hasattr(os, "getpgid")
            and hasattr(os, "killpg")
        ):
            try:
                if os.getpgid(pid) == pid:
                    group_pgid = pid
            except (ProcessLookupError, PermissionError, OSError):
                group_pgid = None
        # The leader is reserved (checked at entry): a group it leads is
        # verified now, and trusted for it until observed empty (round 8,
        # claude N-A). An id that is not the leader's own group is never used.
        if group_pgid is not None:
            try:
                if os.getpgid(pid) == group_pgid:
                    trust_group(process, group_pgid)
                else:
                    group_pgid = None
            except (ProcessLookupError, PermissionError, OSError, AttributeError):
                pass

        def _group_alive() -> bool:
            # A probe of the trusted group; the first that finds it empty
            # forgets the id for good (round 8, claude N-A).
            return observe_group(group_pgid, process)

        _signal(kill=False)
        try:
            try:
                await bounded_wait(process.wait(), timeout=5.0)
                leader_exited = True
            except asyncio.TimeoutError:
                leader_exited = False

            # If the leader is still alive, SIGKILL it (and, when it leads a group, the
            # whole group). The leader exiting is NOT sufficient: a grandchild (e.g. a
            # SIGTERM-ignoring browser) can outlive the leader inside the group and keep
            # the profile SingletonLock — so we still escalate to a group SIGKILL below.
            if not leader_exited:
                _signal(kill=True)
                try:
                    await bounded_wait(process.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    logger.warning(
                        f"[{name}] Process PID={process.pid} did not exit after SIGKILL "
                        "(possible D-state / uninterruptible I/O wait)"
                    )

            if _group_alive():
                if leader_reserved(process):
                    try:
                        os.killpg(group_pgid, signal.SIGKILL)  # type: ignore[arg-type]
                    except (ProcessLookupError, PermissionError, OSError):
                        pass
                else:
                    # The leader is reaped: the id is signalled only through the
                    # retained-group checks, so a reused pid is never reached.
                    _kill_retained_group(group_pgid, owner=process)
                for _ in range(30):  # up to ~3s for the OS to reap the group
                    if not _group_alive():
                        break
                    await asyncio.sleep(0.1)
                else:
                    logger.warning(
                        f"[{name}] process group {group_pgid} survived SIGKILL "
                        "(possible orphaned grandchild / D-state)"
                    )
        except asyncio.CancelledError:
            # Whoever cancelled this wait -- a caller, or loop shutdown cancelling
            # every task -- the tree is SIGKILLed synchronously before the
            # cancellation propagates (Consiliency/pmcp#324).
            _kill_process_tree_now(process, group_pgid=group_pgid)
            raise
    finally:
        # Every exit drops the process with its pipes closed (round
        # 10, codex F001): every caller tears down through here.
        release(process)


# Heartbeat thresholds for health monitoring
HEARTBEAT_WARN_THRESHOLD = 60.0  # Warn if no activity for 60s
HEARTBEAT_STALL_THRESHOLD = 120.0  # Mark as stalled after 120s
HEALTH_CHECK_INTERVAL = 30.0  # Background health check every 30s
# Longest real wait between two idle/ceiling checks in _await_with_idle_timeout.
# The checks themselves read the request clock (ClientManager._clock); this only
# bounds how often they run, so tests can shrink it without changing an outcome.
IDLE_POLL_SLICE_S = 1.0

# Connection retry settings
MAX_CONNECTION_RETRIES = 3
RETRY_DELAYS = [1.0, 2.0, 4.0]  # Exponential backoff delays in seconds
PREFERRED_PROTOCOL_VERSION = "2025-11-25"
DEFAULT_SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"

# Memory monitoring
MEMORY_LOG_INTERVAL = 60.0  # Log memory every 60s
MEMORY_WARN_THRESHOLD_MB = 1024  # Warn if process uses > 1GB

# Stdio read limit for downstream MCP server stdout (bytes per JSON-RPC line).
# asyncio's StreamReader default is 64 KiB, which truncates real-world tool
# responses (page scrapes, screenshots, large file reads) into an opaque
# "disconnected unexpectedly". 10 MiB covers realistic responses; override via
# PMCP_STDIO_READ_LIMIT for hosts that need larger or smaller caps.
DEFAULT_STDIO_READ_LIMIT = 10 * 1024 * 1024

# Chunk size for draining downstream stdout. We read in chunks and split on
# newlines ourselves (rather than StreamReader.readline) so a single oversized
# line can be dropped — failing only its request — instead of raising and tearing
# down the whole server connection (issue #79/1b).
_STDIO_CHUNK_SIZE = 64 * 1024

# Bound on the per-server outbound queue for fire-and-forget frames we originate
# (server->client request replies and notifications/cancelled). One writer task
# per ManagedClient drains it, so a downstream that stalls its own sink cannot
# make us allocate an unbounded number of writer tasks or buffer unbounded
# frames: at most this many queued plus one in-flight, then overflow is dropped.
_OUTBOUND_QUEUE_MAXSIZE = 256


def _stdio_read_limit() -> int:
    raw = os.environ.get("PMCP_STDIO_READ_LIMIT")
    if not raw:
        return DEFAULT_STDIO_READ_LIMIT
    try:
        value = int(raw)
    except ValueError:
        logger.warning(
            "PMCP_STDIO_READ_LIMIT=%r is not an integer; using default %d",
            raw,
            DEFAULT_STDIO_READ_LIMIT,
        )
        return DEFAULT_STDIO_READ_LIMIT
    if value <= 0:
        logger.warning(
            "PMCP_STDIO_READ_LIMIT=%d must be positive; using default %d",
            value,
            DEFAULT_STDIO_READ_LIMIT,
        )
        return DEFAULT_STDIO_READ_LIMIT
    return value


# Absolute backstop for a single downstream request. ``timeout_ms`` is now an
# inactivity (idle) timeout: a call survives as long as the downstream keeps
# producing output. This ceiling caps the total wall-clock time so a chatty but
# never-completing call cannot hang forever. Override via PMCP_REQUEST_CEILING_MS.
DEFAULT_REQUEST_CEILING_MS = 600000  # 10 minutes

# The unusable PMCP_REQUEST_CEILING_MS value last warned about. The setting is
# read for every downstream call and every HTTP request, so the warning is
# given when a value is first seen, not each time it is read.
_ceiling_warned_for: str | None = None


def _request_ceiling_ms() -> int:
    global _ceiling_warned_for
    raw = os.environ.get("PMCP_REQUEST_CEILING_MS")
    if not raw:
        return DEFAULT_REQUEST_CEILING_MS
    try:
        value = int(raw)
    except ValueError:
        if raw != _ceiling_warned_for:
            _ceiling_warned_for = raw
            logger.warning(
                "PMCP_REQUEST_CEILING_MS=%r is not an integer; using default %d",
                raw,
                DEFAULT_REQUEST_CEILING_MS,
            )
        return DEFAULT_REQUEST_CEILING_MS
    if value <= 0:
        if raw != _ceiling_warned_for:
            _ceiling_warned_for = raw
            logger.warning(
                "PMCP_REQUEST_CEILING_MS=%d must be positive; using default %d",
                value,
                DEFAULT_REQUEST_CEILING_MS,
            )
        return DEFAULT_REQUEST_CEILING_MS
    return value


def _get_memory_usage_mb() -> float:
    """Get current process memory usage in MB."""
    try:
        if HAS_RESOURCE and resource_module is not None:
            # ru_maxrss is in KB on Linux, bytes on macOS
            usage = resource_module.getrusage(resource_module.RUSAGE_SELF)
            import sys

            if sys.platform == "darwin":
                return usage.ru_maxrss / 1024 / 1024
            return usage.ru_maxrss / 1024
        # Fallback: read from /proc
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1]) / 1024
    except Exception as e:
        logger.debug(f"memory usage parse error: {describe_exception(e)}")
    return 0.0


def _get_system_memory_pct() -> int:
    """Get system memory usage percentage."""
    try:
        with open("/proc/meminfo") as f:
            meminfo = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = int(parts[1])
            total = meminfo.get("MemTotal", 1)
            available = meminfo.get("MemAvailable", total)
            used_pct = int((total - available) * 100 / total)
            return used_pct
    except Exception as e:
        logger.debug(f"system memory check error: {describe_exception(e)}")
        return 0


def _generate_revision_id() -> str:
    """Generate a revision ID for cache invalidation."""
    suffix = "".join(random.choices(string.ascii_lowercase + string.digits, k=6))
    return f"rev-{int(time.time() * 1000)}-{suffix}"


_LOW_RISK_WORDS = ("read", "get", "list", "search", "query", "fetch", "describe")
_HIGH_RISK_WORDS = (
    "delete",
    "remove",
    "drop",
    "execute",
    "run",
    "write",
    "create",
    "update",
    "modify",
    "send",
    "post",
    "put",
)

# Word-boundary, not substring. Plain `in` matching against a whole description
# is why `resolve-library-id` -- a read-only docs lookup -- was classified HIGH
# and told users it "may modify data": its description says "Source Reputation",
# and "reputation" contains "put". Long descriptions make that near-certain for
# almost any tool.
_LOW_RISK_RE = re.compile(rf"\b({'|'.join(_LOW_RISK_WORDS)})\b")
_HIGH_RISK_RE = re.compile(rf"\b({'|'.join(_HIGH_RISK_WORDS)})\b")


def _infer_risk_hint(
    tool_name: str,
    description: str,
    annotations: dict[str, Any] | None = None,
) -> RiskHint:
    """Infer a raw discovery hint from unverified annotations, then prose.

    These claims are not authorization. Strict flooring and operator trust are
    applied at discovery consumption, without changing this raw inference.
    """
    if annotations:
        # destructive wins over read-only if a server sets both, since the
        # unsafe reading is the safe default.
        if annotations.get("destructiveHint") is True:
            return RiskHint.HIGH
        if annotations.get("readOnlyHint") is True:
            return RiskHint.LOW

    combined = f"{tool_name} {description}".lower()
    if _HIGH_RISK_RE.search(combined):
        return RiskHint.HIGH
    if _LOW_RISK_RE.search(combined):
        return RiskHint.LOW
    return RiskHint.MEDIUM


def _extract_tags(server_name: str, tool_name: str, description: str) -> list[str]:
    """Extract tags from tool name/description."""
    tags: set[str] = {server_name}

    categories: dict[str, list[str]] = {
        "database": ["db", "sql", "query", "table", "database"],
        "file": ["file", "directory", "folder", "path"],
        "git": ["git", "commit", "branch", "repository", "repo"],
        "http": ["http", "api", "request", "fetch", "url"],
        "search": ["search", "find", "grep", "filter"],
        "code": ["code", "function", "class", "symbol"],
    }

    combined = f"{tool_name} {description}".lower()

    for category, keywords in categories.items():
        for keyword in keywords:
            if keyword in combined:
                tags.add(category)
                break

    return list(tags)


def _truncate_description(description: str, max_length: int = 100) -> str:
    """Truncate description for catalog display."""
    if not description:
        return ""
    if len(description) <= max_length:
        return description
    return description[: max_length - 3] + "..."


def _raw_metadata(
    payload: dict[str, Any], known_fields: set[str]
) -> dict[str, Any] | None:
    metadata = {key: value for key, value in payload.items() if key not in known_fields}
    return metadata or None


def _entry_label(entry: Any, key: str = "name") -> str:
    """Best-effort identifier for a catalog entry we failed to parse.

    Deliberately total: it is only ever called from an `except` branch, so a
    label that itself raised would turn a skipped entry back into the lost
    catalog the guard exists to prevent. `entry` is typed `Any` because the
    whole point is that it did not have the shape we expected.
    """
    if isinstance(entry, dict):
        identifier = entry.get(key)
        if isinstance(identifier, str) and identifier:
            return repr(identifier)
        # No usable identifier: describe the entry's structure, never its
        # content -- the downstream's data that failed validation
        # (Consiliency/pmcp#297, rev 10; it was `repr(entry)[:120]`).
        return f"(an entry with {len(entry)} key{'' if len(entry) == 1 else 's'})"
    return f"(a {type(entry).__name__} entry)"


def _required_identity(entry: Any, key: str) -> str:
    """The identity a catalog entry cannot be indexed without.

    Raises rather than defaulting, and that is the whole point. `entry.get(key,
    "")` turns an entry with no identity into one whose identity is the empty
    string, so `{}` indexes as `srv::` -- a wholly synthetic entry that replaces
    the real one and gets published as a change. The MCP models reject those
    payloads outright; defaulting here invents an identity the protocol never
    offered.

    Every caller runs inside its parser's per-entry `try`, so raising routes the
    entry into the existing skip, and a listing in which *no* entry parses
    routes into `_reconcile_once`'s offered-but-none-parseable rule, which keeps
    the prior entries. Both are the behaviour we want for "this entry told us
    nothing": not "it is gone".

    `entry` is typed `Any` because a non-object entry (`["a string"]`) must land
    here too, rather than raising `AttributeError` somewhere less legible.
    """
    if not isinstance(entry, dict):
        raise TypeError(f"catalog entry is {type(entry).__name__}, not an object")
    value = entry.get(key)
    if not isinstance(value, str) or not value:
        raise ValueError(f"catalog entry has no usable `{key}`")
    return value


def _required_object(entry: Any, key: str) -> dict[str, Any]:
    """The object-valued field a catalog entry cannot be indexed without.

    `_required_identity`'s rule, for a field whose value is an object rather
    than a string. It exists as a sibling and not as a flag on that helper
    because that one requires `isinstance(value, str) and value`: called for
    `inputSchema` it would reject every valid tool in the catalog.

    `tool.get("inputSchema", {})` manufactured an accept-anything schema for a
    tool that declared none -- and `{}` is not "we do not know", it is "any
    arguments at all are valid", which is published to every caller and to
    every model reading the catalog. MCP requires `inputSchema` on a tool, so a
    tool without one is a tool we could not read, and #172 already settled what
    to do with those: skip it and say so, rather than invent the missing value.

    Raised inside the parser's per-entry `try`, so the entry lands in the
    existing skip-and-log path and a listing of nothing but such entries lands
    in `_reconcile_once`'s offered-but-none-parseable rule -- prior entries
    kept, nothing published.

    An explicitly empty `{}` is accepted: the server said "any arguments", and
    that is an answer. `null`, a string, a list and an absent field are not.
    """
    if not isinstance(entry, dict):
        raise TypeError(f"catalog entry is {type(entry).__name__}, not an object")
    value = entry.get(key)
    if not isinstance(value, dict):
        raise ValueError(
            f"catalog entry has no usable `{key}`: expected an object, got "
            f"{type(value).__name__}"
        )
    return value


def _listing_entries(name: str, kind: str, result: Any) -> list[dict[str, Any]] | None:
    """The entries a `*/list` reply offered, or `None` if it offered none readably.

    `result.get(kind, [])` conflates two different answers. A reply of
    `{"tools": []}` says the server has no tools; a reply of `result: {}` is
    missing a field the protocol requires, so it says nothing at all -- and the
    default turns the second into the first, clearing the catalog and publishing
    a removal built out of a malformed response. `list()` on a non-list widens
    the same hole: `{"tools": {}}` coerces to `[]` and reads as an explicit
    empty answer, while `{"tools": null}` raises `TypeError` out of
    `_fetch_server_listings` and costs the *other* two kinds their reconcile.

    So: absent field, non-object reply, or non-list value all return `None`,
    which callers already treat as a failed listing -- prior entries kept,
    nothing published. Only a genuine list is an answer, and an empty one still
    clears. "We could not read the answer" is not "they are gone", the same
    principle `_reconcile_once` applies to a request that failed and to a
    listing whose every entry was unparseable.
    """
    if not isinstance(result, dict):
        logger.warning(
            f"[{name}] {kind}/list answered with "
            f"{type(result).__name__}, not an object; treating as unreadable"
        )
        return None
    if kind not in result:
        logger.warning(
            f"[{name}] {kind}/list answered without its required `{kind}` field; "
            f"treating as unreadable rather than as an empty {kind} list"
        )
        return None
    offered = result[kind]
    if not isinstance(offered, list):
        logger.warning(
            f"[{name}] {kind}/list answered with `{kind}` as "
            f"{type(offered).__name__}, not a list; treating as unreadable"
        )
        return None
    return list(offered)


def _schema_dialect(*schemas: dict[str, Any] | None) -> str:
    for schema in schemas:
        if schema and isinstance(schema.get("$schema"), str):
            return schema["$schema"]
    return DEFAULT_SCHEMA_DIALECT


def _usable_names(tools: list[dict[str, Any]]) -> set[str]:
    """The distinct names in a tool listing, without entries that lack one of
    the two members a tool must have."""
    return {
        tool["name"]
        for tool in tools
        if isinstance(tool, dict)
        and isinstance(tool.get("name"), str)
        and isinstance(tool.get("inputSchema"), dict)
    }


def _distinct_indexed(name: str, kind: str, entries: list[tuple[str, Any]]) -> int:
    """How many catalog keys `entries` actually occupies, logging collisions.

    `len(entries)` is the wrong number and `_index_resources` documents the
    right one: "the count returned is what was actually indexed, not what was
    offered, so a caller reporting it is not overstating the catalog." Two
    entries that share an identity are two list items but one dict key -- the
    second overwrites the first -- so the list length overstates the catalog by
    exactly the collisions, and a promise contradicted by the code is worse
    than no promise, because a reader trusts it. Counting distinct identities
    makes the sentence true. (#175 item 5.)

    The collision is logged rather than silently absorbed. Last-write-wins is
    the downstream's bug, not ours, and the honest count makes it *visible* --
    the log is what makes it *diagnosable*. DEBUG because a server can only
    reach here by offering a duplicate, and the operator who cares is already
    looking.

    This counts and logs; it deliberately does **not** write. An earlier draft
    took the catalog dict as a parameter and did both, which moved every write
    out of the three `_index_*` methods and straight past
    `tests/runtime/test_publisher_coverage.py` -- an AST guard that attributes
    each `self._tools`/`self._resources`/`self._prompts` write to its enclosing
    method and fails if one appears outside the five publishing mutators. A
    helper taking the dict as an argument is invisible to it, so the refactor
    would have silently disarmed the guard rather than tripped it. The write
    stays where the guard can see it.
    """
    seen: set[str] = set()
    for entry_id, _entry in entries:
        if entry_id in seen:
            logger.debug(
                f"[{name}] Duplicate {kind} id {entry_id!r} in one listing; "
                "the later entry wins and the count reflects one entry, not two"
            )
        seen.add(entry_id)
    return len(seen)


def _parse_tool_entries(
    name: str, tools: list[dict[str, Any]], limit: int
) -> list[tuple[str, ToolInfo]]:
    """Parse one server's `tools/list` payload into indexable entries.

    Pure: it reads the listing, logs the entries it had to skip, and returns
    what survived. It touches no catalog dict, which is what lets
    `_reconcile_once` run it *before* removing anything and decide from the
    result whether the listing is usable at all -- see its "offered but none
    parseable" rule. `_index_tools` does the writing.

    Downstream catalog text never carries a resolved secret: the listing is
    exact-value redacted first (Consiliency/pmcp#487 plan 3.7).
    """
    tools = redact_registered_in(tools)
    entries: list[tuple[str, ToolInfo]] = []
    known_fields = {
        "name",
        "title",
        "description",
        "inputSchema",
        "outputSchema",
        "icons",
        "annotations",
        "execution",
    }
    for tool in tools:
        if len(entries) >= limit:
            if limit < 1:
                # "has more than 0 tools, truncating" is true and useless: it
                # reads as a server that overran a bound, when what happened is
                # that the bound admits nothing. Name the limit instead, so the
                # reader can see the gateway made this decision. (#175 item 3.)
                #
                # Since #207 a policy file cannot produce this: `LimitsPolicy`
                # bounds the field at `ge=1`. The caller here is
                # `ClientManager`'s constructor parameter, which is deliberately
                # unbounded, so this stays reachable programmatically.
                logger.warning(
                    f"Server {name} offered {len(tools)} tools but "
                    f"max_tools_per_server is {limit}, so none were indexed"
                )
            else:
                logger.warning(f"Server {name} has more than {limit} tools, truncating")
            break

        try:
            tool_name = _required_identity(tool, "name")
            tool_id = make_tool_id(name, tool_name)
            description = tool.get("description", "")
            input_schema = _required_object(tool, "inputSchema")
            output_schema = tool.get("outputSchema")

            tool_info = ToolInfo(
                tool_id=tool_id,
                server_name=name,
                tool_name=tool_name,
                title=tool.get("title"),
                description=description,
                short_description=_truncate_description(description),
                input_schema=input_schema,
                icons=tool.get("icons"),
                output_schema=output_schema,
                annotations=tool.get("annotations"),
                execution=tool.get("execution"),
                schema_dialect=_schema_dialect(input_schema, output_schema),
                raw_metadata=_raw_metadata(tool, known_fields),
                tags=_extract_tags(name, tool_name, description),
                risk_hint_source=(
                    "server"
                    if any(
                        (tool.get("annotations") or {}).get(key) is True
                        for key in ("destructiveHint", "readOnlyHint")
                    )
                    else "heuristic"
                ),
                risk_hint=_infer_risk_hint(
                    tool_name, description, tool.get("annotations")
                ),
            )
        except Exception as e:
            logger.warning(
                f"[{name}] Skipping unparseable tool {_entry_label(tool)}: {describe_exception(e)}"
            )
            continue

        entries.append((tool_id, tool_info))
    return entries


def _parse_resource_entries(
    name: str, resources: list[dict[str, Any]]
) -> list[tuple[str, ResourceInfo]]:
    """Parse one server's `resources/list` payload. Pure, per `_parse_tool_entries`.

    Runs for initial indexing and for reconciliation alike, so what it keeps
    and drops holds on both paths. Before anything else, and before the
    registered-secret redaction, every entry loses its whole
    `_meta["io.modelcontextprotocol/files"]` entry and any `_meta` entry that
    cannot be forwarded as it is (`resource_routing.with_safe_meta`): a
    rewritten security field must never stand in for the real one. `size` is
    kept only when the server declared a nonnegative integer.

    An entry whose URI -- or whose server's name -- has no UTF-8 encoding (a
    lone surrogate, which JSON can carry) is skipped like any other
    unparseable entry: it has no qualified form, so it could be neither
    listed nor stamped on returned content.
    """
    resources, _ = sanitize_files_metadata(resources)
    resources = [with_safe_meta(resource) for resource in resources]
    resources = redact_registered_in(resources)
    entries: list[tuple[str, ResourceInfo]] = []
    known_fields = {
        "uri",
        "name",
        "title",
        "description",
        "mimeType",
        "size",
        "icons",
        "annotations",
    }
    for resource in resources:
        try:
            uri = _required_identity(resource, "uri")
            if not (has_utf8_encoding(uri) and has_utf8_encoding(name)):
                raise ValueError("resource identity has no UTF-8 encoding")
            resource_id = f"{name}::{uri}"
            size = resource.get("size")
            resource_info = ResourceInfo(
                resource_id=resource_id,
                server_name=name,
                uri=uri,
                name=resource.get("name"),
                title=resource.get("title"),
                description=resource.get("description"),
                mime_type=resource.get("mimeType"),
                size=(
                    size
                    if isinstance(size, int)
                    and not isinstance(size, bool)
                    and size >= 0
                    else None
                ),
                icons=resource.get("icons"),
                annotations=resource.get("annotations"),
                raw_metadata=_raw_metadata(resource, known_fields),
            )
        except Exception as e:
            logger.warning(
                f"[{name}] Skipping unparseable resource "
                f"{_entry_label(resource, key='uri')}: {describe_exception(e)}"
            )
            continue

        entries.append((resource_id, resource_info))
    return entries


def _parse_prompt_entries(
    name: str, prompts: list[dict[str, Any]]
) -> list[tuple[str, PromptInfo]]:
    """Parse one server's `prompts/list` payload. Pure, per `_parse_tool_entries`."""
    prompts = redact_registered_in(prompts)
    entries: list[tuple[str, PromptInfo]] = []
    known_prompt_fields = {
        "name",
        "title",
        "description",
        "arguments",
        "icons",
        "annotations",
    }
    known_arg_fields = {"name", "title", "description", "required"}
    for prompt in prompts:
        try:
            prompt_name = _required_identity(prompt, "name")
            prompt_id = f"{name}::{prompt_name}"
            arguments = None
            if prompt.get("arguments"):
                arguments = [
                    PromptArgumentInfo(
                        name=arg.get("name", ""),
                        title=arg.get("title"),
                        description=arg.get("description"),
                        required=arg.get("required", False),
                        raw_metadata=_raw_metadata(arg, known_arg_fields),
                    )
                    for arg in prompt["arguments"]
                ]
            prompt_info = PromptInfo(
                prompt_id=prompt_id,
                server_name=name,
                name=prompt_name,
                title=prompt.get("title"),
                description=prompt.get("description"),
                arguments=arguments,
                icons=prompt.get("icons"),
                annotations=prompt.get("annotations"),
                raw_metadata=_raw_metadata(prompt, known_prompt_fields),
            )
        except Exception as e:
            logger.warning(
                f"[{name}] Skipping unparseable prompt {_entry_label(prompt)}: {describe_exception(e)}"
            )
            continue

        entries.append((prompt_id, prompt_info))
    return entries


def _is_protocol_version_initialize_error(exc: Exception) -> bool:
    if isinstance(exc, DownstreamError):
        if exc.code == -32022:
            return True
        if exc.code != -32602:
            return False
        supported = exc.data.get("supported") if isinstance(exc.data, dict) else None
        if (
            isinstance(supported, list)
            and supported
            and all(isinstance(v, str) for v in supported)
        ):
            return True
    message = str(exc).lower()
    return (
        "protocol" in message
        and ("version" in message or PREFERRED_PROTOCOL_VERSION in message)
        and (
            "initialize" in message or "unsupported" in message or "invalid" in message
        )
    )


def _remote_headers(
    server_name: str,
    config: RemoteMcpServerConfig,
    *,
    project_root: Path | None = None,
) -> dict[str, str] | None:
    """Return remote transport headers with env-var placeholders expanded."""
    if not config.headers:
        return None
    resolution = resolve_remote_headers(
        config.headers, build_remote_header_env_lookup(project_root)
    )
    if "remote_reference_unsupported" in resolution.unavailable_env_vars.values():
        # A reference in a remote header (Consiliency/pmcp#487 plan 3.2.7):
        # typed, and the refused value is never kept.
        raise CredentialUnavailableError("remote_reference_unsupported")
    if resolution.missing_env_vars:
        raise MissingRemoteHeaderAuthError(server_name, resolution.missing_env_vars)
    return resolution.resolved_headers


def _trace_context_payload(
    trace_context: TraceContextInfo | dict[str, Any] | None,
) -> dict[str, str]:
    if trace_context is None:
        return {}
    parsed = (
        trace_context
        if isinstance(trace_context, TraceContextInfo)
        else TraceContextInfo.model_validate(trace_context)
    )
    return parsed.model_dump(exclude_none=True)


@dataclass
class PendingRequest:
    """Metadata for tracking a pending tool invocation."""

    # pmcp's own handle, which callers see (`next_request_handle`). The id on
    # the wire is only the key in `ManagedClient.pending_requests`: it must
    # not reach a caller or a log (Consiliency/pmcp#328).
    request_id: int
    server_name: str
    tool_id: str  # Empty for non-tool requests (initialize, tools/list)
    # Both stamps come from the owning ClientManager's request clock (`_clock`,
    # wall time by default); inside ClientManager they are compared only with
    # readings of that clock. Epoch seconds: handlers/cli render and subtract them.
    started_at: float  # request clock when request started
    last_heartbeat: float  # request clock of last activity
    timeout_ms: int  # Configured timeout
    future: asyncio.Future[Any]
    task_id: str | None = None
    task_status: str | None = None
    # The JSON-RPC method this request carried. Used to shape a downstream
    # notifications/cancelled (the spec forbids cancelling `initialize`), and
    # left "" for callers that don't set it.
    method: str = ""
    #: The HTTP status that refused it, if streamable HTTP answered 401 or 403.
    refused_status: int | None = None


#: Source of `ManagedClient.connection_id`: unique for the process lifetime,
#: unlike `id()`, which a later object can reuse.
_CONNECTION_IDS = itertools.count(1)


def _pins_task(method: Any) -> Any:
    """Pin `(server_name, task_id)` -- a method's first two arguments -- for
    the whole call (Consiliency/pmcp#338, rev 9): the record the request reads
    at its start cannot be evicted before its reply lands."""

    @functools.wraps(method)
    async def pinned(
        self: Any, server_name: str, task_id: str, *a: Any, **k: Any
    ) -> Any:
        with self._pinned([(server_name, task_id)]):
            return await method(self, server_name, task_id, *a, **k)

    return pinned


class TaskReply(NamedTuple):
    """A downstream reply, and the task record pmcp built from *this* reply
    (Consiliency/pmcp#338, rev 6).

    `task` is built from the reply alone, on the connection the request went
    out on, whether or not it was stored (a reply from a replaced connection
    is not). A caller uses it instead of looking the task up by
    `(server, task_id)` after the await: by then the registry may hold another
    connection's task under the same id. None when the reply carries no task
    pmcp records (no task requested, no task payload, or a reply about a
    different task than the one asked for)."""

    result: Any
    task: McpTaskRecord | None


@dataclass
class ManagedClient:
    """A managed connection to a downstream MCP server."""

    config: ResolvedServerConfig
    process: asyncio.subprocess.Process | None = None
    is_remote: bool = False
    write_stream: Any | None = None
    # The httpx2.AsyncClient pmcp owns for a streamable-HTTP downstream (mcp
    # 2.0.0's streamable_http_client() takes a caller-supplied client and does
    # not close it — see IF-0-P2-2). None for SSE and stdio downstreams, which
    # don't take one. Entered into the transport owner task's exit stack (see
    # `transport_owner_task`), so it closes with the transport; exposed here
    # so tests (and callers) can assert `.is_closed`.
    remote_http_client: httpx2.AsyncClient | None = None
    # The task that entered this remote client's transport exit stack and
    # will close it, on request via `transport_shutdown`. anyio cancel scopes
    # are bound to the task that created them, so the stack must be entered
    # and unwound in the same task — this task. None for stdio clients, which
    # have no exit stack.
    transport_owner_task: asyncio.Task[None] | None = None
    # Graceful-teardown signal the owner task parks on (`await shutdown.wait()`)
    # after publishing its streams. Set by `_close_remote_transport` to ask the
    # owner to unwind its own stack, in its own task.
    transport_shutdown: asyncio.Event | None = None
    # The SSE event limit, in bytes, that pmcp gave this connection's
    # transport (`pmcp.client.sse_limits`): the one reading of the setting
    # made for this connection. None when the transport gets no
    # such argument from pmcp -- legacy SSE -- and for
    # stdio: pmcp then configured nothing, whatever the SDK does by itself.
    sse_event_limit: int | None = None
    # Set, to the limit that was enforced, once an SSE event passed it on
    # this connection (`_fail_sse_overflow`). The connection is finished from
    # then on: its reader has stopped.
    sse_overflow_limit: int | None = None
    # Set once this connection's reader has stopped, for whatever reason:
    # nothing can answer on it any more.
    reader_ended: bool = False
    status: ServerStatus = field(
        default_factory=lambda: ServerStatus(
            name="",
            status=ServerStatusEnum.OFFLINE,
            tool_count=0,
        )
    )
    #: By the id on the wire, which stays in here (see `PendingRequest`).
    pending_requests: dict[int, PendingRequest] = field(default_factory=dict)
    # For an adopted process that was sent `initialize` already: that request's
    # id and the line that answers it. The first request here takes both.
    answered: tuple[int, bytes] | None = field(default=None, repr=False)
    read_task: asyncio.Task[None] | None = None
    # stderr reader task for stdio servers; tracked so a failed/replaced connect
    # can cancel it directly instead of relying on server-name-scoped cancellation.
    stderr_task: asyncio.Task[None] | None = None
    # Remote auth headers as RESOLVED at connect time (placeholders expanded).
    # gateway.refresh compares these against freshly-resolved headers to detect
    # token rotation in the env store, which leaves the raw config unchanged.
    resolved_remote_headers: dict[str, str] | None = None
    # Health monitoring: rolling window of response times for avg calculation
    response_times: deque[float] = field(default_factory=lambda: deque(maxlen=100))
    # Reconnect storm guard: True while a _reconnect_loop task is in flight
    reconnecting: bool = False
    # Bounded outbound path for fire-and-forget frames pmcp originates toward
    # this downstream (server->client request replies, notifications/cancelled).
    # Lazily created by `_enqueue_outbound`; a single `outbound_writer` task
    # drains the queue, recreated on demand when the previous one is done.
    outbound: asyncio.Queue[dict[str, Any]] | None = None
    outbound_writer: asyncio.Task[None] | None = None
    # Set by `_abandon_client_io`, for good. A request that was waiting on the
    # client can unwind after that: it may not begin a new writer, which nobody
    # would end.
    abandoned: bool = False
    # Forgets the group the moment it is empty (round 8, claude N-A);
    # cancelled with the client's other tasks (round 9, codex F002).
    group_watch: asyncio.Task[None] | None = None
    # The process group the downstream leads, so every kill path can reach a
    # grandchild after asyncio has reaped the leader (codex rounds 5 and 6,
    # Consiliency/pmcp#324). Set by the creator from the spawn contract
    # (`start_new_session=True` makes the pgid the pid), never looked up
    # afterwards: a leader that exits at once can be reaped before
    # `create_subprocess_exec` even returns.
    group_pgid: int | None = None
    # Which connection this is. A reconnect under the same name makes a new
    # ManagedClient with a new id, so a task record (or a teardown snapshot)
    # from the old connection can be told apart from the replacement
    # (Consiliency/pmcp#338, rev 5).
    connection_id: int = field(default_factory=lambda: next(_CONNECTION_IDS))


@dataclass
class TaskCancelCounts:
    """What a forced teardown did with one server's active MCP tasks
    (Consiliency/pmcp#349). A task that finished by itself is in neither."""

    #: The server answered `tasks/cancel` with this task, cancelled.
    cancelled: int = 0
    #: Let go without that: no cancel could be sent (the task's connection was
    #: gone, or the server does not support tasks), or the server's answer left
    #: the task unfinished or held no task pmcp could read. An empty answer or
    #: an error result does not say the task was cancelled.
    skipped: int = 0


class ServerStartError(ConnectionError):
    """A local server did not start: its command could not be run, or it ended
    or fell silent before pmcp had its tools (Consiliency/pmcp#302).

    The text says which phase failed, the exit status when it is known, and
    where the server's stderr is. It never quotes the stderr, which can hold a
    credential."""


#: How long a failed start waits for the exit status of a server that closed
#: its output, and then for the rest of its stderr to reach the log.
_START_FAILURE_WAIT_S = 1.0


def _exit_text(returncode: Any) -> str:
    """A child's ``returncode`` in words."""
    if type(returncode) is not int:
        return "it closed its output; exit status unknown"
    if returncode < 0:
        try:
            return f"ended by signal {signal.Signals(-returncode).name}"
        except ValueError:
            return f"ended by signal {-returncode}"
    return f"exit status {returncode}"


@dataclass(eq=False)
class _Start:
    """One start of a server, from the moment it is begun until its task ends.
    It owns its server's name meanwhile: nobody else writes the name's state,
    except whoever ends it (`ClientManager._end_start_now`)."""

    config: ResolvedServerConfig
    #: Begun for a lazy registration: the shared lazy start drops that itself.
    lazy: bool
    task: asyncio.Task[None] = field(init=False)
    #: What the current attempt registered, if it got that far.
    client: ManagedClient | None = None
    status: ServerStatus | None = None
    #: Another request ended it. Set before it is cancelled, and asked again
    #: at each step where a cancel that something swallowed would do harm.
    superseded: bool = False

    @property
    def name(self) -> str:
        return self.config.name


class StartRefusedError(Exception):
    """Raised by the check of a lazy start (`ensure_connected`): the server
    came up, but may not run. The check has stopped it."""


class StartOvertakenError(Exception):
    """Raised by `ensure_connected`, for a caller that gave a ``check``: the
    lazy start did not fail, another request ended or replaced it. Asking
    again may start the server. ``entry`` is the error entry, by pmcp.

    ``outdated``: asking again cannot. The server is registered with a config
    that was already replaced when this call was made, and only a refresh
    registers the current one."""

    def __init__(self, entry: str, *, outdated: bool = False) -> None:
        super().__init__(entry)
        self.entry = entry
        self.outdated = outdated


class ClientManager:
    """Manages connections to downstream MCP servers."""

    def __init__(
        self,
        max_tools_per_server: int = 100,
        max_concurrent_spawns: int = 8,
        project_root: Path | None = None,
        *,
        catalog_events: CatalogEventSink | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._catalog_events: CatalogEventSink = (
            catalog_events or _NullCatalogEventSink()
        )
        # The request clock: every PendingRequest stamp (started_at,
        # last_heartbeat, status.last_activity_at) and every comparison against
        # one (idle/ceiling timeout, health monitor, request state, cancel)
        # reads THIS, so a test can drive the idle timeout with a fake clock.
        # Wall time by default: handlers/cli render started_at as an epoch.
        self._clock: Callable[[], float] = clock if clock is not None else time.time
        self._result_guard_sink: Callable[[ResultGuardObservation], None] | None = None
        self._clients: dict[str, ManagedClient] = {}
        # The modern downstream peer (v14 MODERN, M1): its adapter while the
        # operator definition is effective, the upstream binding the gateway
        # serves (only ``local_stdio`` is qualified in this slice) and the
        # names of its tools whose schemas were refused at ingestion.
        self._modern: ModernAdapter | None = None
        # An adapter being built for a new definition (its pending requests
        # are visible, and a forced refresh cancels them), and the entry the
        # effective definition names (kept off the legacy route).
        self._modern_building: ModernAdapter | None = None
        self._modern_retiring: dict[int, ModernAdapter] = {}
        self._modern_entry: str | None = None
        # The effective definition's route allowlist (stage 1 on every route).
        self._modern_routes: frozenset[str] = frozenset()
        self._modern_binding: str | None = None
        self._modern_loopback = False
        # The gateway's server-level policy, as wired by GatewayServer; a
        # manager used on its own allows every server, as legacy does.
        self._modern_server_allowed: Callable[[str], bool] = lambda _name: True
        self._modern_limits: AdapterLimits = MODERN_DEFAULT_LIMITS
        # Per-caller partitions of the modern catalog, least recently used
        # first, and the gateway's policy generation (v14 MODERN M1c-1b).
        self._modern_exclusion_key = _ModernExclusionKey()
        self._modern_partitions: OrderedDict[Principal, _ModernPartition] = (
            OrderedDict()
        )
        # One lock per principal with a fetch in flight, and how many hold or
        # wait for it: reclaimed when that drops to zero.
        self._modern_partition_locks: dict[Principal, list[Any]] = {}
        self._modern_policy_generation: Callable[[], str] = lambda: ""
        self._tools: dict[str, ToolInfo] = {}
        #: Keyed by `(server_name, uri)`, the pair itself -- never by the
        #: `server_name::uri` policy ID, which two different pairs can spell
        #: (`("A::urn", "urn:x")` and `("A", "urn::urn:x")`): one would
        #: replace the other and an origin would vanish from the catalog.
        self._resources: dict[tuple[str, str], ResourceInfo] = {}
        self._prompts: dict[str, PromptInfo] = {}
        self._servers: dict[str, ServerStatus] = {}
        self._lazy_configs: dict[str, ResolvedServerConfig] = {}  # On-demand configs
        self._revision_id: str = _generate_revision_id()
        self._last_refresh_ts: float = time.time()
        self._max_tools_per_server = max_tools_per_server
        self._tools_left_out: dict[str, int] = {}
        # The project this object serves, BOUND at construction: the explicit
        # root, else the served one, else the one discovered from the working
        # directory NOW. Everything it loads (configs, endpoints) and every
        # credential it looks up use this one root, so a later chdir cannot
        # pair this project's endpoint with another project's credential
        # (Consiliency/pmcp#372 round 16, board round 15 claude F001).
        self._project_root: Path = bind_project_root(project_root)
        self._spawn_semaphore = asyncio.Semaphore(max_concurrent_spawns)
        # Held for decisions and teardowns, never while a server starts
        # (Consiliency/pmcp#233 P-02): a start owns its server's name instead
        # (`_connect_tasks`), and runs without the lock.
        #
        # * A start is begun with the lock held, for a name that has none, and
        #   a teardown first ends the start of its server.
        # * A start never takes the lock, so a holder may wait for one that it
        #   has ended. It never waits for one it has not (but `refresh` does
        #   for its own: `_connect_all_unlocked`).
        # * Until a start is over, only that start writes the server's state;
        #   whoever ends it marks it first (`_Start.superseded`). Anything
        #   that runs without the lock and is not the start writes by
        #   identity.
        self._lifecycle_lock = asyncio.Lock()
        # The latest request that took effect for each server, and for all of
        # them: a start requested before it is refused. Only ever raised.
        self._disconnect_floor: dict[str, int] = {}
        self._disconnect_floor_all = 0
        # The start each running start task belongs to.
        self._start_by_task: dict[asyncio.Task[Any], _Start] = {}
        # Config generation per server (Consiliency/pmcp#487 plan 3.5):
        # bumped whenever a lifecycle call brings a DIFFERENT config for the
        # name. References are resolved outside the lifecycle lock; the
        # generation is re-checked once the lock is held, and a changed one
        # discards the resolution (re-resolved once, then a typed retryable
        # ``config_changed``).
        self._config_generations: dict[str, int] = {}
        self._config_fingerprints: dict[str, str] = {}
        self._published_configs: dict[str, ResolvedServerConfig] = {}
        # Which servers' current credential their provider rejected, and the
        # one check in flight per server (Consiliency/pmcp#487 plan 3.8).
        self._credential_states = _auth_check.CredentialStates()
        self._auth_check_tasks: dict[str, asyncio.Task[None]] = {}
        # Set once by `abandon_all_now()` and never cleared: see
        # `_connect_server`.
        self._abandoned = False
        # The one start in flight per server, in two registries that are
        # never mixed (Consiliency/pmcp#491, PR 515 round 3 G1):
        # `_connect_tasks` holds the starts themselves (`_Start`), which need
        # no lock. `_lazy_starts` holds the tasks that the callers of
        # `ensure_connected` share; each takes the lifecycle lock to begin its
        # start, so only a caller that does NOT hold the lock may wait for
        # one.
        self._connect_tasks: dict[str, asyncio.Task[None]] = {}
        self._lazy_starts: dict[str, asyncio.Task[None]] = {}
        self._background_tasks: set[asyncio.Task[Any]] = set()
        self._background_task_servers: dict[asyncio.Task[Any], str | None] = {}
        self._reconnect_tasks: dict[str, asyncio.Task[None]] = {}
        # See `set_start_check`.
        self._start_check: Callable[[ResolvedServerConfig], str | None] | None = None
        # FANOUT: at most one in-flight catalog reconcile per server name, plus
        # the re-run flags a notification sets when it arrives while one is
        # already running. See `_handle_downstream_notification`.
        self._reconcile_tasks: dict[str, asyncio.Task[None]] = {}
        self._reconcile_reruns: set[str] = set()
        # Server names whose `note_*` publishes are currently suppressed, with a
        # depth so overlapping reconciles of the same name nest correctly. Keyed
        # by server so a reconcile of A never swallows a genuine publish for B.
        self._catalog_suppressed: dict[str, int] = {}
        # Every tracked downstream task. Read-only mapping: `_record_task` is
        # the one writer (`TaskRegistry.put`), and `put` applies the per-server
        # and total caps (Consiliency/pmcp#338).
        self._tasks = TaskRegistry()

    async def connect_all(
        self,
        configs: list[ResolvedServerConfig],
        retry: bool = True,
        *,
        prepared: dict[str, SpawnSecrets] | None = None,
        request: int | None = None,
    ) -> list[str]:
        """Connect to all configured servers in parallel.

        Args:
            configs: List of server configurations
            retry: Whether to retry failed connections with exponential backoff
            request: The request this call is part of, when its caller already
                took a number (`next_lifecycle_request`)

        Returns:
            List of error messages for failed connections
        """
        if request is None:
            request = next_lifecycle_request()
        if not configs:
            return []
        configs, secrets, errors = await self._prepare_request(
            configs, prepared, request
        )
        if not configs:
            return errors
        if self._abandoned:
            logger.info("Not connecting: the client manager was abandoned")
            return errors
        # One child per server, none waiting for another. Each ends the start
        # it has begun when it is cancelled, and cancelling this caller
        # cancels them all.
        unique: dict[str, ResolvedServerConfig] = {}
        for config in configs:
            unique.setdefault(config.name, config)
        results = await asyncio.gather(
            *(
                self._connect_errors(
                    name,
                    functools.partial(
                        self._connect_prepared,
                        config,
                        secrets.get(name),
                        retry,
                        request,
                    ),
                )
                for name, config in unique.items()
            )
        )
        found = dict(zip(unique, results))
        for config in configs:
            errors += found[config.name]
        self._revision_id = _generate_revision_id()
        self._last_refresh_ts = time.time()
        return errors

    # --- Request order: which start may still run ---------------------------

    def _floor(self, name: str) -> int:
        return max(self._disconnect_floor.get(name, 0), self._disconnect_floor_all)

    def _raise_floor(self, name: str, request: int) -> None:
        self._disconnect_floor[name] = max(self._disconnect_floor.get(name, 0), request)

    def is_outranked(self, name: str, request: int) -> bool:
        """Has a later disconnect, restart, refresh or shutdown of ``name``
        taken effect since ``request`` was made?"""
        return request < self._floor(name)

    def _refuse_outranked(
        self, configs: list[ResolvedServerConfig], request: int
    ) -> tuple[list[ResolvedServerConfig], list[str]]:
        """``configs`` without the ones ``request`` may no longer start, and
        an error for each of those that is not running. One that is running
        was started by the later request: its caller has a working server."""
        allowed: list[ResolvedServerConfig] = []
        errors: list[str] = []
        for config in configs:
            if not self.is_outranked(config.name, request):
                allowed.append(config)
            elif not self.is_server_online(config.name):
                message = superseded_message(config.name)
                logger.info(message)
                errors.append(message)
        return allowed, errors

    def _ended_by_teardown(self, name: str) -> Exception:
        """What a caller that was not cancelled sees when a teardown cancelled
        the start it was waiting for: never a ``CancelledError``."""
        if self._abandoned:
            return _ManagerAbandoned(
                f"Not connecting {name}: the client manager was abandoned"
            )
        return _StartSuperseded(name)

    # --- Secret references: resolve outside the lock (plan 3.5) -------------

    @staticmethod
    def _fingerprint(config: ResolvedServerConfig) -> str:
        """What makes two configs for one name the same spawn (plan 3.5)."""
        try:
            return json.dumps(
                [
                    config.config.model_dump(mode="json"),
                    sorted(config.credential_sources.items()),
                    config.resolve_secret_refs,
                    config.trust_tool_hints,
                ],
                sort_keys=True,
                default=str,
            )
        except (TypeError, ValueError, AttributeError):
            return repr(config)

    def publish_config(self, config: ResolvedServerConfig) -> int:
        """Publish ``config`` as THE config for its name; the name's generation.

        Called where the manager is handed a replacement -- connect, connect
        all, restart, refresh, lazy registration, adoption, and
        ``prepare_validated`` for ``gateway.refresh`` -- never by a resolution
        or a reconnect (#499 r1 G1). A config whose fingerprint differs from
        the published one bumps the generation, so every resolution in
        flight for the old one is discarded.

        Raises ``ValueError`` for a name reserved for first-party Skills
        while the operator's S0 switch is on: nothing is published for it.
        """
        name = config.name
        if _reserved_name(name):
            raise ValueError(RESERVED_NAME_REFUSAL)
        fingerprint = self._fingerprint(config)
        if self._config_fingerprints.get(name) != fingerprint:
            self._config_fingerprints[name] = fingerprint
            self._config_generations[name] = self._config_generations.get(name, 0) + 1
        self._published_configs[name] = config
        return self._config_generations.get(name, 0)

    def bump_config_generation(self, name: str) -> None:
        """Invalidate any resolution in flight for ``name`` without a new config.

        The published config stays; a resolution started before this is
        re-resolved against it (plan 3.5).
        """
        self._config_generations[name] = self._config_generations.get(name, 0) + 1

    def _config_replaced(self, config: ResolvedServerConfig) -> bool:
        """Has a different config been published for ``config``'s name?"""
        published = self._config_fingerprints.get(config.name)
        return published is not None and published != self._fingerprint(config)

    def _current_config(self, name: str) -> ResolvedServerConfig | None:
        """The config published for ``name`` now, if any."""
        return self._published_configs.get(name)

    def set_start_check(
        self, check: Callable[[ResolvedServerConfig], str | None]
    ) -> None:
        """Install the policy check that every start and adoption asks, with
        the lifecycle lock held, about the very config it uses.

        Whoever asks for a start has judged a config too, but the start may
        use another one, published while it waited for the lock or for its
        secrets. ``check`` gives the message of a refusal, or ``None``."""
        self._start_check = check

    def _start_refusal(self, config: ResolvedServerConfig) -> str | None:
        if self._start_check is None:
            return None
        try:
            return self._start_check(config)
        except Exception as e:  # noqa: BLE001 - a failed check is a refusal
            logger.warning(f"Policy check failed: {type(e).__name__}")
            return StartRefusal(
                f"Refused to start {config.name}: the policy check failed."
            )

    def _refuse_if_denied(self, config: ResolvedServerConfig) -> None:
        refusal = self._start_refusal(config)
        if refusal is not None:
            raise _StartDenied(refusal)

    async def prepare_spawn(self, config: ResolvedServerConfig) -> SpawnSecrets:
        """Resolve ``config``'s secret references, OUTSIDE the lifecycle lock.

        Never publishes ``config`` (#499 r1 G1): it records the generation
        current when the resolution started and ``config``'s fingerprint,
        and the lock-time check discards it if either no longer matches the
        published config. Raises :class:`CredentialUnavailableError` (typed,
        value-free). A config the loader marked ``credential_unavailable``
        fails with that reason -- except a host reason (the token file, the
        platform), which is looked up again now (plan 3.1, #499 r1 N5).

        When that host reason no longer holds, it is CLEARED on ``config``
        itself -- the shared published or lazy object -- so the spawn check
        proceeds (#499 r2 A6, r3 R3-N3). Harmless: a token lost again fails
        this resolution with the same host reason, a config-intrinsic reason
        is never cleared, and the fingerprint does not include it.
        """
        generation = self._config_generations.get(config.name, 0)
        fingerprint = self._fingerprint(config)
        stored = config.credential_unavailable
        if isinstance(stored, str):
            if stored not in _secret_refs.HOST_REASONS:
                raise CredentialUnavailableError(stored)
            current = _secret_refs.static_failure(config)
            if current is not None:
                raise CredentialUnavailableError(current)
            # The host condition is fixed: the cached host-only reason no
            # longer stands, so the spawn check proceeds (#499 r2 A6). A
            # config-intrinsic reason (trust, grammar) is never cleared, and
            # the spawn still needs this fresh resolution.
            config.credential_unavailable = None
        if not isinstance(config.config, LocalMcpServerConfig):
            return SpawnSecrets({}, generation, fingerprint)
        overlay = await _secret_refs.resolve_spawn_env(config)
        return SpawnSecrets(overlay, generation, fingerprint)

    def _stale(self, config: ResolvedServerConfig, secrets: SpawnSecrets) -> bool:
        """Was ``secrets`` resolved for a config that is no longer published?"""
        name = config.name
        if name not in self._config_fingerprints:
            return False  # nothing published for the name: nothing replaced it
        return (
            self._config_generations.get(name, 0) != secrets.generation
            or self._config_fingerprints[name] != secrets.fingerprint
            or self._fingerprint(config) != secrets.fingerprint
        )

    def _record_unavailable(self, name: str, reason: str) -> str:
        """Report a typed resolution failure on ``name`` (never over a live
        instance, or one that another request is starting).

        ``reason`` is a ``credential_state`` constant; the text is value-free.
        """
        if reason not in REASONS:
            reason = OUTPUT_INVALID
        state = f"credential_unavailable ({reason})"
        message = with_next_step(f"Failed to connect to {name}: {state}", reason)
        status = self._servers.get(name)
        if self._live_start(name) is None and (
            status is None or status.status != ServerStatusEnum.ONLINE
        ):
            if status is None:
                status = ServerStatus(
                    name=name, status=ServerStatusEnum.ERROR, tool_count=0
                )
                self._servers[name] = status
            status.status = ServerStatusEnum.ERROR
            status.last_error = state
            status.startup_phase = status.refusal_advice = None
            status.login_refused = False
        logger.warning(message)
        return message

    # --- Provider credential checks (plan 3.8) -------------------------------

    def credential_rejected(self, name: str) -> bool:
        """Did the provider reject the credential ``name`` was last started with?"""
        return self._credential_states.rejected(name)

    def rejected_names(self) -> list[str]:
        return [
            n for n in self._credential_states.names() if self.credential_rejected(n)
        ]

    def forget_credential(self, name: str) -> None:
        """The credential ``name`` was started with is gone: drop its
        rejection and any check still in flight."""
        self._cancel_auth_check(name)
        self._credential_states.forget(name)

    def configured_names(self) -> set[str]:
        """The names whose published config came from a config file."""
        return {
            name
            for name, config in self._published_configs.items()
            if config.source != "manifest"
        }

    def _start_auth_check(
        self,
        name: str,
        child_env: Mapping[str, str | None],
        credential: _auth_check.SpawnCredential | None,
        *,
        complete: bool = True,
    ) -> None:
        """Record a successful spawn and check its credential in the background.

        ``child_env`` is the environment the child was started with (unless
        ``complete`` is false: as much of it as is known), and ``credential``
        the value taken from it: nothing is looked up again. Synchronous, and
        a failure here never reaches the connect: the check runs in a task of
        its own, outside the lifecycle lock, so it neither delays nor aborts
        the connect. A check still in flight for an earlier spawn is
        cancelled; its answer would not count.
        """
        self._cancel_auth_check(name)
        try:
            ticket = self._credential_states.spawned(
                name, child_env, credential, complete=complete
            )
        except Exception as exc:  # noqa: BLE001 - by type only: value-free
            logger.warning(f"[{name}] auth_check not started: {type(exc).__name__}")
            return
        if ticket is None or credential is None:
            return
        task = asyncio.create_task(
            self._run_auth_check(ticket, credential), name=f"auth-check-{name}"
        )
        self._auth_check_tasks[name] = task
        self._track_background_task(task, name)

        def forget(done: asyncio.Task[None]) -> None:
            if self._auth_check_tasks.get(name) is done:
                self._auth_check_tasks.pop(name, None)

        task.add_done_callback(forget)

    def _cancel_auth_check(self, name: str) -> None:
        _cancel_without_waiting(self._auth_check_tasks.pop(name, None))

    async def _run_auth_check(
        self,
        ticket: _auth_check.CheckTicket,
        credential: _auth_check.SpawnCredential,
    ) -> None:
        outcome = await _auth_check.run_auth_check(credential)
        if self._credential_states.answer(ticket, outcome) and outcome == "rejected":
            logger.warning(
                f"[{ticket.name}] credential_rejected: the provider rejected the "
                "credential this server was started with"
            )

    async def _prepare_configs(
        self,
        configs: list[ResolvedServerConfig],
        prepared: dict[str, SpawnSecrets] | None = None,
    ) -> tuple[dict[str, SpawnSecrets], list[str], dict[str, str]]:
        """Resolve every config (concurrently, bounded by the ``op`` cap).

        ``prepared``: resolutions a caller already made (``gateway.refresh``
        resolves before its disconnect loop). Returns
        ``(secrets by name, error messages, failed name -> typed reason)``.
        """
        secrets: dict[str, SpawnSecrets] = {}
        todo: list[ResolvedServerConfig] = []
        for config in configs:
            if prepared is not None and config.name in prepared:
                secrets[config.name] = prepared[config.name]
            elif config.name not in secrets and config not in todo:
                todo.append(config)

        async def prepare_one(config: ResolvedServerConfig) -> SpawnSecrets | str:
            # A failure is its reason (value-free); anything else untyped is
            # ``output_invalid`` -- never a spawn without its resolution.
            try:
                return await self.prepare_spawn(config)
            except CredentialUnavailableError as exc:
                return exc.reason
            except Exception:  # noqa: BLE001 - typed below, never rendered
                return OUTPUT_INVALID

        results = await asyncio.gather(*(prepare_one(config) for config in todo))
        errors: list[str] = []
        failed: dict[str, str] = {}
        for config, result in zip(todo, results):
            if isinstance(result, str):
                errors.append(self._record_unavailable(config.name, result))
                failed[config.name] = result
            else:
                secrets[config.name] = result
        return secrets, errors, failed

    async def prepare_validated(
        self, configs: list[ResolvedServerConfig]
    ) -> ValidatedSpawns:
        """THE pre-teardown discipline of every lifecycle path that replaces a
        running server: ``gateway.refresh``, ``ClientManager.refresh`` and
        ``restart_server`` (plan 3.5; #499 r2 A5, r3 R3-N1).

        Publishes ``configs``, resolves them outside the lifecycle lock, then
        -- under the lock, BEFORE the caller tears anything down -- checks each
        resolution against the config published now. A config replaced while it resolved is re-resolved
        once, outside the lock, against the CURRENT published config, and
        checked again. A second change (``config_changed``) or a failed
        lookup puts the name in ``held``: the caller keeps its running
        instance up and spawns nothing for it. The returned ``configs`` carry
        each replacement in place of the config it superseded.
        """
        kept, refused = _without_reserved_names(configs)
        reserved = {config.name for config in configs} - {c.name for c in kept}
        kept = self._without_modern_entry(kept)
        for config in kept:
            self.publish_config(config)
        current = list(kept)
        secrets, errors, failed = await self._prepare_configs(current)
        errors = refused + errors
        held: dict[str, str] = dict(failed)
        denied: dict[str, str] = {}
        for name in reserved:
            held[name] = OUTPUT_INVALID
        for attempt in range(2):
            async with self._lifecycle_lock:
                stale = {
                    config.name
                    for config in current
                    if config.name not in held
                    and config.name in secrets
                    and self._stale(config, secrets[config.name])
                }
            if not stale:
                break
            if attempt == 1:
                for name in sorted(stale):
                    errors.append(self._record_unavailable(name, CONFIG_CHANGED))
                    held[name] = CONFIG_CHANGED
                break
            replaced: list[ResolvedServerConfig] = []
            for index, config in enumerate(current):
                if config.name not in stale:
                    continue
                secrets.pop(config.name, None)
                replacement = self._current_config(config.name)
                if replacement is None:
                    errors.append(self._record_unavailable(config.name, CONFIG_CHANGED))
                    held[config.name] = CONFIG_CHANGED
                    continue
                refusal = self._start_refusal(replacement)
                if refusal is not None:
                    errors.append(refusal)
                    held[config.name] = CONFIG_CHANGED
                    denied[config.name] = refusal
                    continue
                current[index] = replacement
                replaced.append(replacement)
            more, more_errors, more_failed = await self._prepare_configs(replaced)
            secrets.update(more)
            errors += more_errors
            held.update(more_failed)
        return ValidatedSpawns(current, secrets, errors, held, denied)

    async def _prepare_request(
        self,
        configs: list[ResolvedServerConfig],
        prepared: dict[str, SpawnSecrets] | None,
        request: int,
    ) -> tuple[list[ResolvedServerConfig], dict[str, SpawnSecrets], list[str]]:
        """Publish ``configs`` and resolve them, without the lifecycle lock:
        the ones to connect, their resolutions, and error messages.

        A config not already resolved by the caller (``prepared``) is
        published first: the caller is handing it over as the config for its
        name. A server that ``request`` may no longer start
        (`_refuse_outranked`) is refused before anything is published, since
        its config is older than the one the later request brought.
        """
        configs, errors = _without_reserved_names(configs)
        configs = self._without_modern_entry(configs)
        configs, outranked = self._refuse_outranked(configs, request)
        errors += outranked
        for config in configs:
            if prepared is None or config.name not in prepared:
                self.publish_config(config)
        secrets, more_errors, failed = await self._prepare_configs(configs, prepared)
        errors += more_errors
        return [c for c in configs if c.name not in failed], secrets, errors

    async def _connect_prepared(
        self,
        config: ResolvedServerConfig,
        secrets: SpawnSecrets | None,
        retry: bool,
        request: int,
    ) -> str | None:
        """Connect ``config``'s server for ``request``. Raises what the start
        failed with; returns an error message when nothing could be started,
        or when the policy refuses the config (`_begin_start`).

        A config whose published config changed while it was resolved is never
        spawned (#499 r1 G1): the CURRENT published config is re-resolved
        once, never the caller's superseded object, and spawned in its place.
        A second change is a typed retryable ``config_changed``."""
        name = config.name
        for attempt in range(2):
            # Asked again when the start begins, with the lock held.
            stale = (
                secrets is not None
                and self._stale(config, secrets)
                and not self.is_server_online(name)
                and not self.is_outranked(name, request)
            )
            if not stale:
                try:
                    await self._connect_singleflight(
                        config, retry=retry, secrets=secrets, request=request
                    )
                    return None
                except _StartDenied as denied:
                    return denied.refusal
                except _ResolutionStale:
                    pass
            current = self._current_config(name)
            if attempt or current is None:
                break
            # Asked before its secrets are looked up as well.
            refusal = self._start_refusal(current)
            if refusal is not None:
                return refusal
            found, errors, failed = await self._prepare_configs([current])
            if failed:
                return errors[0]
            config, secrets = current, found.get(name)
        return self._record_unavailable(name, CONFIG_CHANGED)

    async def _connect_errors(
        self, name: str, connect: Callable[[], Awaitable[str | None]]
    ) -> list[str]:
        """``connect_all``'s error entries for one server: what it failed
        with, or the message it returns when nothing could be started."""
        try:
            refused = await connect()
        except _StartSuperseded:
            logger.info(superseded_message(name))
            return [superseded_message(name)]
        except Exception as e:
            described = describe_exception(e)
            logger.error(f"Failed to connect to {name}: {described}")
            # `gateway.provision` reads sign-in data (a `WWW-Authenticate`
            # challenge, URL elicitation JSON) back out of the returned
            # string, so a plain error keeps its own text there: redacted or
            # cut, it no longer parses. A group's own text names nothing, so
            # its causes are returned as they are logged
            # (Consiliency/pmcp#365).
            grouped = next(_iter_leaf_exceptions(e)) is not e
            returned = described if grouped else exception_text(e)
            return [f"Failed to connect to {name}: {returned}"]
        return [] if refused is None else [refused]

    async def _connect_all_unlocked(
        self,
        configs: list[ResolvedServerConfig],
        retry: bool = True,
        secrets: dict[str, SpawnSecrets] | None = None,
    ) -> list[str]:
        """`refresh`'s connects. It has just torn everything down and holds
        the lifecycle lock until they are over: the one exception to the rule
        that no holder waits for a start it has not ended. A start never takes
        the lock, so this ends; nothing in pmcp calls `refresh`, whose
        ``gateway.refresh`` connects through `connect_all`."""
        if not configs:
            return []
        if self._abandoned:
            # A refresh that held the lock across `abandon_all_now()` ends
            # here rather than logging one refused connect per server.
            logger.info("Not connecting: the client manager was abandoned")
            return []
        starts: dict[str, _Start] = {}
        errors: list[str] = []
        for config in configs:
            if config.name not in starts and not self.is_server_online(config.name):
                try:
                    starts[config.name] = self._begin_start(
                        config, _with_overlay(secrets, config.name), retry=retry
                    )
                except _StartDenied as denied:
                    errors.append(denied.refusal)
        await self._await_started(starts.values())
        for config in configs:
            start = starts.get(config.name)
            if start is not None:
                errors += await self._connect_errors(
                    config.name, functools.partial(self._outcome_of, start)
                )

        self._revision_id = _generate_revision_id()
        self._last_refresh_ts = time.time()

        return errors

    # --- Starts: one owner per server name ----------------------------------

    def _live_start(self, name: str) -> _Start | None:
        """The start in flight for ``name``, if there is one."""
        task = _live(self._connect_tasks.get(name))
        return None if task is None else self._start_by_task.get(task)

    def _current_start(self) -> _Start | None:
        """The start whose task is running now. ``None`` for an adoption."""
        task = asyncio.current_task()
        return None if task is None else self._start_by_task.get(task)

    def _refuse_if_superseded(self) -> None:
        """Stop the running start here if another request has ended it. Its
        cancel does that already; this is for a cancel that something
        swallowed. There is no await between this and what it guards."""
        start = self._current_start()
        if start is not None and start.superseded:
            raise _StartSuperseded(start.name)

    def _begin_start(
        self,
        config: ResolvedServerConfig,
        secrets: SpawnSecrets | None,
        *,
        retry: bool = True,
        lazy: bool = False,
    ) -> _Start:
        """Begin the one start of ``config``'s server. Synchronous, with the
        lifecycle lock held and no other start of the name in flight.

        Every start begins here, so this is where the policy is asked about
        the config that is really used (`set_start_check`). A refused one
        raises `_StartDenied`: nothing was started or changed."""
        self._refuse_if_denied(config)
        registered = self._lazy_configs.get(config.name)
        if (
            not lazy
            and registered is not None
            and registered.trust_tool_hints != config.trust_tool_hints
            and self._config_replaced(registered)
        ):
            # Withdraw superseded hint authority, which the teardown of a
            # restart may have restored. Other changes of the config keep
            # their recovery from a failed start.
            self._lazy_configs.pop(config.name, None)
        start = _Start(config, lazy)
        start.task = asyncio.create_task(self._run_start(start, secrets, retry))
        self._start_by_task[start.task] = start
        start.task.add_done_callback(lambda t: self._start_by_task.pop(t, None))
        self._track_background_task(start.task, start.name)
        self._register_start(self._connect_tasks, start.name, start.task)
        return start

    async def _run_start(
        self, start: _Start, secrets: SpawnSecrets | None, retry: bool
    ) -> None:
        """The task of ``start``: connect, then record the outcome, with no
        await in between. Whoever ended the start records it instead."""
        config = start.config
        try:
            # ``secrets`` only when a resolution exists: the one-argument
            # call is unchanged for every config without references.
            connect = self._connect_with_retry if retry else self._connect_server
            if secrets is None:
                await connect(config)
            else:
                await connect(config, secrets)
        except asyncio.CancelledError:
            if not start.superseded and not self._abandoned:
                self._record_start_failure(start, _INTERRUPTED)
            raise
        except Exception as e:
            if not start.superseded:
                self._record_start_failure(start, describe_exception(e))
            raise
        if not start.lazy and self.is_server_online(start.name):
            self._lazy_configs.pop(start.name, None)

    def _record_start_failure(self, start: _Start, text: str) -> None:
        status = self._servers.get(start.name)
        if status is not None:
            status.status = ServerStatusEnum.ERROR
            status.last_error = text

    def _publish_start_status(self, name: str, status: ServerStatus) -> None:
        """Make ``status`` the name's, for a connect that has just cleaned up
        what the name had before."""
        self._refuse_if_superseded()
        start = self._current_start()
        if start is not None:
            start.status = status
        self._servers[name] = status

    def _mark_superseded(self, tasks: Iterable[asyncio.Task[Any]]) -> None:
        for task in tasks:
            start = self._start_by_task.get(task)
            if start is not None:
                start.superseded = True

    def _end_start_now(self, start: _Start) -> None:
        """End ``start`` for another request, or for its cancelled requester.
        Synchronous: its process is dead and its client gone on return, and
        the task ends by itself. One that has finished is left alone: its
        server is online, or it has recorded why it is not.

        The registry entry stays until the task is over, so that no second
        start of the name begins beside it."""
        if start.task.done():
            return
        name, managed = start.name, start.client
        start.superseded = True
        start.task.cancel()
        if managed is not None and self._clients.get(name) is managed:
            self._abandon_client_io(name, managed)
            self._clients.pop(name, None)
            self._remove_server_indexes(name)
        if (
            start.status is not None
            and start.status.status == ServerStatusEnum.CONNECTING
        ):
            start.status.status = ServerStatusEnum.ERROR
            start.status.last_error = _handshake_error(asyncio.CancelledError())

    async def _stop_starts(self, starts: Iterable[_Start]) -> None:
        """End ``starts`` and wait until their tasks are over, with the
        lifecycle lock held. The wait may be cancelled: they are ended by then,
        and each task finishes by itself."""
        ending = [start for start in starts if not start.task.done()]
        for start in ending:
            self._end_start_now(start)
        if ending:
            await asyncio.wait({start.task for start in ending})

    def _forget_ended_start(self, start: _Start) -> None:
        """What a disconnect that ends ``start`` leaves of its server: the same
        as if it had connected first (`_forget_disconnected`). A lazy start
        still has its registration. A replaced config is not registered."""
        config = start.config
        kept = None if start.lazy or self._config_replaced(config) else config
        self._forget_disconnected(start.name, kept)

    async def _outlast_start(self, name: str) -> bool:
        """Wait, without the lifecycle lock, for a start of ``name`` that is
        not a shared lazy one. Was the last one ended by another request?"""
        ended = False
        while _live(self._lazy_starts.get(name)) is None:
            start = self._live_start(name)
            if start is None:
                break
            await asyncio.wait({start.task})
            ended = start.superseded
        return ended

    async def _await_started(self, starts: Iterable[_Start]) -> None:
        """Wait, in their requester's own frame, until the starts it has begun
        are over. A cancelled requester ends the ones that are not, all of
        them synchronously, and then sees its own cancel. A start that has
        finished is left alone.

        `asyncio.wait`, not `await task`: that would raise the start's own
        cancellation here, where it looks like the requester's."""
        begun = list(starts)
        try:
            if begun:
                await asyncio.wait({start.task for start in begun})
        finally:
            for start in begun:
                self._end_start_now(start)

    async def _outcome_of(self, start: _Start) -> None:
        """Raise what ``start``, which is over, failed with, if it did. Never
        suspends, and never raises a ``CancelledError``: its requester was not
        cancelled."""
        if start.superseded:
            raise self._ended_by_teardown(start.name)
        if start.task.cancelled():
            raise _StartInterrupted(start.name)
        start.task.result()

    def _may_ask_again(self, start: _Start, request: int) -> bool:
        """Another request ended ``start``, which was begun for ``request``,
        and nothing outranks that: an earlier disconnect that took its turn
        only now, or an adoption."""
        return (
            start.superseded
            and not self._abandoned
            and not self.is_outranked(start.name, request)
        )

    async def _connect_singleflight(
        self,
        config: ResolvedServerConfig,
        retry: bool = True,
        secrets: SpawnSecrets | None = None,
        *,
        request: int | None = None,
    ) -> None:
        """Connect ``config``'s server, for one ``request``: one start per
        name at a time, whoever asks. Not with the lifecycle lock held.

        The lock is held only to decide. The questions, in this order: is the
        server online; is it starting (then wait for that start, without the
        lock and without owning it, and ask again); does a later request
        outrank this one; was the config replaced. Otherwise this caller
        begins the start, and owns it: when the caller is cancelled, so is the
        start.

        A caller never takes over the outcome of a start it did not begin.
        When another request ends the one it did begin, and does not outrank
        this one, it asks again. Each round needs another start or teardown to
        have finished.

        A caller that is not cancelled never sees a ``CancelledError``: a
        start that ended by a cancel is `_StartSuperseded` (another request
        ended it), `_ManagerAbandoned` (the gateway is shutting down) or
        `_StartInterrupted` (one of its own requests to the server was
        cancelled). ``_ResolutionStale``: ``secrets`` is not the resolution of
        the published config any more.
        """
        if request is None:
            request = next_lifecycle_request()
        name = config.name
        while True:
            async with self._lifecycle_lock:
                if self.is_server_online(name):
                    return
                running = self._live_start(name)
                if running is None:
                    # After `abandon_all_now()` the attempt itself is refused,
                    # and says why (`_connect_server`).
                    if self.is_outranked(name, request) and not self._abandoned:
                        raise _StartSuperseded(name)
                    if secrets is not None and self._stale(config, secrets):
                        raise _ResolutionStale()
                    start = self._begin_start(config, _nonempty(secrets), retry=retry)
            # No suspension between the begin and the wait: leaving the lock
            # does not suspend.
            if running is not None:
                await asyncio.wait({running.task})
                continue
            await self._await_started([start])
            if self._may_ask_again(start, request):
                continue
            await self._outcome_of(start)
            return

    def _register_start(
        self,
        registry: dict[str, asyncio.Task[None]],
        name: str,
        task: asyncio.Task[None],
    ) -> asyncio.Task[None]:
        """Publish ``task`` in ``registry`` (`_connect_tasks` or
        `_lazy_starts`) as the one start in flight for ``name``.

        The task drops its own entry, when it is done and only if it is
        still the registered one. No waiter does: a waiter can be cancelled
        (at every await, inside a cancelled scope) while the start lives on,
        and would either strand a finished task here, so that every later
        caller meets it, or drop a live one, so that a second start begins
        beside it. The outcome is retrieved here too, for a start whose
        every waiter has gone.

        A done-callback runs one loop pass after the task ended, and another
        caller may run first. So nobody joins an entry whose task is done
        (`_live`), and a lazy start also drops its own entry as it ends
        (`_connect_lazy`); the callback is the fallback for a
        start that ended any other way.

        Whoever waits for a start it did not create waits with
        ``asyncio.wait``, which neither cancels the start when the waiter is
        cancelled nor raises the start's outcome: a ``CancelledError`` out of
        it is only ever the waiter's own, and ``task.cancelled()`` afterwards
        means the start itself was cancelled.
        """
        registry[name] = task

        def forget(done: asyncio.Task[None]) -> None:
            if registry.get(name) is done:
                registry.pop(name, None)
            if not done.cancelled():
                done.exception()

        task.add_done_callback(forget)
        return task

    def _watch_server_group(self, name: str, managed: ManagedClient) -> None:
        """Forget a stdio server's group -- spawned or adopted -- the moment
        it is observed empty, so a later teardown never trusts an id that a
        pid wrap handed to another group (round 8, claude N-A). The watcher
        is the server's background task, cancelled with it."""
        if managed.process is not None and managed.group_pgid is not None:
            managed.group_watch = self._track_background_task(
                asyncio.create_task(watch_group(managed.process, managed.group_pgid)),
                name,
            )

    def _track_background_task(
        self, task: _TaskT, server_name: str | None = None
    ) -> _TaskT:
        self._background_tasks.add(task)
        self._background_task_servers[task] = server_name
        task.add_done_callback(self._background_tasks.discard)
        task.add_done_callback(lambda t: self._background_task_servers.pop(t, None))
        return task

    async def _cancel_background_tasks(
        self,
        *,
        server_name: str | None = None,
        exclude: set[asyncio.Task[Any]] | None = None,
    ) -> None:
        # Copy so we never mutate a caller's set, and always exclude the running
        # task: a connect/reconnect task scoped to this server name must never
        # cancel a gather() containing itself (that self-cancel recurses until
        # RecursionError and leaves the server stuck in ERROR).
        tasks = self._background_tasks_for(server_name=server_name, exclude=exclude)
        self._mark_superseded(tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            # `asyncio.wait`, not `gather`: a cancelled `gather` still waits for
            # every child to finish, so a cancelled caller would wait out a
            # child that ignores cancellation (Consiliency/pmcp#324).
            await asyncio.wait(tasks)
            for task in tasks:
                _retrieve_outcome(task)
        self._background_tasks.difference_update(task for task in tasks if task.done())
        for task in tasks:
            if task.done():
                self._background_task_servers.pop(task, None)

    def _cancel_background_tasks_now(self, *, server_name: str | None = None) -> None:
        """`_cancel_background_tasks` without the wait: for a cancelled
        teardown, which must not await (Consiliency/pmcp#324)."""
        tasks = self._background_tasks_for(server_name=server_name)
        self._mark_superseded(tasks)
        for task in tasks:
            _cancel_without_waiting(task)

    def _background_tasks_for(
        self,
        *,
        server_name: str | None = None,
        exclude: set[asyncio.Task[Any]] | None = None,
    ) -> list[asyncio.Task[Any]]:
        exclude = set(exclude) if exclude else set()
        current = asyncio.current_task()
        if current is not None:
            exclude.add(current)
        return [
            task
            for task in self._background_tasks
            if task not in exclude
            and not task.done()
            and (
                server_name is None
                or self._background_task_servers.get(task) == server_name
                or task is self._reconnect_tasks.get(server_name)
                or task is self._connect_tasks.get(server_name)
                or task is self._lazy_starts.get(server_name)
            )
        ]

    @staticmethod
    def _next_request_id(managed: ManagedClient) -> int:
        """An id for a new request on ``managed``: random, and not one it is
        waiting on. A server that prints what a caller sent would otherwise let
        that caller answer another one's request: the text only has to hold a
        response frame with the next id (Consiliency/pmcp#328).

        A forged frame now hits one given pending request with a chance of
        about 1 in 2 billion. That makes a guess unlikely, not impossible:
        each further frame is another try."""
        while True:
            request_id = new_request_id()
            if request_id not in managed.pending_requests:
                return request_id

    def register_lazy_configs(self, configs: list[ResolvedServerConfig]) -> None:
        """Register configs for lazy (on-demand) server connections.

        These servers won't connect until first use via ensure_connected().

        Args:
            configs: List of server configurations to register for lazy start
        """
        configs, _refused = _without_reserved_names(configs)
        configs = self._without_modern_entry(configs)
        for config in configs:
            name = config.name
            # Publish the resolved definition even if a failed disconnect
            # left the previous client running. That client's hint authority
            # must not survive a replacement that is now meant to be lazy.
            self.publish_config(config)
            if name in self._clients:
                logger.debug(
                    f"Server {name} already connected, skipping lazy registration"
                )
                continue

            self._lazy_configs[name] = config
            if self._live_start(name) is not None and name in self._servers:
                # That start's entry: replaced, it would not show the server
                # as online once it is.
                continue
            # Create LAZY status entry so server appears in status listings
            self._servers[name] = ServerStatus(
                name=name,
                status=ServerStatusEnum.LAZY,
                tool_count=0,
            )
            logger.info(f"Registered lazy server: {_lazy_log_name(config)}")

    def prune_lazy_configs(self, keep_names: set[str]) -> None:
        """Drop on-demand (lazy) configs whose name is not in ``keep_names``.

        Used by ``gateway.refresh`` to reconcile the lazy set to the freshly
        resolved keep-set so a server that is now removed / policy-denied /
        missing-auth can no longer be lazily started via ``ensure_connected()``.
        Also clears its lingering ``LAZY`` status entry. Connected servers are
        untouched (they are reconciled by the refresh diff, not here).

        Only a name that IS registered for lazy start is withdrawn
        (`drop_lazy_config`). A lazy start whose server is no longer a lazy
        name -- another caller connected it meanwhile -- is not this call's
        to cancel, whatever ``keep_names`` says (Consiliency/pmcp#491, PR 515
        round 5 I2).
        """
        for name in list(self._lazy_configs):
            if name not in keep_names:
                self.drop_lazy_config(name)

    def drop_lazy_config(self, name: str) -> None:
        """Withdraw ONE server's lazy registration, and its lingering
        ``LAZY`` status entry: it can no longer be started on demand. A name
        that is not registered for lazy start is left alone.

        The lazy start in flight for it must not bring up the server that
        was just withdrawn (Consiliency/pmcp#491, PR 515 round 4 H1). This
        is synchronous and its callers do not hold the lifecycle lock, so
        that start is in one of three states:

        * queued for the lock, or connecting: it is cancelled, without
          waiting. One that was connecting ends its start and clears what
          that left (`_connect_lazy`);
        * its server is already ONLINE: it is not cancelled (round 5 I2).
          If it is the start that connected the server and has not run
          again yet, it finds the registration gone when it does, and tears
          down the server it just started. If another caller connected the
          server, the start ends as a success once it has the lock, and the
          server is that caller's.
        """
        if self._lazy_configs.pop(name, None) is None:
            return
        if not self.is_server_online(name):
            _cancel_without_waiting(self._lazy_starts.pop(name, None))
        status = self._servers.get(name)
        if status is not None and status.status == ServerStatusEnum.LAZY:
            self._servers.pop(name, None)

    async def ensure_connected(
        self,
        server_name: str,
        *,
        check: Callable[[str], Awaitable[None]] | None = None,
    ) -> bool:
        """Ensure a server is connected, triggering lazy-start if needed.

        Args:
            server_name: Name of the server to ensure is connected
            check: Awaited with the name once a start this call begins has
                connected the server. It runs in the shared start, so it also
                runs when every caller has gone (Consiliency/pmcp#507).

        Returns:
            True if server is online, False if connection failed

        Raises:
            ValueError: If server is not registered (neither connected nor lazy)
            StartRefusedError: What the check of the shared start raised, for
                every caller waiting for that start
            StartOvertakenError: Another request ended the start, also one
                made before this call; or one had already replaced the config
                that is registered (``outdated``). Only for a caller that gave
                a ``check``; any other gets False
        """
        request = next_lifecycle_request()
        was_lazy = server_name in self._lazy_configs
        generation = self._config_generations.get(server_name, 0)

        def overtaken(message: str) -> bool:
            logger.info(message)
            if check is not None:
                raise StartOvertakenError(message)
            return False

        def replaced() -> bool:
            """The start may not use the config that is registered.

            A connect or restart that brought a new config and then failed, or
            was stopped, leaves the server registered with the one it ran
            before. No later call can start that, and none starts the new one:
            what a tool call may start is judged by the registration."""
            registered = self._lazy_configs.get(server_name)
            if (
                registered is None
                or not self._config_replaced(registered)
                or self._config_generations.get(server_name, 0) != generation
            ):
                return overtaken(
                    f"Failed to connect to {server_name}: "
                    "another request changed its configuration"
                )
            message = (
                f"Failed to connect to {server_name}: it is registered with a "
                "configuration that has been replaced"
            )
            logger.info(message)
            if check is not None:
                raise StartOvertakenError(message, outdated=True)
            return False

        # Resolve the server's references BEFORE taking the lifecycle lock
        # (Consiliency/pmcp#487 plan 3.5); re-checked under it.
        secrets: SpawnSecrets | None = None
        outdated = False
        attempts = 0
        while True:
            # The server may be starting without being registered for lazy
            # start: at startup, in a refresh, a restart or a reconnect.
            if await self._outlast_start(server_name):
                was_lazy = True
            candidate = self._lazy_configs.get(server_name)
            if (
                candidate is not None
                and not self.is_server_online(server_name)
                and _live(self._lazy_starts.get(server_name)) is None
            ):
                try:
                    secrets = await self.prepare_spawn(candidate)
                except CredentialUnavailableError as exc:
                    self._record_unavailable(server_name, exc.reason)
                    return False
            async with self._lifecycle_lock:
                if self.is_server_online(server_name):
                    return True
                # A finished start is not one to join: it failed, and its
                # done-callback has not run yet.
                task = _live(self._lazy_starts.get(server_name))
                if task is None and self._live_start(server_name) is not None:
                    continue

                if server_name not in self._lazy_configs:
                    if was_lazy:
                        return overtaken(superseded_message(server_name))
                    if server_name not in self._servers:
                        raise ValueError(f"Unknown server: {server_name}")
                    return False

                config = self._lazy_configs[server_name]
                if task is None and self.is_outranked(server_name, request):
                    break
                if task is None and (
                    secrets is None
                    or config is not candidate
                    or self._stale(config, secrets)
                ):
                    attempts += 1
                    if attempts == 1:
                        continue
                    outdated = True
                    break
                logger.info(f"Lazy-starting server: {server_name}")
                if task is None:
                    task = self._register_start(
                        self._lazy_starts,
                        server_name,
                        self._track_background_task(
                            asyncio.create_task(
                                self._lazy_start(config, secrets, check, request)
                            ),
                            server_name,
                        ),
                    )
                break

        if task is None:
            # Another request took the server over while the secrets were
            # resolved, or has brought a config that is not the registered
            # one. When that is a restart, its connect was queued for the
            # lock before this: wait behind it, and use what it started.
            async with self._lifecycle_lock:
                if self.is_server_online(server_name):
                    return True
            await self._outlast_start(server_name)
            if self.is_server_online(server_name):
                return True
            if outdated:
                self._record_unavailable(server_name, CONFIG_CHANGED)
                return replaced()
            return overtaken(superseded_message(server_name))

        # The start is shared by every caller waiting for this server, so no
        # caller owns it (Consiliency/pmcp#491): one that is cancelled -- at
        # its HTTP request's cap, by its client -- leaves it running for the
        # others. When every caller has gone the start still finishes; it is
        # bounded by its own startup timeout and retries, stays a background
        # task of its server (a disconnect or shutdown cancels it), records
        # its own outcome and drops its own entry (`_register_start`).
        #
        # Waited for with the lifecycle lock released: the start takes that
        # lock itself, to decide (`_connect_lazy`).
        await asyncio.wait({task})
        if task.cancelled():
            # The start itself was cancelled: its server was disconnected, or
            # the manager is shutting down. To this caller that is a start
            # that did not connect, never a `CancelledError` of its own.
            return overtaken(superseded_message(server_name))
        # The start recorded its own outcome as it ended. Nothing is written
        # here: by now another caller may have connected the server,
        # and a second ERROR would overwrite its ONLINE.
        failure = task.exception()
        if isinstance(failure, StartRefusedError):
            raise failure
        if isinstance(failure, (_StartSuperseded, _ManagerAbandoned)):
            return overtaken(superseded_message(server_name))
        if isinstance(failure, _StartInterrupted):
            return overtaken(f"Failed to connect to {server_name}: {_INTERRUPTED}")
        if isinstance(failure, _StartDenied):
            # Raised again to be caught by its type: `failure` may be any
            # exception, and the text guard lets nothing be read off one
            # (tests/test_exception_text_sinks.py).
            try:
                raise failure
            except _StartDenied as denied:
                return overtaken(denied.refusal)
        if isinstance(failure, _ConfigReplaced):
            return replaced()
        if failure is not None:
            logger.error(
                f"Failed to lazy-start {server_name}: {describe_exception(failure)}"
            )
            return False
        if not self.is_server_online(server_name):
            # Stopped again before this caller ran: "connected" would send it
            # to look for tools that are gone.
            return overtaken(superseded_message(server_name))
        return True

    async def _lazy_start(
        self,
        config: ResolvedServerConfig,
        secrets: SpawnSecrets | None,
        check: Callable[[str], Awaitable[None]] | None,
        request: int,
    ) -> None:
        """The task `ensure_connected` shares: the start, then its caller's
        check, with the lifecycle lock released, since the check may stop the
        server. ``request`` is the call that began the start."""
        await self._connect_lazy(config, secrets, request)
        task = asyncio.current_task()
        if check is None or task is None:
            return
        # The start is over. A disconnect of the server, which cancels the
        # server's starts, is no reason to cancel the check: whoever waits for
        # it still gets its answer. A shutdown cancels it.
        self._background_task_servers[task] = None
        await check(config.name)

    async def _connect_lazy(
        self,
        config: ResolvedServerConfig,
        secrets: SpawnSecrets | None,
        request: int,
    ) -> None:
        """A lazy start, in the task `ensure_connected` shares
        (`_lazy_starts`, `_lazy_start`). It records its own outcome, and no
        waiter does: every one may have been cancelled by the time it ends.
        The lifecycle lock is held to decide, not while the server starts.

        It decides with the lifecycle lock held, like any other caller, so
        another one can be served first (Consiliency/pmcp#491, PR 515 round 3
        G1):

        * one that connected the server: this start succeeds without
          connecting again;
        * one that is connecting it: this start waits for that, without the
          lock, and decides again;
        * one that withdrew the server's lazy registration (it was removed,
          pruned or denied by policy): this start spawns nothing, and fails
          with the typed, retryable ``config_changed`` (round 4 H1). The
          callers that withdraw one cancel this start themselves --
          `disconnect_server`, `drop_lazy_config`, `refresh` -- so this check
          is the start's own backstop;
        * one that outranks ``request`` (`is_outranked`): it is refused;
        * one that published a different config for the name: the same typed
          failure (the rule of #499 r1 G1);
        * otherwise it begins the start of the server, unless the policy
          refuses its config (`_begin_start`).

        The registration can also be withdrawn WHILE the server starts:
        `drop_lazy_config` is synchronous and takes no lock (round 5 I1).
        However that start then ends -- cancelled before its child was
        registered or during the handshake, failed, or finished with the
        server ONLINE and this task not yet run again -- nothing of the
        withdrawn server is left: see `_forget_withdrawn_start`.
        """
        name = config.name
        start: _Start | None = None
        try:
            while True:
                async with self._lifecycle_lock:
                    if self.is_server_online(name):
                        break
                    running = self._live_start(name)
                    if running is None:
                        if name not in self._lazy_configs:
                            # Whoever withdrew the registration owns the
                            # server's status (it may be gone): nothing is
                            # recorded here.
                            raise _ConfigReplaced()
                        if self.is_outranked(name, request):
                            raise _StartSuperseded(name)
                        if self._config_replaced(config) or (
                            secrets is not None and self._stale(config, secrets)
                        ):
                            self._record_unavailable(name, CONFIG_CHANGED)
                            raise _ConfigReplaced()
                        start = self._begin_start(config, _nonempty(secrets), lazy=True)
                if running is not None or start is None:
                    if running is not None:
                        await asyncio.wait({running.task})
                    continue
                await self._await_started([start])
                if name not in self._lazy_configs:
                    # Withdrawn while the server was starting: the handler
                    # below takes it down, and the waiter is told that it did
                    # not start.
                    raise _ConfigReplaced()
                if self._may_ask_again(start, request):
                    continue
                await self._outcome_of(start)
                break
            # Not when a disconnect has stopped the server since and registered
            # it again.
            if self.is_server_online(name):
                self._lazy_configs.pop(name, None)
        except BaseException:
            # Synchronous: the cancelled path runs it too
            # (Consiliency/pmcp#324).
            if start is not None and name not in self._lazy_configs:
                if self._forget_withdrawn_start(start):
                    self._forget_client(name)
            raise
        finally:
            if self._lazy_starts.get(name) is asyncio.current_task():
                self._lazy_starts.pop(name, None)

    def _forget_withdrawn_start(self, start: _Start) -> bool:
        """``start`` was a lazy one and is over, or has just been ended, and
        its server's registration was withdrawn meanwhile (Consiliency/pmcp#491,
        PR 515 round 5 I1). Abandon what it left, synchronously; ``True`` when
        the caller must still forget the client (`_forget_client`: the client,
        its status entry and its indexes).

        By identity, never by name, as the lifecycle lock is not held and the
        name may be another caller's by now:

        * a client is this start's only if this start registered it. It is
          abandoned as a cancelled teardown abandons one (its provider check
          and its reader cancelled, its process tree killed or its transport
          owner abandoned). The lazy registration is NOT restored, as a
          disconnect would;
        * with no client, the status entry is this start's only if this start
          made it (CONNECTING, or the ERROR of a cancelled or failed
          handshake).

        The name is not registered for lazy start, so a registration made
        after the withdrawal never reaches here.
        """
        name = start.name
        managed = self._clients.get(name)
        if managed is None:
            if start.status is not None and self._servers.get(name) is start.status:
                self._servers.pop(name, None)
            return False
        if managed is not start.client:
            return False
        self._abandon_client_io(name, managed)
        # Whatever else runs for the name: its provider check, a reconcile
        # its first notification started. (This start is the running task,
        # which the sweep never cancels.)
        self._cancel_background_tasks_now(server_name=name)
        self._reconcile_tasks.pop(name, None)
        self._reconcile_reruns.discard(name)
        self._catalog_suppressed.pop(name, None)
        self._revision_id = _generate_revision_id()
        self._last_refresh_ts = time.time()
        return True

    async def connect_server(
        self,
        config: ResolvedServerConfig,
        retry: bool = True,
        *,
        prepared: SpawnSecrets | None = None,
        request: int | None = None,
    ) -> list[str]:
        """Connect one server through same-server single-flight startup.

        Its secret references are resolved first, outside the lifecycle lock
        (``prepared``: already resolved by the caller, e.g. a restart that
        resolved before its teardown). Connection failures, including unsupported
        protocol negotiation, retain the public error-list API. So does a
        connect that a later disconnect, restart, refresh or shutdown
        supersedes (``request``: see :meth:`connect_all`).
        """
        if request is None:
            request = next_lifecycle_request()

        name = config.name
        ready, secrets, errors = await self._prepare_request(
            [config], None if prepared is None else {name: prepared}, request
        )
        if not ready:
            return errors
        try:
            refused = await self._connect_prepared(
                ready[0], secrets.get(name), retry, request
            )
        except _StartSuperseded:
            # Whoever ended the start has recorded the server's status.
            return [superseded_message(name)]
        except Exception as e:
            # The start has recorded its failure on the server's status.
            return [f"Failed to connect to {name}: {describe_exception(e)}"]
        if refused is not None:
            return [refused]
        if self.is_server_online(name):
            # It may have been running, and still be registered for first use
            # (an adopted server is). A start drops that itself (`_run_start`).
            self._lazy_configs.pop(name, None)
        self._revision_id = _generate_revision_id()
        self._last_refresh_ts = time.time()
        return []

    def cancel_pending_requests(self, server: str) -> int:
        """Cancel pending requests for one server and return newly cancelled count."""
        managed = self._clients.get(server)
        if not managed:
            return 0

        cancelled = 0
        for request_id, pending in list(managed.pending_requests.items()):
            if not pending.future.done():
                pending.future.cancel()
                cancelled += 1
            managed.pending_requests.pop(request_id, None)
        managed.status.pending_request_count = len(managed.pending_requests)
        if cancelled:
            logger.warning(
                f"Force-cancelled {cancelled} pending requests for server {server}"
            )
        return cancelled

    async def disconnect_server(
        self,
        name: str,
        force: bool = False,
        *,
        task_counts: TaskCancelCounts | None = None,
        request: int | None = None,
        replacing: bool = False,
    ) -> tuple[bool, int, str | None]:
        """Disconnect one server, refusing active requests unless forced.

        ``task_counts`` (an out-parameter) receives what became of the
        server's active MCP tasks (Consiliency/pmcp#349).

        Connects of the server requested before this call are superseded: from
        when it has the lifecycle lock, or from when it is cancelled before
        that (Consiliency/pmcp#359). ``request``: see :meth:`connect_all`.

        ``replacing``: the caller connects the server again afterwards, under
        the same ``request``. When a later request has taken effect meanwhile,
        that connect will be refused, so nothing is torn down either: the
        server is as the later request left it, and stopping it would leave it
        down. The error is then `superseded_message`. A caller that only
        removes the server does not set this, and always stops it.
        """
        if request is None:
            request = next_lifecycle_request()
        if replacing and self.is_outranked(name, request):
            return (False, 0, superseded_message(name))
        pending_requests = self.get_pending_requests(name)
        active_tasks = self.get_active_tasks(name)
        if (pending_requests or active_tasks) and not force:
            return (
                False,
                0,
                "Disconnect refused because this server has pending requests or active MCP tasks. "
                "Use gateway.list_pending to inspect them or retry with force=true.",
            )

        cancelled = self.cancel_pending_requests(name) if pending_requests else 0
        # Every await before the lifecycle lock is held is part of the
        # teardown too (Consiliency/pmcp#324, implementation addition): a
        # forced disconnect sends `tasks/cancel` for each active MCP task and
        # waits for the reply, and then waits for the lock. A caller cancelled
        # at either await still gets the synchronous teardown, then the cancel.
        # The tasks are cancelled through the one teardown helper
        # (Consiliency/pmcp#338): it owes every active task tracked now, an
        # eviction meanwhile included. When its custody is released, a task it
        # did not cancel goes back to the registry only if it is unfinished, on
        # its server's current connection, and owed by no other running
        # teardown (R4).
        try:
            if active_tasks:
                await self._cancel_tracked_for_teardown([name], counts=task_counts)
            await self._lifecycle_lock.acquire()
        except asyncio.CancelledError:
            if replacing and self.is_outranked(name, request):
                raise  # The server, or its start, is the later request's.
            # First, so that a connect requested earlier and still waiting --
            # for the lock, or for its secrets -- is refused when its turn
            # comes. It has no task or client here that could be cancelled.
            self._raise_floor(name, request)
            start = self._live_start(name)
            # One that is ending already was recorded by whoever ended it.
            if start is not None and start.superseded:
                start = None
            if start is not None:
                self._end_start_now(start)
            before_lock = self._clients.get(name)
            if before_lock is not None:
                before_lock.status.status = ServerStatusEnum.OFFLINE
                self._abandon_client_io(name, before_lock)
                self._forget_disconnected(name, before_lock.config)
            if start is not None:
                self._forget_ended_start(start)
            # Outside the `if`: a connect for this server may be in flight
            # with no client registered yet (e.g. in its retry backoff). It is
            # cancelled either way, or its next attempt spawns after this
            # disconnect. (The start drops its own registry entry when it
            # ends: `_register_start`.) A lazy start is dropped here, so that
            # a later caller does not join it.
            self._cancel_auth_check(name)
            self._cancel_background_tasks_now(server_name=name)
            self._lazy_starts.pop(name, None)
            if before_lock is None and start is None:
                self._record_not_connected(name)
            raise
        try:
            # Again, now that nothing else can run: a later restart may have
            # brought the server up while this waited.
            if replacing and self.is_outranked(name, request):
                logger.info(superseded_message(name))
                return (False, cancelled, superseded_message(name))
            self._raise_floor(name, request)
            return await self._disconnect_server_locked(name, cancelled)
        finally:
            self._lifecycle_lock.release()

    async def _disconnect_server_locked(
        self, name: str, cancelled: int, *, overflow_reason: str | None = None
    ) -> tuple[bool, int, str | None]:
        """`disconnect_server`'s teardown, with the lifecycle lock held.

        ``overflow_reason`` is given by the teardown of a connection whose
        reader stopped at an oversized SSE event
        (`_close_after_sse_overflow`): the text for the server's status.
        That connection is finished whatever its close does, and its server
        was not disconnected on purpose, so two things differ:

        * a transport whose exit raises is forgotten all the same, where a
          deliberate disconnect keeps the client and reports the failure
          (the result is still ``False`` with the described failure);
        * the server stays startable on demand whatever its config's source
          (`_keep_startable`), on the cancelled path too, and its status
          carries the reason. Unless another config has been published for
          the name: the replaced one is then not registered again, for any
          source.

        A deliberate disconnect (no ``overflow_reason``) does neither: its
        bookkeeping is `_forget_disconnected`.

        Either way the registries are written only while the name's client is
        still this connection. Another disconnect
        that was cancelled while it waited for this one has removed the client
        by then, and whoever called it may have withdrawn the server since:
        nothing is registered, restored or recorded under the name after that,
        on the cancelled path or the other (Consiliency/pmcp#359).
        """
        start = self._live_start(name)
        if start is not None:
            # A start is ended first, whatever it has reached. One that is
            # ending already was recorded by whoever ended it.
            ending = start.superseded
            try:
                await self._stop_starts([start])
            except asyncio.CancelledError:
                left = self._clients.get(name)
                if left is not None:
                    self._abandon_client_io(name, left)
                self._cancel_background_tasks_now(server_name=name)
                if left is not None or not ending:
                    self._forget_ended_start(start)
                raise
            # A client that is left is an earlier one, which the start had not
            # come to replace: it is torn down below.
            if not ending and name not in self._clients:
                self._forget_ended_start(start)
        self._cancel_auth_check(name)
        managed = self._clients.get(name)
        # Re-cancel inside the lock: requests may have been queued in the
        # window between the pre-lock inspection above and acquiring the
        # lock, which would otherwise leave orphaned pending futures.
        if managed is not None and managed.pending_requests:
            cancelled += self.cancel_pending_requests(name)
        if not managed:
            # Nothing is connected, but a start may be in flight for the
            # name: a lazy start or a reconnect queued for the lock this
            # caller holds, which would spawn the server once the lock is
            # released (Consiliency/pmcp#491, PR 515 round 4 H1). Cancel and
            # wait them out first. One parked on `Lock.acquire` ends at the
            # cancel, without the lock. The lazy config stays, so a later,
            # deliberate request starts the server.
            try:
                await self._cancel_background_tasks(server_name=name)
            finally:
                # Synchronous, so a cancelled caller runs it too
                # (Consiliency/pmcp#324): every start was already cancelled
                # before the wait began.
                self._forget_starts(name)
                self._record_not_connected(name)
            return (True, cancelled, None)

        config = managed.config
        managed.status.status = ServerStatusEnum.OFFLINE
        managed.status.pending_request_count = 0

        try:
            await _reap_child(managed.read_task, timeout=1.0)
            # Cancel the outbound writer explicitly (in addition to the
            # server-name sweep below), so teardown of this path does not
            # depend on that sweep also matching it -- and reset
            # `outbound`/`outbound_writer`, the same postcondition
            # `_cleanup_client` holds (Consiliency/pmcp#287).
            await self._teardown_outbound(managed, timeout=1.0)
            closed = await self._close_or_terminate(name, managed)
            if closed is not None and overflow_reason is None:
                return (False, cancelled, closed)
            await self._cancel_background_tasks(server_name=name)
        except asyncio.CancelledError:
            # The caller was cancelled mid-disconnect: finish it
            # synchronously, then re-raise (Consiliency/pmcp#324).
            # `disconnect_server`'s `finally` releases the lifecycle lock
            # without awaiting.
            self._abandon_client_io(name, managed)
            self._cancel_background_tasks_now(server_name=name)
            if self._clients.get(name) is not managed:
                pass  # Whoever removed or replaced it has recorded that.
            elif overflow_reason is None:
                self._forget_disconnected(name, config)
            else:
                kept = None if self._config_replaced(config) else config
                self._forget_disconnected(name, kept)
                self._keep_startable(name, kept)
                self._servers[name].last_error = overflow_reason
            raise
        if self._clients.get(name) is not managed:
            pass  # Whoever removed or replaced it has recorded that.
        elif overflow_reason is None:
            self._forget_disconnected(name, config)
        else:
            kept = None if self._config_replaced(config) else config
            self._forget_disconnected(name, kept)
            self._keep_startable(name, kept)
            self._servers[name].last_error = overflow_reason
        return (closed is None, cancelled, closed)

    def _record_not_connected(self, name: str) -> None:
        """The status of a server that has no client and whose starts were
        just cancelled by a disconnect."""
        status = self._servers.get(name)
        if status is not None:
            status.status = (
                ServerStatusEnum.LAZY
                if name in self._lazy_configs
                else ServerStatusEnum.OFFLINE
            )
            status.tool_count = 0
            status.resource_count = 0
            status.prompt_count = 0
            status.pending_request_count = 0

    async def _close_or_terminate(
        self, name: str, managed: ManagedClient
    ) -> str | None:
        """`disconnect_server`'s close step: None on success, else the
        described failure. A cancellation propagates."""
        try:
            if managed.is_remote:
                # _close_remote_transport never swallows a genuine
                # transport-exit failure -- that's deliberate, so it can
                # still reach the `except Exception` below and return
                # (False, cancelled, str(e)) rather than reporting a
                # broken teardown as a successful disconnect. A timeout
                # that escalates to cancel is logged there and returns
                # normally: the transport is closed either way, and
                # `False` here would make a dead-peer disconnect look
                # like a refusal to the caller.
                await self._close_remote_transport(name, managed)
            else:
                await _terminate_process_tree(
                    managed.process, name, group_pgid=managed.group_pgid
                )
        except Exception as e:
            described = describe_exception(e)
            logger.warning(f"Error disconnecting from {name}: {described}")
            return described
        return None

    def _forget_starts(self, name: str) -> None:
        """Drop ``name`` from the start registries, once its starts have
        been cancelled. A start that has not unwound yet stays: it drops
        itself, and until then no second one may begin beside it."""
        if _live(self._connect_tasks.get(name)) is None:
            self._connect_tasks.pop(name, None)
        self._lazy_starts.pop(name, None)
        self._reconnect_tasks.pop(name, None)

    def _forget_disconnected(self, name: str, config: Any) -> None:
        """`disconnect_server`'s registry bookkeeping. Synchronous, so the
        cancelled path runs it too (Consiliency/pmcp#324).

        A server from a config file (``project``, ``user``, ``custom``) goes
        back to being startable on demand. One from the manifest does not:
        after a deliberate disconnect it is offline until it is connected or
        provisioned again (but see `_keep_startable`)."""
        self._forget_starts(name)
        # A reconcile cancelled before it ever started never runs its own
        # `finally`, so clear its bookkeeping here too. The catalog removal
        # below supersedes whatever it would have published.
        self._reconcile_tasks.pop(name, None)
        self._reconcile_reruns.discard(name)
        self._catalog_suppressed.pop(name, None)
        self._clients.pop(name, None)
        self._remove_server_indexes(name)
        if config is not None and config.source in {"project", "user", "custom"}:
            self._lazy_configs[name] = config
        self._servers[name] = ServerStatus(
            name=name,
            status=ServerStatusEnum.LAZY
            if name in self._lazy_configs
            else ServerStatusEnum.OFFLINE,
            tool_count=0,
        )
        self._revision_id = _generate_revision_id()
        self._last_refresh_ts = time.time()
        # No flush() here, deliberately -- see _index_capabilities.

    def _keep_startable(self, name: str, config: Any) -> None:
        """Leave ``name`` startable on demand after `_forget_disconnected`,
        whatever its config's source. Synchronous, like it.

        For a connection that was not disconnected on purpose: one that an
        SSE event over the size limit ended (`_close_after_sse_overflow`).
        The next request for the server can then open a new connection,
        which for a manifest server `_forget_disconnected` alone does not
        allow. Nothing is started here.

        Not when another config has been published for the name since: a
        replaced config is never started again (#499 r1 G1), so the caller
        passes ``None`` for one, here and to `_forget_disconnected`. And not
        for a connection that is no longer the name's client: the caller
        checks that before either call (`_disconnect_server_locked`), since
        a server that was withdrawn meanwhile must not be brought back.
        """
        if config is None or name in self._clients or name in self._lazy_configs:
            return
        self._lazy_configs[name] = config
        status = self._servers.get(name)
        if status is not None and status.status == ServerStatusEnum.OFFLINE:
            status.status = ServerStatusEnum.LAZY

    async def restart_server(
        self,
        config: ResolvedServerConfig,
        force: bool = False,
        *,
        task_counts: TaskCancelCounts | None = None,
    ) -> tuple[bool, int, list[str]]:
        """Restart one server by disconnecting then connecting the same config.

        The new instance's secret references are resolved FIRST, before the
        teardown and outside the lifecycle lock (Consiliency/pmcp#487 plan
        3.5): a failed lookup leaves the running instance up and returns the
        typed error -- no new spawn uses an old value, so this is not a
        fallback.

        A restart that a later request supersedes before its teardown leaves
        the server as that request left it, and returns its error entry
        (``replacing``, see :meth:`disconnect_server`).

        ``task_counts``: see :meth:`disconnect_server`.
        """
        request = next_lifecycle_request()
        name = config.name
        # Validated BEFORE anything destructive (#499 r2 A5): the shared
        # discipline of every replacing path (prepare_validated).
        validated = await self.prepare_validated([config])
        if name in validated.refused:
            return (False, 0, [validated.refused[name]])
        if name in validated.held:
            return self._restart_refused(name, validated.held[name])
        target = validated.configs[0]
        prepared = validated.secrets[name]
        disconnected, cancelled, error = await self.disconnect_server(
            name, force, task_counts=task_counts, request=request, replacing=True
        )
        if not disconnected:
            return (False, cancelled, [error or "Restart refused."])

        # The resolution -- its generation and fingerprint, even with an empty
        # overlay -- always goes with the connect (#499 r2 A4): a replacement
        # published during the teardown is then detected and resolved, never
        # overwritten by republishing this config.
        errors = await self.connect_server(target, prepared=prepared, request=request)
        return (len(errors) == 0, cancelled, errors)

    def _restart_refused(self, name: str, reason: str) -> tuple[bool, int, list[str]]:
        """A restart that tore nothing down: the running instance stays up."""
        if reason not in REASONS:
            reason = OUTPUT_INVALID
        message = with_next_step(
            f"Restart of {name} refused: credential_unavailable ({reason})", reason
        )
        logger.warning(message)
        return (False, 0, [message])

    def is_lazy_server(self, name: str) -> bool:
        """Check if server is registered for lazy start but not yet connected."""
        return name in self._lazy_configs

    def get_lazy_server_names(self) -> list[str]:
        """Get list of servers registered for lazy start."""
        return list(self._lazy_configs.keys())

    async def _connect_with_retry(
        self, config: ResolvedServerConfig, secrets: SpawnSecrets | None = None
    ) -> None:
        """Connect to a server with exponential backoff retry.

        A typed credential failure is never retried (plan 3.5), including
        ``rate_limited``: retrying cannot change its answer. Nor are the two
        SSE event limit failures (`pmcp.client.sse_limits`): an event over
        the limit during the handshake is as large on the next attempt, and
        an unusable setting stays unusable until the gateway's environment
        changes. Each attempt at the first would also repeat the server's
        work. Protocol refusals are terminal too; the version fallback is owned
        by `_send_initialize`. Other downstream failures retain retries.
        """
        last_error: Exception | None = None

        for attempt in range(MAX_CONNECTION_RETRIES):
            try:
                if secrets is None:
                    await self._connect_server(config)
                else:
                    await self._connect_server(config, secrets)
                return  # Success
            except (_ManagerAbandoned, _StartSuperseded):
                raise  # Not a failure to retry: something else ended this.
            except CredentialUnavailableError:
                raise
            except UnsupportedProtocolVersion:
                raise
            except (SseEventLimitExceeded, SseLimitSettingError):
                raise
            except Exception as e:
                last_error = e
                if attempt < MAX_CONNECTION_RETRIES - 1:
                    delay = RETRY_DELAYS[attempt]
                    logger.warning(
                        f"Connection to {config.name} failed (attempt {attempt + 1}/"
                        f"{MAX_CONNECTION_RETRIES}), retrying in {delay}s: "
                        f"{describe_exception(e)}"
                    )
                    await asyncio.sleep(delay)

        # All retries exhausted
        if last_error:
            raise last_error

    async def _connect_server(
        self, config: ResolvedServerConfig, secrets: SpawnSecrets | None = None
    ) -> None:
        """Connect to a single MCP server.

        Every connect path -- startup, `connect_server`, `refresh`, lazy
        start, reconnect -- ends here, so this one check is what stops an
        operation that was already in flight when `abandon_all_now()` ran
        (e.g. a `refresh` holding the lifecycle lock through shutdown) from
        spawning a server afterwards (Consiliency/pmcp#324)."""
        if self._abandoned:
            raise _ManagerAbandoned(
                f"Not connecting {config.name}: the client manager was abandoned"
            )
        self._refuse_if_superseded()
        if _reserved_name(config.name):
            raise ValueError(RESERVED_NAME_REFUSAL)
        previous = self._servers.get(config.name)
        if previous is not None:
            # This attempt may be refused before it makes a status of its own.
            previous.startup_phase = previous.refusal_advice = None
            previous.login_refused = False
        if isinstance(config.config, RemoteMcpServerConfig):
            if config.config.type in ("http", "streamable-http"):
                await self._connect_streamable_http(config)
            else:
                await self._connect_sse(config)
            return

        await self._connect_stdio(config, secrets)

    def _publish_catalog_change(self, kind: str) -> None:
        """Publish one catalog-kind change to the sink, unconditionally."""
        if kind == "tools":
            self._catalog_events.note_tools_changed()
        elif kind == "resources":
            self._catalog_events.note_resources_changed()
        elif kind == "prompts":
            self._catalog_events.note_prompts_changed()

    def _catalog_publishing_suppressed(self, server_name: str) -> bool:
        """True while `server_name` is mid-reconcile, i.e. while its `note_*`
        publishes are being withheld.

        Suppression is keyed by server name rather than being a global flag on
        purpose: reconciling A must not swallow the connect-time publishes of a
        B being indexed concurrently. The reconcile republishes for itself, once
        per kind that actually differs, once it has finished churning.

        Deliberately a *predicate* rather than a wrapper around the sink: each
        publishing mutator keeps its literal `self._catalog_events.note_*(...)`
        call, which is what `tests/runtime/test_publisher_coverage.py`'s AST
        honesty guard asserts. Hiding those calls behind a helper would make
        that guard vacuous.
        """
        return bool(self._catalog_suppressed.get(server_name))

    def _server_catalog_snapshot(self, name: str) -> dict[str, dict[str, Any]]:
        """What one server currently owns, per catalog kind, by *content*.

        Not identifier sets and emphatically not counts. A count-based diff
        misses a rename, an identifier-set diff misses an edit in place: a tool
        whose `description` or `inputSchema` changed under the same name is a
        real catalog change that a subscriber has to hear about. Comparing the
        model dumps catches adds, removes, renames, and edits with one rule.

        `model_dump()` in python mode, not `mode="json"`: every field here was
        parsed out of JSON already, so the python dump is comparable by `==`
        without paying for -- or risking a serializer warning on -- the
        arbitrary values carried in `raw_metadata`.
        """
        return {
            "tools": {
                k: v.model_dump()
                for k, v in self._tools.items()
                if v.server_name == name
            },
            # By URI: one server's entries, so the URI alone identifies each.
            "resources": {
                v.uri: v.model_dump()
                for v in self._resources.values()
                if v.server_name == name
            },
            "prompts": {
                k: v.model_dump()
                for k, v in self._prompts.items()
                if v.server_name == name
            },
        }

    def _remove_server_indexes(
        self,
        name: str,
        *,
        drop_tasks: bool = True,
        kinds: Collection[str] | None = None,
    ) -> None:
        """Remove catalog entries owned by one server.

        `drop_tasks=False` keeps the server's tracked `McpTaskRecord`s. Dropping
        them is right for a disconnect, where pmcp can no longer reach those
        tasks (a stdio server's die with its process; a remote server's keep
        running, which is why a forced disconnect cancels them first), and
        wrong for a `list_changed` reconcile, where the
        server is still up and its in-flight tasks are still running -- evicting
        them there would silently break `gateway.tasks_list`/`tasks_result`.

        `kinds=None` removes all three, which is what a disconnect wants.
        Reconciliation passes only the kinds whose re-listing actually
        succeeded: a `resources/list` that failed means "we could not ask", and
        turning that into "they are gone" both deletes entries the server still
        has and publishes a false removal.
        """
        selected = CATALOG_KINDS if kinds is None else tuple(kinds)
        tools_removed = False
        if "tools" in selected:
            for tool_id, tool in list(self._tools.items()):
                if tool.server_name == name:
                    self._tools.pop(tool_id, None)
                    tools_removed = True
        resources_removed = False
        if "resources" in selected:
            for resource_key, resource in list(self._resources.items()):
                if resource.server_name == name:
                    self._resources.pop(resource_key, None)
                    resources_removed = True
        prompts_removed = False
        if "prompts" in selected:
            for prompt_id, prompt in list(self._prompts.items()):
                if prompt.server_name == name:
                    self._prompts.pop(prompt_id, None)
                    prompts_removed = True
        if drop_tasks:
            self._tasks.drop_server(name)
        suppressed = self._catalog_publishing_suppressed(name)
        if tools_removed and not suppressed:
            self._catalog_events.note_tools_changed()
        if resources_removed and not suppressed:
            self._catalog_events.note_resources_changed()
        if prompts_removed and not suppressed:
            self._catalog_events.note_prompts_changed()

    def _server_supports_tasks(self, managed: ManagedClient) -> bool:
        capabilities = managed.status.server_capabilities or {}
        return "tasks" in capabilities and capabilities.get("tasks") is not False

    def _tool_task_support(self, tool_info: ToolInfo) -> TaskSupportMode:
        support = (tool_info.execution or {}).get("taskSupport")
        if support in {"optional", "required"}:
            return support  # type: ignore[return-value]
        return "forbidden"

    def _task_wire_metadata(
        self, task: TaskMetadataInput | dict[str, Any] | None
    ) -> dict[str, Any]:
        if task is None:
            return {}
        parsed = (
            task
            if isinstance(task, TaskMetadataInput)
            else TaskMetadataInput.model_validate(task)
        )
        payload: dict[str, Any] = {}
        if parsed.metadata:
            payload["metadata"] = parsed.metadata
        # pmcp's seconds become MCP's milliseconds here, and only here
        # (Consiliency/pmcp#330).
        if parsed.ttl is not None:
            payload["ttl"] = task_seconds_to_wire(parsed.ttl)
        if parsed.poll_interval is not None:
            payload["pollInterval"] = task_seconds_to_wire(parsed.poll_interval)
        if parsed.requestor_context:
            payload["requestorContext"] = parsed.requestor_context
        return payload

    def _task_request_params(
        self,
        *,
        task_id: str | None = None,
        cursor: str | None = None,
        requestor_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {}
        if task_id is not None:
            payload["taskId"] = task_id
        if cursor:
            payload["cursor"] = cursor
        if requestor_context:
            payload["task"] = {"requestorContext": requestor_context}
        return payload

    @staticmethod
    def _task_info_from_payload(payload: dict[str, Any]) -> McpTaskInfo | None:
        task_id = payload.get("taskId") or payload.get("task_id")
        if not isinstance(task_id, str) or not task_id:
            return None
        status_message = payload.get("statusMessage", payload.get("status_message"))

        def pick(name: str, keys: tuple[str, ...], values: tuple[Any, ...]) -> Any:
            # One field, several wire aliases (`values` is `payload.get(key)`
            # for each of `keys`, in precedence order). The first USABLE
            # value wins, so `updatedAt: null` next to a usable
            # `lastUpdatedAt` does not hide it. With none usable, the first
            # value sent is passed on for the model to flag. A JSON `null`
            # the downstream SENT is not an absent value: only `ttl: null`
            # means something in MCP ("unlimited"), so for these hints it is
            # unusable -- it must not read as "not sent", or `_record_task`
            # would substitute the current time (Consiliency/pmcp#298).
            sent = [value for key, value in zip(keys, values) if key in payload]
            for value in sent:
                if task_hint_is_usable(name, value):
                    return value
            for value in sent:
                if value is not None:
                    return value
            return UNUSABLE_TASK_VALUE if sent else None

        status = pick("status", ("status",), (payload.get("status"),))
        created_at = pick(
            "created_at",
            ("createdAt", "created_at"),
            (payload.get("createdAt"), payload.get("created_at")),
        )
        updated_at = pick(
            "updated_at",
            ("updatedAt", "updated_at", "lastUpdatedAt", "last_updated_at"),
            (
                payload.get("updatedAt"),
                payload.get("updated_at"),
                payload.get("lastUpdatedAt"),
                payload.get("last_updated_at"),
            ),
        )
        poll_interval = pick(
            "poll_interval",
            ("pollInterval", "poll_interval"),
            (payload.get("pollInterval"), payload.get("poll_interval")),
        )

        return McpTaskInfo(
            task_id=task_id,
            status=status,
            status_message=status_message if isinstance(status_message, str) else None,
            created_at=created_at,
            updated_at=updated_at,
            # MCP's milliseconds become pmcp's seconds here, and only here;
            # `raw` keeps the downstream's own units (Consiliency/pmcp#330),
            # without the values pmcp dropped as unusable (Consiliency/pmcp#297).
            ttl=task_duration_from_wire("ttl", payload.get("ttl")),
            poll_interval=task_duration_from_wire("poll_interval", poll_interval),
            raw=_usable_task_raw(payload),
        )

    def _record_task(
        self,
        server_name: str,
        task_info: McpTaskInfo,
        *,
        tool_id: str | None = None,
        requestor_context: dict[str, Any] | None,
        connection: ManagedClient | None,
    ) -> McpTaskRecord:
        """Build and store one record: the only way a record is made.

        `requestor_context` is required, with no default (Consiliency/pmcp#338,
        rev 5). Each caller passes the context it holds for this task, or an
        explicit `None` it can justify; the structural tests list every call
        and its value. The merge below keeps an existing record's context when
        the caller passes none, but after an eviction there is no existing
        record, so a caller that held a context and dropped it here would lose
        it -- the class four panel rounds found one site at a time.

        Precedence (rev 9): the context a caller supplies with this request
        (`gateway.invoke`'s `task.requestor_context`) wins, as on main; else
        the existing same-connection record's is kept. A reply supplies none,
        so it never overrides. Rev 8's captured `fallback_context` is gone: a
        request that captured a context pins its record (`_pinned`), so the
        record is still there when the reply lands, and the existing record's
        context -- the newest pmcp holds -- is what the merge keeps.

        `connection` is required too (rev 5): the `ManagedClient` the task's
        information came from. The record is bound to it, and a task request
        derived from the record is sent only on that connection
        (`_task_client(..., bound_to=record)`). If that connection is no
        longer the server's -- it was replaced or removed while the request
        was in flight -- the record is built and returned but *not stored*: a
        reply from the old connection must not become state of the new one.
        `None` (an unbound record) is for tests that seed the registry; every
        call in `src/pmcp` passes the connection it used (structurally
        pinned).
        """
        # Ownership first (rev 7): a reply from a connection that is no longer
        # the server's is built from the reply alone -- never merged with what
        # the registry holds now, which may be a replacement connection's
        # same-id task -- and is not stored.
        owned = connection is None or self._owns(server_name, connection)
        key = (server_name, task_info.task_id)
        # Evicted while a forced teardown owed it: its custody still holds it,
        # and pmcp merges with what it holds (rev 11).
        existing = (self._tasks.get(key) or self._tasks.held(key)) if owned else None
        if (
            existing is not None
            and connection is not None
            and existing._connection_id is not None
            and existing._connection_id != connection.connection_id
        ):
            existing = None  # another connection's record: never merged
        now = time.time()
        # created_at: the first usable value pmcp saw (Consiliency/pmcp#298).
        created_at = (
            existing.created_at
            if existing is not None and existing.created_at is not None
            else task_info.created_at
        )
        unusable = [
            name
            for name in task_info.unusable_fields
            if not (name == "created_at" and created_at is not None)
        ]
        # updated_at: the downstream's usable value; None when it was unusable
        # (named in `unusable_fields`); pmcp's observation time only when the
        # downstream sent none at all -- `is None`, not `or`, so a usable 0.0
        # is kept (Consiliency/pmcp#298).
        updated_at = task_info.updated_at
        if updated_at is None and "updated_at" not in task_info.unusable_fields:
            updated_at = now
        record = McpTaskRecord(
            task_id=task_info.task_id,
            status=task_info.status,
            status_message=task_info.status_message,
            created_at=created_at,
            updated_at=updated_at,
            ttl=task_info.ttl,
            poll_interval=task_info.poll_interval,
            unusable_fields=unusable,
            raw=task_info.raw,
            server_name=server_name,
            tool_id=tool_id or (existing.tool_id if existing else None),
            requestor_context=requestor_context
            or (existing.requestor_context if existing else None),
        )
        if not owned:
            return record  # the old connection's reply: not stored
        if connection is not None:
            record._connection_id = connection.connection_id
        # The one way in: `put` applies the per-server and total caps
        # (Consiliency/pmcp#338). It never evicts the record it just stored.
        self._tasks.put(record)
        return record

    def _terminal_task(self, task: McpTaskRecord) -> bool:
        return task_is_terminal(task)

    def get_task_record(self, server_name: str, task_id: str) -> McpTaskRecord | None:
        """The registry's record for one task. In `src/pmcp` it is read only
        by a request that has pinned the key (rev 12, structurally pinned),
        and pinning puts a record the cap had moved into a running teardown's
        custody back in the registry first (`_pinned`): so every request sees
        a task pmcp tracks, custody included, with its context."""
        return self._tasks.get((server_name, task_id))

    def get_tracked_tasks(self, server_name: str | None = None) -> list[McpTaskRecord]:
        """Every task pmcp tracks, for one server or all: the one source every
        reader of task state goes through (rev 12, round-11 F001).

        That is the registry's records, plus the records a running forced
        teardown owes that the cap moved into its custody
        (`TaskRegistry.owed_records`): such a task is still running
        downstream and still owed a `tasks/cancel`, so a second teardown must
        owe it too, a non-forced disconnect must refuse on it, and a refresh
        must count it. An owed record counts only while it belongs to its
        server's current connection: one from a removed or replaced
        connection is not this server's state any more (rev 5)."""
        tracked = [
            task
            for (server, _), task in self._tasks.items()
            if server_name is None or server == server_name
        ]
        tracked.extend(
            task
            for task in self._tasks.owed_records(server_name)
            if self._on_current_connection(task)
        )
        return sorted(tracked, key=lambda task: (task.server_name, task.task_id))

    def _on_current_connection(self, task: McpTaskRecord) -> bool:
        """Whether `task` belongs to its server's current connection (an
        unbound record, as tests seed, belongs to whichever is current)."""
        managed = self._clients.get(task.server_name)
        return managed is not None and task._connection_id in (
            None,
            managed.connection_id,
        )

    def get_active_tasks(self, server_name: str | None = None) -> list[McpTaskRecord]:
        return [
            task
            for task in self.get_tracked_tasks(server_name)
            if not self._terminal_task(task)
        ]

    async def cancel_active_tasks(
        self, server_name: str | None = None
    ) -> tuple[int, list[str]]:
        servers = (
            [server_name]
            if server_name is not None
            else sorted({task.server_name for task in self.get_active_tasks()})
        )
        cancelled = await self._cancel_tracked_for_teardown(servers)
        return cancelled, []

    async def _cancel_tracked_for_teardown(
        self, server_names: list[str], *, counts: TaskCancelCounts | None = None
    ) -> int:
        """Force-cancel every active task of each server in `server_names`.

        The only place a teardown cancels tasks (Consiliency/pmcp#338).

        What it owes is fixed when it is requested (rev 11): its first
        statement, before any await, reads every active task of every named
        server -- through `get_active_tasks`, so including what other running
        teardowns owe and the cap moved into their custodies (rev 12,
        round-11 F001): it cancels those now too, never leaves them to an
        owner that may find the connection gone. Nothing that happens while it waits -- a cancel on another
        server, a listing that floods this one -- can remove an entry from
        that obligation (round 10: rev 10 read each server's snapshot only
        when its turn came, so an eviction meanwhile silently dropped a task
        and left it running).

        The teardown does not pin what it owes (rev 11). It holds it in a
        `TaskCustody`: the registry still evicts an owed record past the caps,
        and hands it to the custody, so it is still cancelled, with the newest
        context pmcp held for it. Since nothing a teardown owes counts against
        the caps, overlapping teardowns cannot stack retention (round 9), and
        no lock is needed to serialise them (rev 10's per-server lock is gone,
        and with it round-10 N1, an unpruned lock per server, and N2, a forced
        disconnect waiting behind a forced refresh's other servers). The one
        record it pins is the entry whose `tasks/cancel` is in flight, as
        `cancel_task` does: one request, one pin (rev 9).

        An owed record the cap evicted before its turn is still cancelled:
        its pin puts it back in the registry. While the custody is
        registered, `_record_task` merges any record of that key with what
        the custody holds, so a reply or a listing's re-track keeps the
        context pmcp held for it.

        Per entry, in snapshot order:
        - the connection the snapshot came from cannot take a task request now
          -- a concurrent disconnect removed it, a reconnect has the server
          listed but not yet connected or replaced it, or it does not
          advertise tasks: skipped, not counted, not an error (rev 5);
        - the entry is pinned for its own request; a record the cap had moved
          into a custody is put back in the registry by the pin (rev 12);
        - finished meanwhile: counted, nothing sent;
        - otherwise: `tasks/cancel` sent through `_send_task_cancel`, with the
          record's context -- the newest pmcp holds: `_record_task` merges
          with a custody's record whenever the registry no longer holds the
          key.

        Returns how many were asked to cancel or found finished. ``counts``
        receives what the servers confirmed (Consiliency/pmcp#349). A
        downstream error propagates, as it always has: a teardown that fails or
        is cancelled ends its obligation with it, and its caller sees the
        failure.
        """
        snapshot = [
            task
            for server_name in sorted(set(server_names))
            for task in self.get_active_tasks(server_name)
        ]
        cancelled = 0
        if counts is None:
            counts = TaskCancelCounts()
        with self._custody(snapshot):
            for snapped in snapshot:
                server_name, task_id = snapped.server_name, snapped.task_id
                if self._task_client_unavailable(server_name, bound_to=snapped):
                    counts.skipped += 1
                    continue
                # this entry's own tasks/cancel is a request in flight like
                # any other: its key is pinned until the reply lands, and the
                # pin puts the record back in the registry if the cap had
                # moved it into a custody (rev 12)
                with self._pinned([(server_name, task_id)]):
                    current = self.get_task_record(server_name, task_id)
                    if current is None:
                        # Unreachable: the connection is the snapshot's, so
                        # the record is in the registry or a custody, and the
                        # pin has put it in the registry. An explicit skip,
                        # not an `assert` (round-9 N1).
                        counts.skipped += 1
                        continue
                    if self._terminal_task(current):
                        cancelled += 1
                        continue
                    _record, answered = await self._send_task_cancel(
                        server_name,
                        task_id,
                        force=True,
                        requestor_context=current.requestor_context,
                        bound_to=snapped,
                        letting_go=True,
                    )
                    cancelled += 1
                    outcome = _cancel_outcome(answered, task_id)
                    if outcome == "cancelled":
                        counts.cancelled += 1
                    elif outcome != "finished":
                        counts.skipped += 1
        return cancelled

    def tools_left_out(self, name: str) -> tuple[int, int]:
        """How many of the tools ``name`` offered last are not listed because of
        ``max_tools_per_server``, and that limit."""
        return self._tools_left_out.get(name, 0), self._max_tools_per_server

    def _index_tools(
        self,
        name: str,
        tools: list[dict[str, Any]],
        *,
        parsed: list[tuple[str, ToolInfo]] | None = None,
    ) -> int:
        """Index one server's tools, skipping any entry we cannot parse.

        The guard is per *entry*, not per call, and that placement is the whole
        point. Reconciliation removes this server's entries and then calls this
        method; an exception escaping here would leave the removal done and the
        re-index half-finished, so one malformed tool from a downstream would
        silently cost the server its entire catalog -- permanently, since the
        read loop stays healthy and no reconnect comes along to heal it. A
        single `try` around the loop would be barely better: it would still lose
        every entry after the bad one.

        `_index_resources` / `_index_prompts` guard identically. `connect_server`
        and `refresh` reach the same three methods, so they inherit this too: a
        server with one unparseable tool now connects with the rest of its
        catalog instead of failing outright.

        The parsing itself lives in `_parse_tool_entries`, which writes nothing.
        `parsed` lets a caller that has already run it -- `_reconcile_once`,
        which must know how many entries survive parsing *before* it removes
        anything -- hand the result straight in, so each listing is parsed once
        and each unparseable entry is logged once. Callers with a raw listing
        omit it and this method parses for them.

        The write stays here, in the method the publisher-coverage AST guard
        attributes it to. The *count* comes from `_distinct_indexed`, and is a
        count of entries that actually landed, so duplicate identities in one
        listing -- one catalog key, whatever the list length -- are counted
        once.
        """
        entries = (
            _parse_tool_entries(name, tools, self._max_tools_per_server)
            if parsed is None
            else parsed
        )
        for tool_id, tool_info in entries:
            self._tools[tool_id] = tool_info
        indexed = _distinct_indexed(name, "tool", entries)
        # Below the limit, what is missing is what pmcp could not read.
        cut = len(entries) >= self._max_tools_per_server
        self._tools_left_out[name] = len(_usable_names(tools)) - indexed if cut else 0
        if indexed and not self._catalog_publishing_suppressed(name):
            self._catalog_events.note_tools_changed()
        return indexed

    def _index_resources(
        self,
        name: str,
        resources: list[dict[str, Any]],
        *,
        parsed: list[tuple[str, ResourceInfo]] | None = None,
    ) -> int:
        """Index one server's resources, skipping any entry we cannot parse.

        Per-entry, for the reason spelled out on `_index_tools`, and `parsed`
        for the reason spelled out there too. The count returned is what was
        actually indexed, not what was offered, so a caller reporting it is not
        overstating the catalog -- a promise this docstring made before the
        code kept it, and `_distinct_indexed` is where it is now kept.
        """
        entries = _parse_resource_entries(name, resources) if parsed is None else parsed
        for _resource_id, resource_info in entries:
            self._resources[(resource_info.server_name, resource_info.uri)] = (
                resource_info
            )
        indexed = _distinct_indexed(name, "resource", entries)
        if indexed and not self._catalog_publishing_suppressed(name):
            self._catalog_events.note_resources_changed()
        return indexed

    def _index_prompts(
        self,
        name: str,
        prompts: list[dict[str, Any]],
        *,
        parsed: list[tuple[str, PromptInfo]] | None = None,
    ) -> int:
        """Index one server's prompts, skipping any entry we cannot parse.

        Per-entry, for the reason spelled out on `_index_tools`. The count
        returned is what was actually indexed, not what was offered -- see
        `_distinct_indexed`, which is where that is made true.
        """
        entries = _parse_prompt_entries(name, prompts) if parsed is None else parsed
        for prompt_id, prompt_info in entries:
            self._prompts[prompt_id] = prompt_info
        indexed = _distinct_indexed(name, "prompt", entries)
        if indexed and not self._catalog_publishing_suppressed(name):
            self._catalog_events.note_prompts_changed()
        return indexed

    async def _fetch_server_listings(
        self, managed: ManagedClient
    ) -> dict[str, list[dict[str, Any]] | None]:
        """List one server's three catalog kinds, mutating nothing.

        Every downstream request reconciliation makes lives here, and no catalog
        write does. That separation is the whole point: the caller can do all of
        its awaiting first and then apply the result in one synchronous block,
        so the catalog is never left empty across a network round trip for a
        concurrent `gateway.invoke` to trip over.

        Return shape, per kind:

        - `list[...]` -- the server answered, and the reply carried the
          collection the protocol requires. An **empty list is an answer**: it
          means the kind is genuinely empty and its entries should be cleared.
        - `None` -- we could not read an answer. The caller must leave that kind
          exactly as it was and publish nothing for it.

        `None` covers two cases that used to look different and are not. The
        request failing is the obvious one. The other is a reply we cannot read:
        its required collection absent, or present but not a list. Those are
        malformed, not empty -- see `_listing_entries`, which draws the line.
        Any kind can now come back `None`, `tools` included.

        Only `tools/list` failing raises. A server that does not implement
        resources or prompts is ordinary and answers those two with an error,
        which is why they are gathered with `return_exceptions=True` and mapped
        to `None` rather than propagated.
        """
        name = managed.config.name

        # All three gathered together, tools included. Awaiting tools to
        # completion first would let a failure on its page TWO escape and cost
        # resources and prompts their reconcile entirely -- a healthy resources
        # change would sit unapplied because an unrelated kind paginated badly
        # (ah board review). Only a page-ONE tools failure is a connect-time
        # error, and that is re-raised below; a later page is just this kind
        # being unreadable, like any other.
        listing_results = await asyncio.gather(
            self._fetch_listing_pages(managed, "tools"),
            self._fetch_listing_pages(managed, "resources"),
            self._fetch_listing_pages(managed, "prompts"),
            return_exceptions=True,
        )

        tools_result = listing_results[0]
        if isinstance(tools_result, BaseException):
            # Preserves the contract that a server which cannot list its tools
            # is a connect-time error, while one without resources or prompts
            # is ordinary. `_fetch_listing_pages` only lets page one raise.
            raise tools_result
        listings: dict[str, list[dict[str, Any]] | None] = {"tools": tools_result}
        for kind, result in (
            ("resources", listing_results[1]),
            ("prompts", listing_results[2]),
        ):
            if isinstance(result, BaseException):
                logger.debug(
                    f"Server {name} doesn't support {kind}: {exception_text(result)}"
                )
                listings[kind] = None
            else:
                listings[kind] = result
        return listings

    async def _fetch_listing_pages(
        self, managed: ManagedClient, kind: str
    ) -> list[dict[str, Any]] | None:
        """Follow `nextCursor` for one kind, or `None` if any page is unreadable.

        The listing path used to send `{}` once and keep whatever came back, so
        a downstream with more entries than its page size had everything past
        page one silently missing -- and, once reconciliation started publishing,
        announced as removed (Consiliency/pmcp#173). The truncation predated
        that; what made it urgent is asserting freshness over a partial view.

        A failure on page N makes the WHOLE kind unreadable rather than partial.
        Merging the pages that did arrive is exactly the false-removal shape this
        module has now been corrected for four times: entries the server still
        has would be dropped and the drop published. `None` means "we could not
        read the answer", and the caller already handles that by keeping the
        prior entries and publishing nothing.

        `tools/list` failing on page one still raises, preserving the contract
        that a server which cannot list its tools is a connect-time error while
        a server without resources or prompts is ordinary.
        """
        collected: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        cursor: str | None = None

        for page in range(_MAX_LISTING_PAGES):
            params: dict[str, Any] = {"cursor": cursor} if cursor else {}
            if page == 0:
                # Page one propagates: whether a server can list a kind at all
                # is the caller's decision to make, and for tools it is a
                # connect-time error.
                result = await self._send_request(managed, f"{kind}/list", params)
            else:
                # A later page failing says nothing about whether the kind is
                # supported -- only that we could not finish reading it. Raising
                # here would cost the OTHER two kinds their reconcile, since all
                # three are gathered together.
                try:
                    result = await self._send_request(managed, f"{kind}/list", params)
                except Exception as exc:
                    logger.warning(
                        f"[{managed.config.name}] {kind}/list page {page + 1} "
                        f"failed ({describe_exception(exc)}); discarding {len(collected)} entries "
                        f"already collected rather than publishing a partial "
                        f"listing"
                    )
                    return None

            entries = _listing_entries(managed.config.name, kind, result)
            if entries is None:
                # _listing_entries already logged why. One bad page discards the
                # whole kind on purpose -- see the docstring.
                if page > 0:
                    logger.warning(
                        f"[{managed.config.name}] {kind}/list page {page + 1} was "
                        f"unreadable; discarding {len(collected)} entries already "
                        f"collected rather than publishing a partial listing"
                    )
                return None
            collected.extend(entries)

            if not isinstance(
                result, dict
            ):  # pragma: no cover - _listing_entries guards
                return None
            # Presence by KEY, not truthiness. `nextCursor: 0` and `""` are
            # falsey, so `x or y` / `if not cursor` read them as "no more pages"
            # and hand back page one as the whole catalog -- the exact
            # truncation this method exists to stop -- while also slipping past
            # the non-string rejection below (ah board review).
            if "nextCursor" in result:
                raw_cursor = result["nextCursor"]
            elif "next_cursor" in result:
                raw_cursor = result["next_cursor"]
            else:
                return collected
            if raw_cursor is None:
                # An explicit null is the protocol's way of saying "no more".
                return collected
            if not isinstance(raw_cursor, str) or not raw_cursor:
                logger.warning(
                    f"[{managed.config.name}] {kind}/list returned an unusable "
                    f"cursor ({describe_value(raw_cursor)}); treating as "
                    f"unreadable rather than as the end of the listing"
                )
                return None
            if raw_cursor in seen_cursors:
                logger.warning(
                    f"[{managed.config.name}] {kind}/list repeated a cursor "
                    f"({describe_value(raw_cursor)}); treating as unreadable "
                    f"rather than looping"
                )
                return None
            seen_cursors.add(raw_cursor)
            cursor = raw_cursor

        logger.warning(
            f"[{managed.config.name}] {kind}/list exceeded {_MAX_LISTING_PAGES} "
            f"pages; treating as unreadable rather than indexing a truncated view"
        )
        return None

    async def _index_capabilities(self, managed: ManagedClient) -> tuple[int, int, int]:
        name = managed.config.name
        listings = await self._fetch_server_listings(managed)
        if managed.sse_overflow_limit is not None:
            # An SSE event passed the size limit while the listings were
            # read (`_fail_sse_overflow`). The request it answered has
            # failed, but a failed `resources/list` or `prompts/list` does
            # not fail a connect by itself, and `tools/list` may have been
            # answered before it. This connection's reader has stopped, so
            # the connect fails here, before anything is indexed or
            # published: a tool left in the catalog would be found by
            # `gateway.invoke`, which would then not start the server.
            # Nothing is awaited from here to the caller's ONLINE.
            raise SseEventLimitExceeded(managed.sse_overflow_limit)
        self._refuse_if_superseded()
        if managed.reader_ended:
            # The connection closed after `tools/list` was answered. What it
            # left unanswered reads as "not supported" above, and the reader
            # saw a connection that was not ONLINE yet, so nothing else
            # reports it. After the two causes above, which also stop the
            # reader and say more.
            raise ConnectionError(
                f"Server {name} closed its connection while it was listing its "
                "tools, resources and prompts"
            )

        indexed = self._index_tools(name, listings["tools"] or [])

        resources = listings["resources"]
        resource_count = (
            0 if resources is None else self._index_resources(name, resources)
        )

        prompts = listings["prompts"]
        prompt_count = 0 if prompts is None else self._index_prompts(name, prompts)

        # No flush() here, deliberately: IF-0-P3B-1's self-scheduling drain
        # is the correctness mechanism, not this call site, and EC-P3B-4
        # exercises exactly this path -- a flush() here would let that
        # acceptance test pass even if the self-scheduling drain were
        # completely broken.
        return indexed, resource_count, prompt_count

    def _handle_downstream_notification(
        self, name: str, managed: ManagedClient, method: str
    ) -> bool:
        """Act on one JSON-RPC notification received from a downstream server.

        This is IF-0-FANOUT-1, the downstream-event contract. It is called from
        both dispatch paths -- `_handle_stdout_line` (stdio) and `_read_sse`
        (remote) -- for every frame that carries a `method` and no `id`.

        Method mapping. Exactly three methods are recognised, each requesting a
        re-index of the *whole* of that one server's catalog (the gateway's
        catalog is index-backed, not proxied, so a per-kind refetch would still
        need the same round trip):

        - `notifications/tools/list_changed`
        - `notifications/resources/list_changed`
        - `notifications/prompts/list_changed`

        Reconcile-then-publish ordering. The gateway serves `gateway.invoke` and
        `gateway.catalog_search` out of its own index, so a notification
        forwarded straight to the subscription sink would tell a client to
        refetch and then hand it the stale catalog. Reconciliation therefore
        always completes before anything is published.

        Fetch-then-swap. Reconciliation lists the server's three catalog kinds
        first and writes nothing while doing so, then removes and re-indexes in
        a single synchronous block. Nothing can interleave inside that block, so
        a `gateway.invoke` running concurrently with a reconcile sees the old
        catalog or the new one, never an empty one. A kind whose listing failed
        is left exactly as it was -- "we could not ask" is not "they are gone" --
        and so are the three states reached by different routes to the same
        place: a reply missing its required collection or carrying a non-list in
        its place, and a listing that offered entries of which not one could be
        parsed. An answer of zero entries is still an answer and does clear the
        kind.

        Suppress-while-churning, publish-once-if-changed. The swap's removal and
        re-index halves both call `CatalogEventSink.note_*` unconditionally, so
        a chatty downstream would spam subscribers even when nothing moved. Sink
        calls originating from the server under reconciliation are suppressed
        for the duration of the swap; afterwards its entries are compared before
        against after, and exactly one `note_*` is published per catalog kind
        that actually differs. Entries, not identifiers and certainly not
        counts: a rename leaves the count unchanged, and an edited description
        or schema leaves the identifiers unchanged too.

        Unrecognised methods are a no-op. Any other `notifications/*` (or any
        other method name) returns False having published nothing, scheduled
        nothing, and raised nothing. This function never raises: `_read_sse`
        wraps its loop in a blanket `except Exception` that tears the connection
        down and triggers a reconnect, so a raise here would turn an unknown
        notification into a dropped server.

        Never blocks the caller. The reconcile runs in a task spawned with
        `asyncio.create_task`, never awaited inline -- see
        `_reconcile_server_catalog` for why an inline await deadlocks
        immediately.

        Args:
            name: The downstream server's registered name.
            managed: The client that received the notification.
            method: The notification's JSON-RPC `method`.

        Returns:
            True if the method was recognised and a reconcile was requested,
            False if it was ignored.
        """
        if method not in DOWNSTREAM_LIST_CHANGED_METHODS:
            return False

        existing = self._reconcile_tasks.get(name)
        if existing is not None and not existing.done():
            # Coalesce: a notification arriving mid-reconcile sets a re-run flag
            # the running task picks up, rather than spawning a second task. A
            # downstream that emits `list_changed` on every request is therefore
            # bounded to one in-flight re-index plus one queued re-run.
            self._reconcile_reruns.add(name)
            return True

        try:
            task = asyncio.create_task(self._reconcile_server_catalog(name))
        except RuntimeError:
            # No running loop. Both real dispatch paths run inside one, so this
            # is unreachable in production; returning False (rather than
            # raising) keeps the never-raises guarantee absolute.
            logger.debug(f"[{name}] No running loop; dropped {method}")
            return False
        self._reconcile_tasks[name] = task
        self._track_background_task(task, name)
        return True

    async def _reconcile_server_catalog(self, name: str) -> None:
        """Re-index one server's catalog, then publish what actually moved.

        Spawned, never awaited from a dispatch path. `_fetch_server_listings`
        awaits `_send_request`, and the future it waits on is resolved by the
        very read loop that received the notification --
        `pending.future.set_result` in `_handle_stdout_line` (stdio) and in
        `_read_sse` (remote). Awaiting inline would make that loop wait on a
        future only it can resolve: an immediate, total deadlock of the
        connection, not an occasional one.

        (Line references as surveyed pre-FANOUT, at ff2cb95: the await is
        `manager.py:1292`, the two resolutions are `:1791` and `:2010`. Anchored
        by symbol above because this change shifts all three.)

        Re-runs are a loop inside this one task rather than a second task, which
        is what keeps the coalescing bound at one in-flight reconcile per server.
        """
        try:
            while True:
                self._reconcile_reruns.discard(name)
                # Re-resolve the client every iteration: a reconnect swaps the
                # ManagedClient object outright, and a stale reference would
                # send `tools/list` down a transport that is already closed.
                managed = self._clients.get(name)
                if managed is None:
                    return
                await self._reconcile_once(name, managed)
                if name not in self._reconcile_reruns:
                    return
                # A re-run is pending. Wait a beat before honouring it so a
                # server that emits `list_changed` in reply to our own
                # `tools/list` cannot spin this loop at full speed; further
                # notifications during the wait fold into this same re-run.
                await asyncio.sleep(_RECONCILE_RERUN_DEBOUNCE_S)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # pragma: no cover - defensive
            # Never let a reconcile surface as an unhandled task exception.
            logger.warning(
                f"[{name}] Catalog reconciliation task failed: {describe_exception(e)}"
            )
        finally:
            self._reconcile_reruns.discard(name)
            if self._reconcile_tasks.get(name) is asyncio.current_task():
                self._reconcile_tasks.pop(name, None)

    async def _reconcile_once(self, name: str, managed: ManagedClient) -> None:
        """One fetch-then-swap pass, published per kind only if that kind moved.

        Fetch first. Every downstream request happens before any catalog write,
        so a `tools/list` that fails costs nothing: there is nothing to roll
        back because nothing was removed. (The previous order -- remove, then
        re-list -- needed a rollback precisely because it had already destroyed
        the state it was trying to preserve.)

        Then swap, synchronously. The block below contains no `await` by
        construction: `_remove_server_indexes` and the three `_index_*` are all
        plain methods. asyncio cannot interleave another task inside it, so a
        concurrent `gateway.invoke` sees either the whole old catalog or the
        whole new one and never the empty window between them. Adding an await
        in there would silently reintroduce that window.

        Per kind, independently. A kind whose listing failed is absent from
        `refreshed`: it is neither removed nor re-indexed nor published, because
        "we could not ask" is not "they are gone". A kind that answered is
        replaced wholesale and published only if its entries actually differ.

        A listing nobody could parse is a failed listing. If a kind offers
        entries and *not one* of them survives parsing, we are in the same
        epistemic state as a failed request -- we could not read the answer --
        so that kind is dropped from `refreshed` too and left exactly as it was.
        A parse failure degrades our visibility of the server's catalog; it does
        not make the server's tools stop working, and publishing a removal on
        the strength of it would tell every subscriber they are gone. Note the
        boundary: a listing that offers *zero* entries is a real answer -- the
        server emptied that kind -- and still clears and publishes. Only
        offered-but-none-parseable is treated as failure. Mixed listings keep
        the per-entry semantics: something parsed, so the kind answered and is
        replaced by what parsed.

        A listing that never arrived readably never reaches that rule at all.
        `_listing_entries` has already collapsed an absent collection, or one
        that is not a list, to `None` -- so it is `offered is None` here, the
        same branch as a request that failed outright. That distinction is load
        bearing: `result: {}` and `{"tools": []}` are different answers, and
        only the second one means the kind is empty. Likewise an entry with no
        identity now fails to parse (`_required_identity`) instead of indexing
        as `srv::`, so a listing of nothing but such entries lands in the
        offered-but-none-parseable rule above rather than replacing real entries
        with synthetic ones.

        (On connect there is no prior catalog to protect -- `_connect_stdio` and
        friends remove this server's indexes first -- so `_index_capabilities`
        deliberately keeps the plain per-entry behaviour: an all-malformed
        listing there yields an empty catalog for that kind, not a failed
        connect.)

        Parsing happens before the apply block, not inside it. It is pure CPU
        and writes nothing, so doing it early costs nothing and is what lets the
        decision above be made while the old catalog is still intact.
        """
        try:
            listings = await self._fetch_server_listings(managed)
        except Exception as e:
            # The downstream announced a change and then failed to list. The
            # catalog has not been touched, so leaving it alone *is* the
            # rollback, and there is nothing to publish.
            logger.warning(
                f"[{name}] Catalog reconciliation failed: {describe_exception(e)}"
            )
            return

        tools = listings["tools"]
        resources = listings["resources"]
        prompts = listings["prompts"]
        parsed_tools = (
            None
            if tools is None
            else _parse_tool_entries(name, tools, self._max_tools_per_server)
        )
        parsed_resources = (
            None if resources is None else _parse_resource_entries(name, resources)
        )
        parsed_prompts = (
            None if prompts is None else _parse_prompt_entries(name, prompts)
        )

        usable: dict[str, bool] = {}
        for kind, offered, parsed in (
            ("tools", tools, parsed_tools),
            ("resources", resources, parsed_resources),
            ("prompts", prompts, parsed_prompts),
        ):
            if offered is None:
                usable[kind] = False
                continue
            if offered and not parsed:
                if kind == "tools" and self._max_tools_per_server < 1:
                    # #175 item 3. A zero limit empties the parse result before
                    # a single entry is looked at, so the generic message below
                    # would accuse the downstream of sending garbage for a
                    # decision this gateway made itself.
                    #
                    # `LimitsPolicy` now bounds the field at `ge=1` (#207), so a
                    # policy file can no longer reach here -- #202 made such a
                    # file terminate startup. `self._max_tools_per_server` comes
                    # from the constructor parameter, which is deliberately left
                    # unbounded, so this branch still guards a live path.
                    logger.warning(
                        f"[{name}] max_tools_per_server is "
                        f"{self._max_tools_per_server}, so none of the "
                        f"{len(offered)} tools offered could be indexed; "
                        "keeping the previous tools rather than reporting "
                        "them removed"
                    )
                else:
                    logger.warning(
                        f"[{name}] Every {kind} entry in the listing was "
                        f"unparseable ({len(offered)} offered); keeping the "
                        f"previous {kind} rather than reporting them removed"
                    )
                usable[kind] = False
                continue
            usable[kind] = True

        refreshed = tuple(k for k in CATALOG_KINDS if usable[k])
        before = self._server_catalog_snapshot(name)

        # ---- apply: synchronous, no `await` below this line --------------
        self._catalog_suppressed[name] = self._catalog_suppressed.get(name, 0) + 1
        try:
            # `drop_tasks=False`: the server is still connected, so its tracked
            # task records must survive a catalog refresh.
            self._remove_server_indexes(name, drop_tasks=False, kinds=refreshed)
            # The counts move with the catalog, as at connect: `gateway.health`
            # reports them.
            status = managed.status
            if usable["tools"] and tools is not None:
                status.tool_count = self._index_tools(name, tools, parsed=parsed_tools)
            if usable["resources"] and resources is not None:
                status.resource_count = self._index_resources(
                    name, resources, parsed=parsed_resources
                )
            if usable["prompts"] and prompts is not None:
                status.prompt_count = self._index_prompts(
                    name, prompts, parsed=parsed_prompts
                )
        finally:
            depth = self._catalog_suppressed.get(name, 1) - 1
            if depth > 0:
                self._catalog_suppressed[name] = depth
            else:
                self._catalog_suppressed.pop(name, None)
        # ---- end apply ----------------------------------------------------

        after = self._server_catalog_snapshot(name)
        for kind in refreshed:
            if before[kind] != after[kind]:
                self._publish_catalog_change(kind)

    async def _connect_stdio(
        self, config: ResolvedServerConfig, secrets: SpawnSecrets | None = None
    ) -> None:
        """Connect to a local stdio MCP server.

        ``secrets``: the overlay its references resolved to, made by the
        caller outside the lifecycle lock (``prepare_spawn``). A config that
        has references to resolve and arrives without it -- or with one made
        for an older generation -- is refused (``resolution_required``,
        ``config_changed``), never spawned with the literal reference.
        """
        name = config.name
        if config.credential_unavailable is not None:
            raise CredentialUnavailableError(config.credential_unavailable)
        overlay = _secret_refs.require_resolved(config, secrets)
        if overlay and secrets is not None and self._stale(config, secrets):
            raise _ConfigReplaced()

        # Clean up any existing live connection before spawning a replacement
        if name in self._clients:
            existing = self._clients[name]
            logger.warning(
                f"[{name}] Existing live connection found; cleaning up before reconnect"
            )
            await self._cleanup_client(name, existing)
        else:
            self._remove_server_indexes(name)

        # Initialize status
        status = self._status_of_local_start(name, config)
        self._publish_start_status(name, status)

        if not isinstance(config.config, LocalMcpServerConfig):
            raise ValueError(f"Server {name} has unsupported local config type")

        local_config = config.config

        if not local_config.command:
            raise ValueError(
                f"Server {name} missing command - only stdio transport supported"
            )

        logger.info(f"Connecting to MCP server: {name}")
        # A package runner fetches and runs the package it names as it spawns,
        # so this spawn is an install spawn (EC-PKGID-4) and logs the rendered,
        # secret-safe argv at WARNING, ahead of the spawn so a spawn that raises
        # still leaves the record. Any other executable is a local binary: it
        # installs nothing, and warning on every start would bury the ones
        # that do.
        if (
            normalized_executable_name(local_config.command)
            in _PACKAGE_RUNNER_EXECUTABLES
        ):
            logger.warning(
                f"Spawning {_operator_safe(name)}: "
                f"{_render_install_argv([local_config.command, *local_config.args])}"
            )

        # Build environment: inherit the gateway env MINUS PMCP-managed secrets
        # (so this server never receives another server's stored credentials),
        # then apply this server's own resolved credentials.
        # A fresh dict per spawn: the resolved values go only into this
        # child's environment, never onto the config (plan 3.5).
        withheld = withheld_at_start(config, self._project_root)
        env = sanitized_subprocess_env(
            _secret_refs.apply_overlay(local_config.env, overlay),
            self._project_root,
            withheld=withheld,
            found=config.found,
        )
        del overlay
        # The exact value this child is given, for the provider check.
        credential = _auth_check.spawn_credential(config.auth_check, env)

        # Spawn process (semaphore caps concurrent spawns to avoid FD exhaustion)
        process: asyncio.subprocess.Process | None = None
        async with self._spawn_semaphore:
            try:
                argv = spawn_argv(
                    [local_config.command, *local_config.args],
                    config.key_argument,
                    env,
                    self._project_root,
                )
                cwd = npx_directory(
                    argv,
                    local_config.cwd,
                    env,
                    only_for_npx(config, withheld),
                    config.of_project,
                )
                process = await spawn_owned(
                    lambda: asyncio.create_subprocess_exec(
                        *argv,
                        stdin=asyncio.subprocess.PIPE,
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                        cwd=cwd,
                        env=env,
                        limit=_stdio_read_limit(),
                        # New session/process group so we can reap the whole tree
                        # (e.g. browsers launched by the server) on disconnect, and
                        # no controlling terminal (`start_new_session=True` on POSIX).
                        **detached(),
                    )
                )
            except NpxStartError as e:
                not_spawned = describe_exception(e)
                if e.advice is not None:
                    status.refusal_advice = sanitize_auth_diagnostic(
                        e.advice, max_length=None
                    )
            except (OSError, MissingApiKeyError) as e:
                not_spawned = describe_exception(e)
        if process is None:
            # Raised here, not in the handler: see `exception_text`.
            not_started = ServerStartError(
                f"Server {name} could not be started (phase: spawn): {not_spawned}"
            )
            status.status = ServerStatusEnum.ERROR
            status.startup_phase = "spawn"
            status.last_error = describe_exception(not_started)
            raise not_started

        managed = ManagedClient(
            config=config,
            process=process,
            status=status,
            # The spawn contract: `start_new_session=True` above makes the
            # child a session and group leader, so its pgid IS its pid --
            # true even if it has already exited and been reaped.
            group_pgid=_spawned_group_pgid(process),
        )
        # The spawn awaited: shutdown may have swept since `_connect_server`
        # checked (round 12).
        self._register_or_kill(name, managed)
        self._watch_server_group(name, managed)
        self._start_auth_check(name, env, credential)
        del credential

        # Start reading stderr in background
        if process.stderr:
            managed.stderr_task = self._track_background_task(
                asyncio.create_task(self._read_stderr(name, process.stderr)),
                name,
            )

        phase: StartupPhase = "initialize"
        try:
            # Start reading stdout
            managed.read_task = self._track_background_task(
                asyncio.create_task(self._read_stdout(name, managed)),
                name,
            )

            # Initialize connection
            await self._send_initialize(managed)
            phase = "list"

            indexed, resource_count, prompt_count = await self._index_capabilities(
                managed
            )

            # Update status
            status.status = ServerStatusEnum.ONLINE
            status.tool_count = indexed
            status.resource_count = resource_count
            status.prompt_count = prompt_count
            status.last_connected_at = time.time()

            logger.info(
                f"Connected to {name}: {indexed} tools, "
                f"{resource_count} resources, {prompt_count} prompts indexed"
            )

        except asyncio.CancelledError as e:
            # Cancelled DURING the handshake: no graceful teardown, the
            # synchronous one (Consiliency/pmcp#324). On main this path ran
            # no teardown at all and leaked the process and the entry.
            status.status = ServerStatusEnum.ERROR
            status.last_error = _handshake_error(e)
            # Whoever has removed the client meanwhile (`_end_start_now`, a
            # cancelled disconnect) has abandoned it too.
            if self._clients.get(name) is managed:
                self._abandon_client_io(name, managed)
            self._drop_client(name, managed)
            raise
        except Exception as e:
            status.status = ServerStatusEnum.ERROR
            status.startup_phase = phase
            status.last_error = describe_exception(e)
            report_failed_start(name, failed_start_hint(config, self._project_root))
            failure = e
            try:
                if isinstance(e, (ConnectionError, TimeoutError)):
                    failure = await self._start_failure(
                        name, managed, phase, silent=isinstance(e, TimeoutError)
                    )
                    status.last_error = describe_exception(failure)
                await self._abort_stdio_handshake(name, managed, process)
            except asyncio.CancelledError:
                # Cancelled while tearing down a failed handshake.
                self._abandon_client_io(name, managed)
                raise
            finally:
                # Drop the stale ERROR client so it can't be found as a live
                # connection on the next connect attempt (issue: stale entry +
                # leak) -- also when a teardown step raises.
                self._drop_client(name, managed)
            if failure is not e:
                raise failure from e
            raise

    async def _start_failure(
        self, name: str, managed: ManagedClient, phase: StartupPhase, *, silent: bool
    ) -> ServerStartError:
        """What to report for a local server that ended, or with ``silent``
        gave no answer in time, during ``phase`` (Consiliency/pmcp#302).

        Its output can close a moment before its exit status is known, so that
        is waited for, and then the reader of its stderr: the teardown cancels
        that reader, and what it had not read would be missing from the log
        this error points at. Both waits are bounded. A caller cancelled here
        abandons the connection as the handshake's own handler does.
        """
        process = managed.process
        try:
            if not silent and process is not None:
                if process.returncode is None:
                    with suppress(asyncio.TimeoutError):
                        await bounded_wait(process.wait(), _START_FAILURE_WAIT_S)
                if process.returncode is not None and managed.stderr_task is not None:
                    await asyncio.wait(
                        {managed.stderr_task}, timeout=_START_FAILURE_WAIT_S
                    )
        except asyncio.CancelledError as cancelled:
            # As for a cancel during the handshake itself.
            managed.status.last_error = _handshake_error(cancelled)
            managed.status.startup_phase = None
            self._abandon_client_io(name, managed)
            self._drop_client(name, managed)
            raise
        returncode = None if process is None else process.returncode
        found = _exit_text(returncode)
        if silent:
            # The server may have ended while a child of it held its output.
            found = (
                "no answer in time"
                if returncode is None
                else f"no answer in time, {found}"
            )
        return ServerStartError(
            f"Server {name} failed to start (phase: {phase}, {found}). "
            "Its stderr goes to pmcp's log, at debug level only."
        )

    async def _abort_stdio_handshake(
        self,
        name: str,
        managed: ManagedClient,
        process: asyncio.subprocess.Process,
    ) -> None:
        """The graceful teardown a failed stdio handshake owes. A caller
        cancellation propagates out of any await here; the handler above
        then finishes synchronously."""
        await _reap_child(managed.read_task)
        await _reap_child(managed.stderr_task)
        # A writer started before the handshake failed (e.g. a `ping`
        # answered during `initialize`) must not survive this pop
        # (Consiliency/pmcp#287).
        await self._teardown_outbound(managed)
        await _terminate_process_tree(process, name, group_pgid=managed.group_pgid)

    def _drop_client(self, name: str, managed: ManagedClient) -> None:
        if self._clients.get(name) is managed:
            self._clients.pop(name, None)

    def abandon_all_now(self) -> None:
        """Abandon every client synchronously, with no await: kill each
        process tree (through its retained group), abandon each remote
        owner, cancel the background tasks without waiting, and drop the
        client and task registries (Consiliency/pmcp#324, codex round 6).

        For a caller whose own teardown work runs in another task that can
        be cancelled before its first instruction -- `GatewayServer.shutdown`
        bounds `disconnect_all()` with `bounded_wait`, and loop shutdown can
        cancel that task before it starts, so neither its workers' handlers
        nor its parent fallback run. The caller's `except CancelledError`
        calls this and re-raises. Repeating it for clients `disconnect_all`
        already abandoned is harmless (see `_disconnect_all_unlocked`).
        Catalogs are left to `disconnect_all` (the publisher-coverage guard
        keeps catalog writes there); the process is exiting.

        It is terminal: `_abandoned` stays set, so a lifecycle operation
        already in flight (a `refresh` holding the lock) or queued behind
        one cannot spawn a server afterwards (`_connect_server`)."""
        self._abandoned = True
        # Every spawn still in flight is owned and killed when it completes
        # (Consiliency/pmcp#388 round 14).
        abandon_pending_spawns()
        for name, managed in list(self._clients.items()):
            self._abandon_client_io(name, managed)
        self._cancel_background_tasks_now()
        self._clients.clear()
        self._connect_tasks.clear()
        self._lazy_starts.clear()
        self._reconnect_tasks.clear()
        self._reconcile_tasks.clear()
        self._auth_check_tasks.clear()

    def _abandon_client_io(self, name: str, managed: ManagedClient) -> None:
        """Everything a teardown must still do when its caller has been
        cancelled -- synchronously, with no await (Consiliency/pmcp#324):

        * cancel the client's reader, stderr and outbound-writer tasks
          without awaiting them (each logs a genuine failure by type);
        * stdio: SIGKILL the process tree (`_kill_process_tree_now`); no
          SIGTERM grace for a cancelled caller;
        * remote: signal the transport owner and cancel it from loop
          callbacks (`_abandon_owner`) without awaiting it. The graceful
          close is abandoned, so a streamable-HTTP
          session-ending DELETE may not be sent; the server reaps the
          session on its own timeout.

        Never raises: a failure in one step is logged by type, and the
        caller's cancellation is what propagates.

        First, an ONLINE client is marked OFFLINE, before its reader is
        cancelled: the reader's `finally` schedules an auto-reconnect for a
        client it still sees ONLINE, and on this path nothing would cancel
        that reconnect (claude round 4, F1: a `disconnect_all` cancelled
        before its workers ran respawned every server 5 s later). One spot
        for every synchronous abandon path -- handshakes, `_cleanup_client`,
        `disconnect_server`, `_shutdown_one`, the `disconnect_all` fallback
        and `adopt_process`.
        """
        if managed.status.status == ServerStatusEnum.ONLINE:
            managed.status.status = ServerStatusEnum.OFFLINE
        if self._clients.get(name) in (None, managed):
            self._cancel_auth_check(name)  # not a replacement's
        for task in (
            managed.read_task,
            managed.stderr_task,
            managed.outbound_writer,
            managed.group_watch,
        ):
            _cancel_without_waiting(task)
        managed.abandoned = True
        managed.outbound = None
        managed.outbound_writer = None
        try:
            if managed.is_remote:
                _abandon_owner(managed.transport_owner_task, managed.transport_shutdown)
            else:
                _kill_process_tree_now(managed.process, group_pgid=managed.group_pgid)
                release(managed.process)  # its pipes, now (round 10)
        except Exception as exc:
            logger.warning(
                f"[{name}] teardown step failed while abandoning a cancelled "
                f"caller's client: {type(exc).__name__}"
            )

    async def _connect_sse(self, config: ResolvedServerConfig) -> None:
        """Connect to a remote SSE MCP server."""
        if not isinstance(config.config, RemoteMcpServerConfig):
            raise ValueError(f"Server {config.name} has unsupported remote config type")

        # Read first, so an unusable setting stops the connect before
        # anything is resolved or opened. `sse_client` takes an event limit,
        # but pmcp does not pass it yet, so none is claimed; the SDK's own
        # limit of 1 MiB applies.
        limit = sse_limit_bytes()
        remote_config = config.config
        headers = _remote_headers(
            config.name, remote_config, project_root=self._project_root
        )
        logger.info(f"[{config.name}] {enforcement_report('sse', limit, False)}")
        await self._connect_remote_stream(
            config,
            sse_client(remote_config.url, headers=headers),
            transport_name="SSE",
            resolved_headers=headers,
        )

    async def _connect_streamable_http(self, config: ResolvedServerConfig) -> None:
        """Connect to a remote streamable-HTTP MCP server."""
        if not isinstance(config.config, RemoteMcpServerConfig):
            raise ValueError(f"Server {config.name} has unsupported remote config type")

        # Read first, so an unusable setting stops the connect before
        # anything is resolved or opened. The limit is passed only when the
        # installed `streamable_http_client` declares the keyword; the call
        # below is made once, with or without it.
        # Read once: this one number goes to the transport, to the
        # connection's own record and into the report.
        limit = sse_limit_bytes()
        limit_kwargs: dict[str, Any] = streamable_limit_kwargs(
            streamable_http_client, limit
        )
        supported = LIMIT_KEYWORD in limit_kwargs
        remote_config = config.config
        headers = _remote_headers(
            config.name, remote_config, project_root=self._project_root
        )
        # mcp 2.0.0's streamable_http_client() no longer builds its own httpx
        # client from headers/timeout kwargs the way 1.x's streamablehttp_client()
        # did internally via create_mcp_http_client(); it takes a caller-supplied
        # httpx2.AsyncClient and (per IF-0-P2-2) does not close it. Reproduce
        # create_mcp_http_client's behaviour explicitly: follow_redirects=True
        # (httpx2's own default is False) and the same (30s connect, 300s read)
        # timeout. `headers` is omitted entirely when unset, matching 1.x's
        # create_mcp_http_client(headers=None) passthrough.
        # These are client defaults; SDK 2.2+ enforces same-origin redirects
        # itself rather than allowing this client to follow arbitrary targets.
        remote_timeout = httpx2.Timeout(30.0, read=300.0)
        answered: list[int] = []
        pending_requests: dict[int, PendingRequest] = {}

        async def note_status(response: httpx2.Response) -> None:
            answered[:] = [response.status_code]
            if response.status_code in ConnectionRefused.LOGIN:
                # Which request it answers: several can be under way. A GET or
                # DELETE has no body, a notification no id, and a reply to the
                # server no method. After a redirect the body is not loaded.
                with suppress(ValueError, httpx2.StreamError):
                    body = await response.request.aread()
                    sent = load_json(body, source="own request")
                    if isinstance(sent, dict) and "method" in sent and "id" in sent:
                        pending = pending_requests.get(sent["id"])
                        if pending is not None:
                            pending.refused_status = response.status_code

        if headers is not None:
            http_client = httpx2.AsyncClient(
                follow_redirects=True, timeout=remote_timeout, headers=headers
            )
        else:
            http_client = httpx2.AsyncClient(
                follow_redirects=True, timeout=remote_timeout
            )
        # The SDK drops the status of a refused request.
        http_client.event_hooks = {"response": [note_status]}
        report = enforcement_report("streamable-http", limit, supported)
        logger.info(f"[{config.name}] {report}")
        await self._connect_remote_stream(
            config,
            streamable_http_client(
                remote_config.url, http_client=http_client, **limit_kwargs
            ),
            transport_name="streamable HTTP",
            resolved_headers=headers,
            remote_http_client=http_client,
            sse_event_limit=limit if supported else None,
            answered=answered,
            pending_requests=pending_requests,
        )

    async def _own_remote_transport(
        self,
        name: str,
        transport_context: Any,
        remote_http_client: httpx2.AsyncClient | None,
        ready: asyncio.Future[tuple[Any, Any]],
        shutdown: asyncio.Event,
    ) -> None:
        """Own a remote client's transport for its whole lifetime: enter its
        exit stack here, park here, and unwind it here.

        anyio cancel scopes are bound to the task that creates them, so the
        task that enters this stack is the only task that may ever close it.
        This task exists so that task is always this one -- never a caller of
        `disconnect_server` / `_disconnect_all_unlocked` / `_cleanup_client`
        running in some other task.
        """
        try:
            async with AsyncExitStack() as stack:
                # LIFO: client entered first so it closes last, preserving
                # the ordering this code documented before this change --
                # transport closes first, the owned httpx2 client last, and
                # a failure entering the transport still closes the client
                # we already own rather than leaking it.
                if remote_http_client is not None:
                    await stack.enter_async_context(remote_http_client)
                transport = await stack.enter_async_context(transport_context)
                ready.set_result(transport[:2])
                await shutdown.wait()
        except BaseException as exc:
            if not ready.done():
                # Pre-handoff failure: the connect caller is the one waiting
                # on `ready`, so hand it the exception rather than raising
                # into a task nobody is awaiting yet. The `async with` above
                # has already unwound whatever it entered.
                ready.set_exception(exc)
                return
            # Post-handoff failure: do NOT swallow. `_close_remote_transport`
            # awaits this task and re-raises what it raises, which is what
            # keeps `disconnect_server`'s (False, cancelled, str(e)) contract
            # reachable.
            raise

    def _on_transport_owner_done(
        self, name: str, shutdown: asyncio.Event, task: asyncio.Task[None]
    ) -> None:
        """Log an owner task that exits before anyone asked it to.

        Without this, a transport that dies while parked at
        `await shutdown.wait()` is invisible until someone disconnects, and
        the loop separately logs "Task exception was never retrieved".
        Reading `task.exception()` here does not consume it: a later
        `_close_remote_transport` awaiting this task still re-raises the
        real failure.
        """
        if task.cancelled() or shutdown.is_set():
            return
        exc = task.exception()
        if exc is not None:
            logger.warning(
                f"[{name}] remote transport owner exited unexpectedly: "
                f"{describe_exception(exc)}"
            )

    async def _close_remote_transport(
        self, name: str, managed: ManagedClient, timeout: float = 5.0
    ) -> None:
        """Signal a remote client's transport owner task to unwind its stack
        and wait for it. The single entry point for all three close sites
        (`disconnect_server`, `_disconnect_all_unlocked._shutdown_one`,
        `_cleanup_client`) -- each decides for itself whether a failure here
        should propagate or be swallowed; this method never swallows on
        their behalf.

        Idempotent: setting the shutdown event twice, awaiting an already-
        finished owner, or being called for a client with no owner (stdio)
        all return without effect.
        """
        task, shutdown = managed.transport_owner_task, managed.transport_shutdown
        if task is None or shutdown is None:
            return
        shutdown.set()
        if task.done():
            # The owner already exited -- possibly with a genuine failure it
            # was carrying (the crash-while-parked case `_on_transport_owner_done`
            # only logs). Retrieve, don't discard: a cancelled owner closed
            # cleanly enough to report as closed, but a real exception must
            # still reach `disconnect_server`'s (False, cancelled, str(e)).
            if not task.cancelled():
                exc = task.exception()
                if exc is not None:
                    raise exc
            return
        try:
            # `asyncio.wait`, never `wait_for(shield(task))`: it does not
            # raise the owner's outcome, so a CancelledError here is our
            # caller's alone (Consiliency/pmcp#324).
            done, _ = await asyncio.wait({task}, timeout=timeout)
            if not done:
                # The budget bounds this graceful wait only, not the
                # escalation: awaiting the cancelled owner is itself
                # unbounded, and an __aexit__ that ignores cancellation hangs
                # there -- the same hang class as a dead-peer teardown.
                # Timeout-as-success is deliberate (a dead peer must not read
                # as "disconnect refused"), but a genuine failure surfacing
                # while the owner unwinds under our cancel still propagates.
                logger.warning(
                    f"[{name}] remote transport did not close within {timeout}s; "
                    "cancelling"
                )
                task.cancel()
                await asyncio.wait({task})
        except asyncio.CancelledError:
            # Our caller was cancelled, during the graceful wait or the
            # escalation. Escalate to the owner so its stack still unwinds,
            # in the owner, but do not wait for it: an owner whose
            # `__aexit__` blocks must not hold a cancelled caller -- or the
            # lifecycle lock `disconnect_server` holds (Consiliency/pmcp#324).
            # A genuine failure surfacing from that unwind is logged by the
            # callback rather than dropped.
            _abandon_owner(
                task, shutdown, lambda t: _log_abandoned_owner_failure(name, t)
            )
            raise
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                raise exc
        # NOTE: no `except Exception` here, deliberately. A transport exit
        # that genuinely fails must propagate, or disconnect_server's
        # `except Exception -> return (False, cancelled, str(e))` can never
        # fire and a broken teardown would report as a successful
        # disconnect. The swallow belongs at the two call sites that
        # legitimately must not fail -- _shutdown_one and _cleanup_client --
        # not here.

    async def _connect_remote_stream(
        self,
        config: ResolvedServerConfig,
        transport_context: Any,
        *,
        transport_name: str,
        resolved_headers: dict[str, str] | None = None,
        remote_http_client: httpx2.AsyncClient | None = None,
        sse_event_limit: int | None = None,
        answered: list[int] | None = None,
        pending_requests: dict[int, PendingRequest] | None = None,
    ) -> None:
        """Connect to a remote MCP server using a read/write stream transport.
        ``answered`` holds the HTTP status of its last answer, if any, and
        ``pending_requests`` becomes the connection's own."""
        name = config.name

        if name in self._clients:
            existing = self._clients[name]
            logger.warning(
                f"[{name}] Existing live connection found; cleaning up before reconnect"
            )
            await self._cleanup_client(name, existing)
        else:
            self._remove_server_indexes(name)

        status = ServerStatus(
            name=name,
            status=ServerStatusEnum.CONNECTING,
            tool_count=0,
        )
        self._publish_start_status(name, status)

        logger.info(f"Connecting to remote MCP server via {transport_name}: {name}")

        ready: asyncio.Future[tuple[Any, Any]] = (
            asyncio.get_running_loop().create_future()
        )
        shutdown = asyncio.Event()
        owner_task = self._track_background_task(
            asyncio.create_task(
                self._own_remote_transport(
                    name, transport_context, remote_http_client, ready, shutdown
                )
            ),
            name,
        )
        owner_task.add_done_callback(
            lambda t: self._on_transport_owner_done(name, shutdown, t)
        )

        # Raised OUTSIDE the handlers: the error it replaces would stay attached
        # as `__context__`, and `exception_text` then describes that one.
        refused: ConnectionRefused | None = None
        try:
            read_stream, write_stream = await ready
            managed = ManagedClient(
                config=config,
                process=None,
                is_remote=True,
                write_stream=write_stream,
                status=status,
                resolved_remote_headers=resolved_headers,
                remote_http_client=remote_http_client,
                transport_owner_task=owner_task,
                transport_shutdown=shutdown,
                sse_event_limit=sse_event_limit,
                pending_requests={} if pending_requests is None else pending_requests,
            )
            # `ready` awaited: a refusal here unwinds the owner below.
            self._register_or_kill(name, managed)
        except BaseException as e:
            # BaseException, not Exception: cancellation is the case that
            # bites here, and it is a BaseException. Cancel rather than
            # signal-and-wait -- a cancelled caller must not linger, and the
            # peer reaps its own session on timeout. The owner's `async
            # with` unwinds in the owner, as always -- never touch its stack
            # from this task. Not awaited either (Consiliency/pmcp#324): an
            # owner whose enter ignores cancellation must not hold us.
            _abandon_owner(owner_task, shutdown)
            if isinstance(e, Exception):
                refused = _refused_connection(config, e, None)
            if refused is None:
                raise
        if refused is not None:
            status.refusal_advice = refused.advice
            status.login_refused = refused.login_refused
            raise refused

        try:
            managed.read_task = self._track_background_task(
                asyncio.create_task(self._read_sse(name, managed, read_stream)),
                name,
            )

            try:
                await self._send_initialize(managed)
            except Exception as e:
                status_code = answered[-1] if answered else None
                refused = _refused_connection(config, e, status_code)
                if refused is None:
                    raise
            if refused is not None:
                status.refusal_advice = refused.advice
                status.login_refused = refused.login_refused
                raise refused

            # Fails with `SseEventLimitExceeded`, before it indexes anything,
            # when an SSE event passed the size limit during the handshake.
            indexed, resource_count, prompt_count = await self._index_capabilities(
                managed
            )

            status.status = ServerStatusEnum.ONLINE
            # Not a local child any more: nothing known about one's credential
            # describes this connection.
            self.forget_credential(name)
            status.tool_count = indexed
            status.resource_count = resource_count
            status.prompt_count = prompt_count
            status.last_connected_at = time.time()

            logger.info(
                f"Connected to {name}: {indexed} tools, "
                f"{resource_count} resources, {prompt_count} prompts indexed"
            )

        except asyncio.CancelledError as e:
            # As in `_connect_stdio` (Consiliency/pmcp#324).
            status.status = ServerStatusEnum.ERROR
            status.last_error = _handshake_error(e)
            # With whatever was indexed for it: see the arm below.
            ours = self._clients.get(name) is managed
            if ours:
                self._abandon_client_io(name, managed)
            self._drop_client(name, managed)
            if ours:
                self._remove_server_indexes(name)
            raise
        except Exception as e:
            status.status = ServerStatusEnum.ERROR
            status.last_error = describe_exception(e)
            try:
                await self._abort_remote_handshake(name, managed)
            except asyncio.CancelledError:
                self._abandon_client_io(name, managed)
                raise
            finally:
                # Drop the stale ERROR client so it can't be found as a live
                # connection on the next connect attempt, and with it
                # whatever was indexed for it. A tool left in the catalog
                # for a server that is not connected is found by
                # `gateway.invoke`, which then does not start the server.
                # By identity, like the drop: the catalog under the name is
                # this connection's only while the name's client is.
                ours = self._clients.get(name) is managed
                self._drop_client(name, managed)
                if ours:
                    self._remove_server_indexes(name)
            raise

    async def _abort_remote_handshake(self, name: str, managed: ManagedClient) -> None:
        """The graceful teardown a failed remote handshake owes; see
        `_abort_stdio_handshake`."""
        await _reap_child(managed.read_task)
        # Same as the stdio handshake path (Consiliency/pmcp#287).
        await self._teardown_outbound(managed)
        await self._close_remote_transport(name, managed)

    async def _read_stderr(self, name: str, stderr: asyncio.StreamReader) -> None:
        """Read stderr from a server process."""
        try:
            while True:
                try:
                    line = await bounded_wait(stderr.readline(), timeout=120.0)
                except asyncio.TimeoutError:
                    logger.debug(f"[{name}] stderr readline timed out, continuing")
                    continue
                if not line:
                    break
                # Exact-value redaction before the line is logged (plan 3.7).
                logger.debug(
                    f"[{name}] stderr: "
                    f"{redact_registered(line.decode('utf-8', 'replace').strip())}"
                )
        except Exception as e:
            logger.debug(f"[{name}] stderr reader error: {describe_exception(e)}")

    def _handle_stdout_line(
        self, name: str, managed: ManagedClient, line: bytes, now: float
    ) -> None:
        """Dispatch one complete JSON-RPC line from a downstream server's stdout."""
        try:
            # `errors="replace"`: a bare `.decode()` raises UnicodeDecodeError on
            # a non-UTF-8 byte, and that is NOT a `json.JSONDecodeError`, so it
            # escaped the handler below, propagated to the stdout read loop's
            # broad `except Exception`, and EXITED the loop -- marking the server
            # unexpectedly disconnected. That is the "the server hangs" report
            # (review finding C-03, Consiliency/pmcp#232). Replacement characters
            # make it a normal parse failure, which is handled.
            text = line.decode("utf-8", "replace")
            if "\ufffd" in text:
                # `errors="replace"` keeps the connection alive, but an
                # undecodable byte INSIDE a JSON string still parses -- it just
                # becomes U+FFFD. Without this the corruption would be accepted
                # silently, which trades one failure mode for a quieter one.
                logger.warning(
                    f"[{name}] downstream sent undecodable bytes on stdout; "
                    "the line was decoded with replacement characters"
                )
            message = load_json(text, source="downstream stdio frame")
        except json.JSONDecodeError as error:
            # Already counted as a heartbeat by the caller. A line that is not
            # a JSON-RPC message is never shown, whatever it holds: a banner,
            # a log line, or part of a frame the downstream broke across lines
            # (Consiliency/pmcp#297, rev 12). MCP's stdio transport allows only
            # newline-delimited messages on stdout; a server's own log belongs
            # on stderr, which is logged as before. The record is fixed text
            # plus the parser's value-free description.
            logger.debug(f"[{name}] non-protocol stdout line: {exception_text(error)}")
            return
        except (ValueError, RecursionError) as e:
            # Parses as neither JSON nor a JSONDecodeError: an integer over
            # `sys.get_int_max_str_digits()` raises a plain ValueError, and
            # deeply nested arrays/objects raise RecursionError. Both used to
            # escape to the read loop's broad `except` and end it. Value-free:
            # the line is attacker-sized (Consiliency/pmcp#287).
            logger.debug(f"[{name}] dropped unparseable frame ({type(e).__name__})")
            return
        self._dispatch_downstream_frame(name, managed, message, now)

    def _dispatch_downstream_frame(
        self, name: str, managed: ManagedClient, frame: Any, now: float
    ) -> None:
        """Route one parsed downstream JSON-RPC frame; never raises.

        Shared by the stdio (`_handle_stdout_line`) and remote (`_read_sse`)
        read loops. The frame is untrusted, and both loops end -- dropping the
        connection -- on any exception that reaches their broad `except`, so
        one malformed frame must never be able to raise out of here
        (Consiliency/pmcp#287). `_route_downstream_frame` rejects every shape
        its own accesses depend on; this wrapper is the backstop for anything
        they miss, and logs only the exception type -- never a frame value.
        """
        try:
            self._route_downstream_frame(name, managed, frame, now)
        except Exception as e:
            logger.warning(
                f"[{name}] dropped a downstream frame whose handling raised "
                f"{type(e).__name__}; the connection stays up"
            )

    def _route_downstream_frame(
        self, name: str, managed: ManagedClient, frame: Any, now: float
    ) -> None:
        """Classify one frame and act on it. See `_dispatch_downstream_frame`.

        A frame that is not a JSON-RPC 2.0 message (`jsonrpc_envelope_problem`)
        is dropped with a value-free record, like a line that is not JSON
        (Consiliency/pmcp#297, rev 13). Before, the guards here were only the
        ones a later access depended on, so `{"jsonrpc": "1.0", "id": 8,
        "error": {...}}`, a frame with no `jsonrpc`, one with both `result`
        and `error`, or one whose `error.code` was an object resolved pending
        request 8, and its `message` reached the caller's log as the
        downstream's error. A malformed frame carrying a pending request's id
        does not settle that request: nothing in a frame that is not a message
        is acted on, its id included, so the request is answered by a valid
        frame or times out (idle timeout; `tools/call`'s ceiling). The
        alternative, failing it with fixed text, would let any line that
        parses with a colliding id end a caller's request.

        One malformed frame is answered: a response that is valid except that
        its `result` is not an object. It is a response to the request it
        names, as a valid one would be, so the caller gets a fixed, value-free
        error instead of a timeout (`answer_for_non_object_result`; the remote
        transports apply it in their message adapter).

        The envelope rules also give the dispatcher what its accesses need: a
        JSON object; an id that is a string or an integer, so a bool or float
        cannot resolve request 1 by numeric equality. `set_result` /
        `set_exception` still raise `InvalidStateError` on a future that is
        already settled (a caller cancelled it, and the response raced its
        `finally` pop), which is checked below.
        """
        answer = answer_for_non_object_result(frame)
        if answer is not None:
            logger.debug(f"[{name}] a response's result is not a JSON object")
            frame = answer
        problem = jsonrpc_envelope_problem(frame)
        if problem is not None:
            logger.debug(f"[{name}] dropped invalid frame: {problem}")
            return
        msg_id = frame.get("id")
        method = frame.get("method")
        # Classify by `method` FIRST (C-01). A frame carrying a `method` can
        # never resolve a pending future, so this both handles server->client
        # requests (method + id) and fixes a latent misrouting: a downstream
        # request whose id happens to collide with one of ours must not be
        # mistaken for that response.
        if isinstance(method, str):
            if msg_id is None:
                # Notification: no id (or `id: null`, which main and the MCP
                # SDK read as a notification; rev 15), nothing to resolve.
                self._handle_downstream_notification(name, managed, method)
            else:
                # Server->client request: reply (ping -> {} else -32601).
                self._reply_to_downstream_request(name, managed, msg_id, method)
        elif msg_id is not None and msg_id in managed.pending_requests:
            pending = managed.pending_requests.pop(msg_id)

            # Track response time
            elapsed_ms = (now - pending.started_at) * 1000
            managed.response_times.append(elapsed_ms)
            if managed.response_times:
                managed.status.avg_response_time_ms = sum(managed.response_times) / len(
                    managed.response_times
                )

            # Update pending count
            managed.status.pending_request_count = len(managed.pending_requests)

            if pending.future.done():
                logger.debug(
                    f"[{name}] dropped a response for an already-settled request"
                )
            elif "error" in frame:
                pending.future.set_exception(_downstream_error(frame["error"]))
            else:
                pending.future.set_result(frame.get("result", {}))

    def _fail_oversized_line(
        self, name: str, managed: ManagedClient, limit: int
    ) -> None:
        """Drop an oversized stdout line: fail the in-flight request it most likely
        belongs to (the oldest pending) but keep the server connected.

        A huge single response (e.g. a browser page snapshot exceeding the read
        limit) used to disconnect the whole server and break the next call until
        reconnect (issue #79/1b). Instead we discard just that line and fail one
        request with an actionable message, leaving the connection and other
        pending requests intact.
        """
        too_long = StdioLineLimitExceeded(limit)
        logger.warning(f"[{name}] {too_long}")
        for req_id, pending in list(managed.pending_requests.items()):
            if not pending.future.done():
                pending.future.set_exception(too_long)
            managed.pending_requests.pop(req_id, None)
            managed.status.pending_request_count = len(managed.pending_requests)
            break

    async def _read_stdout(self, name: str, managed: ManagedClient) -> None:
        """Read JSON-RPC messages from stdout.

        Reads in chunks and splits on newlines ourselves (rather than
        StreamReader.readline) so a single line larger than the read limit is
        dropped — failing only its request — instead of tearing down the whole
        server connection (issue #79/1b).
        """
        if not managed.process or not managed.process.stdout:
            return

        stream = managed.process.stdout
        limit = _stdio_read_limit()
        read_failure_reason: str | None = None
        buf = bytearray()
        # True while discarding the tail of an oversized line, staying byte-aligned
        # to the next newline so following messages are not corrupted.
        skipping = False
        try:
            while True:
                chunk = await stream.read(_STDIO_CHUNK_SIZE)
                if not chunk:
                    # EOF - server process has exited
                    break

                # UPDATE heartbeat on ANY output from server. This includes JSON
                # progress notifications (id: null) that don't resolve a request,
                # so per-request liveness drives the idle timeout in _send_request.
                now = self._clock()
                managed.status.last_activity_at = now
                for req in managed.pending_requests.values():
                    req.last_heartbeat = now

                buf.extend(chunk)
                while True:
                    nl = buf.find(b"\n")
                    if nl == -1:
                        # No complete line yet. If the in-progress line already
                        # exceeds the limit, drop it (fail its request) and skip to
                        # the next newline instead of disconnecting the server.
                        if len(buf) > limit:
                            if not skipping:
                                self._fail_oversized_line(name, managed, limit)
                                skipping = True
                            buf.clear()
                        break
                    raw = bytes(buf[:nl])
                    del buf[: nl + 1]
                    if skipping:
                        # This newline ends the oversized line we were discarding.
                        skipping = False
                        continue
                    self._handle_stdout_line(name, managed, raw, now)
        except Exception as e:
            read_failure_reason = f"stdout read error: {describe_exception(e)}"
            logger.warning(f"[{name}] {read_failure_reason}")
        finally:
            managed.reader_ended = True
            # Mark server as offline when stdout closes
            # Only warn if status was ONLINE (unexpected disconnect)
            # If status is already OFFLINE, it's a graceful shutdown
            if managed.status.status == ServerStatusEnum.ONLINE:
                detail = read_failure_reason or "process exited"
                logger.warning(f"Server {name} disconnected unexpectedly: {detail}")
                managed.status.status = ServerStatusEnum.ERROR
                managed.status.last_error = (
                    read_failure_reason or "Server process exited"
                )
                # Schedule auto-reconnect if we have the config (storm guard: only one task)
                if managed.config is not None and not managed.reconnecting:
                    managed.reconnecting = True
                    self._schedule_reconnect(name, managed.config)
            else:
                logger.debug(f"Server {name} disconnected (graceful shutdown)")
            # Cancel any pending requests
            for request_id, pending in list(managed.pending_requests.items()):
                if not pending.future.done():
                    pending.future.set_exception(
                        ConnectionError(f"Server {name} disconnected")
                    )
            managed.pending_requests.clear()
            managed.status.pending_request_count = 0

    def _schedule_reconnect(self, name: str, config: ResolvedServerConfig) -> None:
        """Schedule one reconnect task per server across client replacement."""
        task = self._reconnect_tasks.get(name)
        if task is not None and not task.done():
            return
        task = asyncio.create_task(
            self._reconnect_loop(
                name,
                config,
                managed=self._clients.get(name),
                request=next_lifecycle_request(),
            ),
            name=f"reconnect-{name}",
        )
        self._reconnect_tasks[name] = task
        self._track_background_task(task, name)

        def clear_reconnect(done: asyncio.Task[None]) -> None:
            if self._reconnect_tasks.get(name) is done:
                self._reconnect_tasks.pop(name, None)

        task.add_done_callback(clear_reconnect)

    async def _reconnect_loop(
        self,
        name: str,
        config: ResolvedServerConfig,
        *,
        managed: ManagedClient | None = None,
        request: int | None = None,
    ) -> None:
        """Attempt to reconnect a crashed server with exponential back-off.

        Tries up to 3 times with 5 s / 15 s / 30 s delays. Gives up if another
        caller has already brought the server back online.

        ``managed`` is the connection that crashed (default: the name's client
        now). This loop ends that one's ``reconnecting`` flag, and its own
        registry entry, never a replacement's. ``request`` is the number it
        took when it was scheduled: a later disconnect, restart, refresh or
        shutdown ends the loop quietly.
        """
        if request is None:
            request = next_lifecycle_request()
        crashed = managed if managed is not None else self._clients.get(name)
        delays = [5.0, 15.0, 30.0]
        try:
            for attempt, delay in enumerate(delays, start=1):
                await asyncio.sleep(delay)
                # If someone else already reconnected (e.g. manual refresh), stop.
                managed = self._clients.get(name)
                if managed and managed.status.status == ServerStatusEnum.ONLINE:
                    logger.debug(
                        f"[{name}] already online; skipping reconnect attempt {attempt}"
                    )
                    return
                logger.info(f"[{name}] reconnect attempt {attempt}/{len(delays)} ...")
                try:
                    # A crashed config that a newer one has replaced is never
                    # respawned, and never re-published (#499 r1 G1).
                    if self._config_replaced(config):
                        # Recorded on the status, not only logged (#499 r2 N4).
                        self._record_unavailable(name, CONFIG_CHANGED)
                        return
                    # Resolved again from the stored reference, before the
                    # lock (Consiliency/pmcp#487 plan 3.5).
                    secrets = await self.prepare_spawn(config)
                    await self._connect_singleflight(
                        config, secrets=secrets, request=request
                    )
                    logger.info(f"[{name}] reconnected successfully")
                    return
                except _StartSuperseded:
                    logger.info(f"[{name}] reconnect stopped: {_SUPERSEDED}")
                    return
                except _StartDenied as denied:
                    logger.warning(f"[{name}] reconnect stopped: refused by policy")
                    status = self._servers.get(name)
                    if status is not None:
                        status.status = ServerStatusEnum.ERROR
                        # A tool call does not start it again after this.
                        status.last_error = (
                            f"{denied.refusal} pmcp has stopped reconnecting: once "
                            "that is settled, call gateway.connect_server or "
                            "gateway.refresh."
                        )
                        status.startup_phase = None
                    return
                except _ResolutionStale:
                    self._record_unavailable(name, CONFIG_CHANGED)
                    return
                except CredentialUnavailableError as e:
                    logger.warning(
                        f"[{name}] reconnect attempt {attempt} failed: "
                        f"credential_unavailable ({e.reason})"
                    )
                    if not _secret_refs.is_retryable_reason(e.reason):
                        self._record_unavailable(name, e.reason)
                        # A typed lookup failure is not retried (plan 3.5).
                        logger.error(
                            f"[{name}] reconnect stopped: the credential is "
                            "unavailable; server remains offline"
                        )
                        return
                except (
                    SseEventLimitExceeded,
                    SseLimitSettingError,
                    UnsupportedProtocolVersion,
                ) as e:
                    # These failures are terminal in `_connect_with_retry`:
                    # another attempt would meet the same event, setting or
                    # protocol refusal. Record on status, never a live instance.
                    stopped = describe_exception(e)
                    status = self._servers.get(name)
                    if status is not None and status.status != ServerStatusEnum.ONLINE:
                        status.status = ServerStatusEnum.ERROR
                        status.last_error = stopped
                    logger.error(
                        f"[{name}] reconnect stopped: {stopped} "
                        "The server remains offline."
                    )
                    return
                except Exception as e:
                    safe_error = describe_exception(e)
                    logger.warning(
                        f"[{name}] reconnect attempt {attempt} failed: {safe_error}"
                    )
            logger.error(
                f"[{name}] all reconnect attempts failed; server remains offline"
            )
        finally:
            if self._reconnect_tasks.get(name) is asyncio.current_task():
                self._reconnect_tasks.pop(name, None)
            if crashed is not None:
                crashed.reconnecting = False

    async def _read_sse(
        self, name: str, managed: ManagedClient, read_stream: Any
    ) -> None:
        """Read JSON-RPC messages from an mcp read stream.

        Serves both remote transports: legacy SSE (`sse_client`) and
        streamable HTTP (`streamable_http_client`, including its server-pushed
        GET stream).
        """
        # The SSE event limit pmcp gave this transport, or None. An oversized
        # event is only recognised on a transport that was given the limit,
        # and only for that exact limit (`pmcp.client.sse_limits`); anywhere
        # else it is whatever error or disconnect it was before.
        limit = managed.sse_event_limit
        try:
            async for message in read_stream:
                # Any output counts as per-request liveness, including progress
                # notifications (id: null), so the idle timeout sees the keepalive.
                now = self._clock()
                managed.status.last_activity_at = now
                for req in managed.pending_requests.values():
                    req.last_heartbeat = now

                if isinstance(message, ValidationError):
                    # The mcp transports validate every incoming frame
                    # themselves (`jsonrpc_message_adapter.validate_json`) and,
                    # when that fails, put the pydantic `ValidationError` on the
                    # read stream in place of the message and keep reading
                    # (mcp/client/sse.py `sse_reader`, streamable_http.py
                    # `_handle_sse_event` with no originating request). It is
                    # one malformed frame -- non-JSON, not an object, a bad
                    # `id`/`method`/`params`/`result`/`error` -- not a dead
                    # transport, so drop it rather than end the loop. Only the
                    # type is logged: the error's text carries the frame's
                    # contents (`input_value=...`). Consiliency/pmcp#287.
                    logger.debug(
                        f"[{name}] dropped a downstream message that failed "
                        f"JSON-RPC validation ({type(message).__name__})"
                    )
                    continue
                if isinstance(message, Exception):
                    # Anything else on the stream is a transport failure
                    # (httpx/SSE errors, a broken stream): end the loop so the
                    # server goes to ERROR and reconnects. The one exception
                    # is an SSE event over the size limit, which is typed
                    # and does not reconnect (`_fail_sse_overflow`).
                    if limit is not None and is_overflow_exception(message, limit):
                        raise SseEventLimitExceeded(limit)
                    raise message

                try:
                    # `mode="python"`, not "json": the SDK already parsed the
                    # frame (`validate_json`, which reads `NaN`, `Infinity` and
                    # `1e400` as floats), and a JSON-mode dump would turn those
                    # into `None` -- indistinguishable from a sent `null` (MCP's
                    # "unlimited" `ttl`). Python mode hands the dispatcher the
                    # same values the stdio path's `json.loads` does, so task
                    # normalisation sees them (Consiliency/pmcp#298).
                    payload = message.message.model_dump(
                        by_alias=True,
                        mode="python",
                        exclude_none=True,
                    )
                except Exception as e:
                    logger.debug(
                        f"[{name}] dropped undumpable frame ({type(e).__name__})"
                    )
                    continue
                # SDK 2.3 reports a response stream that passed the limit as
                # a JSON-RPC error for that request, not as an exception. The
                # message goes with its dump: the dump leaves out a member
                # that is `None`, sent or not, and the message knows which.
                if limit is not None and self._is_sse_overflow_report(
                    managed, message.message, payload, limit
                ):
                    raise SseEventLimitExceeded(limit)
                # Same dispatcher as the stdio path, so the two cannot drift.
                # It never raises for a frame's shape, which matters more here
                # -- this loop's blanket `except Exception` would tear the
                # connection down and trigger a reconnect.
                self._dispatch_downstream_frame(name, managed, payload, now)
        except SseEventLimitExceeded as overflow:
            # Before the generic arm and the `finally`: by the time they run
            # the calls are settled and the connection is no longer ONLINE,
            # so neither replaces the cause nor schedules a reconnect.
            self._fail_sse_overflow(name, managed, overflow.limit_bytes)
        except Exception as e:
            # The same error raised by the stream itself, alone or inside an
            # exception group.
            if limit is not None and is_overflow_exception(e, limit):
                self._fail_sse_overflow(name, managed, limit)
            else:
                logger.debug(f"[{name}] SSE read error: {describe_exception(e)}")
        finally:
            managed.reader_ended = True
            if managed.status.status == ServerStatusEnum.ONLINE:
                logger.warning(f"Server {name} disconnected unexpectedly")
                managed.status.status = ServerStatusEnum.ERROR
                managed.status.last_error = "SSE connection closed"
                # Schedule auto-reconnect if we have the config (storm guard: only one task)
                if managed.config is not None and not managed.reconnecting:
                    managed.reconnecting = True
                    self._schedule_reconnect(name, managed.config)
            else:
                logger.debug(f"Server {name} disconnected (graceful shutdown)")

            for request_id, pending in list(managed.pending_requests.items()):
                if not pending.future.done():
                    pending.future.set_exception(
                        ConnectionError(f"Server {name} disconnected")
                    )
            managed.pending_requests.clear()
            managed.status.pending_request_count = 0

    @staticmethod
    def _is_sse_overflow_report(
        managed: ManagedClient, message: Any, frame: Any, limit_bytes: int
    ) -> bool:
        """Is ``frame`` SDK 2.3's report that a response stream of this
        connection passed ``limit_bytes``? Asked only for a connection whose
        transport was given that limit. ``message`` is the SDK's model that
        ``frame`` was dumped from.

        The SDK writes the report as the answer to the request whose
        response stream overflowed, so it counts only as that:

        * a JSON-RPC 2.0 message (`jsonrpc_envelope_problem`), which also
          makes its id a string or an integer: a bool or a float cannot
          name request 1 by numeric equality;
        * for a request that is waiting on this connection now. An id
          nothing waits for (a frame the server pushed on the standalone
          ``GET`` stream, a late answer to a call that was given up) names
          no response stream of ours;
        * whose error is the SDK's, whole: the code, the exact text for
          this limit, and no other member (`is_overflow_error_frame`);
        * and was given a code and a message and nothing else
          (`sent_error_members`). An error a peer sent with ``"data":
          null`` has the same dump as the SDK's own, since the dump leaves
          out what is ``None``, but the member was sent.

        Anything else goes on to the dispatcher as the ordinary frame it is.
        What is left is a server, or a proxy, that answers a waiting request
        with exactly this frame; see `pmcp.client.sse_limits`.
        """
        return (
            jsonrpc_envelope_problem(frame) is None
            and frame.get("id") in managed.pending_requests
            and is_overflow_error_frame(frame, limit_bytes)
            and sent_error_members(message) == {"code", "message"}
        )

    def _fail_sse_overflow(
        self, name: str, managed: ManagedClient, limit_bytes: int
    ) -> None:
        """A downstream SSE event passed the size limit: fail what waits on
        the connection and take it out of service.

        Synchronous, and run by the reader before its generic disconnect
        handling. Every waiting request gets its own `SseEventLimitExceeded`
        and the pending map is emptied. The oversized event belonged to one
        request, but the rest are failed too: the connection they wait on is
        about to be closed, and nothing is replayed on a new one.

        An ONLINE connection is marked OFFLINE here, which is what keeps the
        reader's `finally` from treating this as an unexpected disconnect and
        scheduling a reconnect, and its teardown is handed to a task of its
        own (`_close_after_sse_overflow`): the reader cannot wait for the
        teardown, which waits for the reader. A connection that is still in
        its handshake is left to the connect that is running it, which sees
        `sse_overflow_limit`, fails with the typed cause and tears down what
        it opened.
        """
        cause = SseEventLimitExceeded(limit_bytes)
        logger.warning(f"[{name}] {cause}")
        managed.sse_overflow_limit = limit_bytes
        for pending in list(managed.pending_requests.values()):
            if not pending.future.done():
                pending.future.set_exception(SseEventLimitExceeded(limit_bytes))
        managed.pending_requests.clear()
        managed.status.pending_request_count = 0
        if managed.status.status != ServerStatusEnum.ONLINE:
            return
        managed.status.status = ServerStatusEnum.OFFLINE
        managed.status.last_error = str(cause)
        self._track_background_task(
            asyncio.create_task(
                self._close_after_sse_overflow(name, managed, str(cause))
            ),
            name,
        )

    async def _close_after_sse_overflow(
        self, name: str, managed: ManagedClient, reason: str
    ) -> None:
        """Close the connection `_fail_sse_overflow` took out of service.

        The teardown is `disconnect_server`'s, under the lifecycle lock: the
        transport's owner task leaves its own exit stack and closes the HTTP
        client, and the server goes back to being startable on demand, so
        the next request for it opens a new connection. That holds for every
        config source, the manifest included, which a deliberate disconnect
        leaves offline (``overflow_reason``, see `_disconnect_server_locked`):
        `gateway.invoke` starts a server it has no tool for only when the
        manager says it is startable. A config that was replaced meanwhile
        is not put back, whatever its source. No reconnect is scheduled and
        nothing is replayed.

        By identity, before the teardown and again after it: a connection
        that something else replaced or removed while this task waited for
        the lock is not touched, and one that was removed while its
        transport was closing leaves the name as whoever removed it left it
        (`_disconnect_server_locked`). A cancellation is handled by the
        teardown itself, synchronously, and so is a transport whose exit
        raises (logged there): the connection is unusable either way, so it
        is not kept.

        A deliberate disconnect that waits for the lock behind this teardown
        and is not cancelled finds no client when it has the lock, and
        leaves the server as it is then: startable, a manifest server
        included. Whoever withdraws a server drops its on-demand
        registration after disconnecting it (`drop_lazy_config`,
        `prune_lazy_configs`), and that takes this one too.
        """
        while True:
            # A start of the server that is running replaces this connection
            # itself, or fails before it does.
            start = self._live_start(name)
            if start is not None:
                await asyncio.wait({start.task})
                continue
            async with self._lifecycle_lock:
                if self._live_start(name) is not None:
                    continue
                if self._clients.get(name) is managed:
                    await self._disconnect_server_locked(
                        name, 0, overflow_reason=reason
                    )
                return

    async def _send_message_to_downstream(
        self, managed: ManagedClient, payload: dict[str, Any]
    ) -> None:
        """Write one fire-and-forget frame to a downstream server.

        The single guarded writer behind the bounded outbound path. Only for
        frames we originate and do not wait on (request replies,
        notifications/cancelled) -- `_send_request`'s own request write stays
        inline so its errors keep propagating to the caller. All write failures
        are logged and swallowed here (a dead pipe must not tear anything down),
        matching `_handle_downstream_notification`'s never-raises contract.
        """
        name = managed.config.name
        try:
            if managed.is_remote:
                if managed.write_stream is None:
                    return
                _encode_outbound_frame(payload)
                msg = mcp_types.jsonrpc_message_adapter.validate_python(payload)
                await managed.write_stream.send(SessionMessage(msg))
            else:
                if not managed.process or not managed.process.stdin:
                    return
                data = _encode_outbound_frame(payload) + "\n"
                managed.process.stdin.write(data.encode())
                await managed.process.stdin.drain()
        except Exception as e:
            logger.debug(
                f"[{name}] failed to write outbound frame "
                f"{payload.get('method') or payload.get('id')}: {describe_exception(e)}"
            )

    async def _teardown_outbound(
        self, managed: ManagedClient, *, timeout: float | None = None
    ) -> None:
        """Cancel a client's outbound writer and reset its outbound path.

        The postcondition every teardown path owes (Consiliency/pmcp#287): no
        live `_drain_outbound` task, and `managed.outbound` /
        `managed.outbound_writer` both None. `_cleanup_client` states it inline;
        `disconnect_server` and the handshake-failure paths of `_connect_stdio`
        and `_connect_remote_stream` share it here. Before this, a writer
        started during a failed handshake (a server->client `ping` answered
        before `initialize` completed) survived the except-path pop, because
        that path cancelled only the read/stderr tasks and -- deliberately --
        runs no server-name background-task sweep.

        The refs are dropped BEFORE the await, so a concurrent
        `_enqueue_outbound` during the wait lazily builds a fresh
        queue + writer rather than having its new writer's ref overwritten
        with None (which would orphan it). Never raises for a non-cancellation
        failure.
        """
        writer = managed.outbound_writer
        managed.outbound = None
        managed.outbound_writer = None
        # `_reap_child`: the writer's own cancellation is never seen; a
        # CancelledError out of here is the caller's and propagates
        # (Consiliency/pmcp#324).
        await _reap_child(writer, timeout=timeout)

    async def _drain_outbound(self, managed: ManagedClient) -> None:
        """The one writer task per client: drain the bounded outbound queue.

        Blocking on `queue.get()` and on a stalled sink is the point -- it bounds
        the whole path to `maxsize` queued plus one in-flight regardless of how
        hard a downstream floods us, using exactly one task.
        """
        queue = managed.outbound
        if queue is None:
            return
        while True:
            payload = await queue.get()
            await self._send_message_to_downstream(managed, payload)

    def _enqueue_outbound(
        self, name: str, managed: ManagedClient, frame: dict[str, Any]
    ) -> None:
        """Enqueue one fire-and-forget frame; create the queue/writer lazily.

        Sync and never raises: `create_task` is guarded (`except RuntimeError`
        for no running loop) and `put_nowait` overflow is caught and dropped, so
        callers (`_reply_to_downstream_request`,
        `_schedule_cancelled_notification`) can be called from a sync dispatch
        path and from a cancellation cleanup without any failure mode escaping.
        """
        if managed.abandoned or (managed.is_remote and managed.write_stream is None):
            return
        if managed.outbound is None:
            managed.outbound = asyncio.Queue(maxsize=_OUTBOUND_QUEUE_MAXSIZE)
        if managed.outbound_writer is None or managed.outbound_writer.done():
            try:
                writer = asyncio.create_task(self._drain_outbound(managed))
            except RuntimeError:
                # No running loop: both real dispatch paths run inside one, so
                # this is unreachable in production. Drop rather than raise to
                # keep the never-raises guarantee.
                logger.debug(f"[{name}] no running loop; dropped outbound frame")
                return
            managed.outbound_writer = writer
            self._track_background_task(writer, name)
        try:
            managed.outbound.put_nowait(frame)
        except asyncio.QueueFull:
            logger.warning(
                f"[{name}] outbound queue full ({_OUTBOUND_QUEUE_MAXSIZE}); "
                "dropped a downstream reply/notification frame"
            )

    def _reply_to_downstream_request(
        self, name: str, managed: ManagedClient, msg_id: Any, method: str
    ) -> None:
        """Answer a server->client JSON-RPC request (C-01).

        We advertise no client capabilities (`"capabilities": {}` in
        `initialize`), so the only request we can honour is base-protocol `ping`
        (empty result). Any other method is refused with `-32601` rather than
        forwarded to the prompt-injectable agent -- a conscious trust-boundary
        refusal, not a gap.
        """
        if method == "ping":
            frame: dict[str, Any] = {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        else:
            frame = {
                "jsonrpc": "2.0",
                "id": msg_id,
                "error": {
                    "code": mcp_types.METHOD_NOT_FOUND,
                    "message": "Method not found",
                },
            }
        self._enqueue_outbound(name, managed, frame)

    def _schedule_cancelled_notification(
        self, managed: ManagedClient, request_id: int, method: str, reason: str
    ) -> None:
        """Send `notifications/cancelled` downstream for a request we abandoned (C-04).

        Enqueued, never awaited, so it can never skip a `finally` pop. The spec
        forbids cancelling `initialize`, so that method is silently skipped.
        """
        if method == "initialize":
            return
        frame = {
            "jsonrpc": "2.0",
            "method": "notifications/cancelled",
            "params": {"requestId": request_id, "reason": reason},
        }
        self._enqueue_outbound(managed.config.name, managed, frame)

    async def _send_request(
        self,
        managed: ManagedClient,
        method: str,
        params: dict[str, Any],
        tool_id: str = "",
        timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        """Send a JSON-RPC request and wait for response."""
        if managed.sse_overflow_limit is not None:
            # This connection's reader stopped at an oversized SSE event
            # (`_fail_sse_overflow`): a request sent now could be carried out
            # by the server, and its answer would never be read.
            raise SseEventLimitExceeded(managed.sse_overflow_limit)
        answered, managed.answered = managed.answered, None
        request_id = answered[0] if answered else self._next_request_id(managed)
        now = self._clock()

        request = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params,
        }

        # Create PendingRequest with metadata for health monitoring
        future: asyncio.Future[Any] = asyncio.get_event_loop().create_future()
        pending = PendingRequest(
            request_id=next_request_handle(),
            server_name=managed.config.name,
            tool_id=tool_id,
            started_at=now,
            last_heartbeat=now,
            timeout_ms=timeout_ms,
            future=future,
            method=method,
        )
        managed.pending_requests[request_id] = pending
        managed.status.pending_request_count = len(managed.pending_requests)

        # Wait for response with an inactivity (idle) timeout: the call survives
        # as long as the downstream keeps producing output (per-request
        # last_heartbeat), bounded by an absolute ceiling backstop.
        #
        # The generous absolute ceiling applies only to tool invocations, which
        # can legitimately run long (e.g. browser automation). Control-plane
        # requests (initialize, tools/list, resources/list, tasks/*) keep the
        # tighter idle deadline as their ceiling, so one chatty-but-stuck server
        # can't stall startup/refresh/connect_all for the full ceiling.
        idle_timeout_s = timeout_ms / 1000.0
        ceiling_s = (
            _request_ceiling_ms() / 1000.0 if method == "tools/call" else idle_timeout_s
        )
        try:
            # Send request. The write is INSIDE the try (C-02): a write error
            # (e.g. BrokenPipeError from drain()) is neither TimeoutError nor
            # CancelledError, so it propagates untouched -- and the `finally`
            # still pops the pending entry.
            if managed.is_remote:
                if managed.write_stream is None:
                    raise RuntimeError("Remote stream not connected")
                # mcp 2.0.0's JSONRPCMessage is a bare union (JSONRPCRequest |
                # JSONRPCNotification | JSONRPCResponse | JSONRPCError), not a
                # pydantic model, so it has no .model_validate(); construct via
                # its published TypeAdapter instead.
                _encode_outbound_frame(request)
                msg = mcp_types.jsonrpc_message_adapter.validate_python(request)
                try:
                    await managed.write_stream.send(SessionMessage(msg))
                except Exception:
                    # The transport's write stream has no buffer, so this
                    # write can still be waiting to be taken when an
                    # oversized SSE event ends the connection. The request
                    # was failed with the typed cause then
                    # (`_fail_sse_overflow`, which records the overflow on
                    # the connection in the same step), and the write fails
                    # here when the transport is closed under it: the caller
                    # gets that cause, not the closed stream's error. A
                    # write that fails on a connection with no overflow
                    # keeps its own error.
                    if managed.sse_overflow_limit is None:
                        raise
                    if future.done() and not future.cancelled():
                        # The same cause, which nothing else will read.
                        future.exception()
                    raise SseEventLimitExceeded(managed.sse_overflow_limit) from None
            else:
                if not managed.process or not managed.process.stdin:
                    raise RuntimeError("Process not running")

                if answered:
                    name = managed.config.name
                    self._handle_stdout_line(name, managed, answered[1], now)
                else:
                    data = _encode_outbound_frame(request) + "\n"
                    managed.process.stdin.write(data.encode())
                    await managed.process.stdin.drain()

            result = await self._await_with_idle_timeout(
                managed,
                pending.request_id,
                pending,
                future,
                idle_timeout_s=idle_timeout_s,
                ceiling_s=ceiling_s,
            )
            return result
        except DownstreamError as error:
            error.status_code = pending.refused_status
            raise
        except asyncio.TimeoutError:
            # Idle or absolute-ceiling timeout: tell the downstream to stop work
            # on this id (C-04). The arm covers both, so the reason is neutral.
            self._schedule_cancelled_notification(
                managed, request_id, method, "timeout"
            )
            raise TimeoutError(f"Request {method} timed out")
        except asyncio.CancelledError:
            # The caller was cancelled while we were mid-flight (C-04). Only
            # notify when we still own the pending entry: `cancel_request` pops
            # BEFORE it cancels the future and sends its own notification, so
            # this guard dedupes the gateway.cancel path to exactly one frame.
            if request_id in managed.pending_requests:
                self._schedule_cancelled_notification(
                    managed, request_id, method, "caller cancelled"
                )
            raise
        finally:
            # C-02 invariant: the entry is popped on EVERY exit -- success (the
            # reader already popped; this is a no-op), timeout, cancellation, or
            # a mid-write error. Nothing above is awaited after this, so no
            # cancellation can skip it.
            managed.pending_requests.pop(request_id, None)
            managed.status.pending_request_count = len(managed.pending_requests)

    async def _await_with_idle_timeout(
        self,
        managed: ManagedClient,
        request_id: int,
        pending: PendingRequest,
        future: asyncio.Future[Any],
        idle_timeout_s: float,
        ceiling_s: float,
    ) -> Any:
        """Await ``future`` until it resolves, the downstream goes idle, or the
        absolute ceiling is hit.

        Waits in short slices so per-request liveness (``pending.last_heartbeat``,
        bumped by the stdout/SSE readers on any downstream output) can extend the
        deadline. ``asyncio.shield`` ensures a slice timeout never cancels the real
        future, so a response arriving mid-slice is returned rather than dropped.
        Raises ``asyncio.TimeoutError`` on idle/ceiling so the caller maps it to the
        usual ``TimeoutError``.

        The slice (``IDLE_POLL_SLICE_S``) is real event-loop time and only decides
        how often the check runs; what the check *sees* is ``self._clock``.
        """
        slice_s = min(idle_timeout_s, IDLE_POLL_SLICE_S)
        while True:
            try:
                return await bounded_wait(asyncio.shield(future), timeout=slice_s)
            except asyncio.TimeoutError:
                if future.done():
                    return future.result()
                now = self._clock()
                if now - pending.started_at >= ceiling_s:
                    logger.warning(
                        "[%s] request %d hit absolute ceiling (%.1fs)",
                        managed.config.name,
                        request_id,
                        ceiling_s,
                    )
                    raise
                if now - pending.last_heartbeat >= idle_timeout_s:
                    raise
                # Downstream is still active; keep waiting.

    async def _send_initialize(self, managed: ManagedClient) -> None:
        """Negotiate once, with at most one compatible legacy fallback."""
        params = initialize_params()
        requested_protocol_version = PREFERRED_PROTOCOL_VERSION
        fallback: str | None = None
        refused = False
        try:
            result = await self._send_request(managed, "initialize", params)
        except DownstreamError as version_error:
            # A structured error always takes precedence over its prose.
            if version_error.code not in (-32022, -32602):
                raise
            if version_error.code == -32022:
                refused = True
            else:
                supported = (
                    version_error.data.get("supported")
                    if isinstance(version_error.data, dict)
                    else None
                )
                if (
                    isinstance(supported, list)
                    and supported
                    and all(isinstance(v, str) for v in supported)
                ):
                    fallback = next(
                        (
                            v
                            for v in SUPPORTED_PROTOCOL_VERSIONS
                            if v in supported and v != requested_protocol_version
                        ),
                        None,
                    )
                    refused = fallback is None
                elif _is_protocol_version_initialize_error(version_error):
                    fallback = "2024-11-05"
                else:
                    raise
        except Exception as exc:
            if not _is_protocol_version_initialize_error(exc):
                raise
            fallback = "2024-11-05"
        # Raise outside the handler so the refusal retains no peer error/data
        # through exception context. The fallback itself is attempted once.
        if refused:
            raise UnsupportedProtocolVersion()
        if fallback is not None:
            try:
                result = await self._send_request(
                    managed,
                    "initialize",
                    {**params, "protocolVersion": fallback},
                )
            except Exception as exc:
                if not _is_protocol_version_initialize_error(exc):
                    raise
                refused = True
            if refused:
                raise UnsupportedProtocolVersion()

        protocol_version = result.get("protocolVersion")
        if not isinstance(protocol_version, str):
            raise MissingProtocolVersion(ConnectionRefused.NO_VERSION)
        if protocol_version not in SUPPORTED_PROTOCOL_VERSIONS:
            raise UnsupportedProtocolVersion()
        managed.status.protocol_version = protocol_version

        capabilities = result.get("capabilities")
        if isinstance(capabilities, dict):
            managed.status.server_capabilities = capabilities

        # Send initialized notification (no response expected)
        notification = {
            "jsonrpc": "2.0",
            "method": "notifications/initialized",
        }
        if managed.is_remote:
            if managed.write_stream is None:
                raise RuntimeError("Remote stream not connected")
            msg = mcp_types.jsonrpc_message_adapter.validate_python(notification)
            await managed.write_stream.send(SessionMessage(msg))
        elif managed.process and managed.process.stdin:
            data = _encode_outbound_frame(notification) + "\n"
            managed.process.stdin.write(data.encode())
            await managed.process.stdin.drain()

    async def disconnect_all(self) -> None:
        """Disconnect from all servers.

        A cancel while waiting for the lifecycle lock -- another operation
        holds it, and `GatewayServer.shutdown`'s budget runs out -- still
        abandons every client synchronously before it propagates
        (Consiliency/pmcp#324, implementation addition): the fallback inside
        `_disconnect_all_unlocked` is only reached once the lock is held.

        The modern peer is retired first, synchronously (no call to it can
        succeed after shutdown begins), and its cancelled calls drained.

        Every connect requested before this has the lock is superseded, one
        requested while it waited for it included: its number is taken then,
        not at the call (Consiliency/pmcp#359)."""
        modern = self._retire_modern_now()
        if modern:
            await asyncio.gather(*modern, return_exceptions=True)
        try:
            await self._lifecycle_lock.acquire()
        except asyncio.CancelledError:
            self.abandon_all_now()
            raise
        try:
            self._disconnect_floor_all = next_lifecycle_request()
            await self._disconnect_all_unlocked()
        finally:
            self._lifecycle_lock.release()

    async def _disconnect_all_unlocked(self) -> None:
        """Disconnect from all servers while caller owns the lifecycle boundary."""
        # Stop health monitor if running
        self.stop_health_monitor()

        async def _shutdown_one(name: str, managed: ManagedClient) -> None:
            try:
                logger.info(f"Disconnecting from {name}")

                # Mark as disconnecting BEFORE canceling read task to avoid
                # false "disconnected unexpectedly" warnings
                managed.status.status = ServerStatusEnum.OFFLINE

                # Cancel pending requests first
                for request_id, pending in list(managed.pending_requests.items()):
                    if not pending.future.done():
                        pending.future.cancel()
                managed.pending_requests.clear()
                managed.status.pending_request_count = 0

                # Cancel read task
                await _reap_child(managed.read_task, timeout=1.0)

                # Close transport. _close_remote_transport itself never
                # swallows a genuine transport-exit failure; the swallow
                # belongs here -- this loop runs under `asyncio.gather`
                # across every connected client, and one client's teardown
                # failure must not abort the others' or the wholesale
                # shutdown budget (issue #79/1c).
                if managed.is_remote:
                    await self._close_remote_transport(name, managed)
                else:
                    await _terminate_process_tree(
                        managed.process, name, group_pgid=managed.group_pgid
                    )
            except asyncio.CancelledError:
                # disconnect_all was cancelled (e.g. the shutdown budget in
                # server.py ran out): kill and abandon now, without awaiting,
                # then re-raise; the gather re-raises it to disconnect_all's
                # caller (Consiliency/pmcp#324).
                self._abandon_client_io(name, managed)
                raise
            except Exception as e:
                logger.warning(
                    f"Error disconnecting from {name}: {describe_exception(e)}"
                )

        # Reap servers concurrently: each _terminate_process_tree can cost up to
        # ~8s for a hung stdio server, and disconnect_all() runs under a bounded
        # shutdown budget (server.py wraps it in bounded_wait). A sequential loop
        # would let two+ hung servers blow that budget and leave later groups
        # unsignalled — orphaning browsers (issue #79/1c) at shutdown. Concurrent
        # reaping makes total time ≈ the slowest single server.
        clients: list[tuple[str, ManagedClient]] = []
        current = asyncio.current_task()
        exclude = {current} if current is not None else set()
        try:
            # Before anything is listed: until it is over, a start may still
            # register a client or begin a credential check.
            await self._stop_starts(list(self._start_by_task.values()))
            for name in list(self._auth_check_tasks):
                self._cancel_auth_check(name)
            clients = list(self._clients.items())
            if clients:
                await asyncio.gather(
                    *(_shutdown_one(name, managed) for name, managed in clients),
                    return_exceptions=True,
                )
            await self._cancel_background_tasks(exclude=exclude)
        except asyncio.CancelledError:
            # Parent-level fallback (Consiliency/pmcp#324): a cancel that lands
            # before a `_shutdown_one` worker has run its first instruction
            # never reaches that worker's own handler, so kill and abandon
            # every client here, synchronously, whether or not its worker ran
            # (repeating it for one that did is harmless), then drop the
            # registries and re-raise. The current clients, as the cancel may
            # have come while the starts were ending, before they were listed.
            for name in list(self._auth_check_tasks):
                self._cancel_auth_check(name)
            for name, managed in [*clients, *self._clients.items()]:
                self._abandon_client_io(name, managed)
            self._cancel_background_tasks_now()
            raise
        finally:
            # The registry clears are synchronous, so the cancelled path runs
            # them too; they stay in this method, which the publisher-coverage
            # AST guard (tests/runtime/test_publisher_coverage.py) requires.
            #
            # No client can be registered while this runs: every start has
            # been ended and refuses to register one, no other can begin
            # without the lifecycle lock, which this method's callers hold
            # throughout, and `adopt_process` holds it too
            # (Consiliency/pmcp#324, rounds 5-6). So `clients` is all of them.
            # A start that has not unwound (a cancelled caller) stays
            # registered until it has: see `_forget_starts`.
            for name in list(self._connect_tasks):
                self._forget_starts(name)
            self._lazy_starts.clear()
            self._reconnect_tasks.clear()
            self._reconcile_tasks.clear()
            self._reconcile_reruns.clear()
            self._catalog_suppressed.clear()
            self._clients.clear()
            # Capture non-empty immediately before each clear (not after — the
            # clear must happen first for the dict to actually be empty
            # afterward, but the check must be the pre-clear state) so a
            # wholesale teardown still announces what it emptied. Without this,
            # refresh([]) (disconnect-all + no reconnect) empties every catalog
            # and publishes nothing — the listener-with-no-publishers failure
            # this phase exists to prevent. Deliberately NOT routed through
            # _remove_server_indexes: that method is per-server-name, this is a
            # wholesale clear, and rewriting it as a loop over names would
            # change shutdown semantics for no benefit.
            had_tools = bool(self._tools)
            had_resources = bool(self._resources)
            had_prompts = bool(self._prompts)
            self._tools.clear()
            self._resources.clear()
            self._prompts.clear()
            self._tasks.clear()
            self._servers.clear()
            self._lazy_configs.clear()
            if had_tools:
                self._catalog_events.note_tools_changed()
            if had_resources:
                self._catalog_events.note_resources_changed()
            if had_prompts:
                self._catalog_events.note_prompts_changed()

    async def _cleanup_client(self, name: str, managed: ManagedClient) -> None:
        """Cancel a client's read task, kill its process, and remove it from registries.

        Safe to call on any managed client regardless of state. A remote close
        failure is logged and suppressed; a terminate failure propagates after
        the registries are cleared. A cancellation of the caller finishes the
        teardown synchronously (`_abandon_client_io`) and then propagates
        (Consiliency/pmcp#324).

        Cancels only *this* client's own read/stderr tasks — not every background
        task scoped to the server name. A reconnect runs its connect inside a task
        that is itself scoped to the name; a server-name-wide cancel here would
        cancel the in-flight reconnect (cascading into the running connect task)
        and abort the very recovery that called us.
        """
        # Include `outbound_writer`: a fixed tuple was cancelled here, but the
        # `while True` writer is not a background-task sweep target on this path
        # (`_cleanup_client` deliberately does NOT call `_cancel_background_tasks`),
        # so without this it leaked one writer task per reconnect generation.
        #
        # An ONLINE client is marked OFFLINE before its reader is cancelled:
        # the reader's `finally` takes ONLINE for an unexpected exit and
        # schedules a reconnect, which would bring this client back if its
        # replacement then failed or was cancelled (Consiliency/pmcp#336).
        if managed.status.status == ServerStatusEnum.ONLINE:
            managed.status.status = ServerStatusEnum.OFFLINE
        try:
            await self._cleanup_client_io(name, managed)
        except asyncio.CancelledError:
            self._abandon_client_io(name, managed)
            raise
        finally:
            self._forget_client(name, managed)

    def _forget_client(self, name: str, managed: ManagedClient | None = None) -> None:
        """Drop ``name``'s client, status entry and indexes. With ``managed``,
        only what belongs to that connection: a teardown that finishes late
        must not remove the client that replaced it, which would then run
        without being known as online (Consiliency/pmcp#359)."""
        current = self._clients.get(name)
        if managed is None or self._servers.get(name) is managed.status:
            self._servers.pop(name, None)
        if managed is not None and current is not None and current is not managed:
            return
        self._clients.pop(name, None)
        self._remove_server_indexes(name)

    async def _cleanup_client_io(self, name: str, managed: ManagedClient) -> None:
        """`_cleanup_client`'s graceful teardown; a caller cancellation
        propagates out of any await here."""
        for task in (
            managed.read_task,
            managed.stderr_task,
            managed.outbound_writer,
            managed.group_watch,
        ):
            await _reap_child(task)
        # Reset the outbound path so nothing survives onto a next generation.
        # The writer was cancelled above, but the Queue -- and any reply /
        # notifications/cancelled frames the dead connection left buffered,
        # keyed to request ids that no longer exist -- would otherwise stay on
        # this object. Dropping it means `_enqueue_outbound` lazily rebuilds a
        # fresh queue + writer, so a reused client can never drain a dead
        # connection's frames into a new downstream process, and stale frames
        # never occupy the bounded cap against the new connection's traffic.
        # (Reconnect today allocates a fresh ManagedClient, so this hardens
        # `_cleanup_client`'s postcondition rather than fixing an active bug --
        # but the guarantee should not depend on that distant invariant, on a
        # boundary where the peer is untrusted.) No `await` between the cancel
        # above and this reset, so it cannot race a concurrent recreate.
        managed.outbound = None
        managed.outbound_writer = None
        if managed.is_remote:
            # Previously a no-op for remote clients: this function closed no
            # transport at all here, so a reconnect (the only caller that hits
            # this branch) leaked the SSE/streamable-HTTP transport — and, since
            # IF-0-P2-2, would also leak the owned httpx2.AsyncClient. Guarded
            # the same way as the two explicit-disconnect close sites
            # (`disconnect_server`, `_disconnect_all_unlocked`), but this
            # function's contract is "never raises" (for non-cancellation
            # failures -- `_close_remote_transport` itself never swallows, so
            # an unmatched error is logged and swallowed here instead).
            try:
                await self._close_remote_transport(name, managed)
            except Exception as e:
                logger.warning(
                    f"[{name}] Error closing remote transport: {describe_exception(e)}"
                )
        else:
            try:
                await _terminate_process_tree(
                    managed.process, name, group_pgid=managed.group_pgid
                )
            finally:
                release(managed.process)  # its pipes, now (round 10)

    async def refresh(self, configs: list[ResolvedServerConfig]) -> list[str]:
        """Refresh connections (disconnect + reconnect).

        Every config's references are resolved first, outside the lock; the
        teardown follows only then (Consiliency/pmcp#487 plan 3.5).

        It supersedes every connect requested before it, once it has the
        lock; cancelled before that, it had no effect. A server that a later
        request brought up meanwhile is kept (Consiliency/pmcp#359).
        """
        request = next_lifecycle_request()
        validated = await self.prepare_validated(configs)
        async with self._lifecycle_lock:
            return validated.errors + await self._refresh_locked(
                validated.configs, validated.secrets, set(validated.held), request
            )

    async def _refresh_locked(
        self,
        configs: list[ResolvedServerConfig],
        secrets: dict[str, SpawnSecrets],
        held: set[str],
        request: int,
    ) -> list[str]:
        """``refresh``'s teardown and connect, with the lifecycle lock held.

        A running server in ``held`` (its lookup failed, or its config changed
        twice while it resolved) is KEPT (plan 3.5, #499 r1 A2): nothing new
        is spawned with an old value, and tearing it down would turn a
        credential problem into an outage. Every other server is torn down as
        before.

        A running server that a request later than ``request`` brought up is
        kept too: this refresh may not start it again (`_refuse_outranked`),
        so stopping it would leave it down. One the refresh only removes, that
        is in no config here, is always torn down.
        """
        newer = {
            config.name
            for config in configs
            if config.name not in held and self.is_outranked(config.name, request)
        }
        self._disconnect_floor_all = max(self._disconnect_floor_all, request)
        keep = {name for name in held | newer if self.is_server_online(name)}
        if keep:
            # Every other server with a client, and every other one with
            # only a start in flight -- a lazy start or a reconnect queued
            # for this lock (Consiliency/pmcp#491, PR 515 round 4 H1):
            # `_disconnect_all_unlocked` below cancels those too.
            starting = [
                name
                for registry in (
                    self._connect_tasks,
                    self._lazy_starts,
                    self._reconnect_tasks,
                )
                for name, task in registry.items()
                if _live(task) is not None
            ]
            torn_down = dict.fromkeys([*self._clients, *starting])
            try:
                for name in [n for n in torn_down if n not in keep]:
                    await self._disconnect_server_locked(name, 0)
            finally:
                # What `_disconnect_all_unlocked` clears, for every server
                # but the kept ones (round 5 I3): each teardown above
                # registers its server for lazy start again, and a server
                # that was only registered was not touched at all. Left in
                # place, a server this refresh dropped was respawned by the
                # next request for it, and one it reconnects below ended
                # ONLINE and still lazy. A kept server is running, so it is
                # not a lazy server either. Synchronous, so a cancelled
                # caller runs it too (Consiliency/pmcp#324).
                self._lazy_configs.clear()
                for name in [n for n in self._servers if n not in keep]:
                    if name not in self._clients:
                        self._servers.pop(name, None)
        else:
            await self._disconnect_all_unlocked()
        for name in self._credential_states.names():
            if name not in {c.name for c in configs} and name not in self._clients:
                self.forget_credential(name)
        # Asked again: a disconnect cancelled during the teardowns above
        # outranks this refresh for its server.
        ready: list[ResolvedServerConfig] = []
        errors: list[str] = []
        for config in configs:
            if config.name in held:
                continue
            if self.is_outranked(config.name, request):
                logger.info(superseded_message(config.name))
                errors.append(superseded_message(config.name))
            else:
                ready.append(config)
        if any(_nonempty(secrets.get(config.name)) for config in ready):
            return errors + await self._connect_all_unlocked(ready, secrets=secrets)
        return errors + await self._connect_all_unlocked(ready)

    async def adopt_process(
        self,
        name: str,
        process: asyncio.subprocess.Process,
        config: ResolvedServerConfig,
        *,
        evidence: _auth_check.SpawnEvidence | None = None,
        answered: tuple[int, bytes] | None = None,
    ) -> None:
        """Adopt an already-running subprocess as a managed MCP client.

        Used when npx-based servers start during installation.
        The process must have stdin/stdout pipes available.

        Args:
            name: Server name
            process: Running subprocess with stdin/stdout pipes
            config: Server configuration
            evidence: What the process was really started with (the variables
                provider checks name, and the credential to check;
                Consiliency/pmcp#487 plan 3.8), captured when it was spawned;
                never looked up again here. ``None``: unknown
            answered: The id of an ``initialize`` request that the process was
                sent, and the line it answered with. ``None``: it is sent here

        Adoption registers a client outside a start, so it holds the lifecycle
        lock until it is over, its handshake included: it waits for a
        `disconnect_all`/`refresh`/`disconnect_server` in progress to finish,
        and no teardown can be suspended while it registers
        (Consiliency/pmcp#324, rounds 5-6). It ends a start of its server that
        is in flight: the handed-over process is running already.

        A cancel while waiting for the lock kills the handed-over process
        synchronously (`_kill_process_tree_now`, with the group read before
        the wait: its group if it leads one, even after the leader exited,
        else the leader only -- the installer does not start a new session)
        and re-raises: nothing was registered, and the caller
        (`_finalize_server_ready`) catches only `Exception`.

        Raises:
            _ManagerAbandoned: If `abandon_all_now()` has run (the gateway is
                shutting down); the process is left to the caller, which
                kills it on any handoff failure (`_finalize_server_ready`)
            _StartSuperseded: If a later disconnect, restart, refresh or
                shutdown took effect while this waited for the lock, or for
                the teardown of the client it replaces; the process is left to
                the caller as well
            _StartDenied: If the policy refuses ``config``; the process is
                left to the caller as well
            RuntimeError: If process is not running or missing pipes
            Exception: If MCP initialization fails
        """
        request = next_lifecycle_request()
        self._refuse_adoption_if_abandoned(name)
        # A reserved first-party name is refused before anything is published
        # or registered for it; the caller kills the handed-over process.
        if _reserved_name(name) or _reserved_name(config.name):
            raise ValueError(RESERVED_NAME_REFUSAL)
        # The adopted process runs this config: it is THE one for the name
        # (plan 3.5, #499 r1 G1).
        self.publish_config(config)
        # Read the group now, while the leader is alive (or an unreaped
        # zombie): a leader that exits during the wait can then still have
        # its descendants killed through the retained id (codex round 7).
        group_pgid = _own_group_pgid(process)
        try:
            await self._lifecycle_lock.acquire()
        except asyncio.CancelledError:
            # The one synchronous kill path, with its safeguards: never
            # signals a reaped leader's pid, checks a retained group for
            # reuse, and never raises (so the cancel is what propagates).
            _kill_process_tree_now(process, group_pgid=group_pgid)
            release(process)
            raise
        try:
            if self.is_outranked(name, request) and not self._abandoned:
                raise _StartSuperseded(name)
            self._refuse_if_denied(config)
            await self._adopt_process_locked(
                name,
                process,
                config,
                evidence,
                request=request,
                group_pgid=group_pgid,
                answered=answered,
            )
        finally:
            self._lifecycle_lock.release()

    def _register_or_kill(self, name: str, managed: ManagedClient) -> None:
        """Register a client -- the only place one is registered -- unless
        the manager has been abandoned, checked here with no await between
        the check and the registration (Consiliency/pmcp#388 round 12, codex
        F001). Every registration path (connect, reconnect, refresh, lazy
        start, adoption) awaits before it registers, and `abandon_all_now()`
        may have swept in that await: a client registered afterwards would
        outlive the shutdown with no owner. Refused, its process is killed
        with its group and its pipes closed, and `_ManagerAbandoned` raised.

        A name reserved for first-party Skills (S0 switch on) is refused the
        same way, with ``ValueError``: no path registers such a peer."""
        if _reserved_name(name):
            if managed.process is not None:
                _kill_process_tree_now(managed.process, group_pgid=managed.group_pgid)
            raise ValueError(RESERVED_NAME_REFUSAL)
        if self._abandoned:
            if managed.process is not None:
                _kill_process_tree_now(managed.process, group_pgid=managed.group_pgid)
            raise _ManagerAbandoned(
                f"Not registering {name}: the client manager was abandoned"
            )
        start = self._current_start()
        if start is not None:
            if start.superseded:
                if managed.process is not None:
                    _kill_process_tree_now(
                        managed.process, group_pgid=managed.group_pgid
                    )
                raise _StartSuperseded(name)
            start.client = managed
        # The name's records are dropped here too, the instant before the new
        # connection is registered (every caller dropped them before its
        # awaits; nothing has been indexed for the new one yet).
        self._remove_server_indexes(name)
        self._clients[name] = managed

    def _status_of_local_start(
        self, name: str, config: ResolvedServerConfig
    ) -> ServerStatus:
        """The status of a server whose process starts, or was started by its
        installation."""
        return ServerStatus(
            name=name,
            status=ServerStatusEnum.CONNECTING,
            tool_count=0,
            keys_left_out=bool(inherited_keys_left_out(config, self._project_root)),
        )

    def _refuse_adoption_if_abandoned(self, name: str) -> None:
        # Adoption registers a client without going through `_connect_server`,
        # so it checks abandonment itself: nothing may register a client after
        # `abandon_all_now()` (Consiliency/pmcp#324, codex round 2).
        if self._abandoned:
            raise _ManagerAbandoned(
                f"Not adopting {name}: the client manager was abandoned"
            )

    async def _adopt_process_locked(
        self,
        name: str,
        process: asyncio.subprocess.Process,
        config: ResolvedServerConfig,
        evidence: _auth_check.SpawnEvidence | None = None,
        *,
        request: int,
        group_pgid: int | None = None,
        answered: tuple[int, bytes] | None = None,
    ) -> None:
        """`adopt_process` with the lifecycle lock held. ``group_pgid``: the
        group the process led when it was handed over."""
        # Re-checked under the lock (abandonment may have run while this
        # waited for it). No await between here and the registration below,
        # so a client adopted before abandonment is in the set
        # `abandon_all_now()` kills.
        self._refuse_adoption_if_abandoned(name)
        # Validate process state
        if process.returncode is not None:
            raise RuntimeError(f"Process for {name} has already exited")
        if not process.stdin:
            raise RuntimeError(f"Process for {name} has no stdin pipe")
        if not process.stdout:
            raise RuntimeError(f"Process for {name} has no stdout pipe")

        logger.info(f"Adopting process for MCP server: {name}")

        # A client already registered under this name -- a lazy connect of
        # the same server during a long install -- is torn down, not
        # overwritten: its process would otherwise be left running with no
        # owner (round 11, claude).
        # A start of the server still in flight is ended first; its requester
        # asks again, and finds the adopted server.
        start, existing = self._live_start(name), None
        try:
            if start is not None:
                await self._stop_starts([start])
            existing = self._clients.get(name)
            if existing is not None:
                await self._cleanup_client(name, existing)
        except asyncio.CancelledError:
            # Not registered yet, so nobody else would kill it.
            _kill_process_tree_now(process, group_pgid=group_pgid)
            release(process)
            raise
        if start is not None or existing is not None:
            # A disconnect cancelled during those teardowns outranks this
            # adoption (Consiliency/pmcp#359). It found only the old client,
            # and has recorded the server's state; no await from here to the
            # registration.
            if self.is_outranked(name, request) and not self._abandoned:
                raise _StartSuperseded(name)

        # #175 item 2. Every other path into the indexers clears this server's
        # entries first. The two this one is modelled on are the connect and
        # cleanup paths -- `_connect_stdio`, `_connect_remote_stream` and
        # `_cleanup_client` -- which remove unconditionally, up front, exactly
        # as here. `_reconcile_once` also removes before it indexes, but it is
        # not the precedent for this line and should not be read as one: it
        # fetches first and removes inside a synchronous apply block, per kind,
        # only for the kinds whose re-listing actually succeeded. That is a
        # different rule for a different situation (a live server whose prior
        # catalog must survive a failed listing), and copying it here would be
        # wrong.
        #
        # Without this, adopting a server that had been indexed under the same
        # name left the previous listing's entries in the catalog beside the
        # new one: tools the adopted process does not serve, still routable,
        # until something else removed them. Uniform beats an exception
        # documented in two places. Deliberately no line numbers -- the ones
        # this comment first carried were stale within a single change.
        self._remove_server_indexes(name)

        # Initialize status
        status = self._status_of_local_start(name, config)
        self._servers[name] = status

        managed = ManagedClient(
            config=config,
            process=process,
            status=status,
            # Not spawned here, so there is no spawn contract: read the group
            # now; `None` unless the process leads its own (it was validated
            # as running above).
            group_pgid=_own_group_pgid(process),
            answered=answered,
        )
        # The same-name teardown above awaited: a `disconnect_all` cancelled
        # meanwhile ran `abandon_all_now()` (round 12, codex F001).
        self._register_or_kill(name, managed)
        self._watch_server_group(name, managed)
        self._start_auth_check(
            name,
            {} if evidence is None else evidence.values,
            None if evidence is None else evidence.credential,
            complete=False,
        )
        del evidence

        # Start reading stderr in background (if available)
        if process.stderr:
            managed.stderr_task = self._track_background_task(
                asyncio.create_task(self._read_stderr(name, process.stderr)),
                name,
            )

        phase: StartupPhase = "initialize"
        try:
            # Start reading stdout for JSON-RPC responses
            managed.read_task = self._track_background_task(
                asyncio.create_task(self._read_stdout(name, managed)),
                name,
            )

            # Initialize MCP connection
            await self._send_initialize(managed)
            phase = "list"

            indexed, resource_count, prompt_count = await self._index_capabilities(
                managed
            )

            # Update status
            status.status = ServerStatusEnum.ONLINE
            status.tool_count = indexed
            status.resource_count = resource_count
            status.prompt_count = prompt_count
            status.last_connected_at = time.time()

            # Update revision
            self._revision_id = _generate_revision_id()
            self._last_refresh_ts = time.time()

            logger.info(f"Adopted {name}: {indexed} tools indexed")

        except asyncio.CancelledError as e:
            # As in `_connect_stdio` (Consiliency/pmcp#324).
            status.status = ServerStatusEnum.ERROR
            status.last_error = _handshake_error(e)
            self._abandon_client_io(name, managed)
            self._forget_client(name, managed)
            raise
        except Exception as e:
            status.status = ServerStatusEnum.ERROR
            status.last_error = describe_exception(e)
            failure = e
            if isinstance(e, (ConnectionError, TimeoutError)):
                failure = await self._start_failure(
                    name, managed, phase, silent=isinstance(e, TimeoutError)
                )
            await self._cleanup_client(name, managed)
            if failure is not e:
                raise failure from e
            raise

    def set_result_guard_sink(
        self, sink: Callable[[ResultGuardObservation], None] | None
    ) -> None:
        """Install a value-free observer; enforcement does not depend on it."""
        self._result_guard_sink = sink

    def _guard_result(
        self,
        managed: ManagedClient,
        method: GuardMethod,
        result: Any,
        *,
        classify: bool = True,
        task_requested: bool = False,
        task_supported: bool = False,
    ) -> Any:
        result, count = sanitize_files_metadata(result)
        reason = None
        if classify:
            try:
                result = _classify_complete_result(
                    result,
                    method=method,
                    protocol_version=managed.status.protocol_version,
                    task_requested=task_requested,
                    task_supported=task_supported,
                )
            except UnsupportedResult as exc:
                reason = exc.reason
        if self._result_guard_sink is not None and (count or reason):
            self._result_guard_sink(
                ResultGuardObservation(
                    method=method,
                    protocol_version=(
                        managed.status.protocol_version
                        if managed.status.protocol_version
                        in SUPPORTED_PROTOCOL_VERSIONS
                        else None
                    ),
                    dropped_meta_count=count,
                    server_name=managed.config.name,
                    dropped_meta_key=FILES_META_KEY if count else None,
                    result_guard_reason=reason,
                )
            )
        if reason:
            raise UnsupportedResult(reason)
        return result

    # --- Modern downstream peer (v14 MODERN, M1) ----------------------------

    def set_modern_upstream_binding(
        self, binding: str | None, *, loopback: bool = False
    ) -> None:
        """Record the upstream binding the gateway serves.

        ``local_stdio`` -- one local owner over stdio, process-scoped -- and
        ``http`` (v14 MODERN M1c-2a) are qualified. Over HTTP each verified
        caller has its own partition; shared-secret requests, and
        unauthenticated requests to a gateway bound to a loopback host
        (``loopback``), each have a request-local one; any other
        unauthenticated request is refused ``unqualified_route`` before
        anything reaches the peer. Under any other binding the modern peer is
        never contacted and every modern dispatch refuses
        ``unqualified_route``."""
        self._modern_binding = binding
        self._modern_loopback = loopback

    def _modern_binding_qualified(self) -> bool:
        return self._modern_binding in ("local_stdio", "http")

    def modern_loopback_unauthenticated(self) -> bool:
        """Do unauthenticated HTTP requests get request-local partitions?"""
        return self._modern_binding == "http" and self._modern_loopback

    def modern_server_name(self) -> str | None:
        """The server entry the modern peer occupies, while it is installed."""
        adapter = self._modern
        return adapter.config.server_name if adapter is not None else None

    def modern_excluded_refusal(self, tool_id: str) -> str | None:
        """``schema_unsupported`` for a modern tool the caller's partition
        excluded at ingestion."""
        partition = self._modern_view()
        if (
            partition is not None
            and self._modern_exclusion_key.digest(tool_id) in partition.excluded
        ):
            return "schema_unsupported"
        return None

    # --- Per-caller partitions (v14 MODERN M1c-1b) ---------------------------

    def set_modern_policy_generation(self, generation: Callable[[], str]) -> None:
        """The gateway's policy generation (its digest): a partition built
        under another policy is stale."""
        self._modern_policy_generation = generation

    def _modern_generation(self, adapter: ModernAdapter) -> tuple[str, str, str]:
        return (
            adapter.config.definition_id,
            adapter.config.revision,
            self._modern_policy_generation(),
        )

    def _make_partition(
        self,
        adapter: ModernAdapter,
        catalog: ModernCatalog,
        generation: tuple[str, str, str],
        principal: Principal = OWNER,
    ) -> _ModernPartition:
        name = adapter.config.server_name
        size_bytes = catalog.size_bytes
        listings = []
        for listing in (catalog.tools, catalog.resources, catalog.prompts):
            clean = redact_registered_in(listing)
            size_bytes += max(
                0,
                len(json.dumps(clean, separators=(",", ":")).encode())
                - len(json.dumps(listing, separators=(",", ":")).encode()),
            )
            listings.append(clean)
        # Keep exact exclusion lookup without retaining rejected peer names.
        # Catalog admission already charged their raw UTF-8 bytes.
        excluded = frozenset(
            self._modern_exclusion_key.digest(make_tool_id(name, tool))
            for tool in catalog.excluded
        )
        size_bytes += sum(max(0, 64 - len(tool.encode())) for tool in catalog.excluded)
        descriptor = catalog.descriptor
        if descriptor is not None:
            clean_capabilities = redact_registered_in(descriptor.capabilities)
            original_bytes = len(
                json.dumps(descriptor.capabilities, separators=(",", ":")).encode()
            )
            clean_bytes = len(
                json.dumps(clean_capabilities, separators=(",", ":")).encode()
            )
            # Preserve the original admission charge, but count any expansion
            # caused by redaction before this partition can be published.
            size_bytes += max(0, clean_bytes - original_bytes)
            descriptor = ModernDescriptor(descriptor.revision, clean_capabilities)
        return _ModernPartition(
            generation=generation,
            tools=dict(
                _parse_tool_entries(name, listings[0], self._max_tools_per_server)
            ),
            resources={
                (info.server_name, info.uri): info
                for _id, info in _parse_resource_entries(name, listings[1])
            },
            prompts=dict(_parse_prompt_entries(name, listings[2])),
            excluded=excluded,
            expires_at=catalog.expires_at,
            # The partition's own key counts too: principal and generation.
            size_bytes=size_bytes + _partition_key_bytes(principal, generation),
            descriptor=descriptor,
        )

    def _publish_partition(
        self, principal: Principal, partition: _ModernPartition
    ) -> None:
        """Pin ``partition`` for the request that fetched it, and keep it for
        later requests only when the caller is verified (or the stdio owner)
        and it is still fresh. A request-local partition never enters the
        shared store, so an unverified request can never evict a verified
        caller's."""
        pin_partition(principal, partition)
        if isinstance(principal, RequestLocal):
            return
        if partition.expires_at is not None and self._clock() >= partition.expires_at:
            return
        self._modern_partitions[principal] = partition
        self._modern_partitions.move_to_end(principal)
        # At most catalog_entries partitions and catalog_bytes in all; each
        # partition is already within catalog_bytes (an over-cap one is
        # refused while it is built). Only cache entries are evicted -- never
        # task custody.
        adapter = self._modern
        if adapter is None:
            return
        limits = adapter.limits
        while len(self._modern_partitions) > limits.catalog_entries or (
            sum(p.size_bytes for p in self._modern_partitions.values())
            > limits.catalog_bytes
        ):
            evicted, _ = self._modern_partitions.popitem(last=False)
            self._reclaim_partition_lock(evicted)

    def _modern_view(self) -> _ModernPartition | None:
        """The calling principal's usable partition, or ``None``.

        The partition this request already fetched is used for the whole
        request, however short the peer's freshness. Otherwise the kept
        partition, unless stale: another generation (definition, revision,
        policy) or past the peer's freshness. A stale one is dropped here and
        refetched by the next :meth:`ensure_modern_partition`. Nothing
        polls."""
        adapter = self._modern
        if adapter is None or not self._modern_binding_qualified():
            return None
        generation = self._modern_generation(adapter)
        principal = current_principal()
        if isinstance(principal, Unauthenticated):
            return None
        pinned = pinned_partition(principal)
        if isinstance(pinned, _ModernPartition) and pinned.generation == generation:
            return pinned
        partition = self._modern_partitions.get(principal)
        if partition is None:
            return None
        stale = partition.generation != generation or (
            partition.expires_at is not None and self._clock() >= partition.expires_at
        )
        if stale:
            self._modern_partitions.pop(principal, None)
            return None
        self._modern_partitions.move_to_end(principal)
        return partition

    def modern_fetch_allowed(self, method: str) -> bool:
        """May a shared surface fetch the caller's partition for ``method``?
        Only under the qualified binding, with an installed peer, the method
        on the definition's route allowlist and the server allowed by policy:
        a request those would refuse sends nothing to the peer."""
        adapter = self._modern
        return (
            adapter is not None
            and self._modern_binding_qualified()
            and not isinstance(current_principal(), Unauthenticated)
            and method in self._modern_routes
            and self._modern_server_allowed(adapter.config.server_name)
        )

    async def _build_modern_catalog(self, adapter: ModernAdapter) -> ModernCatalog:
        """Keep every build's transport in a child owner, including config delivery."""
        operation = asyncio.create_task(adapter.build())
        try:
            await asyncio.wait({operation})
            return operation.result()
        except asyncio.CancelledError:
            if operation.done():
                _retrieve_outcome(operation)
            else:
                adapter.cancel_operation(operation)
                operation.add_done_callback(_retrieve_outcome)
            # Config delivery may now withdraw the candidate gracefully.
            # The cancelled caller never awaits the child's cleanup.
            raise

    async def ensure_modern_partition(self, method: str | None = None) -> bool:
        """Make sure the calling principal has a usable partition: fetched on
        its first access, refetched when stale. ``method`` (when given) must
        pass :meth:`modern_fetch_allowed` first. The policy generation is
        captured before the fetch; a fetch that saw the policy change is not
        published and is refetched once. A failed fetch serves nothing (no
        stale entries) and answers ``False``."""
        adapter = self._modern
        if adapter is None or not self._modern_binding_qualified():
            return False
        if method is not None and not self.modern_fetch_allowed(method):
            return False
        if self._modern_view() is not None:
            return True
        principal = current_principal()
        entry = self._modern_partition_locks.setdefault(principal, [asyncio.Lock(), 0])
        entry[1] += 1
        try:
            async with entry[0]:
                if self._modern_view() is not None:
                    return True
                for _attempt in range(2):
                    # Re-checked before every fetch: a route or server the
                    # policy denied meanwhile gets no further request.
                    if method is not None and not self.modern_fetch_allowed(method):
                        return False
                    generation = self._modern_generation(adapter)
                    try:
                        catalog = await self._build_modern_catalog(adapter)
                    except AdapterRefused:
                        return False
                    if self._modern is not adapter:
                        return False
                    if self._modern_generation(adapter) != generation:
                        continue  # the policy changed during the fetch
                    if method is not None and not self.modern_fetch_allowed(method):
                        return False  # denied during the fetch: nothing kept
                    partition = self._make_partition(
                        adapter, catalog, generation, principal
                    )
                    if partition.size_bytes > adapter.limits.catalog_bytes:
                        return False  # over the bound, its key included
                    self._publish_partition(principal, partition)
                    return True
                return False
        finally:
            entry[1] -= 1
            self._reclaim_partition_lock(principal)

    def _reclaim_partition_lock(self, principal: Principal) -> None:
        """Drop a principal's lock once nothing holds or waits for it."""
        entry = self._modern_partition_locks.get(principal)
        if entry is not None and entry[1] <= 0 and not entry[0].locked():
            del self._modern_partition_locks[principal]

    def drop_modern_partition(self, principal: Principal) -> None:
        """End a request-local partition with its request (it was only ever
        pinned there; nothing shared to drop but its lock)."""
        self._modern_partitions.pop(principal, None)
        self._reclaim_partition_lock(principal)

    def modern_entry_name(self) -> str | None:
        """The entry the effective modern definition names (installed or
        not); the operator's own name, never a caller's."""
        return self._modern_entry

    def is_modern_tool(self, tool_id: str) -> bool:
        """Does ``tool_id`` name a tool of the entry the effective modern
        definition occupies (installed or not)?"""
        server, separator, _name = tool_id.partition("::")
        return bool(separator) and server == self._modern_entry

    def set_modern_server_policy(self, allowed: Callable[[str], bool]) -> None:
        """The gateway's server-level policy (``servers`` allow/deny): a
        modern peer it denies is never installed and never dispatched to."""
        self._modern_server_allowed = allowed

    def modern_route_refusal(
        self,
        tool_id: str,
        *,
        tool_allowed: bool = True,
        method: str = "tools/call",
        before_fetch: bool = False,
    ) -> str | None:
        """The stage-2 adapter refusal a call to ``tool_id`` gets, before any
        lookup, mirror or schema use, in the contract's order (the first that
        applies wins, so no later stage can reveal what an earlier one
        hides):

        1. ``unqualified_route`` -- the opted-in entry under an upstream
           binding this slice does not qualify (HTTP-serving gateways), or
           ``method`` (``tools/call``, ``resources/read`` or ``prompts/get``)
           outside the definition's route allowlist;
        2. ``access_denied`` -- the server or the tool is denied or hidden by
           the current policy (``tool_allowed`` is the caller's tool check);
        3. ``unavailable`` -- no adapter is installed for the entry (its
           definition could not be applied, or the peer is gone);
        4. ``schema_unsupported`` -- a tool excluded at schema ingestion
           (``tools/call`` only: a tool's exclusion says nothing about a
           resource or prompt of the same name).

        ``None`` for a legacy target, which is never refused here."""
        if not self.is_modern_tool(tool_id):
            return None
        if not self._modern_binding_qualified():
            return "unqualified_route"
        if isinstance(current_principal(), Unauthenticated):
            # An unauthenticated HTTP request outside the loopback mode: the
            # modern route is not served to it at all.
            return "unqualified_route"
        if method not in self._modern_routes:
            return "unqualified_route"
        server = tool_id.partition("::")[0]
        if not tool_allowed or not self._modern_server_allowed(server):
            return "access_denied"
        if self._modern_adapter_for(server) is None:
            return "unavailable"
        if before_fetch:
            # Everything a refusal can say without the caller's partition:
            # answered before any request reaches the peer.
            return None
        if self._modern_view() is None:
            # No adapter, or no fresh partition for this caller (its fetch
            # failed): nothing stale is served.
            return "unavailable"
        if method != "tools/call":
            return None
        return self.modern_excluded_refusal(tool_id)

    def _modern_adapter_for(self, server_name: str) -> ModernAdapter | None:
        adapter = self._modern
        if adapter is not None and adapter.config.server_name == server_name:
            return adapter
        return None

    def _modern_origin_qualified(self, server_name: str) -> bool:
        """An installed, discovered adapter under the qualified binding: the
        one modern origin a resource read may name."""
        adapter = self._modern_adapter_for(server_name)
        return (
            adapter is not None
            and not adapter.disabled
            and self._modern_binding_qualified()
        )

    def _without_modern_entry(
        self, configs: list[ResolvedServerConfig]
    ) -> list[ResolvedServerConfig]:
        """``configs`` without the entry the effective modern definition
        names: it never takes the legacy initialize/initialized route while
        opted in -- also when its adapter could not be installed."""
        name = self._modern_entry
        if name is None:
            return configs
        return [config for config in configs if config.name != name]

    def _modern_pending(
        self, server: str | None, *, caller: bool = False
    ) -> list[PendingRequest]:
        """The modern peer's in-flight requests; with ``caller``, only the
        calling principal's own (none for an unauthenticated caller)."""
        pending: list[PendingRequest] = []
        principal = current_principal()
        if caller and isinstance(principal, Unauthenticated):
            return pending
        adapters = {
            id(adapter): adapter
            for adapter in (
                self._modern,
                self._modern_building,
                *self._modern_retiring.values(),
            )
            if adapter is not None
        }
        for adapter in adapters.values():
            if server and server != adapter.config.server_name:
                continue
            pending.extend(
                PendingRequest(
                    request_id=entry.handle,
                    server_name=adapter.config.server_name,
                    tool_id=entry.label,
                    started_at=entry.started_at,
                    last_heartbeat=entry.started_at,
                    timeout_ms=int(entry.timeout_s * 1000),
                    future=entry.task,
                    method=entry.method,
                )
                for entry in adapter.pending_entries()
                if entry.task is not None and (not caller or entry.owner == principal)
            )
        return pending

    def _note_modern_drops(self, server_name: str, method: str, count: int) -> None:
        """Files-key drops of one adapter, attributed to the entry that
        adapter was built for (bound per candidate, never looked up)."""
        if self._result_guard_sink is None or method not in _MODERN_GUARD_METHODS:
            return
        self._result_guard_sink(
            ResultGuardObservation(
                method=method,  # type: ignore[arg-type]
                protocol_version=None,
                dropped_meta_count=count,
                server_name=server_name,
                dropped_meta_key=FILES_META_KEY,
            )
        )

    def _retire_modern_now(
        self, *, graceful: bool = False, candidate: ModernAdapter | None = None
    ) -> list[asyncio.Task[Any]]:
        """Synchronously take the modern peer out of service: withdraw its
        catalog entries (task custody kept, ``drop_tasks=False``), refuse new
        calls and cancel every pending one, including retired owners. Caller
        abandonment uses scope cancellation; explicit disable uses Task.cancel.
        Both retain pending custody until the owner exits. Returns the tasks
        for a caller that can drain them; never awaits on a cancellation path."""
        old, building = self._modern, self._modern_building
        self._modern = None
        self._modern_building = None
        # Every caller's partition dies with the peer (disconnect, a new
        # definition, shutdown): nothing cached survives it.
        self._modern_partitions.clear()
        for principal in list(self._modern_partition_locks):
            self._reclaim_partition_lock(principal)
        tasks: list[asyncio.Task[Any]] = []
        if old is not None:
            self._remove_server_indexes(old.config.server_name, drop_tasks=False)
        adapters = {
            id(adapter): adapter
            for adapter in (old, building, candidate, *self._modern_retiring.values())
            if adapter is not None
        }
        for adapter in adapters.values():
            owned = adapter.retire_now() if graceful else adapter.disable_now()
            tasks.extend(owned)
            if owned and id(adapter) not in self._modern_retiring:
                self._modern_retiring[id(adapter)] = adapter
                self._observe_modern_retirement(adapter, owned)
        return tasks

    def _observe_modern_retirement(
        self, adapter: ModernAdapter, tasks: list[asyncio.Task[Any]]
    ) -> None:
        """Release retired adapters only after their transport owners have exited."""

        def completed(task: asyncio.Task[Any]) -> None:
            _retrieve_outcome(task)
            if not adapter.pending_count():
                self._modern_retiring.pop(id(adapter), None)

        for task in tasks:
            task.add_done_callback(completed)

    def _modern_candidate(self, current: ModernPeerConfig) -> ModernAdapter:
        """A fresh adapter for ``current``, its credential resolved, or a
        fixed refusal. Never contacts the peer."""
        credential: str | None = None
        reference = current.credential_ref
        if not self._modern_server_allowed(current.server_name):
            # The server-level policy denies the entry: not applied.
            raise ModernConfigRefused()
        if reference is not None:
            if reference in _GATEWAY_INBOUND_CREDENTIALS:
                raise ModernConfigRefused()
            # Operator sources only: the process environment and the user
            # store, never a startup or project file.
            credential = credential_value(
                reference, root=self._project_root, startup_files=False
            )
            if not credential or _secret_refs.is_reference_shaped(credential):
                # This binding accepts literal credentials only. Never send a
                # secret reference as a bearer or fall back to unauthenticated.
                raise ModernConfigRefused()
            register_secret_value(credential)
        return ModernAdapter(
            current,
            credential=credential,
            limits=self._modern_limits,
            drop_sink=functools.partial(self._note_modern_drops, current.server_name),
            clock=self._clock,
        )

    async def on_modern_config_changed(
        self,
        previous: ModernPeerConfig | None,
        current: ModernPeerConfig | None,
    ) -> None:
        """Apply an effective modern-peer definition change (IF-M2).

        The replacement is built and validated first (credential, then,
        under the qualified ``local_stdio`` binding, discovery, every listing
        and schema admission) while the previous peer is still in service.
        Then, synchronously, the previous peer is retired (catalog withdrawn,
        task custody kept, new calls refused, pending calls cancelled) and the
        replacement installed with its whole catalog; the retired calls are
        drained after.

        Fail closed: if the change is refused, fails or is cancelled at any
        point, the previous peer is retired too and nothing is installed, and
        :class:`ModernConfigRefused` is raised (cancellation re-raises), so
        the caller marks the delivery for a retry. The entry the effective
        definition names stays off the legacy route either way.

        An unauthenticated caller (a ``gateway.refresh`` on an HTTP gateway
        that refuses it the modern route) never triggers a build: the change
        is refused before anything is touched, so the delivery stays pending
        for an authorized trigger and the peer is never contacted -- nor the
        operator's credential sent -- on its behalf.
        """
        if current is not None and isinstance(current_principal(), Unauthenticated):
            raise ModernConfigRefused()
        if current is not None and any(
            adapter.pending_count() for adapter in self._modern_retiring.values()
        ):
            # Do not accumulate abandoned generations while bounded cleanup
            # is still running. Explicit removal/shutdown may force the drain.
            raise ModernConfigRefused()
        self._modern_entry = current.server_name if current is not None else None
        self._modern_routes = (
            current.route_allowlist if current is not None else frozenset()
        )
        catalog: ModernCatalog | None = None
        candidate: ModernAdapter | None = None
        # The whole callback is one cleanup scope: a failure or cancellation
        # anywhere -- the build, the legacy displacement, the drain after the
        # swap -- retires the candidate and the previous peer, so no adapter
        # is ever live with a definition the gateway did not record.
        try:
            if current is not None:
                candidate = self._modern_candidate(current)
                self._modern_building = candidate
                if self._modern_binding_qualified():
                    # Validated at apply on every qualified binding; kept as
                    # the owner's partition only over stdio.
                    catalog = await self._build_modern_catalog(candidate)
                    # Admit the representation that would be stored,
                    # including its key and any expansion from redaction.
                    partition = self._make_partition(
                        candidate, catalog, self._modern_generation(candidate)
                    )
                    if partition.size_bytes > candidate.limits.catalog_bytes:
                        raise AdapterRefused("budget_exceeded")
                if current.server_name in self._clients:
                    # The same entry connected on the legacy route before it
                    # was opted in: it leaves that route before the modern
                    # catalog is published, so its teardown cannot withdraw it.
                    disconnected, _cancelled, _error = await self.disconnect_server(
                        current.server_name, force=True
                    )
                    if not disconnected or current.server_name in self._clients:
                        # The legacy route did not let go: installing now
                        # would let a later teardown withdraw the catalog.
                        raise ModernConfigRefused()
            # Swap, synchronously: the candidate is no longer "being built",
            # the previous peer is retired, and the candidate goes in whole.
            self._modern_building = None
            drained = self._retire_modern_now()
            if candidate is not None and current is not None:
                self._install_modern(candidate, current.server_name, catalog)
            if drained:
                await asyncio.gather(*drained, return_exceptions=True)
        except BaseException as exc:
            self._retire_modern_now(graceful=True, candidate=candidate)
            if isinstance(exc, Exception):
                logger.warning(MODERN_CHANGE_FAILED)
                raise ModernConfigRefused() from None
            raise

    def _install_modern(
        self, adapter: ModernAdapter, name: str, catalog: ModernCatalog | None
    ) -> None:
        """Install ``adapter``, synchronously. The catalog the install built
        (under the qualified stdio binding) is the process owner's
        partition: the shared catalog never holds modern entries."""
        self._modern = adapter
        self._modern_partitions.clear()
        if catalog is not None:
            # Kept only while fresh: a peer declaring ttlMs 0 is refetched by
            # the owner's next request.
            partition = self._make_partition(
                adapter, catalog, self._modern_generation(adapter)
            )
            fresh = partition.expires_at is None or self._clock() < partition.expires_at
            if (
                fresh
                and partition.size_bytes <= adapter.limits.catalog_bytes
                and self._modern_binding == "local_stdio"
            ):
                self._modern_partitions[OWNER] = partition
        if name not in self._clients:
            self._lazy_configs.pop(name, None)
            self._servers.pop(name, None)

    async def _modern_dispatch(
        self,
        adapter: ModernAdapter,
        method: str,
        params: dict[str, Any],
        timeout_ms: int,
        *,
        label: str = "",
        input_schema: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not self._modern_binding_qualified() or isinstance(
            current_principal(), Unauthenticated
        ):
            raise AdapterRefused("unqualified_route")
        if not self._modern_server_allowed(adapter.config.server_name):
            raise AdapterRefused("access_denied")
        faulted = False
        cancelled = False
        # The transport owns its context in a child. Cancelling that operation
        # leaves the upstream writer alive to carry a closed refusal.
        operation = asyncio.create_task(
            adapter.call(
                method,
                params,
                timeout_s=timeout_ms / 1000,
                label=label,
                input_schema=input_schema,
                absolute_timeout_s=_request_ceiling_ms() / 1000
                if method == "tools/call"
                else None,
            )
        )
        try:
            # wait never raises the child's outcome: cancellation here is
            # unambiguously the caller's, including simultaneous completion.
            await asyncio.wait({operation})
            if operation.cancelled():
                if adapter.disabled:
                    raise asyncio.CancelledError()
                cancelled = True
            else:
                return operation.result()
        except asyncio.CancelledError:
            # The adapter retains this operation in its pending table until
            # cleanup ends. A cancelled caller never waits on that cleanup.
            if operation.done():
                _retrieve_outcome(operation)
            else:
                adapter.cancel_operation(operation)
                operation.add_done_callback(_retrieve_outcome)
            raise
        except (AdapterRefused, ModernPeerError):
            raise
        except Exception:
            # Anything else is a fault of the route, not an answer: a fixed,
            # value-free internal error (raised below, outside the handler,
            # so no cause rides along).
            faulted = True
        if cancelled:
            raise AdapterRefused("request_cancelled")
        if faulted:
            raise ModernInternalError()
        raise AssertionError("unreachable")  # pragma: no cover

    async def call_tool(
        self,
        tool_id: str,
        args: dict[str, Any],
        timeout_ms: int = 30000,
        *,
        task: TaskMetadataInput | dict[str, Any] | None = None,
        trace_context: TraceContextInfo | dict[str, Any] | None = None,
    ) -> Any:
        """Call a tool on a downstream server; the reply only."""
        reply = await self.call_tool_with_task(
            tool_id, args, timeout_ms, task=task, trace_context=trace_context
        )
        return reply.result

    async def call_tool_with_task(
        self,
        tool_id: str,
        args: dict[str, Any],
        timeout_ms: int = 30000,
        *,
        task: TaskMetadataInput | dict[str, Any] | None = None,
        trace_context: TraceContextInfo | dict[str, Any] | None = None,
    ) -> TaskReply:
        """Call a tool on a downstream server: the reply, and the task record
        built from it when a task was requested (rev 6)."""
        if self.modern_excluded_refusal(tool_id) is not None:
            raise AdapterRefused("schema_unsupported")
        tool_info = self.get_tool(tool_id)
        if not tool_info:
            raise ValueError(f"Unknown tool: {tool_id}")

        managed = self._clients.get(tool_info.server_name)
        adapter = self._modern_adapter_for(tool_info.server_name)
        if adapter is not None:
            if _task_asked_for(task):
                # The Tasks route is disabled in this slice: no dispatch.
                raise AdapterRefused("unqualified_route")
            result = await self._modern_dispatch(
                adapter,
                "tools/call",
                {"name": tool_info.tool_name, "arguments": args},
                timeout_ms,
                label=tool_id,
                input_schema=tool_info.input_schema,
            )
            return TaskReply(result, None)

        if (
            not managed
            or (not managed.is_remote and managed.process is None)
            or (managed.is_remote and managed.write_stream is None)
        ):
            raise RuntimeError(f"Server {tool_info.server_name} is not connected")

        if managed.status.status != ServerStatusEnum.ONLINE:
            raise RuntimeError(
                f"Server {tool_info.server_name} is {managed.status.status.value}"
            )

        support = self._tool_task_support(tool_info)
        asked = effective_task_mode(tool_info, task)
        if asked and support == "forbidden":
            raise RuntimeError(f"Tool {tool_id} does not support MCP task execution")
        if asked and not self._server_supports_tasks(managed):
            raise RuntimeError(
                f"Server {tool_info.server_name} does not advertise MCP task support"
            )

        params: dict[str, Any] = {"name": tool_info.tool_name, "arguments": args}
        trace_meta = _trace_context_payload(trace_context)
        if trace_meta:
            params["_meta"] = {**params.get("_meta", {}), **trace_meta}
        requestor_context: dict[str, Any] | None = None
        task_requested = asked
        if task_requested:
            parsed_task = (
                task
                if isinstance(task, TaskMetadataInput)
                else TaskMetadataInput.model_validate(task or {})
            )
            params["task"] = self._task_wire_metadata(parsed_task)
            requestor_context = parsed_task.requestor_context

        # Send tool call with metadata for health monitoring
        result = await self._send_request(
            managed,
            "tools/call",
            params,
            tool_id=tool_id,
            timeout_ms=timeout_ms,
        )
        result = self._guard_result(
            managed,
            "tools/call",
            result,
            task_requested=task_requested,
            task_supported=self._server_supports_tasks(managed),
        )
        built: McpTaskRecord | None = None
        if task_requested and isinstance(result, dict):
            found = task_answer_of(result)
            if found is not None:
                built = self._record_task(
                    tool_info.server_name,
                    found[1],
                    tool_id=tool_id,
                    requestor_context=requestor_context,
                    connection=managed,
                )
            # A task call returns, and is sized from, the answer reduced to
            # what pmcp could use (Consiliency/pmcp#297 rev 14/17).
            result = usable_task_response(result)

        return TaskReply(result, built)

    @contextmanager
    def _pinned(self, keys: list[tuple[str, str]]) -> Iterator[None]:
        """Pin `keys` in the registry for the duration of a request, and
        release them however it ends -- reply, exception, cancellation or
        timeout (rev 9). The only place pins are taken or released, and the
        only place a custody's record is restored to the registry (rev 12)."""
        with ExitStack() as release:
            for key in keys:
                self._tasks.pin(key)
                # registered per key: every release runs even if one raises
                # (round-9 N3), and a pin taken is released if a later one fails
                release.callback(self._tasks.unpin, key)
                # Rev 12 (round-11 codex F001): a key the cap moved into a
                # running teardown's custody comes back into the registry,
                # where this pin keeps it until the request ends -- however
                # that teardown ends. Only a record of the server's current
                # connection: another connection's is not this server's state.
                if key not in self._tasks:
                    held = self._tasks.held(key)
                    if held is not None and self._on_current_connection(held):
                        self._tasks.restore(held)
            yield

    @contextmanager
    def _custody(self, records: list[McpTaskRecord]) -> Iterator[TaskCustody]:
        """Register what a forced teardown owes for its whole run, and release
        it however the teardown ends (rev 11). The only place `watch` and
        `unwatch` are called.

        Releasing does not itself discard a task that was not cancelled (rev
        13, round-12 F001). An abort is not a discharge: a teardown can end before its
        last `tasks/cancel` -- its caller cancelled, a downstream error, or a
        forced disconnect of *another* server cancelling its in-flight
        request. Each owed record the custody still holds that pmcp no longer
        tracks otherwise (not in the registry, not owed by another running
        teardown), that is unfinished, and that is on its server's current
        connection, goes back into the registry: tracked and retriable again,
        so a later forced teardown cancels it and a disconnect without
        `force` refuses on it. Back in the registry it is an ordinary record,
        under the caps like any other: returned oldest-owed first, each ranks
        as the newest, so when the returned records and the server's own
        exceed its cap, the cap evicts in its usual order (finished first,
        then unfinished, each oldest first) whatever nothing pins: the
        server's older tasks before the returned ones, and the oldest
        returned ones if they still exceed it (round-13 N1). That
        priority is intended: a task pmcp owed a cancel outranks newer tasks
        it never owed (round-13 N2)."""
        custody = self._tasks.watch(records)
        try:
            yield custody
        finally:
            self._tasks.unwatch(custody)
            leftovers = sorted(
                (
                    record
                    for key, record in custody.items()
                    if key not in self._tasks
                    and self._tasks.held(key) is None
                    and not self._terminal_task(record)
                    and self._on_current_connection(record)
                ),
                key=lambda record: record._recorded_order,
            )
            for record in leftovers:
                self._tasks.restore(record)

    def _owns(self, server_name: str, connection: ManagedClient) -> bool:
        """Whether `connection` is still `server_name`'s connection. An identity
        check against a connection a request captured, never a resolution by
        name: the one way a request may look at `_clients` after its first
        await (rev 7, structurally pinned)."""
        return self._clients.get(server_name) is connection

    def _task_client_unavailable(
        self, server_name: str, *, bound_to: McpTaskRecord | None
    ) -> str | None:
        """Why no task request can be sent to `server_name` right now, or None
        when one can. `_task_client` raises it; a forced teardown skips.

        `bound_to` is the stored record the request is derived from, or None
        for a request that uses no stored task state (rev 5). A record from a
        previous connection of the server is refused: its task id and context
        belong to that connection, and the replacement may be another URL or
        tenant, where the same id can name an unrelated task."""
        managed = self._clients.get(server_name)
        if (
            not managed
            or (not managed.is_remote and managed.process is None)
            or (managed.is_remote and managed.write_stream is None)
        ):
            return f"Server {server_name} is not connected"
        if not self._server_supports_tasks(managed):
            return f"Server {server_name} does not advertise MCP task support"
        if (
            bound_to is not None
            and bound_to._connection_id is not None
            and bound_to._connection_id != managed.connection_id
        ):
            return (
                f"Server {server_name} was reconnected; this task belongs to "
                "its previous connection"
            )
        return None

    def can_list_tasks(self, server_name: str) -> bool:
        """Whether `list_tasks(server_name)` has a connection to ask right now.
        Never starts a server.

        A server that crashed or is shutting down keeps its client for a
        while, so its status has to be ONLINE as well."""
        managed = self._clients.get(server_name)
        return (
            managed is not None
            and managed.status.status == ServerStatusEnum.ONLINE
            and self._task_client_unavailable(server_name, bound_to=None) is None
        )

    def _task_client(
        self, server_name: str, *, bound_to: McpTaskRecord | None
    ) -> ManagedClient:
        """The connection to send a task request on: the one funnel every
        `tasks/*` send goes through (rev 5, structurally pinned)."""
        reason = self._task_client_unavailable(server_name, bound_to=bound_to)
        if reason is not None:
            raise RuntimeError(reason)
        return self._clients[server_name]

    async def list_tasks(
        self,
        server_name: str | None = None,
        cursor: str | None = None,
        *,
        requestor_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Proxy downstream tasks/list and update the transient task registry."""
        servers = [server_name] if server_name else sorted(self._clients)
        all_tasks: list[dict[str, Any]] = []
        next_cursor: str | None = None
        for name in servers:
            # bound to nothing: a listing is the caller's query, built from no
            # stored task state
            managed = self._task_client(name, bound_to=None)
            params = self._task_request_params(
                cursor=cursor,
                requestor_context=requestor_context,
            )
            result = await self._send_request(managed, "tasks/list", params)
            result = self._guard_result(managed, "tasks/list", result, classify=False)
            for payload in result.get("tasks", []):
                if not isinstance(payload, dict):
                    continue
                task_info = self._task_info_from_payload(payload)
                if task_info is None:
                    continue
                # None: a listing does not say which context a task belongs
                # to (the caller's listing context scopes the query, not the
                # task). A task pmcp tracks keeps its own via the merge; one it
                # had evicted had already lost it (the stated residual).
                record = self._record_task(
                    name,
                    task_info,
                    requestor_context=None,
                    connection=managed,
                )
                all_tasks.append(record.model_dump())
            next_cursor = result.get("nextCursor") or result.get("next_cursor")
        return {"tasks": all_tasks, "nextCursor": next_cursor}

    @_pins_task
    async def get_task(
        self,
        server_name: str,
        task_id: str,
        *,
        requestor_context: dict[str, Any] | None = None,
    ) -> McpTaskInfo:
        """Proxy downstream tasks/get and update the transient task registry."""
        record = self.get_task_record(server_name, task_id)
        # The one resolution of this request's connection (rev 7).
        managed = self._task_client(server_name, bound_to=record)
        return await self._fetch_task(
            server_name,
            task_id,
            sent_context=requestor_context
            or (record.requestor_context if record is not None else None),
            connection=managed,
        )

    async def _fetch_task(
        self,
        server_name: str,
        task_id: str,
        *,
        sent_context: dict[str, Any] | None,
        connection: ManagedClient,
    ) -> McpTaskRecord:
        """Send `tasks/get` with `sent_context` on `connection`, the connection
        the calling request resolved once at its entry (rev 7), and record the
        reply. It resolves nothing by server name; the caller has pinned the
        task's record (rev 9)."""
        managed = connection
        result = await self._send_request(
            managed,
            "tasks/get",
            self._task_request_params(task_id=task_id, requestor_context=sent_context),
        )
        result = self._guard_result(managed, "tasks/get", result, classify=False)
        found = task_answer_of(result)
        if found is None:
            raise KeyError(f"Task not found: {server_name}::{task_id}")
        return self._record_task(
            server_name,
            found[1],
            requestor_context=None,  # a reply supplies no context
            connection=managed,
        )

    async def get_task_result(
        self,
        server_name: str,
        task_id: str,
        *,
        requestor_context: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Proxy downstream tasks/result; the reply only."""
        reply = await self.get_task_result_with_task(
            server_name, task_id, requestor_context=requestor_context
        )
        result: dict[str, Any] = reply.result
        return result

    @_pins_task
    async def get_task_result_with_task(
        self,
        server_name: str,
        task_id: str,
        *,
        requestor_context: dict[str, Any] | None = None,
    ) -> TaskReply:
        """Proxy downstream tasks/result: the reply, and the record of
        `task_id` built from it, or from the `tasks/get` fallback (rev 6)."""
        record = self.get_task_record(server_name, task_id)
        managed = self._task_client(server_name, bound_to=record)
        context = requestor_context or (
            record.requestor_context if record is not None else None
        )
        result = await self._send_request(
            managed,
            "tasks/result",
            self._task_request_params(task_id=task_id, requestor_context=context),
        )
        result = self._guard_result(managed, "tasks/result", result, classify=False)
        built: McpTaskRecord | None = None
        # The parser is the only task recogniser (Consiliency/pmcp#297 rev
        # 15): a reply carries a task only if it parses. The `tasks/get`
        # fallback keeps main's condition exactly -- the reply names no task
        # at all -- and Consiliency/pmcp#338's connection rule.
        found = task_answer_of(result)
        if found is not None:
            built = self._record_task(
                server_name,
                found[1],
                requestor_context=None,  # a reply supplies no context
                connection=managed,
            )
        elif not _names_a_task(result) and self._owns(server_name, managed):
            # The fallback continues this request on the connection it started
            # on, never one resolved again by name (rev 7). If that connection
            # was replaced during `tasks/result`, there is nothing to continue
            # on: the result is returned without a task record.
            built = await self._fetch_task(
                server_name,
                task_id,
                sent_context=context,
                connection=managed,
            )
        # A reply about a different task is recorded, but it is not this
        # task's record. The reply is returned reduced to what pmcp could use
        # (Consiliency/pmcp#297).
        if built is not None and built.task_id != task_id:
            built = None
        return TaskReply(usable_task_response(result), built)

    @_pins_task
    async def cancel_task(
        self,
        server_name: str,
        task_id: str,
        force: bool = False,
        *,
        requestor_context: dict[str, Any] | None = None,
    ) -> tuple[bool, McpTaskInfo | None, str]:
        """Proxy downstream tasks/cancel with idempotent local terminal handling.

        Returns whether the task is known to be over, the task as pmcp then
        knows it, and a message. A task whose cancel the server did not confirm
        is returned, and stays tracked, with the status it had or the one the
        server gave it."""
        record = self.get_task_record(server_name, task_id)
        if record is not None and self._terminal_task(record):
            return (True, record, f"Task is already terminal: {record.status}")
        if record is None:
            return (False, None, f"Task not found: {server_name}::{task_id}")
        recorded, answered = await self._send_task_cancel(
            server_name,
            task_id,
            force=force,
            requestor_context=requestor_context or record.requestor_context,
            bound_to=record,
        )
        outcome = _cancel_outcome(answered, task_id)
        if outcome == "cancelled":
            return (True, recorded, "Task cancelled")
        if outcome == "finished":
            return (True, recorded, f"Task had already finished: {recorded.status}")
        task = record if outcome == "unconfirmed" else recorded
        return (False, task, _CANCEL_NOT_CONFIRMED[outcome])

    async def _send_task_cancel(
        self,
        server_name: str,
        task_id: str,
        *,
        force: bool,
        requestor_context: dict[str, Any] | None,
        bound_to: McpTaskRecord,
        letting_go: bool = False,
    ) -> tuple[McpTaskRecord, McpTaskInfo | None]:
        """Send `tasks/cancel` with `requestor_context` and record the reply:
        the one sender, for `cancel_task` and the forced teardowns
        (Consiliency/pmcp#338). Sent only on the connection `bound_to` came
        from (rev 5); the caller has pinned the task's key (rev 9).

        Returns the record, and the task the server answered with. That is
        ``None`` when the answer is an error result or has no task pmcp can
        parse. The record is then left as it was, unless ``letting_go``: a
        teardown stops tracking the task, so it is recorded as cancelled
        although the server did not say so."""
        managed = self._task_client(server_name, bound_to=bound_to)
        params = self._task_request_params(
            task_id=task_id, requestor_context=requestor_context
        )
        params["force"] = force
        result = await self._send_request(managed, "tasks/cancel", params)
        result = self._guard_result(managed, "tasks/cancel", result, classify=False)
        # An error result confirms nothing, whatever else it holds.
        failed = isinstance(result, dict) and result.get("isError") is True
        found = None if failed else task_answer_of(result)
        answered = found[1] if found is not None else None
        if answered is not None:
            task_info = answered
        elif not letting_go:
            return bound_to, None
        else:
            # The answer carries no task pmcp can parse, so nothing in it was
            # read: `raw` stays empty rather than holding the whole answer
            # (rev 15, round-14 claude F001: an unparseable task's `ttl` went
            # back out through `gateway.tasks_cancel`).
            task_info = McpTaskInfo(
                task_id=task_id,
                status="cancelled",
                updated_at=time.time(),
            )
        record = self._record_task(
            server_name,
            task_info,
            requestor_context=None,  # a reply supplies no context
            connection=managed,
        )
        return record, answered

    def known_server_names(self) -> frozenset[str]:
        """Every server name this manager knows: connected, tracked or
        registered for lazy start, and a qualified modern origin. The
        registry a server-qualified resource URI's origin is checked
        against."""
        modern = self.modern_server_name()
        qualified = (
            {modern}
            if modern is not None and self._modern_origin_qualified(modern)
            else set()
        )
        # The entry the effective modern definition names is known even when
        # its route is refused, so a qualified read of it reaches the route
        # check (and its fixed refusal) rather than "Unknown resource".
        if self._modern_entry is not None:
            qualified.add(self._modern_entry)
        return frozenset(
            {*self._clients, *self._servers, *self._lazy_configs, *qualified}
        )

    def _online_resource_connection(self, server_name: str) -> ManagedClient | None:
        """The connection a resource read may use right now, or `None`: the
        server must already be ONLINE with a usable transport. Never starts,
        provisions or reconnects anything."""
        managed = self._clients.get(server_name)
        if (
            managed is None
            or (not managed.is_remote and managed.process is None)
            or (managed.is_remote and managed.write_stream is None)
            or managed.status.status != ServerStatusEnum.ONLINE
        ):
            return None
        return managed

    def is_resource_origin_online(self, server_name: str) -> bool:
        """Whether a resource read can be dispatched to `server_name` as it
        stands, with no connection attempt. A qualified modern origin is
        online while its adapter is installed and discovered."""
        if self._modern_origin_qualified(server_name):
            return True
        return self._online_resource_connection(server_name) is not None

    async def read_resource(
        self, resource: ResolvedResource | str, timeout_ms: int = 30000
    ) -> Any:
        """Read a resource from a downstream server.

        `resource` is a resolved descriptor (`resource_routing`), whose origin
        and downstream URI are separate fields, or a catalog `resource_id`.
        A descriptor need not be in the catalog -- an authorized
        server-qualified URI may name an unlisted resource -- but its origin
        must be a known server and its ID must be that origin's. Connection
        identity always comes from those fields or from the catalog entry,
        never from splitting a URI. The caller has checked policy.

        The origin must already be online: this never connects, starts or
        reconnects a server, and refuses `not_connected` otherwise.

        The result passes the result guard first (`_guard_result`: the Files
        metadata entry is dropped and an unsupported result shape raises
        `UnsupportedResult`). It is then admitted before any whole-result
        scan: every blob is bounded, strictly decoded and scanned
        (`admit_resource_contents`), raising `ResourceReadRefused` for the
        whole response. Only then is the rest redacted; an admitted blob is
        returned byte-identical.
        """
        if isinstance(resource, str):
            matches = self._resources_with_id(resource)
            if not matches:
                raise ValueError(f"Unknown resource: {resource}")
            if len(matches) > 1:
                # Two catalog entries spell this ID: never the first match.
                raise ResourceReadRefused("ambiguous_uri")
            server_name, uri = matches[0].server_name, matches[0].uri
        else:
            server_name, uri = resource.server_name, resource.uri
            if (
                resource.resource_id != f"{server_name}::{uri}"
                or server_name not in self.known_server_names()
            ):
                raise UnknownResource("Unknown resource")

        adapter = self._modern_adapter_for(server_name)
        if adapter is not None:
            result = await self._modern_dispatch(
                adapter, "resources/read", {"uri": uri}, timeout_ms
            )
            await admit_resource_contents(result)
            return redact_resource_result(result)

        # Liveness and identity are read here, at dispatch, whatever the
        # caller saw earlier.
        managed = self._online_resource_connection(server_name)
        if managed is None:
            raise ResourceReadRefused("not_connected")

        result = await self._send_request(
            managed,
            "resources/read",
            {"uri": uri},
            timeout_ms=timeout_ms,
        )
        # The result guard first (Files metadata dropped, unsupported result
        # shapes refused), on the raw result; admission and redaction only
        # ever see what it returned.
        result = self._guard_result(managed, "resources/read", result)
        await admit_resource_contents(result)
        return redact_resource_result(result)

    async def get_prompt(
        self,
        prompt_id: str,
        arguments: dict[str, str] | None = None,
        timeout_ms: int = 30000,
    ) -> Any:
        """Get a prompt from a downstream server.

        Its base64 payloads are checked as the blobs of a resource read are
        (`admit_prompt_result`) and returned unchanged; registered secrets are
        redacted in the rest.
        """
        prompt_info = self.get_prompt_info(prompt_id)
        if not prompt_info:
            raise ValueError(f"Unknown prompt: {prompt_id}")

        adapter = self._modern_adapter_for(prompt_info.server_name)
        if adapter is not None:
            modern_params: dict[str, Any] = {"name": prompt_info.name}
            if arguments:
                modern_params["arguments"] = arguments
            result = await self._modern_dispatch(
                adapter, "prompts/get", modern_params, timeout_ms
            )
            await admit_prompt_result(result)
            return redact_prompt_result(result)

        managed = self._clients.get(prompt_info.server_name)
        if (
            not managed
            or (not managed.is_remote and managed.process is None)
            or (managed.is_remote and managed.write_stream is None)
        ):
            raise RuntimeError(f"Server {prompt_info.server_name} is not connected")

        if managed.status.status != ServerStatusEnum.ONLINE:
            raise RuntimeError(
                f"Server {prompt_info.server_name} is {managed.status.status.value}"
            )

        params: dict[str, Any] = {"name": prompt_info.name}
        if arguments:
            params["arguments"] = arguments

        result = await self._send_request(
            managed,
            "prompts/get",
            params,
            timeout_ms=timeout_ms,
        )
        result = self._guard_result(managed, "prompts/get", result)
        await admit_prompt_result(result)
        return redact_prompt_result(result)

    def get_tool(self, tool_id: str) -> ToolInfo | None:
        """Get tool info by ID: the shared catalog, or the calling
        principal's modern partition."""
        found = self._tools.get(tool_id)
        if found is not None:
            return found
        partition = self._modern_view()
        return partition.tools.get(tool_id) if partition is not None else None

    def get_all_tools(self) -> list[ToolInfo]:
        """Get all tools: the shared catalog and the calling principal's
        modern partition (never another caller's)."""
        partition = self._modern_view()
        tools = dict(self._tools)
        if partition is not None:
            tools.update(partition.tools)
        return sorted(tools.values(), key=lambda tool: tool.tool_id)

    def _resources_with_id(self, resource_id: str) -> list[ResourceInfo]:
        """Every catalog entry whose `server_name::uri` ID is `resource_id`.
        Usually one; two different `(server_name, uri)` pairs can spell the
        same ID."""
        return [
            resource
            for resource in self._all_resource_entries().values()
            if resource.resource_id == resource_id
        ]

    def _all_resource_entries(self) -> dict[tuple[str, str], ResourceInfo]:
        partition = self._modern_view()
        if partition is None:
            return self._resources
        return {**self._resources, **partition.resources}

    def get_resource(self, resource_id: str) -> ResourceInfo | None:
        """Get resource info by ID: the one catalog entry with that ID, or
        `None` when there is none or when two entries share it."""
        matches = self._resources_with_id(resource_id)
        return matches[0] if len(matches) == 1 else None

    def get_all_resources(self) -> list[ResourceInfo]:
        """Get all resources: every `(server_name, uri)` pair, in a stable
        order."""
        return sorted(
            self._all_resource_entries().values(),
            key=lambda resource: (
                resource.resource_id,
                resource.server_name,
                resource.uri,
            ),
        )

    def get_prompt_info(self, prompt_id: str) -> PromptInfo | None:
        """Get prompt info by ID (shared, or the caller's modern partition)."""
        found = self._prompts.get(prompt_id)
        if found is not None:
            return found
        partition = self._modern_view()
        return partition.prompts.get(prompt_id) if partition is not None else None

    def get_all_prompts(self) -> list[PromptInfo]:
        """Get all prompts: shared, and the caller's modern partition."""
        partition = self._modern_view()
        prompts = dict(self._prompts)
        if partition is not None:
            prompts.update(partition.prompts)
        return sorted(prompts.values(), key=lambda prompt: prompt.prompt_id)

    def get_server_status(self, name: str) -> ServerStatus | None:
        """Get server status."""
        return self._servers.get(name)

    def get_all_server_statuses(self) -> list[ServerStatus]:
        """Get all server statuses."""
        return sorted(self._servers.values(), key=lambda status: status.name)

    def get_connected_configs(self) -> dict[str, ResolvedServerConfig]:
        """Return resolved configs for currently-connected servers, keyed by name.

        Used by gateway.refresh to diff the running set against a freshly
        resolved config set so unchanged servers are left running.
        """
        return {name: managed.config for name, managed in self._clients.items()}

    def get_starting_configs(self) -> dict[str, ResolvedServerConfig]:
        """The config of each start in flight, keyed by server name. A start
        has no client before its handshake, nor between two attempts, so
        `get_connected_configs` does not list its server then. The same goes
        for a crashed server waiting for its next reconnect attempt, which
        starts the published config or none."""
        reconnecting = {
            name: self._published_configs[name]
            for name, task in self._reconnect_tasks.items()
            if not task.done() and name in self._published_configs
        }
        return reconnecting | {
            start.name: start.config
            for start in self._start_by_task.values()
            if not start.superseded and not start.task.done()
        }

    def published_configs(self) -> dict[str, ResolvedServerConfig]:
        """The config last published for each name (a copy of the mapping)."""
        return dict(self._published_configs)

    def lazy_configs(self) -> dict[str, ResolvedServerConfig]:
        """The configs registered for lazy start (a copy of the mapping)."""
        return dict(self._lazy_configs)

    def get_connected_resolved_headers(self, name: str) -> dict[str, str] | None:
        """Return the remote auth headers a connected server was actually
        connected with (placeholders resolved at connect time), or None.

        Used by gateway.refresh to detect token rotation in the env store: the
        raw config keeps the same ``${VAR}`` placeholder, so only comparing the
        connect-time resolved value against a freshly-resolved value reveals the
        change.
        """
        managed = self._clients.get(name)
        return managed.resolved_remote_headers if managed is not None else None

    def get_registry_meta(self) -> tuple[str, float]:
        """Get registry metadata (revision_id, last_refresh_ts)."""
        return (self._revision_id, self._last_refresh_ts)

    def is_server_online(self, name: str) -> bool:
        """Check if server is online. The opted-in modern entry is online
        while its adapter is installed under the qualified binding (its
        tools are reachable through the caller's partition)."""
        if self._modern_origin_qualified(name):
            return True
        status = self._servers.get(name)
        return status is not None and status.status == ServerStatusEnum.ONLINE

    # === Health Monitoring Methods ===

    def start_health_monitor(self) -> None:
        """Start the background health monitoring task."""
        if not hasattr(self, "_health_task") or self._health_task is None:
            self._health_task: asyncio.Task[None] | None = self._track_background_task(
                asyncio.create_task(self._health_monitor_loop())
            )
            logger.info("Started health monitor background task")

    def stop_health_monitor(self) -> None:
        """Stop the health monitoring task."""
        if hasattr(self, "_health_task") and self._health_task:
            self._health_task.cancel()
            self._health_task = None
            logger.debug("Stopped health monitor background task")

    async def _health_monitor_loop(self) -> None:
        """Background task to monitor server and request health."""
        last_memory_log = 0.0
        while True:
            try:
                await asyncio.sleep(HEALTH_CHECK_INTERVAL)
                now = self._clock()

                # Periodic memory logging
                if now - last_memory_log >= MEMORY_LOG_INTERVAL:
                    proc_mem = _get_memory_usage_mb()
                    sys_mem_pct = _get_system_memory_pct()
                    server_count = len(self._clients)

                    # Count child processes
                    child_count = 0
                    for managed in self._clients.values():
                        if managed.process and managed.process.returncode is None:
                            child_count += 1

                    log_msg = (
                        f"[TELEMETRY] pmcp: {proc_mem:.1f}MB | "
                        f"system: {sys_mem_pct}% | "
                        f"servers: {server_count} ({child_count} alive)"
                    )

                    if proc_mem > MEMORY_WARN_THRESHOLD_MB:
                        logger.warning(f"{log_msg} - HIGH MEMORY")
                    elif sys_mem_pct > 80:
                        logger.warning(f"{log_msg} - SYSTEM MEMORY HIGH")
                    else:
                        logger.info(log_msg)

                    last_memory_log = now

                for name, managed in self._clients.items():
                    if not self._check_server_health(name, managed):
                        continue

                    # Check for stalled requests
                    for req_id, pending in list(managed.pending_requests.items()):
                        elapsed_since_heartbeat = now - pending.last_heartbeat

                        if elapsed_since_heartbeat > HEARTBEAT_STALL_THRESHOLD:
                            logger.warning(
                                f"Request {name}::{req_id} stalled "
                                f"(no heartbeat for {elapsed_since_heartbeat:.0f}s)"
                            )
                        elif elapsed_since_heartbeat > HEARTBEAT_WARN_THRESHOLD:
                            logger.info(
                                f"Request {name}::{req_id} slow "
                                f"(no heartbeat for {elapsed_since_heartbeat:.0f}s)"
                            )
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.debug(f"Health monitor error: {describe_exception(e)}")

    def _check_server_health(self, name: str, managed: ManagedClient) -> bool:
        """Check server transport health, preserving status error strings."""
        if managed.is_remote:
            if managed.read_task and managed.read_task.done():
                if managed.status.status != ServerStatusEnum.ERROR:
                    logger.warning(f"Server {name} remote stream disconnected")
                    managed.status.status = ServerStatusEnum.ERROR
                    managed.status.last_error = "Remote stream disconnected"
                return False

            if managed.write_stream is None:
                if managed.status.status != ServerStatusEnum.ERROR:
                    managed.status.status = ServerStatusEnum.ERROR
                    managed.status.last_error = "Remote stream unavailable"
                return False

            return True

        if managed.process:
            returncode = managed.process.returncode
            if returncode is not None:
                logger.warning(f"Server {name} process exited with code {returncode}")
                managed.status.status = ServerStatusEnum.ERROR
                managed.status.last_error = f"Process exited: {returncode}"
                return False

        return True

    def get_pending_requests(
        self, server: str | None = None, *, caller: bool = False
    ) -> list[PendingRequest]:
        """Get all pending requests, optionally filtered by server.

        With ``caller`` (``gateway.list_pending``), the modern peer's entries
        are only the calling principal's own: one caller never sees another's
        in-flight modern requests. Gateway-wide callers (refresh, shutdown)
        see them all."""
        result: list[PendingRequest] = []
        for name, managed in sorted(self._clients.items()):
            if server and name != server:
                continue
            result.extend(list(managed.pending_requests.values()))
        result.extend(self._modern_pending(server, caller=caller))
        # Oldest first for each server. The ids are random, so they say nothing.
        return sorted(
            result, key=lambda pending: (pending.server_name, pending.started_at)
        )

    def cancel_all_pending_requests(self) -> int:
        """Cancel all pending requests and return the number newly cancelled."""
        cancelled = 0
        for _, managed in list(self._clients.items()):
            for request_id, pending in list(managed.pending_requests.items()):
                if not pending.future.done():
                    pending.future.cancel()
                    cancelled += 1
                managed.pending_requests.pop(request_id, None)
            managed.status.pending_request_count = len(managed.pending_requests)
        for pending in self._modern_pending(None):
            if not pending.future.done():
                pending.future.cancel()
                cancelled += 1
        if cancelled:
            logger.warning(f"Force-cancelled {cancelled} pending requests")
        return cancelled

    def get_request_state(self, pending: PendingRequest) -> RequestState:
        """Determine current state of a pending request."""
        now = self._clock()
        elapsed = now - pending.started_at
        heartbeat_age = now - pending.last_heartbeat

        if pending.future.done():
            if pending.future.cancelled():
                return RequestState.CANCELLED
            return RequestState.COMPLETED
        if elapsed * 1000 > pending.timeout_ms:
            return RequestState.TIMEOUT
        if heartbeat_age > HEARTBEAT_STALL_THRESHOLD:
            return RequestState.STALLED
        if heartbeat_age > HEARTBEAT_WARN_THRESHOLD:
            return RequestState.ACTIVE  # Still active but slow
        return RequestState.PENDING

    async def cancel_request(
        self, request_id: str, force: bool = False
    ) -> tuple[str, str, bool, float | None]:
        """
        Cancel a pending request.

        Args:
            request_id: Format "server_name::local_id", as
                ``gateway.list_pending`` shows it: not the id on the wire
            force: Force cancel even if heartbeat is recent

        Returns:
            (status, message, was_stalled, elapsed_seconds)
            - status: "cancelled", "not_found", "already_complete", "refused"
        """
        # Parse request_id format "server_name::local_id"
        if "::" not in request_id:
            return (
                "not_found",
                "Invalid request_id format: expected server_name::local_id "
                f"({describe_value(request_id)})",
                False,
                None,
            )
        parsed_id = parse_request_id(request_id)
        if parsed_id is None:
            return (
                "not_found",
                "Invalid local_id: expected an integer (a string)",
                False,
                None,
            )
        server_name, local_id = parsed_id

        managed = self._clients.get(server_name)
        if not managed:
            return ("not_found", f"Server not found: {server_name}", False, None)

        wire_id, pending = next(
            (
                (key, entry)
                for key, entry in managed.pending_requests.items()
                if entry.request_id == local_id
            ),
            (None, None),
        )
        if wire_id is None or pending is None:
            return ("not_found", f"Request not found: {request_id}", False, None)

        if pending.future.done():
            return ("already_complete", "Request already completed", False, None)

        now = self._clock()
        elapsed = now - pending.started_at
        heartbeat_age = now - pending.last_heartbeat
        was_stalled = heartbeat_age > HEARTBEAT_STALL_THRESHOLD

        # Safety check: refuse to cancel healthy long-running requests unless forced
        if not force and not was_stalled and elapsed < pending.timeout_ms / 1000:
            return (
                "refused",
                f"Request is healthy (heartbeat {heartbeat_age:.0f}s ago). "
                f"Use force=true to cancel anyway.",
                False,
                elapsed,
            )

        # Cancel the request. Pop BEFORE cancelling the future (C-04 dedup): the
        # future.cancel() propagates a CancelledError into `_send_request`, and
        # its `except CancelledError` only notifies when the id is still pending.
        # Removing it first makes THIS the single site that notifies downstream.
        managed.pending_requests.pop(wire_id, None)
        managed.status.pending_request_count = len(managed.pending_requests)
        pending.future.cancel()
        self._schedule_cancelled_notification(
            managed, wire_id, pending.method, "cancelled via gateway.cancel"
        )
        logger.info(
            f"Cancelled request {request_id} (stalled={was_stalled}, elapsed={elapsed:.1f}s)"
        )

        return ("cancelled", "Request cancelled successfully", was_stalled, elapsed)
