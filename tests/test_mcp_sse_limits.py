"""The finite SSE event limit for remote downstream servers (roadmap v14, C2).

What is real and what is a double here, since the two are different evidence:

* ``pmcp.client.manager`` and ``pmcp.client.sse_limits`` are the code under
  test, entered through ``ClientManager.connect_server`` and so through
  ``_connect_streamable_http`` / ``_connect_sse``.
* The downstream server is an in-process ``httpx2`` transport (`_Downstream`):
  no socket is opened. It serves real SSE bytes in the chunks a test chooses.
* The byte counting is always httpx2's own SSE decoder.
* The streamable-HTTP client transport is the installed SDK's
  ``streamable_http_client`` when it declares ``max_sse_event_size`` (SDK
  2.3.0 and later). On an SDK that does not (2.2), it is `_sdk23_shaped`: a
  small transport that reads SSE through ``httpx2.EventSource`` with the
  limit and reports an overflow the way SDK 2.3.0 does. A run records which
  one it used as the ``sse_limit_transport`` suite property in JUnit. Set
  ``PMCP_TEST_REQUIRE_SDK_SSE_LIMIT=1`` to make the double a failure, for a
  run that must prove the behaviour against the SDK's own transport.
* The signature-gate tests use plain signature doubles and never open a
  transport. The tests that need to end a read stream, put an exception or
  a hand-made frame on it, make it raise, or stop the transport taking
  writes, use `_StreamDouble` (no limit keyword) and `_LimitStreamDouble`
  (with it), which hand the test the stream's other end. No SDK 2.2 or 2.3
  transport puts the event-size error on the read stream as an exception or
  raises it from the stream; those cases show that pmcp would classify one
  that did.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import inspect
import json
import logging
import os
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import anyio
import httpx2
import mcp.types as mcp_types
import pytest
from mcp.client.sse import sse_client as real_sse_client
from mcp.client.streamable_http import (
    streamable_http_client as real_streamable_http_client,
)
from mcp.shared.message import SessionMessage

from pmcp import env_store
from pmcp.client import manager as manager_module
from pmcp.client import sse_limits
from pmcp.client.manager import ClientManager, DownstreamError
from pmcp.client.sse_limits import SseEventLimitExceeded, SseLimitSettingError
from pmcp.sdk_rejections import sdk_message_phrase
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig, ServerStatusEnum

if sys.version_info < (3, 11):
    from exceptiongroup import ExceptionGroup

SETTING = "PMCP_MAX_SSE_EVENT_SIZE_BYTES"
DEFAULT_LIMIT = 1048576
NAME = "limited"
# Distinctive, so a log line or an error that carried either would be found.
URL = "http://downstream.invalid/mcp-url-marker-7f3a"
HEADER_VALUE = "header-marker-91c2"
REQUIRE_SDK_TRANSPORT = "PMCP_TEST_REQUIRE_SDK_SSE_LIMIT"
WAIT = 15.0

_EVENT_LINE = "event: message"
_DATA_PREFIX = "data: "


# --- SSE bytes ---------------------------------------------------------------


def counted_size(data: str) -> int:
    """The bytes httpx2 counts for one event: every line of it, without the
    line ends."""
    return len(_EVENT_LINE.encode()) + len((_DATA_PREFIX + data).encode())


def sse_event(data: str) -> bytes:
    return f"{_EVENT_LINE}\n{_DATA_PREFIX}{data}\n\n".encode()


def chunked(raw: bytes, size: int) -> list[bytes]:
    return [raw[i : i + size] for i in range(0, len(raw), size)]


def text_result(request_id: Any, text: str) -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"content": [{"type": "text", "text": text}]},
        },
        ensure_ascii=False,
    )


def blob_result(request_id: Any, data: str) -> str:
    return json.dumps(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {
                "content": [{"type": "image", "data": data, "mimeType": "image/png"}]
            },
        }
    )


def text_filling(request_id: Any, counted: int, unit: str = "x") -> str:
    """Text that makes the tool result's event count exactly ``counted``
    bytes. ``unit`` repeats; ASCII pads what is left."""
    overhead = counted_size(text_result(request_id, ""))
    room = counted - overhead
    assert room >= 0, "limit too small for an empty result"
    repeats, pad = divmod(room, len(unit.encode()))
    text = unit * repeats + "p" * pad
    assert counted_size(text_result(request_id, text)) == counted
    return text


# --- the in-process downstream server ---------------------------------------


class _Body(httpx2.AsyncByteStream):
    """A response body in the chunks given, then held open if asked."""

    def __init__(self, chunks: list[bytes], hold: asyncio.Event | None = None) -> None:
        self._chunks = chunks
        self._hold = hold

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for chunk in self._chunks:
            yield chunk
            await asyncio.sleep(0)
        if self._hold is not None:
            await self._hold.wait()

    async def aclose(self) -> None:
        return None


Reply = Callable[[Any, dict[str, Any]], "_Body | dict[str, Any]"]


class _Downstream(httpx2.AsyncBaseTransport):
    """A streamable-HTTP MCP server as an httpx2 transport.

    ``tools[name]`` answers a ``tools/call``: with a JSON-RPC frame (sent as
    one SSE event) or with a `_Body` of raw SSE bytes. ``calls`` is every
    JSON-RPC method received, in order, with the tool name for a call.
    """

    def __init__(self) -> None:
        self.tools: dict[str, Reply] = {}
        self.calls: list[str] = []
        self.http_methods: list[str] = []
        self.release = asyncio.Event()
        # {method: counted size}: answer that listing with one event this big.
        self.oversized_listing: dict[str, int] = {}
        # When set, an oversized listing is not answered until this is.
        self.oversized_after: asyncio.Event | None = None
        # {"resources" | "prompts": entries}: answer that kind's listing with
        # these. A kind that is not here is not implemented by the server.
        self.listings: dict[str, list[dict[str, Any]]] = {}

    def control_reply(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """The reply to everything that is not a ``tools/call``."""
        method, request_id = payload.get("method"), payload.get("id")
        if request_id is None:
            return None
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": payload["params"]["protocolVersion"],
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "limit-fixture", "version": "1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {"name": name, "inputSchema": {"type": "object"}}
                    for name in sorted(self.tools)
                ]
            }
        elif method in {f"{kind}/list" for kind in self.listings}:
            kind = method.split("/")[0]
            result = {kind: self.listings[kind]}
        else:
            return {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": -32601, "message": "Method not found"},
            }
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        self.http_methods.append(request.method)
        if request.method != "POST":
            return httpx2.Response(405, request=request)
        payload = json.loads(await request.aread())
        method = payload.get("method")
        if method == "tools/call":
            tool = payload["params"]["name"]
            self.calls.append(f"tools/call:{tool}")
            reply = self.tools[tool](payload["id"], payload["params"])
        else:
            self.calls.append(str(method))
            control = self.control_reply(payload)
            if control is None:
                return httpx2.Response(202, request=request)
            reply = control
            if method in self.oversized_listing:
                if self.oversized_after is not None:
                    await self.oversized_after.wait()
                filler = text_filling(payload["id"], self.oversized_listing[method])
                reply = _Body([sse_event(text_result(payload["id"], filler))])
        if isinstance(reply, dict):
            reply = _Body([sse_event(json.dumps(reply))])
        return httpx2.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=reply,
            request=request,
        )


# --- transports --------------------------------------------------------------


@asynccontextmanager
async def _sdk23_shaped(
    url: str,
    *,
    http_client: httpx2.AsyncClient | None = None,
    terminate_on_close: bool = True,
    max_sse_event_size: int | None = DEFAULT_LIMIT,
) -> AsyncIterator[tuple[Any, Any]]:
    """What SDK 2.3.0's ``streamable_http_client`` does with the limit, for
    an SDK that has no such keyword: read each SSE response through
    ``httpx2.EventSource(response, max_event_size=...)`` and, on its
    ``SSEError``, resolve the request with a ``CONNECTION_CLOSED`` JSON-RPC
    error whose message is ``"SSE stream failed: "`` plus the error's text.
    """
    assert http_client is not None
    read_writer, read_stream = anyio.create_memory_object_stream[Any](0)
    write_stream, write_reader = anyio.create_memory_object_stream[Any](0)

    async def post(session_message: SessionMessage) -> None:
        message = session_message.message
        body = message.model_dump(by_alias=True, mode="json", exclude_unset=True)
        async with http_client.stream(
            "POST",
            url,
            json=body,
            headers={"accept": "application/json, text/event-stream"},
        ) as response:
            if response.status_code == 202:
                return
            response.raise_for_status()
            request_id = getattr(message, "id", None)
            try:
                source = httpx2.EventSource(response, max_event_size=max_sse_event_size)
                async for sse in source:
                    if not sse.data:
                        continue
                    parsed = mcp_types.jsonrpc_message_adapter.validate_json(
                        sse.data, by_name=False
                    )
                    await read_writer.send(SessionMessage(parsed))
                    if isinstance(
                        parsed, (mcp_types.JSONRPCResponse, mcp_types.JSONRPCError)
                    ):
                        return
            except httpx2.SSEError as exc:
                error = mcp_types.ErrorData(
                    code=mcp_types.CONNECTION_CLOSED,
                    message=f"SSE stream failed: {exc}",
                )
                await read_writer.send(
                    SessionMessage(
                        mcp_types.JSONRPCError(
                            jsonrpc="2.0", id=request_id, error=error
                        )
                    )
                )

    async with anyio.create_task_group() as group:

        async def write_loop() -> None:
            async with write_reader:
                async for session_message in write_reader:
                    group.start_soon(post, session_message)

        group.start_soon(write_loop)
        try:
            yield read_stream, write_stream
        finally:
            group.cancel_scope.cancel()
            read_writer.close()


class _Raise:
    """Sent to a `_StreamDouble`'s read stream: the stream raises ``error``
    from its iteration, where anything else sent is handed to the reader."""

    def __init__(self, error: BaseException) -> None:
        self.error = error


class _RawFrame:
    """A message whose dump is exactly ``frame``: for a frame the SDK's own
    models would refuse to build or would normalise.

    Like the SDK's model of an error response, it has an ``error`` that
    records the members it was given (pydantic's ``model_fields_set``): here
    exactly the keys of the frame's error object. ``members=False`` leaves
    that record out.
    """

    def __init__(self, frame: dict[str, Any], members: bool = True) -> None:
        self._frame = frame
        error = frame.get("error")
        if members and isinstance(error, dict):
            self.error = SimpleNamespace(model_fields_set=set(error))

    def model_dump(self, **kwargs: Any) -> dict[str, Any]:
        return json.loads(json.dumps(self._frame))


def _raw(frame: dict[str, Any], members: bool = True) -> SessionMessage:
    return SessionMessage(_RawFrame(frame, members))  # type: ignore[arg-type]


class _RaisingReader:
    """A read stream that raises a `_Raise`'s error out of its iteration."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream

    def __aiter__(self) -> _RaisingReader:
        return self

    async def __anext__(self) -> Any:
        try:
            item = await self._stream.receive()
        except anyio.EndOfStream:
            raise StopAsyncIteration from None
        if isinstance(item, _Raise):
            raise item.error
        return item


class _StreamDouble:
    """A remote transport that is only its two streams.

    The test holds the read stream's writer, so it can end the stream, put
    an exception or a frame on it, or make it raise (`_Raise`), which no
    HTTP response can be made to do. Requests are answered from a
    `_Downstream`'s control replies; a ``tools/call`` is left pending. It
    takes no limit keyword, as SDK 2.2's transports do not.
    """

    #: Each stream's buffer. The SDK's own streams have none (0); 16 lets a
    #: test put a frame on the read stream without waiting for the reader.
    capacity = 16

    def __init__(self, server: _Downstream) -> None:
        self.server = server
        self.read_writer: Any = None
        self.calls: list[str] = []
        #: How many of the manager's writes this transport takes before it
        #: stops taking any. None: all of them.
        self.take: int | None = None

    @asynccontextmanager
    async def __call__(self, url: str, **kwargs: Any) -> AsyncIterator[tuple[Any, Any]]:
        self.read_writer, read_stream = anyio.create_memory_object_stream[Any](
            self.capacity
        )
        write_stream, write_reader = anyio.create_memory_object_stream[Any](
            self.capacity
        )

        async def answer() -> None:
            # Closed when the transport is left, as the SDK closes its own
            # (`async with write_stream_reader`): a write still waiting to
            # be taken fails then.
            async with write_reader:
                while self.take is None or len(self.calls) < self.take:
                    try:
                        session_message = await write_reader.receive()
                    except anyio.EndOfStream:
                        return
                    payload = session_message.message.model_dump(
                        by_alias=True, mode="json", exclude_unset=True
                    )
                    self.calls.append(str(payload.get("method")))
                    if payload.get("method") == "tools/call":
                        continue
                    reply = self.server.control_reply(payload)
                    if reply is not None:
                        await self.read_writer.send(
                            SessionMessage(
                                mcp_types.jsonrpc_message_adapter.validate_python(reply)
                            )
                        )
                await anyio.sleep_forever()

        async with anyio.create_task_group() as group:
            group.start_soon(answer)
            try:
                yield _RaisingReader(read_stream), write_stream
            finally:
                group.cancel_scope.cancel()


class _LimitStreamDouble(_StreamDouble):
    """A `_StreamDouble` that declares the limit keyword, as SDK 2.3's
    transport does, so the manager treats the connection as limited."""

    def __init__(self, server: _Downstream) -> None:
        super().__init__(server)
        self.limits: list[int | None] = []

    def __call__(  # type: ignore[override]
        self,
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        max_sse_event_size: int | None = None,
    ) -> Any:
        self.limits.append(max_sse_event_size)
        return super().__call__(url)


class _ZeroCapacityDouble(_LimitStreamDouble):
    """A `_LimitStreamDouble` whose streams have no buffer, like the SDK's:
    a write waits until the transport takes it."""

    capacity = 0


class _AsyncioShim:
    """``asyncio`` as the manager sees it, with every sleep cut to one pass
    of the loop and its length recorded. Everything else is the real
    module. For the waits between connection attempts, which are seconds
    long."""

    def __init__(self) -> None:
        self.slept: list[float] = []

    async def sleep(self, delay: float, result: Any = None) -> Any:
        self.slept.append(delay)
        await asyncio.sleep(0)
        return result

    def __getattr__(self, name: str) -> Any:
        return getattr(asyncio, name)


class _Httpx2Shim:
    """``httpx2`` as the manager sees it, with every ``AsyncClient`` it builds
    wired to the in-process server. Everything else is the real module."""

    def __init__(self, transport: httpx2.AsyncBaseTransport) -> None:
        self._transport = transport
        self.clients: list[httpx2.AsyncClient] = []

    def AsyncClient(self, **kwargs: Any) -> httpx2.AsyncClient:  # noqa: N802
        client = httpx2.AsyncClient(transport=self._transport, **kwargs)
        self.clients.append(client)
        return client

    def __getattr__(self, name: str) -> Any:
        return getattr(httpx2, name)


class _Fixture:
    """One manager, one in-process server, and what the manager did with its
    transports."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, transport_label: str) -> None:
        self.monkeypatch = monkeypatch
        self.transport_label = transport_label
        self.server = _Downstream()
        self.shim = _Httpx2Shim(self.server)
        monkeypatch.setattr(manager_module, "httpx2", self.shim)
        self.manager = ClientManager()
        self.config = ResolvedServerConfig(
            name=NAME,
            source="user",
            config=RemoteMcpServerConfig(
                type="http", url=URL, headers={"X-Marker": HEADER_VALUE}
            ),
        )
        # Each transport the manager opened: the keywords it was given, and
        # the tasks that entered and left it.
        self.opened: list[dict[str, Any]] = []
        self.reconnects: list[str] = []
        monkeypatch.setattr(
            self.manager,
            "_schedule_reconnect",
            lambda name, config: self.reconnects.append(name),
        )
        self._record(manager_module.streamable_http_client)

    def _record(self, factory: Callable[..., Any]) -> None:
        """Wrap the transport factory, keeping the signature the manager
        inspects (``functools.wraps`` leaves ``__wrapped__`` for it)."""

        @functools.wraps(factory)
        def recording(*args: Any, **kwargs: Any) -> Any:
            entry: dict[str, Any] = {"kwargs": kwargs, "before": self.cleanup_state()}
            self.opened.append(entry)
            inner = factory(*args, **kwargs)

            @asynccontextmanager
            async def tracked() -> AsyncIterator[Any]:
                entry["entered_in"] = asyncio.current_task()
                try:
                    async with inner as streams:
                        yield streams
                finally:
                    entry["exited_in"] = asyncio.current_task()

            return tracked()

        self.monkeypatch.setattr(manager_module, "streamable_http_client", recording)

    def cleanup_state(self) -> list[tuple[bool, bool]]:
        """For each earlier connection: (transport left, HTTP client closed)."""
        return [
            ("exited_in" in entry, client.is_closed)
            for entry, client in zip(self.opened, self.shim.clients)
        ]

    def tool(self, name: str, reply: Reply) -> None:
        self.server.tools[name] = reply

    async def connect(self) -> Any:
        errors = await asyncio.wait_for(
            self.manager.connect_server(self.config, retry=False), WAIT
        )
        assert errors == [], errors
        return self.manager._clients[NAME]

    def call(self, tool: str) -> asyncio.Task[Any]:
        return asyncio.ensure_future(
            self.manager.call_tool(f"{NAME}::{tool}", {}, timeout_ms=int(WAIT * 1000))
        )

    async def settle(self, managed: Any) -> None:
        """Wait for a connection's reader, owner and any teardown to end."""

        async def gone() -> None:
            while (
                self.manager._clients.get(NAME) is managed
                or not managed.transport_owner_task.done()
                or not managed.read_task.done()
            ):
                await asyncio.sleep(0.01)

        await asyncio.wait_for(gone(), WAIT)

    async def close(self) -> None:
        self.server.release.set()
        await asyncio.wait_for(self.manager.disconnect_all(), WAIT)


_RECORDED_TRANSPORTS: set[str] = set()


@pytest.fixture
async def limited(
    monkeypatch: pytest.MonkeyPatch,
    record_testsuite_property: Callable[[str, object], None],
) -> AsyncIterator[_Fixture]:
    monkeypatch.delenv(SETTING, raising=False)
    transport = _sdk_transport_under_test()
    if transport is real_streamable_http_client:
        label = f"mcp SDK {sse_limits.sdk_version()} streamable_http_client"
    else:
        if os.environ.get(REQUIRE_SDK_TRANSPORT):
            pytest.fail(
                f"{REQUIRE_SDK_TRANSPORT} is set, but the installed mcp SDK "
                f"({sse_limits.sdk_version()}) has no max_sse_event_size keyword: "
                "this run cannot prove the limit against the SDK's own transport"
            )
        monkeypatch.setattr(manager_module, "streamable_http_client", transport)
        label = (
            f"SDK-2.3-shaped double over httpx2 {httpx2.__version__} EventSource "
            f"(installed mcp SDK {sse_limits.sdk_version()} has no limit keyword)"
        )
    if label not in _RECORDED_TRANSPORTS:
        _RECORDED_TRANSPORTS.add(label)
        record_testsuite_property("sse_limit_transport", label)
    fixture = _Fixture(monkeypatch, label)
    try:
        yield fixture
    finally:
        await fixture.close()


def _sdk_transport_under_test() -> Callable[..., Any]:
    """The limit-taking transport this run uses (see the module docstring)."""
    if sse_limits.accepts_limit_keyword(real_streamable_http_client):
        return real_streamable_http_client
    return _sdk23_shaped


def _text_of(result: Any) -> str:
    return result["content"][0]["text"]


def _overflow_tool(limit: int, unit: str = "x", chunk: int | None = None) -> Reply:
    """A tool whose result event is one byte over ``limit``."""

    def reply(request_id: Any, params: dict[str, Any]) -> _Body:
        raw = sse_event(
            text_result(request_id, text_filling(request_id, limit + 1, unit))
        )
        return _Body([raw] if chunk is None else chunked(raw, chunk))

    return reply


def _hanging_tool(server: _Downstream) -> Reply:
    """A tool that sends a comment and then nothing until the test ends."""
    return lambda request_id, params: _Body([b": waiting\n\n"], hold=server.release)


async def _pending(managed: Any, count: int) -> None:
    async def reached() -> None:
        while len(managed.pending_requests) < count:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(reached(), WAIT)


# --- V2: the nine named tests ------------------------------------------------


def _sdk22_shape(
    url: str,
    *,
    http_client: httpx2.AsyncClient | None = None,
    terminate_on_close: bool = True,
) -> Any:
    raise AssertionError("signature double: never called")


def _sdk23_shape(
    url: str,
    *,
    http_client: httpx2.AsyncClient | None = None,
    terminate_on_close: bool = True,
    max_sse_event_size: int | None = DEFAULT_LIMIT,
) -> Any:
    raise AssertionError("signature double: never called")


def _kwargs_only_shape(url: str, **kwargs: Any) -> Any:
    raise AssertionError("signature double: never called")


def _positional_only_shape(url: str, max_sse_event_size: int = 1, /) -> Any:
    raise AssertionError("signature double: never called")


class _Stop(Exception):
    """Ends a connect at the moment the transport would be entered."""


async def test_signature_gate_22_and_23(monkeypatch: pytest.MonkeyPatch) -> None:
    """The limit is passed only to a callable that declares the keyword by
    name, as an int, once, and is never retried without it."""
    monkeypatch.delenv(SETTING, raising=False)
    gate = sse_limits.streamable_limit_kwargs

    # Signature doubles: nothing is opened.
    assert gate(_sdk22_shape, DEFAULT_LIMIT) == {}
    assert gate(_sdk23_shape, DEFAULT_LIMIT) == {"max_sse_event_size": DEFAULT_LIMIT}
    assert gate(asynccontextmanager(_sdk23_shape), DEFAULT_LIMIT) == {
        "max_sse_event_size": DEFAULT_LIMIT
    }
    assert gate(asynccontextmanager(_sdk22_shape), DEFAULT_LIMIT) == {}
    # `**kwargs` would absorb the keyword, which proves nothing about it.
    assert gate(_kwargs_only_shape, DEFAULT_LIMIT) == {}
    assert gate(_positional_only_shape, DEFAULT_LIMIT) == {}
    assert gate(object(), DEFAULT_LIMIT) == {}  # type: ignore[arg-type]
    assert gate(print, DEFAULT_LIMIT) == {}
    # The gate passes on the limit it is given. It does not read the
    # setting, so one connection cannot end up with two readings of it.
    monkeypatch.setenv(SETTING, "8192")
    passed = gate(_sdk23_shape, 4096)
    assert passed == {"max_sse_event_size": 4096}
    assert type(passed["max_sse_event_size"]) is int
    monkeypatch.delenv(SETTING)

    # The installed SDK: the gate agrees with its real signatures, and the
    # legacy transport has no such keyword in any supported SDK.
    installed = inspect.signature(real_streamable_http_client).parameters
    assert sse_limits.accepts_limit_keyword(real_streamable_http_client) is (
        "max_sse_event_size" in installed
    )
    assert not sse_limits.accepts_limit_keyword(real_sse_client)

    # The manager's own call, entered through `_connect_streamable_http`.
    config = ResolvedServerConfig(
        name=NAME, source="user", config=RemoteMcpServerConfig(type="http", url=URL)
    )

    async def connect_with(factory: Callable[..., Any]) -> None:
        monkeypatch.setattr(manager_module, "streamable_http_client", factory)
        with pytest.raises(_Stop):
            await asyncio.wait_for(
                ClientManager()._connect_streamable_http(config), WAIT
            )

    seen: list[dict[str, Any]] = []

    @asynccontextmanager
    async def refuse_to_open() -> AsyncIterator[Any]:
        raise _Stop()
        yield  # pragma: no cover

    def sdk22(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        terminate_on_close: bool = True,
    ) -> Any:
        # No `**kwargs`: an unknown keyword here is a TypeError, not a _Stop.
        seen.append({"shape": "2.2"})
        return refuse_to_open()

    def sdk23(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        terminate_on_close: bool = True,
        max_sse_event_size: int | None = None,
    ) -> Any:
        seen.append({"shape": "2.3", "limit": max_sse_event_size})
        return refuse_to_open()

    def kwargs_only(url: str, **kwargs: Any) -> Any:
        seen.append({"shape": "kwargs", "kwargs": sorted(kwargs)})
        return refuse_to_open()

    await connect_with(sdk22)
    await connect_with(sdk23)
    await connect_with(kwargs_only)
    monkeypatch.setenv(SETTING, "2048")
    await connect_with(sdk23)
    monkeypatch.delenv(SETTING)
    assert seen == [
        {"shape": "2.2"},
        {"shape": "2.3", "limit": DEFAULT_LIMIT},
        {"shape": "kwargs", "kwargs": ["http_client"]},
        {"shape": "2.3", "limit": 2048},
    ]

    # A factory that declares the keyword and then rejects the call is called
    # once: no second attempt without the keyword.
    attempts: list[dict[str, Any]] = []

    def rejecting(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        max_sse_event_size: int | None = None,
    ) -> Any:
        attempts.append({"limit": max_sse_event_size})
        raise TypeError("rejected")

    monkeypatch.setattr(manager_module, "streamable_http_client", rejecting)
    with pytest.raises(TypeError):
        await asyncio.wait_for(ClientManager()._connect_streamable_http(config), WAIT)
    assert attempts == [{"limit": DEFAULT_LIMIT}]


_SECRET_LOOKING = "hunter2-value-marker-5d1e"
_BAD_VALUES = [
    "",
    "0",
    "00",
    "-1",
    "-0",
    "+5",
    " 5",
    "5 ",
    "5\n",
    "1e6",
    "1.5",
    "0x10",
    "1_000",
    "１２３",  # full-width digits: decimal to `int()`, not ASCII
    "none",
    "None",
    "null",
    "unlimited",
    "inf",
    "-",
    "9" * 19,
    "9" * 5000,
    _SECRET_LOOKING,
]


async def test_invalid_limit_is_value_free(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """An unusable value stops the connect before anything is opened, with
    one fixed text that names the setting and never the value."""
    monkeypatch.delenv(SETTING, raising=False)
    # A gateway limit: classified as one of pmcp's own variables, so no
    # repository file supplies it, in any case.
    assert SETTING in env_store.OPERATIONAL_ENV_VARS
    for spelling in (SETTING, SETTING.lower()):
        assert env_store.is_pmcp_environment_name(spelling)
        assert not env_store.repository_may_supply(spelling)
    assert sse_limits.sse_limit_bytes() == DEFAULT_LIMIT
    for good, expected in (("1", 1), ("4096", 4096), ("0004096", 4096)):
        monkeypatch.setenv(SETTING, good)
        assert sse_limits.sse_limit_bytes() == expected

    fixed = str(SseLimitSettingError())
    assert SETTING in fixed and str(DEFAULT_LIMIT) in fixed
    for bad in _BAD_VALUES:
        monkeypatch.setenv(SETTING, bad)
        with pytest.raises(SseLimitSettingError) as raised:
            sse_limits.sse_limit_bytes()
        # The same text whatever the value was: it cannot contain it.
        assert str(raised.value) == fixed
        assert raised.value.args == ()

    # At the manager: neither transport factory is called and no HTTP client
    # is built, for either remote transport.
    opened: list[str] = []

    def must_not_open(kind: str) -> Callable[..., Any]:
        def factory(*args: Any, **kwargs: Any) -> Any:
            opened.append(kind)
            raise AssertionError(f"{kind} opened with an unusable limit")

        return factory

    class _NoClients(_Httpx2Shim):
        def AsyncClient(self, **kwargs: Any) -> httpx2.AsyncClient:  # noqa: N802
            opened.append("http client")
            raise AssertionError("an HTTP client was built with an unusable limit")

    monkeypatch.setattr(
        manager_module, "streamable_http_client", must_not_open("streamable")
    )
    monkeypatch.setattr(manager_module, "sse_client", must_not_open("sse"))
    monkeypatch.setattr(manager_module, "httpx2", _NoClients(_Downstream()))
    caplog.set_level(logging.DEBUG)
    for bad in ("0", "unlimited", _SECRET_LOOKING):
        monkeypatch.setenv(SETTING, bad)
        for transport in ("http", "sse"):
            manager = ClientManager()
            config = ResolvedServerConfig(
                name=NAME,
                source="user",
                config=RemoteMcpServerConfig(type=transport, url=URL),
            )
            errors = await asyncio.wait_for(
                manager.connect_server(config, retry=False), WAIT
            )
            assert errors == [f"Failed to connect to {NAME}: {fixed}"]
            # Refused before the connect made anything: no status entry, no
            # client, and nothing startable.
            assert manager.get_all_server_statuses() == []
            assert NAME not in manager._clients
            assert not manager.is_lazy_server(NAME)

            # A server the manager already knows, started as `gateway.invoke`
            # starts one: the refusal is what its status shows, and that is
            # the fixed text, whatever the value was.
            manager.register_lazy_configs([config])
            assert await asyncio.wait_for(manager.ensure_connected(NAME), WAIT) is False
            (status,) = manager.get_all_server_statuses()
            assert status.name == NAME
            assert status.status == ServerStatusEnum.ERROR
            assert status.last_error == fixed
            assert NAME not in manager._clients
    assert opened == []
    assert _SECRET_LOOKING not in caplog.text
    assert "unlimited" not in caplog.text.replace("no unlimited setting", "")


def _reports(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if "SSE event limit:" in record.getMessage()
    ]


async def test_legacy_sse_reports_unsupported(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Each connection reports its enforcement once. The legacy transport
    and a streamable transport without the keyword say ``unsupported`` and
    are given no limit; nothing in the report locates the server."""
    monkeypatch.delenv(SETTING, raising=False)
    caplog.set_level(logging.INFO)
    version = sse_limits.sdk_version()
    assert version != "unknown"
    server = _Downstream()
    server.tools["echo"] = lambda request_id, params: {}

    async def connect(transport: str, factory_name: str, factory: Any) -> Any:
        caplog.clear()
        monkeypatch.setattr(manager_module, factory_name, factory)
        manager = ClientManager()
        config = ResolvedServerConfig(
            name=NAME,
            source="user",
            config=RemoteMcpServerConfig(
                type=transport, url=URL, headers={"X-Marker": HEADER_VALUE}
            ),
        )
        errors = await asyncio.wait_for(
            manager.connect_server(config, retry=False), WAIT
        )
        assert errors == [], errors
        managed = manager._clients[NAME]
        reports = _reports(caplog)
        await asyncio.wait_for(manager.disconnect_all(), WAIT)
        assert "marker" not in " ".join(reports)
        assert "downstream.invalid" not in " ".join(reports)
        return managed, reports

    # Legacy HTTP+SSE: the real `sse_client` has no limit keyword, and the
    # double is given none.
    assert "max_sse_event_size" not in inspect.signature(real_sse_client).parameters
    legacy = _StreamDouble(server)
    legacy_kwargs: list[dict[str, Any]] = []

    def legacy_factory(url: str, **kwargs: Any) -> Any:
        legacy_kwargs.append(kwargs)
        return legacy(url)

    managed, reports = await connect("sse", "sse_client", legacy_factory)
    assert reports == [
        f"[{NAME}] SSE event limit: transport=sse mcp_sdk={version} "
        f"limit_bytes={DEFAULT_LIMIT} enforcement=unsupported"
    ]
    assert managed.sse_event_limit is None
    assert [sorted(k) for k in legacy_kwargs] == [["headers"]]

    # Streamable HTTP on an SDK without the keyword (2.2's shape).
    monkeypatch.setattr(manager_module, "httpx2", _Httpx2Shim(server))
    plain = _StreamDouble(server)

    def sdk22(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        terminate_on_close: bool = True,
    ) -> Any:
        return plain(url)

    monkeypatch.setenv(SETTING, "2048")
    managed, reports = await connect("http", "streamable_http_client", sdk22)
    assert reports == [
        f"[{NAME}] SSE event limit: transport=streamable-http mcp_sdk={version} "
        "limit_bytes=2048 enforcement=unsupported"
    ]
    assert managed.sse_event_limit is None

    # ... and on one with it (2.3's shape): supported, and given the integer.
    given: list[Any] = []

    def sdk23(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        terminate_on_close: bool = True,
        max_sse_event_size: int | None = None,
    ) -> Any:
        given.append(max_sse_event_size)
        return plain(url)

    managed, reports = await connect("http", "streamable_http_client", sdk23)
    assert reports == [
        f"[{NAME}] SSE event limit: transport=streamable-http mcp_sdk={version} "
        "limit_bytes=2048 enforcement=supported"
    ]
    assert managed.sse_event_limit == 2048
    assert given == [2048]

    # The installed SDK's own transport: supported exactly when its signature
    # has the keyword.
    monkeypatch.delenv(SETTING)
    server.release.set()
    managed, reports = await connect(
        "http", "streamable_http_client", real_streamable_http_client
    )
    supported = sse_limits.accepts_limit_keyword(real_streamable_http_client)
    assert reports == [
        f"[{NAME}] SSE event limit: transport=streamable-http mcp_sdk={version} "
        f"limit_bytes={DEFAULT_LIMIT} "
        f"enforcement={'supported' if supported else 'unsupported'}"
    ]
    assert managed.sse_event_limit == (DEFAULT_LIMIT if supported else None)


async def test_below_limit_preserves_content(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Events up to and including the limit arrive whole and unchanged: at
    the exact byte, with multi-byte text, and split across chunks."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    expected: dict[str, str] = {}
    counted: dict[str, int] = {}

    def exact(tool: str, unit: str, chunk: int | None) -> None:
        def reply(request_id: Any, params: dict[str, Any]) -> _Body:
            text = text_filling(request_id, limit, unit)
            expected[tool] = text
            counted[tool] = counted_size(text_result(request_id, text))
            raw = sse_event(text_result(request_id, text))
            return _Body([raw] if chunk is None else chunked(raw, chunk))

        limited.tool(tool, reply)

    exact("ascii_exact", "x", None)
    exact("two_byte_exact", "é", None)
    exact("three_byte_exact", "日", None)
    exact("four_byte_exact", "🎈", None)
    # Seven-byte chunks cut inside multi-byte characters and inside lines.
    exact("split_exact", "日本é🎈", 7)
    exact("one_byte_chunks", "é", 1)
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    managed = await limited.connect()
    assert limited.opened[0]["kwargs"]["max_sse_event_size"] == limit
    assert managed.sse_event_limit == limit

    for tool in sorted(limited.server.tools):
        result = await asyncio.wait_for(limited.call(tool), WAIT)
        if tool == "small":
            assert _text_of(result) == "small result"
            continue
        assert _text_of(result) == expected[tool], tool
        assert counted[tool] == limit, tool
    # Characters are not what is counted: the multi-byte results are well
    # under the limit in characters and exactly at it in bytes.
    assert len(expected["four_byte_exact"]) < limit // 3

    assert managed.status.status == ServerStatusEnum.ONLINE
    assert limited.manager._clients[NAME] is managed
    assert len(limited.opened) == 1 and limited.reconnects == []
    assert managed.pending_requests == {}


def text_result_frame(request_id: Any) -> dict[str, Any]:
    return json.loads(text_result(request_id, "small result"))


@pytest.mark.parametrize(
    ("unit", "chunk"),
    [("x", None), ("é", None), ("日本é🎈", 7), ("x", 1)],
    ids=["one-byte-over", "multibyte", "split-multibyte-chunks", "one-byte-chunks"],
)
async def test_overflow_fails_pending_and_closes_owner(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, unit: str, chunk: int | None
) -> None:
    """One event a single byte over the limit fails every waiting call with
    the typed cause, empties the pending map, takes the connection offline
    and closes it in the task that opened it."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("big", _overflow_tool(limit, unit, chunk))
    limited.tool("hang", _hanging_tool(limited.server))
    managed = await limited.connect()
    owner, reader = managed.transport_owner_task, managed.read_task
    client = limited.shim.clients[0]

    waiting = [limited.call("hang"), limited.call("hang")]
    await _pending(managed, 2)
    oversized = limited.call("big")
    outcomes = await asyncio.wait_for(
        asyncio.gather(*waiting, oversized, return_exceptions=True), WAIT
    )

    assert [type(o) for o in outcomes] == [SseEventLimitExceeded] * 3, outcomes
    assert {o.limit_bytes for o in outcomes} == {limit}
    assert len({id(o) for o in outcomes}) == 3
    for outcome in outcomes:
        assert str(limit) in str(outcome) and SETTING in str(outcome)
        assert "marker" not in str(outcome)
    assert managed.pending_requests == {}
    assert managed.status.pending_request_count == 0
    assert managed.status.status == ServerStatusEnum.OFFLINE

    await limited.settle(managed)
    assert limited.reconnects == []
    assert managed.reconnecting is False
    assert NAME not in limited.manager._reconnect_tasks
    assert reader.done() and not reader.cancelled() and reader.exception() is None
    # The owner left its own stack: same task in and out, no cancellation,
    # and the HTTP client closed with it.
    assert owner.done() and not owner.cancelled() and owner.exception() is None
    opened = limited.opened[0]
    assert opened["entered_in"] is owner and opened["exited_in"] is owner
    assert client.is_closed
    assert NAME not in limited.manager._clients
    status = {s.name: s for s in limited.manager.get_all_server_statuses()}[NAME]
    assert status.status == ServerStatusEnum.LAZY
    assert str(limit) in (status.last_error or "")
    assert status.pending_request_count == 0


async def test_next_call_reconnects_without_replay(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """After an overflow the next call opens a new connection, once the old
    one is fully closed, and the failed call is not sent again. A teardown
    that is cancelled part-way leaves the same result."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("big", _overflow_tool(limit))
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    first = await limited.connect()

    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    # Until the old connection is gone a call is refused; it does not hang
    # and is not sent.
    if limited.manager._clients.get(NAME) is first:
        with pytest.raises(RuntimeError):
            await asyncio.wait_for(limited.call("small"), WAIT)
    await limited.settle(first)
    assert limited.server.calls.count("tools/call:big") == 1
    assert limited.server.calls.count("tools/call:small") == 0

    # What `gateway.invoke` does for a server that is not connected.
    assert limited.manager.is_lazy_server(NAME)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    second = limited.manager._clients[NAME]
    assert second is not first
    # When the second transport was opened, the first had left its stack and
    # its HTTP client was closed.
    assert limited.opened[1]["before"] == [(True, True)]
    assert _text_of(await asyncio.wait_for(limited.call("small"), WAIT)) == (
        "small result"
    )
    assert limited.server.calls.count("initialize") == 2
    assert limited.server.calls.count("tools/call:big") == 1
    assert limited.server.calls.count("tools/call:small") == 1
    assert limited.reconnects == []

    # Cancelled during teardown: the transport's exit is held open, the
    # teardown is cancelled while it waits, and nothing is left behind.
    held = asyncio.Event()
    inner_factory = manager_module.streamable_http_client

    @functools.wraps(inner_factory)
    def slow_to_close(*args: Any, **kwargs: Any) -> Any:
        inner = inner_factory(*args, **kwargs)

        @asynccontextmanager
        async def holding() -> AsyncIterator[Any]:
            async with inner as streams:
                try:
                    yield streams
                finally:
                    await held.wait()

        return holding()

    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)
    monkeypatch.setattr(manager_module, "streamable_http_client", slow_to_close)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    third = limited.manager._clients[NAME]
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    teardowns = [
        task
        for task in limited.manager._background_tasks
        if getattr(task.get_coro(), "__name__", "") == "_close_after_sse_overflow"
    ]
    assert len(teardowns) == 1

    async def closing() -> None:
        while not third.transport_shutdown.is_set():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(closing(), WAIT)
    teardowns[0].cancel()
    await asyncio.wait_for(asyncio.wait(teardowns), WAIT)
    assert teardowns[0].cancelled()
    assert NAME not in limited.manager._clients
    assert third.pending_requests == {}
    assert limited.manager.is_lazy_server(NAME)
    assert limited.reconnects == []
    held.set()
    await asyncio.wait_for(asyncio.wait({third.transport_owner_task}), WAIT)
    assert limited.server.calls.count("tools/call:big") == 2  # one per request


async def test_blob_event_overflow_is_not_truncated_success(limited: _Fixture) -> None:
    """At the default limit an oversized blob fails the call. It is not
    returned shortened, and a blob that fits is returned byte for byte."""
    assert sse_limits.sse_limit_bytes() == DEFAULT_LIMIT
    fits = "QUJD" * (700 * 1024 // 4)
    too_big = "QUJD" * (DEFAULT_LIMIT // 4)  # the data alone is the limit
    assert counted_size(blob_result(1, fits)) < DEFAULT_LIMIT
    assert counted_size(blob_result(1, too_big)) > DEFAULT_LIMIT
    limited.tool(
        "blob_fits",
        lambda request_id, params: _Body(
            chunked(sse_event(blob_result(request_id, fits)), 64 * 1024)
        ),
    )
    limited.tool(
        "blob_too_big",
        lambda request_id, params: _Body(
            chunked(sse_event(blob_result(request_id, too_big)), 64 * 1024)
        ),
    )
    managed = await limited.connect()
    assert limited.opened[0]["kwargs"]["max_sse_event_size"] == DEFAULT_LIMIT

    result = await asyncio.wait_for(limited.call("blob_fits"), WAIT)
    assert result["content"][0]["data"] == fits
    assert result["content"][0]["mimeType"] == "image/png"

    outcome = await asyncio.wait_for(
        asyncio.gather(limited.call("blob_too_big"), return_exceptions=True), WAIT
    )
    assert type(outcome[0]) is SseEventLimitExceeded, outcome
    assert outcome[0].limit_bytes == DEFAULT_LIMIT
    assert "QUJD" not in str(outcome[0])
    await limited.settle(managed)
    assert NAME not in limited.manager._clients
    assert limited.server.calls.count("tools/call:blob_too_big") == 1


def _error_frame(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _sdk_overflow_text(limit: int) -> str:
    return f"SSE stream failed: Server-sent event exceeded the {limit} byte limit."


async def test_nonoverflow_error_keeps_classification(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Only the SDK's overflow report for the configured limit is an
    overflow. Other errors fail their own call and leave the connection up;
    other transport failures are an ordinary disconnect."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    closed = mcp_types.CONNECTION_CLOSED
    near_misses = {
        "other_limit": (closed, _sdk_overflow_text(limit + 1)),
        "other_code": (-32603, _sdk_overflow_text(limit)),
        "longer_text": (closed, _sdk_overflow_text(limit) + " and more"),
        "prefixed_text": (closed, "note: " + _sdk_overflow_text(limit)),
        "no_prefix": (
            closed,
            f"Server-sent event exceeded the {limit} byte limit.",
        ),
        "stream_ended": (closed, "SSE stream ended without a response"),
        "tool_failed": (-32000, "the tool failed"),
    }
    for tool, (code, message) in near_misses.items():
        limited.tool(
            tool,
            lambda request_id, params, c=code, m=message: _error_frame(
                request_id, c, m
            ),
        )
    limited.tool("hang", _hanging_tool(limited.server))
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    managed = await limited.connect()
    bystander = limited.call("hang")
    await _pending(managed, 1)

    for tool, (code, message) in near_misses.items():
        with pytest.raises(DownstreamError) as raised:
            await asyncio.wait_for(limited.call(tool), WAIT)
        # Exactly what any other downstream error gets. That is the server's
        # own message, except where pmcp already shows a fixed phrase for
        # text the installed SDK formats itself (`pmcp.sdk_rejections`): on
        # SDK 2.3 that covers every "SSE stream failed: ..." message.
        usual = manager_module._downstream_error({"code": code, "message": message})
        assert (raised.value.code, raised.value.message) == (
            usual.code,
            usual.message,
        ), tool
        assert raised.value.message in (message, sdk_message_phrase(code)), tool
        assert managed.status.status == ServerStatusEnum.ONLINE, tool
    assert not bystander.done()
    assert _text_of(await asyncio.wait_for(limited.call("small"), WAIT)) == (
        "small result"
    )
    assert limited.manager._clients[NAME] is managed
    assert len(limited.opened) == 1 and limited.reconnects == []
    bystander.cancel()
    await asyncio.wait({bystander})
    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)

    # Transport failures that are not the event-size error for this limit,
    # put on the read stream: the calls get the ordinary disconnect, and a
    # reconnect is scheduled as before.
    event_size = f"Server-sent event exceeded the {limit} byte limit."
    not_overflow: list[tuple[type[_StreamDouble], BaseException]] = [
        (_LimitStreamDouble, httpx2.ReadError("connection reset")),
        (
            _LimitStreamDouble,
            httpx2.SSEError(
                "Expected response with content type 'text/event-stream', "
                "got 'text/html'."
            ),
        ),
        (_LimitStreamDouble, httpx2.SSEError("Server-sent event exceeded a limit.")),
        (
            _LimitStreamDouble,
            ExceptionGroup("transport", [httpx2.ReadError("reset"), ValueError("x")]),
        ),
        # The text, but not httpx2's error.
        (_LimitStreamDouble, RuntimeError(event_size)),
        # httpx2's error for a limit pmcp did not set.
        (
            _LimitStreamDouble,
            httpx2.SSEError(f"Server-sent event exceeded the {limit + 1} byte limit."),
        ),
        (_LimitStreamDouble, httpx2.SSEError(event_size + " More.")),
        # A transport pmcp could not give the limit to: whatever limit the
        # SDK applies there by itself stays an ordinary disconnect.
        (_StreamDouble, httpx2.SSEError(event_size)),
        (_StreamDouble, ExceptionGroup("task group", [httpx2.SSEError(event_size)])),
    ]
    for transport, failure in not_overflow:
        double = transport(limited.server)
        monkeypatch.setattr(manager_module, "streamable_http_client", double)
        limited.reconnects.clear()
        assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
        managed = limited.manager._clients[NAME]
        assert managed.sse_event_limit == (
            limit if transport is _LimitStreamDouble else None
        )
        call = limited.call("hang")
        await _pending(managed, 1)
        await double.read_writer.send(failure)
        outcome = await asyncio.wait_for(
            asyncio.gather(call, return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is ConnectionError, (failure, outcome)
        assert str(outcome[0]) == f"Server {NAME} disconnected"
        assert managed.status.status == ServerStatusEnum.ERROR
        assert managed.status.last_error == "SSE connection closed"
        assert limited.reconnects == [NAME], failure
        assert managed.pending_requests == {}
        await asyncio.wait_for(
            limited.manager.disconnect_server(NAME, force=True), WAIT
        )


async def test_overflow_suppresses_auto_reconnect_only(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An overflow schedules no reconnect, however it reaches the reader: as
    the SDK's frame, as an exception, or inside nested exception groups. A
    stream that simply ends still schedules one."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("big", _overflow_tool(limit))
    limited.tool("hang", _hanging_tool(limited.server))

    # 1. The SDK's frame, through the limit-taking transport.
    managed = await limited.connect()
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    await limited.settle(managed)
    assert limited.reconnects == []
    assert managed.reconnecting is False

    # 2. The event-size error itself on the read stream of a transport that
    # was given the limit: alone, in exception groups, as a cause or context.
    event_size = f"Server-sent event exceeded the {limit} byte limit."
    overflow = httpx2.SSEError(event_size)
    wrapped = RuntimeError("stream failed")
    wrapped.__cause__ = httpx2.SSEError(event_size)
    in_context = RuntimeError("cleanup failed")
    in_context.__context__ = httpx2.SSEError(event_size)
    as_exceptions: list[BaseException] = [
        overflow,
        ExceptionGroup("task group", [overflow]),
        ExceptionGroup(
            "outer",
            [
                ValueError("unrelated"),
                ExceptionGroup("inner", [httpx2.ReadError("reset"), overflow]),
            ],
        ),
        wrapped,
        ExceptionGroup("outer", [in_context]),
    ]
    for failure in as_exceptions:
        double = _LimitStreamDouble(limited.server)
        monkeypatch.setattr(manager_module, "streamable_http_client", double)
        assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
        managed = limited.manager._clients[NAME]
        assert managed.sse_event_limit == limit and double.limits == [limit]
        calls = [limited.call("hang"), limited.call("hang")]
        await _pending(managed, 2)
        await double.read_writer.send(failure)
        outcomes = await asyncio.wait_for(
            asyncio.gather(*calls, return_exceptions=True), WAIT
        )
        assert [type(o) for o in outcomes] == [SseEventLimitExceeded] * 2, failure
        assert {o.limit_bytes for o in outcomes} == {limit}
        assert managed.pending_requests == {}
        await limited.settle(managed)
        assert limited.reconnects == [], failure
        assert NAME not in limited.manager._reconnect_tasks
        assert limited.manager.is_lazy_server(NAME)

    # 3. An ordinary disconnect: the stream ends. Reconnect is scheduled,
    # once, and the calls get the ordinary cause.
    double = _StreamDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    managed = limited.manager._clients[NAME]
    call = limited.call("hang")
    await _pending(managed, 1)
    double.read_writer.close()
    outcome = await asyncio.wait_for(asyncio.gather(call, return_exceptions=True), WAIT)
    assert type(outcome[0]) is ConnectionError
    assert managed.status.status == ServerStatusEnum.ERROR
    assert managed.status.last_error == "SSE connection closed"
    assert limited.reconnects == [NAME]
    assert managed.reconnecting is True
    assert limited.manager._clients[NAME] is managed
    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)

    # 4. During the handshake, in a listing whose failure alone would not
    # fail a connect, and in `tools/list`: the connect fails with the typed
    # cause and leaves nothing half-connected. No reconnect is scheduled.
    limited.reconnects.clear()
    limited._record(_sdk_transport_under_test())
    for listing in ("resources/list", "prompts/list", "tools/list"):
        limited.server.oversized_listing = {listing: limit + 1}
        clients_before = len(limited.shim.clients)
        errors = await asyncio.wait_for(
            limited.manager.connect_server(limited.config, retry=False), WAIT
        )
        assert len(errors) == 1 and str(limit) in errors[0], (listing, errors)
        assert SETTING in errors[0]
        assert NAME not in limited.manager._clients
        assert not limited.manager.is_server_online(NAME)
        assert [c.is_closed for c in limited.shim.clients[clients_before:]] == [True]
        assert limited.reconnects == []
    limited.server.oversized_listing = {}
    await limited.connect()
    assert limited.manager.is_server_online(NAME)


# --- review round 1 ----------------------------------------------------------


def _frame_message(frame: dict[str, Any]) -> SessionMessage:
    return SessionMessage(mcp_types.jsonrpc_message_adapter.validate_python(frame))


def _overflow_report(request_id: Any, limit: int) -> dict[str, Any]:
    """The frame SDK 2.3 puts on the read stream for a response stream that
    passed ``limit``."""
    return _error_frame(
        request_id, mcp_types.CONNECTION_CLOSED, _sdk_overflow_text(limit)
    )


def _status(limited: _Fixture) -> Any:
    status = limited.manager.get_server_status(NAME)
    assert status is not None
    return status


@pytest.mark.parametrize("source", ["manifest", "project", "user", "custom"])
async def test_overflow_leaves_every_source_startable(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """After an overflow the server can be started by the next request for
    it, whatever its config came from, and is not reconnected by itself. A
    manifest server is not put back by an ordinary disconnect, so the
    overflow teardown has to do it."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.config.source = source  # type: ignore[assignment]
    limited.tool("big", _overflow_tool(limit))
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    first = await limited.connect()
    assert not limited.manager.is_lazy_server(NAME)

    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    await limited.settle(first)

    assert limited.manager.is_lazy_server(NAME)
    assert limited.manager._lazy_configs[NAME] is limited.config
    status = _status(limited)
    assert status.status == ServerStatusEnum.LAZY
    assert str(limit) in (status.last_error or "")
    # Nothing reopened it: no reconnect was scheduled, and no start ran.
    await asyncio.sleep(0.05)
    assert limited.reconnects == []
    assert NAME not in limited.manager._reconnect_tasks
    assert len(limited.opened) == 1
    assert limited.server.calls.count("initialize") == 1

    # What `gateway.invoke` does for a tool it does not know: it starts the
    # server only when the manager says it is startable.
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    second = limited.manager._clients[NAME]
    assert second is not first and second.config is limited.config
    assert limited.opened[1]["before"] == [(True, True)]
    assert _text_of(await asyncio.wait_for(limited.call("small"), WAIT)) == (
        "small result"
    )
    assert limited.server.calls.count("initialize") == 2
    assert limited.server.calls.count("tools/call:big") == 1
    assert limited.reconnects == []


def _hold_exit(monkeypatch: pytest.MonkeyPatch, failing: bool = False) -> asyncio.Event:
    """Make each transport opened from now on wait at its exit until the
    returned event is set, and then, if ``failing``, raise from it."""
    released = asyncio.Event()
    inner_factory = manager_module.streamable_http_client

    @functools.wraps(inner_factory)
    def held_at_exit(*args: Any, **kwargs: Any) -> Any:
        inner = inner_factory(*args, **kwargs)

        @asynccontextmanager
        async def holding() -> AsyncIterator[Any]:
            async with inner as streams:
                try:
                    yield streams
                finally:
                    await released.wait()
            if failing:
                raise RuntimeError("the transport's exit failed")

        return holding()

    monkeypatch.setattr(manager_module, "streamable_http_client", held_at_exit)
    return released


async def test_overflow_recovery_is_the_overflows_alone(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the overflow teardown adds for a manifest server, and where it
    stops: a deliberate disconnect still leaves one offline, also when it
    overlaps the overflow's teardown; a config that was replaced while the
    connection was up is not put back; and a teardown that is cancelled, or
    whose transport fails to close, still leaves the server startable."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.config.source = "manifest"
    limited.tool("big", _overflow_tool(limit))
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    sdk_transport = manager_module.streamable_http_client

    # 1. A deliberate disconnect, no overflow: offline, not startable.
    await limited.connect()
    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)
    assert not limited.manager.is_lazy_server(NAME)
    assert _status(limited).status == ServerStatusEnum.OFFLINE

    # 2. A deliberate disconnect that arrives while the overflow teardown is
    # waiting to run: the disconnect is what happens.
    managed = await limited.connect()
    async with limited.manager._lifecycle_lock:
        with pytest.raises(SseEventLimitExceeded):
            await asyncio.wait_for(limited.call("big"), WAIT)
        assert limited.manager._clients[NAME] is managed
        await limited.manager._disconnect_server_locked(NAME, 0)
    await limited.settle(managed)
    await asyncio.sleep(0.05)
    assert not limited.manager.is_lazy_server(NAME)
    assert _status(limited).status == ServerStatusEnum.OFFLINE

    # 3. Replaced: another config was published for the name while the
    # connection was up. The old one is not made startable again.
    managed = await limited.connect()
    replacement = ResolvedServerConfig(
        name=NAME,
        source="manifest",
        config=RemoteMcpServerConfig(type="http", url=URL + "/replacement"),
    )
    limited.manager.publish_config(replacement)
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    await limited.settle(managed)
    assert not limited.manager.is_lazy_server(NAME)
    status = _status(limited)
    assert status.status == ServerStatusEnum.OFFLINE
    assert str(limit) in (status.last_error or "")
    assert limited.reconnects == []
    limited.manager.publish_config(limited.config)

    def teardowns_running() -> list[asyncio.Task[Any]]:
        return [
            task
            for task in limited.manager._background_tasks
            if getattr(task.get_coro(), "__name__", "") == "_close_after_sse_overflow"
        ]

    async def closing(connection: Any) -> None:
        while not connection.transport_shutdown.is_set():
            await asyncio.sleep(0.005)

    # 4. The teardown is cancelled while the transport is closing.
    released = _hold_exit(monkeypatch)
    managed = await limited.connect()
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    teardowns = teardowns_running()
    assert len(teardowns) == 1
    await asyncio.wait_for(closing(managed), WAIT)
    teardowns[0].cancel()
    await asyncio.wait_for(asyncio.wait(teardowns), WAIT)
    assert teardowns[0].cancelled()
    assert NAME not in limited.manager._clients
    assert limited.manager.is_lazy_server(NAME)
    assert limited.manager._lazy_configs[NAME] is limited.config
    released.set()
    await asyncio.wait_for(asyncio.wait({managed.transport_owner_task}), WAIT)

    # 5. A deliberate disconnect that is itself cancelled while it waits for
    # the teardown: it removes the connection and cancels the teardown, and
    # the cancelled teardown does not then put the server back.
    released.clear()
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    managed = limited.manager._clients[NAME]
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    teardowns = teardowns_running()
    assert len(teardowns) == 1
    await asyncio.wait_for(closing(managed), WAIT)
    assert limited.manager._lifecycle_lock.locked()
    disconnect = asyncio.ensure_future(
        limited.manager.disconnect_server(NAME, force=True)
    )
    await asyncio.sleep(0.05)
    assert not disconnect.done() and limited.manager._clients[NAME] is managed
    disconnect.cancel()
    await asyncio.wait_for(asyncio.wait({disconnect, *teardowns}), WAIT)
    assert disconnect.cancelled() and teardowns[0].cancelled()
    assert NAME not in limited.manager._clients
    assert not limited.manager.is_lazy_server(NAME)
    assert _status(limited).status == ServerStatusEnum.OFFLINE
    released.set()
    await asyncio.wait_for(asyncio.wait({managed.transport_owner_task}), WAIT)

    # 6. The transport's exit raises: the connection is not kept, and the
    # server is startable.
    monkeypatch.setattr(manager_module, "streamable_http_client", sdk_transport)
    released = _hold_exit(monkeypatch, failing=True)
    released.set()
    managed = await limited.connect()
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    await limited.settle(managed)
    assert managed.transport_owner_task.exception() is not None
    assert NAME not in limited.manager._clients
    assert limited.manager.is_lazy_server(NAME)
    status = _status(limited)
    assert status.status == ServerStatusEnum.LAZY
    assert str(limit) in (status.last_error or "")
    assert limited.reconnects == []

    monkeypatch.setattr(manager_module, "streamable_http_client", sdk_transport)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    assert _text_of(await asyncio.wait_for(limited.call("small"), WAIT)) == (
        "small result"
    )


async def test_send_waiting_at_overflow_gets_typed_cause(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A call whose request is still waiting to be taken by the transport
    when the overflow happens fails with the typed cause, not with the
    closed stream's error. The streams have no buffer, as the SDK's do not,
    and the write's other end is closed when the transport is left."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("hang", _hanging_tool(limited.server))
    double = _ZeroCapacityDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    managed = await limited.connect()
    assert managed.sse_event_limit == limit

    # The transport takes one more write, the first call, and then none.
    double.take = len(double.calls) + 1
    first = limited.call("hang")
    await _pending(managed, 1)
    (first_id,) = managed.pending_requests

    async def taken() -> None:
        while double.calls.count("tools/call") < 1:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(taken(), WAIT)
    waiting = limited.call("hang")
    await _pending(managed, 2)

    async def parked() -> None:
        while managed.write_stream.statistics().tasks_waiting_send < 1:
            await asyncio.sleep(0.005)

    await asyncio.wait_for(parked(), WAIT)
    waiting_future = list(managed.pending_requests.values())[-1].future

    await double.read_writer.send(_frame_message(_overflow_report(first_id, limit)))
    outcomes = await asyncio.wait_for(
        asyncio.gather(first, waiting, return_exceptions=True), WAIT
    )
    assert [type(o) for o in outcomes] == [SseEventLimitExceeded] * 2, outcomes
    assert {o.limit_bytes for o in outcomes} == {limit}
    # The cause its request was failed with, and nothing of the closed
    # stream's error with it.
    assert type(waiting_future.exception()) is SseEventLimitExceeded
    assert str(outcomes[1]) == str(waiting_future.exception())
    assert outcomes[1].__cause__ is None and outcomes[1].__suppress_context__

    await limited.settle(managed)
    # The write that waited was never taken: nothing was sent after the
    # overflow, and nothing is sent again.
    assert double.calls.count("tools/call") == 1
    assert managed.pending_requests == {}
    assert managed.status.pending_request_count == 0
    assert limited.reconnects == []
    assert limited.manager.is_lazy_server(NAME)

    # A write that fails for any other reason keeps its own error.
    double = _ZeroCapacityDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    managed = limited.manager._clients[NAME]
    await managed.write_stream.aclose()
    outcome = await asyncio.wait_for(
        asyncio.gather(limited.call("hang"), return_exceptions=True), WAIT
    )
    assert type(outcome[0]) is anyio.ClosedResourceError, outcome
    assert managed.sse_overflow_limit is None


class _Refused(Exception):
    """An ordinary connection failure."""


async def test_overflow_and_unusable_setting_are_never_retried(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Neither failure changes by trying again, so neither is tried again:
    not by a connect with its default retry, not by a lazy start, and not by
    the reconnect loop. An ordinary failure is still retried by all three."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    caplog.set_level(logging.DEBUG)
    shim = _AsyncioShim()
    monkeypatch.setattr(manager_module, "asyncio", shim)
    manager = limited.manager
    backoff = set(manager_module.RETRY_DELAYS) | {5.0, 15.0, 30.0}
    attempts: list[str] = []
    real_connect = manager._connect_server

    async def counted(config: Any, *args: Any) -> None:
        attempts.append(config.name)
        await real_connect(config, *args)

    monkeypatch.setattr(manager, "_connect_server", counted)

    def waits() -> list[float]:
        return [delay for delay in shim.slept if delay in backoff]

    def reset() -> None:
        attempts.clear()
        shim.slept.clear()
        caplog.clear()

    def one_attempt(what: str) -> None:
        assert attempts == [NAME], (what, attempts)
        assert "retrying" not in caplog.text, what
        assert NAME not in manager._clients, what
        assert not manager.is_server_online(NAME), what

    # 1. An overflow during the handshake.
    overflow_text = str(SseEventLimitExceeded(limit))
    for listing in ("tools/list", "resources/list"):
        limited.server.oversized_listing = {listing: limit + 1}

        # `connect_server` with its default: retry.
        reset()
        errors = await asyncio.wait_for(manager.connect_server(limited.config), WAIT)
        assert errors == [f"Failed to connect to {NAME}: {overflow_text}"]
        one_attempt(f"connect_server {listing}")
        assert waits() == []

        # A lazy start, as `gateway.invoke` makes one.
        reset()
        manager.register_lazy_configs([limited.config])
        assert await asyncio.wait_for(manager.ensure_connected(NAME), WAIT) is False
        one_attempt(f"ensure_connected {listing}")
        assert waits() == []
        assert _status(limited).status == ServerStatusEnum.ERROR
        assert _status(limited).last_error == overflow_text

        # The reconnect loop: one attempt after its first wait, then it
        # stops instead of waiting for the next.
        reset()
        await asyncio.wait_for(manager._reconnect_loop(NAME, limited.config), WAIT)
        one_attempt(f"reconnect {listing}")
        assert waits() == [5.0]
        assert _status(limited).status == ServerStatusEnum.ERROR
        assert _status(limited).last_error == overflow_text
        assert "reconnect stopped" in caplog.text
    limited.server.oversized_listing = {}

    # 2. A setting that cannot be used, on both remote transports.
    setting_text = str(SseLimitSettingError())
    legacy = ResolvedServerConfig(
        name=NAME, source="user", config=RemoteMcpServerConfig(type="sse", url=URL)
    )
    monkeypatch.setenv(SETTING, "unlimited")
    for config in (limited.config, legacy):
        opened_before = len(limited.opened)
        reset()
        errors = await asyncio.wait_for(manager.connect_server(config), WAIT)
        assert errors == [f"Failed to connect to {NAME}: {setting_text}"]
        one_attempt("connect_server setting")
        assert waits() == []

        reset()
        manager.register_lazy_configs([config])
        assert await asyncio.wait_for(manager.ensure_connected(NAME), WAIT) is False
        one_attempt("ensure_connected setting")
        assert waits() == []
        assert _status(limited).last_error == setting_text

        reset()
        _status(limited).last_error = "SSE connection closed"
        await asyncio.wait_for(manager._reconnect_loop(NAME, config), WAIT)
        one_attempt("reconnect setting")
        assert waits() == [5.0]
        assert _status(limited).status == ServerStatusEnum.ERROR
        assert _status(limited).last_error == setting_text
        assert "reconnect stopped" in caplog.text
        assert len(limited.opened) == opened_before
    manager.publish_config(limited.config)
    monkeypatch.setenv(SETTING, str(limit))

    # 3. Control: an ordinary failure is retried as before, by each path.
    def refusing(
        url: str,
        *,
        http_client: httpx2.AsyncClient | None = None,
        max_sse_event_size: int | None = None,
    ) -> Any:
        @asynccontextmanager
        async def refuse() -> AsyncIterator[Any]:
            raise _Refused()
            yield  # pragma: no cover

        return refuse()

    monkeypatch.setattr(manager_module, "streamable_http_client", refusing)
    retries = manager_module.MAX_CONNECTION_RETRIES
    reset()
    errors = await asyncio.wait_for(manager.connect_server(limited.config), WAIT)
    assert len(errors) == 1
    assert attempts == [NAME] * retries
    assert waits() == manager_module.RETRY_DELAYS[: retries - 1]

    reset()
    manager.register_lazy_configs([limited.config])
    assert await asyncio.wait_for(manager.ensure_connected(NAME), WAIT) is False
    assert attempts == [NAME] * retries

    reset()
    await asyncio.wait_for(manager._reconnect_loop(NAME, limited.config), WAIT)
    assert attempts == [NAME] * (3 * retries)
    assert [delay for delay in waits() if delay >= 5.0] == [5.0, 15.0, 30.0]
    assert "all reconnect attempts failed" in caplog.text
    assert "reconnect stopped" not in caplog.text


async def test_report_is_an_overflow_only_for_a_waiting_request(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The SDK's overflow report is an overflow only as the SDK sends it: on
    a transport that was given the limit, as a JSON-RPC 2.0 error response
    for a request that is waiting, with a code and a message and nothing
    else. The same code and text in any other frame is an ordinary error."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    closed = mcp_types.CONNECTION_CLOSED
    exact = _sdk_overflow_text(limit)

    # 1. With `data`, through the transport under test, for the request
    # that is waiting for it. `0`, `False` and empty values are data too, and
    # so is an explicit `null`: the member was sent, which the SDK's own
    # report never does.
    data_values: dict[str, Any] = {
        "data_null": None,
        "data_object": {"detail": 1},
        "data_text": "more",
        "data_zero": 0,
        "data_false": False,
        "data_empty_list": [],
        "data_empty_text": "",
    }
    for tool, data in data_values.items():
        limited.tool(
            tool,
            lambda request_id, params, d=data: {
                "jsonrpc": "2.0",
                "id": request_id,
                "error": {"code": closed, "message": exact, "data": d},
            },
        )
    limited.tool("hang", _hanging_tool(limited.server))
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    managed = await limited.connect()
    assert managed.sse_event_limit == limit
    bystander = limited.call("hang")
    await _pending(managed, 1)
    for tool, data in data_values.items():
        outcome = await asyncio.wait_for(
            asyncio.gather(limited.call(tool), return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is DownstreamError, (tool, outcome)
        usual = manager_module._downstream_error(
            {"code": closed, "message": exact, "data": data}
        )
        assert (outcome[0].code, outcome[0].message) == (
            usual.code,
            usual.message,
        ), tool
        assert managed.status.status == ServerStatusEnum.ONLINE, tool
        assert managed.sse_overflow_limit is None, tool
    assert not bystander.done()
    assert _text_of(await asyncio.wait_for(limited.call("small"), WAIT)) == (
        "small result"
    )
    assert len(limited.opened) == 1 and limited.reconnects == []
    bystander.cancel()
    await asyncio.wait({bystander})
    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)

    # 2. Frames put on the read stream as they are, which is how the
    # standalone GET stream's frames arrive: the exact code and text, but
    # not as an error response for a waiting request.
    double = _LimitStreamDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    managed = limited.manager._clients[NAME]
    assert managed.sse_event_limit == limit
    call = limited.call("hang")
    await _pending(managed, 1)
    (waiting_id,) = managed.pending_requests
    assert type(waiting_id) is int
    error = {"code": closed, "message": exact}
    not_reports: dict[str, dict[str, Any]] = {
        "an id nothing waits for": {
            "jsonrpc": "2.0",
            "id": waiting_id + 1000,
            "error": error,
        },
        "the id as text": {"jsonrpc": "2.0", "id": str(waiting_id), "error": error},
        "a null id": {"jsonrpc": "2.0", "id": None, "error": error},
        "no id": {"jsonrpc": "2.0", "error": error},
        # Not JSON-RPC 2.0 messages, though each names the waiting request.
        "a float id": {"jsonrpc": "2.0", "id": float(waiting_id), "error": error},
        "another version": {"jsonrpc": "1.0", "id": waiting_id, "error": error},
        "no version": {"id": waiting_id, "error": error},
        "a result as well": {
            "jsonrpc": "2.0",
            "id": waiting_id,
            "error": error,
            "result": {},
        },
        "a request": {
            "jsonrpc": "2.0",
            "id": waiting_id,
            "method": "ping",
            "error": error,
        },
        "a text code": {
            "jsonrpc": "2.0",
            "id": waiting_id,
            "error": {"code": str(closed), "message": exact},
        },
    }
    for what, frame in not_reports.items():
        await double.read_writer.send(_raw(frame))
        # A frame that is read after it: the reader is still reading.
        await double.read_writer.send(
            _raw({"jsonrpc": "2.0", "method": "notifications/message"})
        )
        await asyncio.sleep(0.02)
        assert managed.sse_overflow_limit is None, what
        assert managed.status.status == ServerStatusEnum.ONLINE, what
        assert list(managed.pending_requests) == [waiting_id], what
        assert not call.done(), what
        assert not managed.read_task.done(), what
    assert limited.manager._clients[NAME] is managed
    assert limited.reconnects == []

    # With `data`, for the waiting request: its own ordinary error. As the
    # SDK's model of the frame a peer sent, with `data` given as `null` and
    # as a value, and as a frame whose message does not record which members
    # its error was given.
    null_data, some_data = {**error, "data": None}, {**error, "data": {}}
    not_the_sdks: dict[str, tuple[Callable[..., SessionMessage], Any]] = {
        "null data, as the SDK parses it": (_frame_message, null_data),
        "null data": (_raw, null_data),
        "data": (_raw, some_data),
        "members unknown": (functools.partial(_raw, members=False), error),
    }
    for what, (as_sent, sent_error) in not_the_sdks.items():
        message = as_sent({"jsonrpc": "2.0", "id": waiting_id, "error": sent_error})
        members = sse_limits.sent_error_members(message.message)
        assert members == (None if what == "members unknown" else set(sent_error))
        await double.read_writer.send(message)
        outcome = await asyncio.wait_for(
            asyncio.gather(call, return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is DownstreamError, (what, outcome)
        assert managed.status.status == ServerStatusEnum.ONLINE, what
        assert managed.sse_overflow_limit is None, what
        assert not managed.read_task.done(), what
        call = limited.call("hang")
        await _pending(managed, 1)
        (waiting_id,) = managed.pending_requests

    # 3. The accepted remainder: the exact frame for a waiting request is
    # the report, whoever wrote it. A server that sends it closes its own
    # connection and nothing else. Built here the way SDK 2.3 builds its
    # own: an error given a code and a message, and nothing for `data`.
    built = mcp_types.JSONRPCError(
        jsonrpc="2.0",
        id=waiting_id,
        error=mcp_types.ErrorData(code=closed, message=exact),
    )
    assert sse_limits.sent_error_members(built) == {"code", "message"}
    await double.read_writer.send(SessionMessage(built))
    outcome = await asyncio.wait_for(asyncio.gather(call, return_exceptions=True), WAIT)
    assert type(outcome[0]) is SseEventLimitExceeded, outcome
    await limited.settle(managed)
    assert limited.reconnects == []

    # The same as a peer sends it and the SDK parses it, and as a frame put
    # on the stream as it is.
    for as_sent in (_frame_message, _raw):
        double = _LimitStreamDouble(limited.server)
        monkeypatch.setattr(manager_module, "streamable_http_client", double)
        assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
        managed = limited.manager._clients[NAME]
        call = limited.call("hang")
        await _pending(managed, 1)
        (waiting_id,) = managed.pending_requests
        await double.read_writer.send(as_sent(_overflow_report(waiting_id, limit)))
        outcome = await asyncio.wait_for(
            asyncio.gather(call, return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is SseEventLimitExceeded, (as_sent, outcome)
        await limited.settle(managed)
        assert limited.reconnects == []

    # 4. A transport that was not given the limit: the same frame for a
    # waiting request is an ordinary error there.
    double = _StreamDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
    managed = limited.manager._clients[NAME]
    assert managed.sse_event_limit is None
    call = limited.call("hang")
    await _pending(managed, 1)
    (waiting_id,) = managed.pending_requests
    await double.read_writer.send(_raw(_overflow_report(waiting_id, limit)))
    outcome = await asyncio.wait_for(asyncio.gather(call, return_exceptions=True), WAIT)
    assert type(outcome[0]) is DownstreamError, outcome
    assert managed.status.status == ServerStatusEnum.ONLINE
    assert managed.sse_overflow_limit is None
    assert limited.manager._clients[NAME] is managed


async def test_overflowed_connection_sends_nothing_more(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`_send_request` itself refuses a connection whose reader stopped at an
    overflow, while its transport is still open: the request is not written,
    where it would be carried out and its answer never read."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("hang", _hanging_tool(limited.server))
    double = _LimitStreamDouble(limited.server)
    monkeypatch.setattr(manager_module, "streamable_http_client", double)
    managed = await limited.connect()
    call = limited.call("hang")
    await _pending(managed, 1)
    (waiting_id,) = managed.pending_requests

    # The teardown needs the lifecycle lock, so the transport stays open
    # while it is held here.
    async with limited.manager._lifecycle_lock:
        await double.read_writer.send(
            _frame_message(_overflow_report(waiting_id, limit))
        )
        outcome = await asyncio.wait_for(
            asyncio.gather(call, return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is SseEventLimitExceeded, outcome
        assert limited.manager._clients[NAME] is managed
        assert not managed.transport_owner_task.done()
        assert managed.sse_overflow_limit == limit
        written = list(double.calls)

        with pytest.raises(SseEventLimitExceeded) as raised:
            await asyncio.wait_for(
                limited.manager._send_request(
                    managed,
                    "tools/call",
                    {"name": "hang", "arguments": {}},
                    timeout_ms=1000,
                ),
                WAIT,
            )
        assert raised.value.limit_bytes == limit
        await asyncio.sleep(0.05)
        assert double.calls == written
        assert managed.pending_requests == {}
        assert managed.status.pending_request_count == 0
    await limited.settle(managed)
    assert limited.reconnects == []


async def test_overflow_raised_by_the_read_stream(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The event-size error raised out of the read stream's iteration, not
    handed over as an item, is the same overflow. Anything else raised
    there, and the same error on a transport that was not given the limit,
    is the ordinary disconnect."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.tool("hang", _hanging_tool(limited.server))
    event_size = f"Server-sent event exceeded the {limit} byte limit."
    await limited.connect()
    await asyncio.wait_for(limited.manager.disconnect_server(NAME, force=True), WAIT)

    raised_overflows: list[BaseException] = [
        httpx2.SSEError(event_size),
        ExceptionGroup("task group", [httpx2.SSEError(event_size)]),
    ]
    for failure in raised_overflows:
        double = _LimitStreamDouble(limited.server)
        monkeypatch.setattr(manager_module, "streamable_http_client", double)
        assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
        managed = limited.manager._clients[NAME]
        calls = [limited.call("hang"), limited.call("hang")]
        await _pending(managed, 2)
        await double.read_writer.send(_Raise(failure))
        outcomes = await asyncio.wait_for(
            asyncio.gather(*calls, return_exceptions=True), WAIT
        )
        assert [type(o) for o in outcomes] == [SseEventLimitExceeded] * 2, failure
        assert {o.limit_bytes for o in outcomes} == {limit}
        assert managed.sse_overflow_limit == limit
        await limited.settle(managed)
        assert limited.reconnects == [], failure
        assert limited.manager.is_lazy_server(NAME)
        assert str(limit) in (_status(limited).last_error or "")

    ordinary: list[tuple[type[_StreamDouble], BaseException]] = [
        (_LimitStreamDouble, httpx2.ReadError("connection reset")),
        (
            _LimitStreamDouble,
            httpx2.SSEError(f"Server-sent event exceeded the {limit + 1} byte limit."),
        ),
        (_StreamDouble, httpx2.SSEError(event_size)),
    ]
    for transport, failure in ordinary:
        double = transport(limited.server)
        monkeypatch.setattr(manager_module, "streamable_http_client", double)
        limited.reconnects.clear()
        assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT)
        managed = limited.manager._clients[NAME]
        call = limited.call("hang")
        await _pending(managed, 1)
        await double.read_writer.send(_Raise(failure))
        outcome = await asyncio.wait_for(
            asyncio.gather(call, return_exceptions=True), WAIT
        )
        assert type(outcome[0]) is ConnectionError, (failure, outcome)
        assert managed.sse_overflow_limit is None
        assert managed.status.status == ServerStatusEnum.ERROR
        assert managed.status.last_error == "SSE connection closed"
        assert limited.reconnects == [NAME], failure
        await asyncio.wait_for(
            limited.manager.disconnect_server(NAME, force=True), WAIT
        )


async def test_limit_is_read_once_per_connection(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """One reading of the setting serves a connection: the number given to
    the transport, the number an overflow is recognised by and the number in
    the report are the same, even if the setting changes in between."""
    caplog.set_level(logging.INFO)
    readings = iter([4096, 8192, 16384, 32768])
    read: list[int] = []

    def reading() -> int:
        read.append(next(readings))
        return read[-1]

    monkeypatch.setattr(manager_module, "sse_limit_bytes", reading)
    monkeypatch.setattr(sse_limits, "sse_limit_bytes", reading)
    limited.tool("big", _overflow_tool(4096))
    managed = await limited.connect()
    assert read == [4096]
    assert limited.opened[0]["kwargs"]["max_sse_event_size"] == 4096
    assert managed.sse_event_limit == 4096
    assert [report.split("limit_bytes=")[1] for report in _reports(caplog)] == [
        "4096 enforcement=supported"
    ]
    # ... so the transport's own report of that limit is recognised.
    with pytest.raises(SseEventLimitExceeded) as raised:
        await asyncio.wait_for(limited.call("big"), WAIT)
    assert raised.value.limit_bytes == 4096
    await limited.settle(managed)


# --- review round 2 ----------------------------------------------------------


def _overflow_teardowns(limited: _Fixture) -> list[asyncio.Task[Any]]:
    return [
        task
        for task in limited.manager._background_tasks
        if getattr(task.get_coro(), "__name__", "") == "_close_after_sse_overflow"
    ]


async def _closing(connection: Any) -> None:
    """Wait until a connection's teardown has asked its transport to close."""
    await asyncio.wait_for(connection.transport_shutdown.wait(), WAIT)


_SOURCES = ["manifest", "project", "user", "custom"]


@pytest.mark.parametrize("source", _SOURCES)
async def test_withdrawn_server_is_not_restarted_after_overflow(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A server that is disconnected and withdrawn while its overflow
    teardown is closing the transport stays withdrawn, whatever its config
    came from: the teardown, cancelled by that disconnect, finds the
    connection already removed and registers nothing, so the next request
    for the server does not start it."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.config.source = source  # type: ignore[assignment]
    limited.tool("big", _overflow_tool(limit))
    released = _hold_exit(monkeypatch)
    managed = await limited.connect()
    try:
        with pytest.raises(SseEventLimitExceeded):
            await asyncio.wait_for(limited.call("big"), WAIT)
        await _closing(managed)
        (teardown,) = _overflow_teardowns(limited)
        assert limited.manager._lifecycle_lock.locked()
        waiting = asyncio.Event()

        async def disconnect_and_withdraw() -> None:
            # What a removal does: disconnect, then withdraw the on-demand
            # registration, also when the disconnect itself is cancelled.
            waiting.set()
            try:
                await limited.manager.disconnect_server(NAME, force=True)
            finally:
                limited.manager.drop_lazy_config(NAME)

        disconnect = asyncio.ensure_future(disconnect_and_withdraw())
        await asyncio.wait_for(waiting.wait(), WAIT)
        await asyncio.sleep(0.05)
        assert not disconnect.done() and limited.manager._clients[NAME] is managed
        disconnect.cancel()
        await asyncio.wait_for(asyncio.wait({disconnect, teardown}), WAIT)
        assert disconnect.cancelled() and teardown.cancelled()

        assert NAME not in limited.manager._clients
        assert not limited.manager.is_lazy_server(NAME)
        assert NAME not in limited.manager._lazy_configs
        # The next request for it. A server from a config file is not known
        # to the manager at all once it is withdrawn; a manifest server is
        # known and offline. Neither is started.
        try:
            started = await asyncio.wait_for(
                limited.manager.ensure_connected(NAME), WAIT
            )
        except ValueError:
            assert source != "manifest"
            assert limited.manager.get_server_status(NAME) is None
            started = False
        assert started is False
        assert NAME not in limited.manager._clients
        assert len(limited.opened) == 1
        assert limited.server.calls.count("initialize") == 1
        assert limited.reconnects == []
        assert not limited.manager._lifecycle_lock.locked()
    finally:
        released.set()
        await asyncio.wait_for(asyncio.wait({managed.transport_owner_task}), WAIT)


@pytest.mark.parametrize("source", _SOURCES)
async def test_overflow_does_not_put_back_a_replaced_config(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, source: str
) -> None:
    """A config that was replaced while its connection was up is not made
    startable again by the overflow teardown, whatever it came from: not by
    the bookkeeping an ordinary disconnect does for a config file's server,
    and not by what the teardown adds for a manifest server. Also when the
    teardown is cancelled."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.config.source = source  # type: ignore[assignment]
    limited.tool("big", _overflow_tool(limit))
    replacement = ResolvedServerConfig(
        name=NAME,
        source=source,  # type: ignore[arg-type]
        config=RemoteMcpServerConfig(type="http", url=URL + "/replacement"),
    )

    def replaced_and_not_startable() -> None:
        assert NAME not in limited.manager._clients
        assert limited.manager._lazy_configs.get(NAME) is not limited.config
        assert NAME not in limited.manager._lazy_configs
        assert not limited.manager.is_lazy_server(NAME)
        status = _status(limited)
        assert status.status == ServerStatusEnum.OFFLINE
        assert str(limit) in (status.last_error or "")
        assert limited.reconnects == []

    # The teardown runs to its end.
    managed = await limited.connect()
    limited.manager.publish_config(replacement)
    with pytest.raises(SseEventLimitExceeded):
        await asyncio.wait_for(limited.call("big"), WAIT)
    await limited.settle(managed)
    replaced_and_not_startable()
    assert await asyncio.wait_for(limited.manager.ensure_connected(NAME), WAIT) is False
    assert len(limited.opened) == 1

    # The teardown is cancelled while the transport is closing.
    limited.manager.publish_config(limited.config)
    released = _hold_exit(monkeypatch)
    managed = await limited.connect()
    limited.manager.publish_config(replacement)
    try:
        with pytest.raises(SseEventLimitExceeded):
            await asyncio.wait_for(limited.call("big"), WAIT)
        await _closing(managed)
        (teardown,) = _overflow_teardowns(limited)
        teardown.cancel()
        await asyncio.wait_for(asyncio.wait({teardown}), WAIT)
        assert teardown.cancelled()
        replaced_and_not_startable()
    finally:
        released.set()
        await asyncio.wait_for(asyncio.wait({managed.transport_owner_task}), WAIT)


@pytest.mark.parametrize("source", _SOURCES)
@pytest.mark.parametrize("now", ["removed", "replaced"])
async def test_overflow_teardown_leaves_a_name_it_no_longer_owns(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, source: str, now: str
) -> None:
    """A teardown that finishes after the name's client stopped being its
    connection writes nothing under the name: no on-demand registration, no
    status, no error text, and it does not remove the connection that took
    the name."""
    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    limited.config.source = source  # type: ignore[assignment]
    limited.tool("big", _overflow_tool(limit))
    released = _hold_exit(monkeypatch)
    managed = await limited.connect()
    manager = limited.manager
    try:
        with pytest.raises(SseEventLimitExceeded):
            await asyncio.wait_for(limited.call("big"), WAIT)
        await _closing(managed)
        (teardown,) = _overflow_teardowns(limited)

        # Something else decided what the name is while the transport closed.
        theirs = manager_module.ServerStatus(
            name=NAME, status=ServerStatusEnum.OFFLINE, tool_count=0
        )
        manager._servers[NAME] = theirs
        successor = copy.copy(managed)
        if now == "removed":
            del manager._clients[NAME]
        else:
            manager._clients[NAME] = successor
        revision = manager._revision_id

        released.set()
        await asyncio.wait_for(asyncio.wait({teardown}), WAIT)
        assert teardown.exception() is None

        assert manager._clients.get(NAME) is (successor if now == "replaced" else None)
        assert NAME not in manager._lazy_configs
        assert manager._servers[NAME] is theirs
        assert theirs.status == ServerStatusEnum.OFFLINE and theirs.last_error is None
        assert manager._revision_id == revision
        assert limited.reconnects == []
    finally:
        released.set()
        manager._clients.pop(NAME, None)
        await asyncio.wait_for(asyncio.wait({managed.transport_owner_task}), WAIT)


class _Events:
    """A catalog event sink that records what it was told."""

    def __init__(self) -> None:
        self.noted: list[str] = []

    def note_tools_changed(self) -> None:
        self.noted.append("tools")

    def note_resources_changed(self) -> None:
        self.noted.append("resources")

    def note_prompts_changed(self) -> None:
        self.noted.append("prompts")

    async def flush(self) -> None:
        return None


def _indexed(limited: _Fixture) -> dict[str, list[str]]:
    """What the catalog holds for the server, by kind."""
    manager = limited.manager
    return {
        "tools": [t.tool_id for t in manager.get_all_tools() if t.server_name == NAME],
        "resources": [
            r.resource_id for r in manager.get_all_resources() if r.server_name == NAME
        ],
        "prompts": [
            p.prompt_id for p in manager.get_all_prompts() if p.server_name == NAME
        ],
    }


_NOTHING: dict[str, list[str]] = {"tools": [], "resources": [], "prompts": []}


def _serve_all_three_kinds(limited: _Fixture) -> None:
    limited.tool("small", lambda request_id, params: text_result_frame(request_id))
    limited.server.listings = {
        "resources": [{"uri": "file:///limit-fixture.txt", "name": "fixture"}],
        "prompts": [{"name": "fixture-prompt"}],
    }


@pytest.mark.parametrize("overflowing", ["resources/list", "prompts/list"])
async def test_handshake_overflow_indexes_and_publishes_nothing(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch, overflowing: str
) -> None:
    """An oversized answer to `resources/list` or `prompts/list` during the
    handshake, after the other listings were answered, leaves nothing of the
    server in the catalog and publishes no catalog event. So the next
    `gateway.invoke` for one of its tools does not find a tool of a server
    that is not connected: it starts the server, and succeeds once the
    listing fits."""
    from pmcp.policy.policy import PolicyManager
    from pmcp.tools.handlers import GatewayTools

    limit = 4096
    monkeypatch.setenv(SETTING, str(limit))
    _serve_all_three_kinds(limited)
    manager = limited.manager
    events = _Events()
    monkeypatch.setattr(manager, "_catalog_events", events)

    # The oversized listing is answered last: the other two are read first.
    others_read = asyncio.Event()
    limited.server.oversized_after = others_read
    read: set[str] = set()
    fetch_pages = manager._fetch_listing_pages

    async def fetch_and_note(managed: Any, kind: str) -> Any:
        try:
            return await fetch_pages(managed, kind)
        finally:
            read.add(f"{kind}/list")
            if read >= {"tools/list", "resources/list", "prompts/list"} - {overflowing}:
                others_read.set()

    monkeypatch.setattr(manager, "_fetch_listing_pages", fetch_and_note)
    limited.server.oversized_listing = {overflowing: limit + 1}
    overflow_text = str(SseEventLimitExceeded(limit))

    # A connect.
    errors = await asyncio.wait_for(
        manager.connect_server(limited.config, retry=False), WAIT
    )
    assert errors == [f"Failed to connect to {NAME}: {overflow_text}"]
    assert read == {"tools/list", "resources/list", "prompts/list"}
    assert _indexed(limited) == _NOTHING
    assert events.noted == []
    assert NAME not in manager._clients and not manager.is_server_online(NAME)

    # `gateway.invoke` for a server that is startable on demand.
    tools = GatewayTools(client_manager=manager, policy_manager=PolicyManager())
    manager.register_lazy_configs([limited.config])
    read.clear()
    others_read.clear()
    refused = await asyncio.wait_for(
        tools.invoke({"tool_id": f"{NAME}::small", "arguments": {}}), WAIT
    )
    assert refused.ok is False
    assert _indexed(limited) == _NOTHING
    assert events.noted == []
    assert manager.is_lazy_server(NAME)
    assert _status(limited).status == ServerStatusEnum.ERROR
    assert _status(limited).last_error == overflow_text
    assert limited.server.calls.count("tools/call:small") == 0

    # The listing fits now: the same invoke starts the server and is served.
    limited.server.oversized_listing = {}
    starts = limited.server.calls.count("initialize")
    served = await asyncio.wait_for(
        tools.invoke({"tool_id": f"{NAME}::small", "arguments": {}}), WAIT
    )
    assert served.ok is True, served.errors
    assert limited.server.calls.count("initialize") == starts + 1
    assert limited.server.calls.count("tools/call:small") == 1
    assert manager.is_server_online(NAME)
    assert _indexed(limited) == {
        "tools": [f"{NAME}::small"],
        "resources": [f"{NAME}::file:///limit-fixture.txt"],
        "prompts": [f"{NAME}::fixture-prompt"],
    }
    assert limited.reconnects == []


async def test_failed_handshake_leaves_nothing_indexed(
    limited: _Fixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A handshake that fails, or is cancelled, after part of the server's
    catalog was indexed takes that part out again with the client."""
    _serve_all_three_kinds(limited)
    manager = limited.manager
    events = _Events()
    monkeypatch.setattr(manager, "_catalog_events", events)

    # Fails: the last of the three kinds cannot be indexed.
    def unindexable(*args: Any, **kwargs: Any) -> int:
        assert _indexed(limited)["tools"] and _indexed(limited)["resources"]
        raise _Refused()

    with monkeypatch.context() as patched:
        patched.setattr(manager, "_index_prompts", unindexable)
        errors = await asyncio.wait_for(
            manager.connect_server(limited.config, retry=False), WAIT
        )
    assert len(errors) == 1, errors
    assert _indexed(limited) == _NOTHING
    assert NAME not in manager._clients
    # What was published as added was published as removed.
    assert sorted(events.noted) == ["resources", "resources", "tools", "tools"]

    # Cancelled: after everything was indexed, before the connect returned.
    events.noted.clear()
    indexed = asyncio.Event()
    index_capabilities = manager._index_capabilities

    async def index_and_wait(managed: Any) -> Any:
        await index_capabilities(managed)
        indexed.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patched:
        patched.setattr(manager, "_index_capabilities", index_and_wait)
        connect = asyncio.ensure_future(
            manager.connect_server(limited.config, retry=False)
        )
        await asyncio.wait_for(indexed.wait(), WAIT)
        assert all(_indexed(limited).values())
        connect.cancel()
        await asyncio.wait_for(asyncio.wait({connect}), WAIT)
    assert connect.cancelled()
    assert _indexed(limited) == _NOTHING
    assert NAME not in manager._clients
    assert sorted(events.noted) == sorted(["tools", "resources", "prompts"] * 2)

    # By identity: a failed handshake whose connection is no longer the
    # name's client leaves the catalog under the name to the one that is.
    successors: list[Any] = []

    def taken_over(*args: Any, **kwargs: Any) -> int:
        successors.append(copy.copy(manager._clients[NAME]))
        manager._clients[NAME] = successors[0]
        raise _Refused()

    with monkeypatch.context() as patched:
        patched.setattr(manager, "_index_prompts", taken_over)
        errors = await asyncio.wait_for(
            manager.connect_server(limited.config, retry=False), WAIT
        )
    assert len(errors) == 1, errors
    assert manager._clients.pop(NAME) is successors[0]
    assert _indexed(limited)["tools"] and _indexed(limited)["resources"]

    successors.clear()
    indexed.clear()

    async def index_and_be_taken_over(managed: Any) -> Any:
        await index_capabilities(managed)
        successors.append(copy.copy(managed))
        manager._clients[NAME] = successors[0]
        indexed.set()
        await asyncio.Event().wait()

    with monkeypatch.context() as patched:
        patched.setattr(manager, "_index_capabilities", index_and_be_taken_over)
        connect = asyncio.ensure_future(
            manager.connect_server(limited.config, retry=False)
        )
        await asyncio.wait_for(indexed.wait(), WAIT)
        connect.cancel()
        await asyncio.wait_for(asyncio.wait({connect}), WAIT)
    assert connect.cancelled()
    assert manager._clients.pop(NAME) is successors[0]
    assert all(_indexed(limited).values())

    # And a handshake that succeeds keeps what it indexed.
    await limited.connect()
    assert all(_indexed(limited).values())
