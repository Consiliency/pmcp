"""HTTP request lifetimes (Consiliency/pmcp#491).

Three limits apply to one POST on the streamable-HTTP transport, and they are
kept apart:

1. ``request_timeout`` (``--request-timeout``, seconds) bounds the body read
   and the wait for the request to *start being served*.
2. A request that started is bounded by an absolute cap: the larger of the
   manager's ``PMCP_REQUEST_CEILING_MS`` and ``request_timeout``.
3. A downstream ``tools/call`` keeps its own inactivity timeout and ceiling
   in ``pmcp.client.manager``; nothing here replaces them.

"Started" means a pmcp request handler has begun for the request, or the
first response byte has been sent, whichever comes first. Bytes alone are not
enough: a 2026-07-28 request whose handler is silent sends nothing for the
SDK's SSE deferral window (15 seconds, an SDK constant) and, if it finishes
inside that window, nothing at all before its result in plain JSON. Under a
``--request-timeout`` shorter than the window a healthy call would be
mistaken for a request that never got going. The handler running is the right
second arm because it is the point where the gateway has accepted the request
and work exists for the cap to bound: from then on the handler's own deadline
(below) guarantees the request an answer, so the control timeout has nothing
left to protect. A handshake-era request answered over SSE starts at once,
because the SDK sends that response's headers before it dispatches.

The cap is enforced where the handler runs. `within_request_lifetime`
(applied by ``pmcp.server._described_errors`` to every pmcp handler) puts the
handler under a deadline; when it fires the handler is cancelled the way a
client's ``notifications/cancelled`` cancels it, so a downstream call in
flight takes the manager's caller-cancel path and is told to stop, and the
request is answered once, by the SDK, with a JSON-RPC error on the stream
that is still open. The deadline belongs to the request, not to its POST: a
handler that begins after its client dropped the connection (which, before
2026-07-28, is not a cancellation) still runs under it, and one that would
begin at or after it is refused before its body runs.

The transport itself (`serve_within_lifetime`) cuts a request only when that
did not end it: `HTTP_CUT_GRACE_S` after the deadline, and then the caller
writes nothing more to a response that had started. A request the transport
cut, at either wait, is marked, and a handler that would begin for it
afterwards is refused instead of running with nobody to answer. From the cut
on nothing the request's work sends is written, including what it sends
while it unwinds from the cancellation. Work that ignores the cut is waited
for `HTTP_UNWIND_WAIT_S` and then left behind: the request ends without it.

The whole bound on one request is therefore, in order: ``request_timeout``
for the body; then the cap, `HTTP_CAP_MARGIN_S`, `HTTP_CUT_GRACE_S` and
`HTTP_UNWIND_WAIT_S`.

Ordering against the manager's ceiling: both read the same setting, and the
HTTP timer starts first, so the handler deadline is the cap plus
`HTTP_CAP_MARGIN_S`. A downstream ``tools/call`` that began within the margin
(less the manager's one-second check interval) of its request is therefore
ended by the manager, whose typed timeout (E303, a tool result) is the
answer. A call that began later in its request -- after a slow lazy start,
say -- has not reached the manager's ceiling when the request reaches its
cap, and the HTTP cap's JSON-RPC error is the answer.

This module holds no request content: its errors and log lines are fixed
text, numbers of seconds and the transport's own request label.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable
from typing import Any, Callable, TypeVar

import anyio
from mcp.shared.exceptions import MCPError
from mcp.types import INTERNAL_ERROR, REQUEST_TIMEOUT

from pmcp.client import manager as _client_manager

logger = logging.getLogger(__name__)

#: Seconds added to the cap before the handler deadline fires. The manager's
#: ceiling for a downstream ``tools/call`` is the same setting, starts after
#: the HTTP timer and is checked once per ``IDLE_POLL_SLICE_S`` (1 second), so
#: without a margin the HTTP cap would always fire first. With it the
#: manager's typed timeout (E303, as a tool result) is what the caller gets
#: whenever the downstream call began within the margin of the request.
HTTP_CAP_MARGIN_S: float = 5.0

#: Seconds after the handler deadline before the transport cuts the request
#: itself: time for the cancelled handler to unwind and for the terminal
#: error to reach the wire.
HTTP_CUT_GRACE_S: float = 5.0

#: Seconds the transport waits, after it cancelled a request's work, for that
#: work to unwind. Work that is still running then (it ignores cancellation,
#: or is shielded) is left behind: the request ends without it.
HTTP_UNWIND_WAIT_S: float = 5.0

#: A handler refused because its request was already cut. Fixed text.
REQUEST_CUT_MESSAGE = "Request was closed by the gateway before it was served."

#: A handler whose work was cancelled by something other than its request.
#: Fixed text.
REQUEST_INTERRUPTED_MESSAGE = (
    "Request was interrupted inside the gateway before it completed."
)

_T = TypeVar("_T")


class RequestNeverStarted(asyncio.TimeoutError):
    """`serve_within_lifetime` ended a request at the control timeout: it had
    not started. The caller logs this one (and answers 504)."""


def http_request_cap_s(request_timeout: float) -> float:
    """The absolute cap for a started request, in seconds.

    The larger of ``PMCP_REQUEST_CEILING_MS`` (milliseconds; the manager's own
    helper, so the two ceilings cannot drift) and ``request_timeout``
    (seconds): raising ``--request-timeout`` never shortens a request.
    """
    return max(_client_manager._request_ceiling_ms() / 1000.0, float(request_timeout))


def request_cap_message(cap_s: float, margin_s: float) -> str:
    """The terminal error's text: pmcp's own sentence and the bound that
    applied, which is the ceiling plus its margin."""
    return (
        f"Request exceeded its HTTP time limit of {cap_s + margin_s:g} seconds "
        f"(the {cap_s:g}-second request ceiling plus a {margin_s:g}-second "
        "margin) and was cancelled. Raise PMCP_REQUEST_CEILING_MS "
        "(milliseconds) or --request-timeout / PMCP_REQUEST_TIMEOUT (seconds) "
        "to allow longer requests; the larger of the two is the ceiling."
    )


class RequestLifetime:
    """One POST's lifetime: whether it started, and when it must end."""

    __slots__ = (
        "cap_s",
        "closed",
        "cut",
        "deadline",
        "label",
        "margin_s",
        "may_open_session",
        "started",
    )

    def __init__(
        self, cap_s: float, label: str = "-", *, may_open_session: bool = False
    ) -> None:
        loop = asyncio.get_running_loop()
        self.cap_s = cap_s
        self.margin_s = HTTP_CAP_MARGIN_S
        #: The transport's own id for the request, for log lines only.
        self.label = label
        #: On the event loop's clock, which is also anyio's under asyncio.
        self.deadline = loop.time() + cap_s + self.margin_s
        self.started: asyncio.Future[None] = loop.create_future()
        #: Set when the HTTP request is over, however it ended. Nothing is
        #: written to its response afterwards.
        self.closed = False
        #: Set when the transport ended the request itself (at one of its
        #: waits, or because its own caller was cancelled). No handler may
        #: begin for it afterwards.
        self.cut = False
        #: The request carried no session id, so the SDK may create the task
        #: that serves a new session inside it. That task, and everything it
        #: starts, inherits this lifetime in its context and outlives the
        #: request; once such a request is over nothing may join its lifetime.
        self.may_open_session = may_open_session

    @property
    def limit_s(self) -> float:
        """The handler deadline, in seconds from the request's arrival."""
        return self.cap_s + self.margin_s

    def mark_started(self) -> None:
        if not self.started.done():
            self.started.set_result(None)


_REQUEST_LIFETIME: contextvars.ContextVar[RequestLifetime | None] = (
    contextvars.ContextVar("pmcp_http_request_lifetime", default=None)
)

#: The lifetime a handler in this context has joined. A task copies its
#: creator's context, so everything a handler starts carries this too -- a
#: lazy server start and that server's read loops, for instance, which
#: outlive the request. `within_request_lifetime` reads it to tell "this is
#: the handler of that request" from "this was started by it".
_JOINED: contextvars.ContextVar[RequestLifetime | None] = contextvars.ContextVar(
    "pmcp_http_request_lifetime_joined", default=None
)


def _refuse(work: Awaitable[Any]) -> None:
    """Dispose of ``work`` that will not be awaited."""
    close = getattr(work, "close", None)
    if close is not None:
        close()


def _cancelled_as_task_or_scope() -> bool:
    """Whether the running task is itself being cancelled: a cancel scope
    around it is cancelled or past its deadline, or its ``cancel()`` is
    outstanding. Synchronous, so it can be asked while a `CancelledError` is
    being handled.

    ``Task.cancelling`` exists from Python 3.11. Before that a task cannot
    tell that it was cancelled directly; `within_request_lifetime` then
    relies on the things that cancel a handler's task in this transport
    being visible another way: an anyio cancel scope around the handler (the
    SDK's, a task group's) and `serve_within_lifetime`, which marks the
    request cut first. The handler's own deadline scope is not asked about:
    `within_request_lifetime` asks after leaving it.
    """
    task = asyncio.current_task()
    cancelling = getattr(task, "cancelling", None)
    if cancelling is not None and cancelling():
        return True
    # -inf when a scope around the task is cancelled; that scope's deadline
    # when it has passed and the cancellation is still on its way.
    return anyio.current_effective_deadline() <= anyio.current_time()


async def within_request_lifetime(work: Awaitable[_T]) -> _T:
    """Await a request handler's ``work`` inside its HTTP request's lifetime.

    Outside an HTTP request (stdio) this is ``await work``. Inside one it
    marks the request started and bounds the work by the request's deadline.
    The SDK runs a handler in the context of the task that posted its
    request, on the legacy and the 2026-07-28 paths alike, which is how the
    lifetime set by `serve_within_lifetime` is found here.

    At the deadline the work is cancelled and `MCPError` (``REQUEST_TIMEOUT``)
    is raised in its place. A result the work returned anyway wins. The
    deadline holds whether or not the POST is still open: before 2026-07-28 a
    dropped connection does not cancel the call, so its handler may begin, or
    still be running, after the POST ended.

    The work is never started, and the same error code is raised, for a
    request the transport has already cut and for one whose deadline has
    already passed.

    Two kinds of caller find a lifetime here that is not theirs to join, and
    are awaited plainly: work started by a handler that joined it (see
    `_JOINED`; a nested handler is the same case, and is already inside the
    outer one's deadline), and anything running in the context of a finished
    request that may have opened a session (see
    `RequestLifetime.may_open_session`).

    Cancellation of the request passes through untouched: the client's own,
    the session's or the server's shutdown, the transport's cut. A
    `CancelledError` that is none of those -- the work awaited something that
    another party cancelled -- is answered as an error instead: the
    request-timeout error when the deadline has passed by then (even if the
    deadline's own timer has not run yet), an internal error before it. A
    handler task that ends cancelled is, to the SDK's task group, the session
    being torn down: it would cancel every other request on that session.
    """
    lifetime = _REQUEST_LIFETIME.get()
    if lifetime is None:
        return await work
    if lifetime.cut:
        # The transport already ended this request (504, or a closed
        # connection). On the handshake-era path the handler runs in the
        # session's task, which that cut does not reach: starting the work
        # now would leave it running with nobody to answer.
        _refuse(work)
        raise MCPError(REQUEST_TIMEOUT, REQUEST_CUT_MESSAGE)
    if _JOINED.get() is lifetime or (lifetime.closed and lifetime.may_open_session):
        return await work
    if asyncio.get_running_loop().time() >= lifetime.deadline:
        _refuse(work)
        logger.warning(
            "request [%s] reached pmcp's handler after its %ss limit; not run",
            lifetime.label,
            lifetime.limit_s,
        )
        raise MCPError(
            REQUEST_TIMEOUT, request_cap_message(lifetime.cap_s, lifetime.margin_s)
        )
    lifetime.mark_started()
    joined = _JOINED.set(lifetime)
    try:
        try:
            with anyio.CancelScope(deadline=lifetime.deadline):
                return await work
        except asyncio.CancelledError:
            # A cancellation the deadline scope did not absorb, so not the
            # one that scope delivered. Asked out here, where that scope's
            # own deadline no longer counts: only the request's own
            # cancellation may leave as one.
            if lifetime.cut or _cancelled_as_task_or_scope():
                raise
    finally:
        _JOINED.reset(joined)
    # Two ways here. The scope absorbed the cancellation its own deadline
    # delivered: the request timed out. Or the work raised a `CancelledError`
    # that was nobody's cancellation of this request: an interruption --
    # unless the deadline has passed by now, in which case the request has
    # timed out as well, whether or not the scope's timer had run yet, and
    # is answered as that. Any other exit returned or raised above.
    if asyncio.get_running_loop().time() < lifetime.deadline:
        logger.warning(
            "request [%s]: its work was cancelled from outside the request;"
            " answered with an error",
            lifetime.label,
        )
        raise MCPError(INTERNAL_ERROR, REQUEST_INTERRUPTED_MESSAGE)
    logger.warning(
        "request [%s] reached its %ss limit (the %ss HTTP request ceiling and"
        " its margin); its handler was cancelled",
        lifetime.label,
        lifetime.limit_s,
        lifetime.cap_s,
    )
    raise MCPError(
        REQUEST_TIMEOUT, request_cap_message(lifetime.cap_s, lifetime.margin_s)
    )


def _discard_outcome(task: asyncio.Future[Any]) -> None:
    """Retrieve a finished task's outcome so asyncio does not log it."""
    if not task.cancelled():
        task.exception()


#: Work the transport stopped waiting for, held until it ends: the event loop
#: keeps only weak references to tasks. Each entry removes itself.
_DETACHED: set[asyncio.Future[Any]] = set()


def _forget_detached(task: asyncio.Future[Any]) -> None:
    _DETACHED.discard(task)
    _discard_outcome(task)


def _leave_behind(task: asyncio.Future[Any]) -> None:
    """Stop waiting for ``task``: keep it referenced until it is done, and
    retrieve its outcome then."""
    if task.done():
        _discard_outcome(task)
        return
    _DETACHED.add(task)
    task.add_done_callback(_forget_detached)


async def serve_within_lifetime(
    serve: Callable[[], Awaitable[None]],
    lifetime: RequestLifetime,
    start_timeout: float,
) -> None:
    """Run ``serve()`` (the SDK's handling of one request) under the
    transport's two waits, and raise `asyncio.TimeoutError` if either ends
    it: ``start_timeout`` for the request to start (`RequestNeverStarted`),
    then the lifetime's deadline plus `HTTP_CUT_GRACE_S`. Returns normally
    only when the work finished inside them.

    Expiry marks the request cut and closed, cancels the work and waits
    `HTTP_UNWIND_WAIT_S` for it to unwind. Which wait expired is decided
    once, there, and logged once: here for a started request, by the caller
    for `RequestNeverStarted`. Whether or not the work unwound, and however
    it ended, the request is over: work that is still running is left behind
    (`_leave_behind`). A cancelled caller (in practice, server shutdown)
    cancels the work and waits on nothing, as `pmcp.waits.bounded_wait` does
    (Consiliency/pmcp#324); `asyncio.wait` never raises the work's own
    outcome, so a `CancelledError` out of it is only ever the caller's.

    ``lifetime.closed`` is set at the cut -- before the wait for the work to
    unwind, so nothing it sends while unwinding is written -- and on every
    other exit. The caller's writer checks it: nothing is written for a
    request that is over.
    """

    async def run() -> None:
        _REQUEST_LIFETIME.set(lifetime)
        await serve()

    loop = asyncio.get_running_loop()
    task = asyncio.ensure_future(run())
    try:
        try:
            await asyncio.wait(
                {task, lifetime.started},
                timeout=start_timeout,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if not task.done() and lifetime.started.done():
                remaining = lifetime.deadline + HTTP_CUT_GRACE_S - loop.time()
                await asyncio.wait({task}, timeout=max(remaining, 0.0))
            if task.done():
                return task.result()
            # Cut first: a handler that begins from here on is refused, and
            # one that is running can tell this cancellation is its own.
            # Closed at the same moment, before the wait below: what the
            # work sends while it unwinds from the cancellation is not
            # written either.
            lifetime.cut = True
            lifetime.closed = True
            expired: asyncio.TimeoutError
            if lifetime.started.done():
                # The handler deadline did not end it; the transport does.
                logger.warning(
                    "request [%s] did not stop at its %ss limit; closed by the"
                    " transport",
                    lifetime.label,
                    lifetime.limit_s,
                )
                expired = asyncio.TimeoutError()
            else:
                expired = RequestNeverStarted()
            task.cancel()
            await asyncio.wait({task}, timeout=HTTP_UNWIND_WAIT_S)
        except asyncio.CancelledError:
            lifetime.cut = True
            lifetime.closed = True
            if not task.done():
                task.cancel()
            _leave_behind(task)
            raise
        if not task.done():
            logger.warning(
                "request [%s] was still running %ss after it was cancelled; the"
                " transport stopped waiting for it",
                lifetime.label,
                HTTP_UNWIND_WAIT_S,
            )
        _leave_behind(task)
        raise expired
    finally:
        lifetime.closed = True
