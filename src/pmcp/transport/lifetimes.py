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
left to protect.

The cap is enforced where the handler runs. `within_request_lifetime`
(applied by ``pmcp.server._described_errors`` to every pmcp handler) puts the
handler under a deadline; when it fires the handler is cancelled the way a
client's ``notifications/cancelled`` cancels it, so a downstream call in
flight takes the manager's caller-cancel path and is told to stop, and the
request is answered once, by the SDK, with a JSON-RPC error on the stream
that is still open. The transport itself (`serve_within_lifetime`) cuts a
request only when that did not end it: `HTTP_CUT_GRACE_S` after the deadline,
and then the caller writes nothing more to a response that had started. A
request the transport cut, at either wait, is marked, and a handler that
would begin for it afterwards is refused instead of running with nobody to
answer.

Ordering against the manager's ceiling: both read the same setting, and the
HTTP timer starts first, so the handler deadline is the cap plus
`HTTP_CAP_MARGIN_S`. A downstream ``tools/call`` that began within the margin
(less the manager's one-second check interval) of its request is therefore
ended by the manager, whose typed timeout (E303, a tool result) is the
answer. A call that began later in its request -- after a slow lazy start,
say -- has not reached the manager's ceiling when the request reaches its
cap, and the HTTP cap's JSON-RPC error is the answer.

This module holds no request content: its errors and log lines are fixed
text, a number of seconds and the transport's own request label.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
from collections.abc import Awaitable
from typing import Any, Callable, TypeVar

import anyio
from mcp.shared.exceptions import MCPError
from mcp.types import REQUEST_TIMEOUT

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

#: A handler refused because its request was already cut. Fixed text.
REQUEST_CUT_MESSAGE = "Request was closed by the gateway before it was served."

_T = TypeVar("_T")


def http_request_cap_s(request_timeout: float) -> float:
    """The absolute cap for a started request, in seconds.

    The larger of ``PMCP_REQUEST_CEILING_MS`` (milliseconds; the manager's own
    helper, so the two ceilings cannot drift) and ``request_timeout``
    (seconds): raising ``--request-timeout`` never shortens a request.
    """
    return max(_client_manager._request_ceiling_ms() / 1000.0, float(request_timeout))


def request_cap_message(cap_s: float) -> str:
    """The terminal error's text: pmcp's own sentence and the limit."""
    return (
        f"Request exceeded the HTTP request ceiling of {cap_s:g} seconds. Raise "
        "PMCP_REQUEST_CEILING_MS (milliseconds) or --request-timeout / "
        "PMCP_REQUEST_TIMEOUT (seconds) to allow longer requests; the larger "
        "of the two applies."
    )


class RequestLifetime:
    """One POST's lifetime: whether it started, and when it must end."""

    __slots__ = ("cap_s", "closed", "cut", "deadline", "label", "started")

    def __init__(self, cap_s: float, label: str = "-") -> None:
        loop = asyncio.get_running_loop()
        self.cap_s = cap_s
        #: The transport's own id for the request, for log lines only.
        self.label = label
        #: On the event loop's clock, which is also anyio's under asyncio.
        self.deadline = loop.time() + cap_s + HTTP_CAP_MARGIN_S
        self.started: asyncio.Future[None] = loop.create_future()
        #: Set when the HTTP request is over. A handler that finds a closed
        #: lifetime in its context inherited it from a finished request (the
        #: task that serves a legacy session is created inside the POST that
        #: opened it) and must not adopt that request's deadline.
        self.closed = False
        #: Set when the transport ended the request at one of its own waits.
        #: No handler may begin for it afterwards.
        self.cut = False

    def mark_started(self) -> None:
        if not self.started.done():
            self.started.set_result(None)


_REQUEST_LIFETIME: contextvars.ContextVar[RequestLifetime | None] = (
    contextvars.ContextVar("pmcp_http_request_lifetime", default=None)
)


async def within_request_lifetime(work: Awaitable[_T]) -> _T:
    """Await a request handler's ``work`` inside its HTTP request's lifetime.

    Outside an HTTP request (stdio) this is ``await work``. Inside one it
    marks the request started and bounds the work by the request's deadline.
    The SDK runs a handler in the context of the task that posted its
    request, on the legacy and the 2026-07-28 paths alike, which is how the
    lifetime set by `serve_within_lifetime` is found here.

    At the deadline the work is cancelled and `MCPError` (``REQUEST_TIMEOUT``)
    is raised in its place. A result the work returned anyway wins, and a
    cancellation from anywhere else (the client's own, shutdown) passes
    through untouched. For a request the transport has already cut the work
    is never started and the same error code is raised.
    """
    lifetime = _REQUEST_LIFETIME.get()
    if lifetime is not None and lifetime.cut:
        # The transport already ended this request (504, or a closed
        # connection). On the handshake-era path the handler runs in the
        # session's task, which that cut does not reach: starting the work
        # now would leave it running with nobody to answer.
        close = getattr(work, "close", None)
        if close is not None:
            close()
        raise MCPError(REQUEST_TIMEOUT, REQUEST_CUT_MESSAGE)
    if lifetime is None or lifetime.closed:
        return await work
    lifetime.mark_started()
    with anyio.CancelScope(deadline=lifetime.deadline) as scope:
        return await work
    # Reached only when the scope absorbed the cancellation its own deadline
    # delivered; any other exit returned or raised above.
    assert scope.cancelled_caught
    logger.warning(
        "request [%s] reached the HTTP request ceiling (%ss); its handler was"
        " cancelled",
        lifetime.label,
        lifetime.cap_s,
    )
    raise MCPError(REQUEST_TIMEOUT, request_cap_message(lifetime.cap_s))


def _discard_outcome(task: asyncio.Future[Any]) -> None:
    """Retrieve a finished task's outcome so asyncio does not log it."""
    if not task.cancelled():
        task.exception()


async def serve_within_lifetime(
    serve: Callable[[], Awaitable[None]],
    lifetime: RequestLifetime,
    start_timeout: float,
) -> None:
    """Run ``serve()`` (the SDK's handling of one request) under the
    transport's two waits, and raise `asyncio.TimeoutError` if either ends
    it: ``start_timeout`` for the request to start, then the lifetime's
    deadline plus `HTTP_CUT_GRACE_S`. ``lifetime.started`` tells the caller
    which one it was.

    Expiry cancels the work and waits for it to unwind, and returns normally
    if it finished anyway. A cancelled caller (in practice, server shutdown)
    cancels the work and waits on nothing, as `pmcp.waits.bounded_wait` does
    (Consiliency/pmcp#324); `asyncio.wait` never raises the work's own
    outcome, so a `CancelledError` out of it is only ever the caller's.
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
        except asyncio.CancelledError:
            if not task.done():
                task.cancel()
            task.add_done_callback(_discard_outcome)
            raise
        if task.done():
            return task.result()
        if lifetime.started.done():
            # The handler deadline did not end it; the transport does.
            logger.warning(
                "request [%s] did not stop at its %ss ceiling; closed by the transport",
                lifetime.label,
                lifetime.cap_s,
            )
        lifetime.cut = True
        task.cancel()
        try:
            await asyncio.wait({task})
        except asyncio.CancelledError:
            task.add_done_callback(_discard_outcome)
            raise
        if task.cancelled():
            raise asyncio.TimeoutError
        return task.result()
    finally:
        lifetime.closed = True
