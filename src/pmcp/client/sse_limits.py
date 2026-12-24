"""The finite SSE event limit for remote downstream servers.

One setting, ``PMCP_MAX_SSE_EVENT_SIZE_BYTES`` (bytes, default 1048576), read
from the gateway's own environment once for each connection to a remote
server. That one reading is the number given to the transport, the number an
overflow is recognised by and the number reported.

What pmcp can and cannot do with it:

* The mcp SDK's ``streamable_http_client`` takes the limit as its
  ``max_sse_event_size`` keyword from 2.3.0. pmcp passes the integer only when
  the installed callable declares that keyword by name (`accepts_limit_keyword`).
  A ``**kwargs`` catch-all is not proof, and the call is never retried without
  the keyword after a ``TypeError``: by then a transport may be open.
* SDK 2.2's ``streamable_http_client`` and the legacy ``sse_client`` of SDK
  2.2 and 2.3 take no such argument. SDK 2.4's ``sse_client`` takes the same
  keyword, but pmcp does not pass it yet. Enforcement on all of these is
  reported as ``unsupported``. That is a statement about what pmcp
  configured, not about what the SDK or its HTTP library does: either may
  apply a limit of its own (SDK 2.4's ``sse_client`` applies 1 MiB).
* ``None`` (the SDK's spelling of "no limit") is never passed.

How an oversized event reaches pmcp, as read from SDK 2.3.0, 2.4.1 and httpx2:

* httpx2's SSE decoder raises ``SSEError("Server-sent event exceeded the N
  byte limit.")`` once the bytes of one event's lines pass the limit.
* For the response stream of a request, the SDK catches that error itself and
  puts a JSON-RPC error for the request on the read stream: code
  ``CONNECTION_CLOSED`` and message ``"SSE stream failed: "`` plus the text
  above. Nothing is raised to the caller of the transport, so the frame is
  the only identification there is. It counts as the report only as the SDK
  sends it: a JSON-RPC 2.0 error response for a request that is waiting on
  the connection, whose error has that code, that exact text with the
  configured number, and no other member (`is_overflow_error_frame`; the
  manager checks the envelope and the waiting request). The same code and
  text for an id nothing waits for (a frame on the standalone ``GET`` stream,
  say) or with ``data`` is an ordinary downstream error. That includes
  ``"data": null``: the SDK builds its report from a code and a message
  alone, and its model of a frame records which members the frame gave
  (`sent_error_members`), so a ``data`` that was sent is seen whatever its
  value. A member the SDK's error model does not have is dropped when the
  SDK parses the frame and is not seen by pmcp at all.
* Accepted limitation: a server, or a proxy in front of it, that answers a
  waiting request with exactly that frame is indistinguishable from the SDK
  and is treated as an overflow; the effect is limited to that server's own
  connection, which is closed and can be started again.
* Should the error reach pmcp as an exception instead (alone, as a cause or a
  context, or inside an exception group), `is_overflow_exception` finds it.
  No SDK 2.2, 2.3 or 2.4 transport delivers it that way to the reader of the
  stream; the check is there so that one that does is not read as an ordinary
  disconnect.

Both checks are made only for a connection whose transport pmcp gave the
limit to, and only for that exact number. On a transport that reports
``unsupported``, a limit applied by the SDK or its HTTP library ends as the
ordinary downstream error or disconnect it always was.

Nothing here holds a URL, a header or any part of an event: the errors and the
report are fixed text, the setting's name and numbers.
"""

from __future__ import annotations

import importlib.metadata
import inspect
import os
import re
from collections.abc import Callable, Mapping
from typing import Any

import httpx2
from mcp.types import CONNECTION_CLOSED

#: The setting's name. `sse_limit_bytes` reads it by a literal of its own, which
#: is what the environment-variable inventory looks for.
SETTING_NAME = "PMCP_MAX_SSE_EVENT_SIZE_BYTES"

#: The default, in bytes: 1 MiB, the SDK 2.3 default for the same limit.
DEFAULT_MAX_SSE_EVENT_SIZE_BYTES = 1048576

#: The keyword `streamable_http_client` takes the limit as, from SDK 2.3.0.
LIMIT_KEYWORD = "max_sse_event_size"

#: The longest value read. Eighteen digits is below 2**63 and far above any
#: size a process could buffer, and it keeps `int()` away from its own limit.
_MAX_DIGITS = 18

# ASCII digits only: `\d` and `str.isdigit` also accept other scripts' digits.
_DECIMAL = re.compile(r"[0-9]+")

_INVALID_SETTING = (
    f"{SETTING_NAME} must be a positive decimal integer number of bytes "
    f"(default {DEFAULT_MAX_SSE_EVENT_SIZE_BYTES}). Unset it to use the default; "
    "there is no unlimited setting."
)

# httpx2's text for the event-size error (`httpx2/_sse.py`, `_check_size`).
_OVERFLOW_TEXT = re.compile(
    r"Server-sent event exceeded the ([0-9]{1,%d}) byte limit\." % _MAX_DIGITS
)
# The SDK's prefix when it reports a failed response stream as a JSON-RPC
# error (`mcp/client/streamable_http.py`, `_handle_sse_response`).
_FRAME_PREFIX = "SSE stream failed: "

# How many exceptions `is_overflow_exception` looks at before giving up.
_MAX_EXCEPTIONS_WALKED = 256


class SseLimitSettingError(ValueError):
    """``PMCP_MAX_SSE_EVENT_SIZE_BYTES`` is not a positive decimal integer.

    Takes no argument and carries no value: its text names the setting only.
    """

    def __init__(self) -> None:
        super().__init__()

    def __str__(self) -> str:
        return _INVALID_SETTING


class SseEventLimitExceeded(Exception):
    """A downstream server sent one SSE event larger than the limit.

    Given to every request that was waiting on the connection, which is then
    closed. Nothing is replayed. ``limit_bytes`` is the limit that was
    enforced; the text is fixed apart from that number.
    """

    def __init__(self, limit_bytes: int) -> None:
        super().__init__(limit_bytes)
        self.limit_bytes = limit_bytes

    def __str__(self) -> str:
        return (
            f"A downstream SSE event exceeded the {self.limit_bytes}-byte limit; "
            "the request failed and the connection to the server was closed. "
            "The request was not replayed. Increase the finite "
            f"{SETTING_NAME} setting if larger events are valid."
        )


def sse_limit_bytes() -> int:
    """The configured limit in bytes.

    Unset means the default. Anything else must be ASCII decimal digits
    naming a positive integer: an empty value, a sign, whitespace, an
    exponent, another base, zero, and words such as ``none`` or ``unlimited``
    raise `SseLimitSettingError`, whose text never includes the value.
    """
    raw = os.environ.get("PMCP_MAX_SSE_EVENT_SIZE_BYTES")
    if raw is None:
        return DEFAULT_MAX_SSE_EVENT_SIZE_BYTES
    if len(raw) > _MAX_DIGITS or _DECIMAL.fullmatch(raw) is None:
        raise SseLimitSettingError()
    value = int(raw)
    if value <= 0:
        raise SseLimitSettingError()
    return value


def accepts_limit_keyword(factory: Callable[..., Any]) -> bool:
    """True when ``factory`` declares ``max_sse_event_size`` by name.

    Only a named parameter that can be passed by keyword counts. A callable
    whose signature cannot be read, or which would only absorb the keyword in
    ``**kwargs``, does not.
    """
    try:
        parameter = inspect.signature(factory).parameters.get(LIMIT_KEYWORD)
    except (TypeError, ValueError):
        return False
    return parameter is not None and parameter.kind in (
        inspect.Parameter.KEYWORD_ONLY,
        inspect.Parameter.POSITIONAL_OR_KEYWORD,
    )


def streamable_limit_kwargs(
    factory: Callable[..., Any], limit_bytes: int
) -> dict[str, int]:
    """The keyword arguments that give ``factory`` the limit ``limit_bytes``.

    ``{"max_sse_event_size": limit_bytes}`` when ``factory`` declares the
    keyword, else ``{}``. The setting is not read here: the caller reads it
    once per connection (`sse_limit_bytes`, which refuses an unusable value
    on every SDK version) and passes that reading on, so the transport and
    the connection's own record of the limit cannot differ. The value is
    always an ``int``, never ``None``.
    """
    if not accepts_limit_keyword(factory):
        return {}
    return {LIMIT_KEYWORD: limit_bytes}


def sdk_version() -> str:
    """The installed mcp SDK's version, or ``unknown``."""
    try:
        return importlib.metadata.version("mcp")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def enforcement_report(transport: str, limit_bytes: int, supported: bool) -> str:
    """One connection's enforcement, as a log line without its server name.

    ``transport`` is pmcp's own label for the transport. ``unsupported`` means
    pmcp could not give this transport the limit; it claims nothing about a
    limit the SDK applies by itself.
    """
    enforcement = "supported" if supported else "unsupported"
    return (
        f"SSE event limit: transport={transport} mcp_sdk={sdk_version()} "
        f"limit_bytes={limit_bytes} enforcement={enforcement}"
    )


def is_overflow_error_frame(frame: Any, limit_bytes: int) -> bool:
    """True when ``frame`` carries the error the SDK (2.3 and later) puts on
    the read stream for a response stream that passed ``limit_bytes``.

    The error must be the SDK's own, whole: its code, its message and
    nothing else. The code, the whole message and the number must all match:
    an error that names another limit, carries the text inside a longer
    message, or has any other member (``data``, whatever its value) is an
    ordinary downstream error.

    This looks at the error only, and at its dump: a member whose value is
    ``None`` is not in a dump that leaves ``None`` out, so whether ``data``
    was sent as ``null`` is asked of the message (`sent_error_members`).
    Whether the frame is a JSON-RPC 2.0 error response, and whether a request
    is waiting for it, is the caller's to check as well: it holds the
    connection (`ClientManager._is_sse_overflow_report`).
    """
    if not isinstance(frame, Mapping):
        return False
    error = frame.get("error")
    if not isinstance(error, Mapping):
        return False
    if set(error) != {"code", "message"}:
        return False
    code = error.get("code")
    message = error.get("message")
    if type(code) is not int or code != CONNECTION_CLOSED:
        return False
    if not isinstance(message, str) or not message.startswith(_FRAME_PREFIX):
        return False
    matched = _OVERFLOW_TEXT.fullmatch(message[len(_FRAME_PREFIX) :])
    return matched is not None and int(matched.group(1)) == limit_bytes


def sent_error_members(message: Any) -> frozenset[str] | None:
    """The names of the members ``message``'s error object was given.

    ``message`` is the SDK's model of one frame, as it is on the read stream.
    A pydantic model records the fields it was built from
    (``model_fields_set``), whatever their values: an error a peer sent with
    ``"data": null`` has ``data`` among them, and the error the SDK builds
    for its own overflow report (``ErrorData(code=..., message=...)``) has a
    code and a message only. On both, ``data`` is ``None``.

    ``None`` when ``message`` has no error object, or one that does not
    record this: nothing is known about what was sent then, and the caller
    does not take the frame for the SDK's report.
    """
    members = getattr(getattr(message, "error", None), "model_fields_set", None)
    if not isinstance(members, (set, frozenset)):
        return None
    return frozenset(members)


def is_overflow_exception(exc: BaseException, limit_bytes: int) -> bool:
    """True when ``exc`` holds httpx2's SSE event-size error for
    ``limit_bytes``.

    Looks at ``exc`` itself, the members of an exception group, and each
    one's ``__cause__`` and ``__context__``, to any depth. Only httpx2's
    ``SSEError`` with its event-size text and this number counts: its other
    uses (a wrong content type, say), another limit and every other
    disconnect are not this overflow. A predicate: the error's text is read
    here to be matched, and only ``True`` or ``False`` leaves.
    """
    seen: set[int] = set()
    stack: list[BaseException] = [exc]
    while stack and len(seen) < _MAX_EXCEPTIONS_WALKED:
        current = stack.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, httpx2.SSEError):
            matched = _OVERFLOW_TEXT.fullmatch(str(current))
            if matched is not None and int(matched.group(1)) == limit_bytes:
                return True
        members = getattr(current, "exceptions", None)
        if isinstance(members, (tuple, list)):
            stack.extend(m for m in members if isinstance(m, BaseException))
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                stack.append(linked)
    return False
