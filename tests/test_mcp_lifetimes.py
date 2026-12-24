"""HTTP call lifetimes (EC-REPAIR-1, Consiliency/pmcp#491).

`--request-timeout` used to hard-cap every POST on the streamable-HTTP
transport, so a healthy `tools/call` was cut at 60 seconds with a truncated
stream and its downstream work left running. The contract pinned here:

* `--request-timeout` bounds the body read and the time until a request
  *starts being served*: a pmcp handler has begun, or the first response byte
  has been sent. The second arm matters where nothing reaches the wire before
  the result (a 2026-07-28 request that answers in plain JSON).
* A request that started gets an HTTP-layer absolute cap: the larger of
  `PMCP_REQUEST_CEILING_MS` and `--request-timeout`, plus
  `HTTP_CAP_MARGIN_S` so the manager's own ceiling error is delivered first.
  `subscriptions/listen` stays exempt.
* When the cap fires the handler is cancelled where it runs and the request
  is answered once, with a JSON-RPC error, on the stream that is still open.
  Only a handler that does not stop is cut at the socket, after
  `HTTP_CUT_GRACE_S`.

Timing rule (`tests/_timing.py`): every `timeout=` below is a hang guard. The
assertions are outcomes; the only clock comparisons are lower bounds on a real
sleep.
"""

from __future__ import annotations

import asyncio
import contextlib
import contextvars
import gc
import json
import logging
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import anyio
import httpx
import pytest
import uvicorn
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server import Server
from mcp.server.context import ServerRequestContext
from mcp.shared.exceptions import MCPError
from mcp.shared.inbound import (
    MCP_METHOD_HEADER,
    MCP_NAME_HEADER,
    MCP_PROTOCOL_VERSION_HEADER,
)
from mcp.types import (
    CLIENT_CAPABILITIES_META_KEY,
    INTERNAL_ERROR,
    PROTOCOL_VERSION_META_KEY,
    REQUEST_TIMEOUT,
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)
from mcp.types.version import LATEST_MODERN_VERSION
from sse_starlette.sse import AppStatus

from pmcp.client import manager as client_manager
from pmcp.client.manager import ClientManager, ManagedClient
from pmcp.server import GatewayServer, _described_errors
from pmcp.transport import http as http_transport
from pmcp.transport import lifetimes
from pmcp.transport.http import create_http_app
from pmcp.types import (
    LocalMcpServerConfig,
    ResolvedServerConfig,
    RiskHint,
    ServerStatus,
    ServerStatusEnum,
    ToolInfo,
)
from tests._timing import eventually

#: Hang guard for every wait in this module; never an assertion.
_HANG_GUARD_S = 30.0

#: `--request-timeout` for the tests: short, so "outlived it" is a real sleep
#: of a few multiples rather than a minute.
_REQUEST_TIMEOUT_S = 0.3

ToolBody = Callable[[dict[str, Any]], Awaitable[str]]


class _Probe:
    """What one tool body saw: how often it ran, and how each run ended."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.calls = 0
        self.completed = 0
        self.cancelled = 0

    async def wait_for_release(self, arguments: dict[str, Any]) -> str:
        """A tool that runs until the test releases it."""
        self.calls += 1
        self.entered.set()
        try:
            await self.release.wait()
        except BaseException:
            self.cancelled += 1
            raise
        self.completed += 1
        return "released"


def _tool_server(
    tools: dict[str, ToolBody],
    *,
    before_call: Callable[[], Awaitable[None]] | None = None,
) -> Server:
    """A real SDK server whose handlers are wrapped as `GatewayServer` wraps
    its own (`_create_server`): the wrapper is where a handler joins its HTTP
    request's lifetime.

    ``before_call`` runs after the SDK dispatched a ``tools/call`` and before
    pmcp's handler begins: the window in which a request can end, or reach
    its deadline, with its handler still to come."""

    async def list_tools(
        ctx: ServerRequestContext[Any, Any], params: PaginatedRequestParams | None
    ) -> ListToolsResult:
        return ListToolsResult(
            tools=[
                Tool(name=name, input_schema={"type": "object"})
                for name in sorted(tools)
            ]
        )

    async def call_tool(
        ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams
    ) -> CallToolResult:
        text = await tools[params.name](params.arguments or {})
        return CallToolResult(content=[TextContent(type="text", text=text)])

    on_call_tool = _described_errors(call_tool)
    if before_call is not None:
        pmcp_handler = on_call_tool

        async def on_call_tool(
            ctx: ServerRequestContext[Any, Any], params: CallToolRequestParams
        ) -> CallToolResult:
            await before_call()
            return await pmcp_handler(ctx, params)

    return Server(
        "lifetimes",
        on_list_tools=_described_errors(list_tools),
        on_call_tool=on_call_tool,
    )


def _alloc_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextlib.asynccontextmanager
async def _served(
    server: Server, *, request_timeout: float = _REQUEST_TIMEOUT_S
) -> AsyncIterator[str]:
    """Serve `create_http_app(server)` on a spare loopback port; yield its
    `/mcp` URL."""
    app = create_http_app(server, request_timeout=request_timeout)  # type: ignore[arg-type]
    port = _alloc_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="on",
        # A test may leave a request in flight on purpose; never wait on it.
        timeout_graceful_shutdown=1,
    )
    uv_server = uvicorn.Server(config)
    task = asyncio.create_task(uv_server.serve())
    try:
        await eventually(
            lambda: uv_server.started,
            timeout=_HANG_GUARD_S,
            interval=0.02,
            message="lifetimes app never started",
        )
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        uv_server.should_exit = True
        await asyncio.wait_for(task, _HANG_GUARD_S)
        # sse_starlette latches this process-wide when a uvicorn server
        # exits; every later SSE stream in the process would end at once.
        AppStatus.should_exit = False


@contextlib.asynccontextmanager
async def _sdk_session(url: str) -> AsyncIterator[ClientSession]:
    """The MCP SDK's own streamable-HTTP client: the handshake-era wire."""
    async with streamable_http_client(url) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), _HANG_GUARD_S)
            yield session


def _text(result: CallToolResult) -> str:
    block = result.content[0]
    assert isinstance(block, TextContent), block
    return block.text


def _modern_call(
    name: str, *, request_id: int = 1
) -> tuple[dict[str, str], dict[str, Any]]:
    """A 2026-07-28 `tools/call` POST: headers and body."""
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
        MCP_PROTOCOL_VERSION_HEADER: LATEST_MODERN_VERSION,
        MCP_METHOD_HEADER: "tools/call",
        MCP_NAME_HEADER: name,
    }
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {
            "name": name,
            "_meta": {
                PROTOCOL_VERSION_META_KEY: LATEST_MODERN_VERSION,
                CLIENT_CAPABILITIES_META_KEY: {},
            },
        },
    }
    return headers, body


def _decode(response: httpx.Response) -> dict[str, Any]:
    """The JSON-RPC message of a response, plain JSON or one SSE frame."""
    if "text/event-stream" in response.headers.get("content-type", ""):
        frames = [
            line[len("data:") :].strip()
            for line in response.text.splitlines()
            if line.startswith("data:")
        ]
        assert frames, response.text
        return json.loads(frames[-1])
    return response.json()


@pytest.fixture
def short_cap(monkeypatch: pytest.MonkeyPatch) -> float:
    """An HTTP cap that fires within a second: the ceiling is 400 ms (above
    `--request-timeout`, so the ceiling is the larger of the two), the margin
    100 ms. Returns the ceiling in seconds."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "400")
    monkeypatch.setattr(lifetimes, "HTTP_CAP_MARGIN_S", 0.1)
    monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 5.0)
    return 0.4


@pytest.fixture
def created(monkeypatch: pytest.MonkeyPatch) -> list[lifetimes.RequestLifetime]:
    """Every `RequestLifetime` the transport creates, in order."""
    made: list[lifetimes.RequestLifetime] = []
    real = lifetimes.RequestLifetime

    def recording(*args: Any, **kwargs: Any) -> lifetimes.RequestLifetime:
        lifetime = real(*args, **kwargs)
        made.append(lifetime)
        return lifetime

    monkeypatch.setattr(http_transport, "RequestLifetime", recording)
    return made


def _transport_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """The warnings the HTTP transport logged, as their templates."""
    return [
        str(record.msg)
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name in ("pmcp.transport.http", "pmcp.transport.lifetimes")
    ]


_LEGACY_HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


async def _raw_legacy_session(client: httpx.AsyncClient, url: str) -> dict[str, str]:
    """Open a 2025-11-25 session by hand; return the headers its requests
    carry. For tests that need the HTTP response itself, which the SDK's
    client does not expose."""
    opened = await client.post(
        url,
        headers=_LEGACY_HEADERS,
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "lifetimes", "version": "0"},
            },
        },
    )
    assert opened.status_code == 200, opened.text
    session = {
        **_LEGACY_HEADERS,
        "Mcp-Session-Id": opened.headers["mcp-session-id"],
        MCP_PROTOCOL_VERSION_HEADER: "2025-11-25",
    }
    ready = await client.post(
        url,
        headers=session,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert ready.status_code == 202, ready.text
    return session


def _legacy_call(name: str, request_id: int) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "tools/call",
        "params": {"name": name, "arguments": {}},
    }


# ---------------------------------------------------------------------------
# The cap is the larger of the two settings, compared in one unit
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ceiling_ms", "request_timeout_s", "expected_s"),
    [
        (None, 60, 600.0),  # the defaults: 10 minutes against 60 seconds
        ("120000", 60, 120.0),  # a lowered ceiling still above the timeout
        ("600000", 900, 900.0),  # the #491 workaround: a raised timeout wins
        ("1000", 60, 60.0),  # a ceiling below the timeout never shortens it
        ("not-a-number", 60, 600.0),  # the manager helper's own fallback
    ],
)
def test_the_cap_is_the_larger_setting_in_seconds(
    monkeypatch: pytest.MonkeyPatch,
    ceiling_ms: str | None,
    request_timeout_s: int,
    expected_s: float,
) -> None:
    """`PMCP_REQUEST_CEILING_MS` is milliseconds and `--request-timeout`
    seconds: the cap is their maximum in seconds, so raising
    `--request-timeout` never shortens a request that completes today."""
    if ceiling_ms is None:
        monkeypatch.delenv("PMCP_REQUEST_CEILING_MS", raising=False)
    else:
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", ceiling_ms)
    assert lifetimes.http_request_cap_s(request_timeout_s) == expected_s


def test_an_invalid_ceiling_is_reported_once_not_once_per_request(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """The HTTP transport reads the ceiling for every request. A value it
    cannot use is reported when first seen, not on every request (a log
    line per request is a log anyone who can send requests can fill)."""
    monkeypatch.setattr(client_manager, "_ceiling_warned_for", None)
    with caplog.at_level(logging.WARNING, logger="pmcp.client.manager"):
        for bad in ("soon", "soon", "soon", "-5", "-5"):
            monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", bad)
            assert lifetimes.http_request_cap_s(60) == 600.0
    reported = [
        record.getMessage()
        for record in caplog.records
        if "PMCP_REQUEST_CEILING_MS" in record.getMessage()
    ]
    assert len(reported) == 2, reported
    assert "not an integer" in reported[0] and "must be positive" in reported[1]


def test_the_cap_reads_the_manager_ceiling_helper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One helper decides both ceilings, so they cannot drift apart."""
    monkeypatch.setattr(client_manager, "_request_ceiling_ms", lambda: 42_000)
    assert lifetimes.http_request_cap_s(1) == 42.0


# ---------------------------------------------------------------------------
# A healthy call outlives --request-timeout (the #491 regression)
# ---------------------------------------------------------------------------


async def test_a_legacy_sdk_call_outlives_the_request_timeout() -> None:
    """The #491 report, over the SDK's own client: a `tools/call` still
    running after `--request-timeout` returns its result, exactly once, and a
    request made meanwhile on the same session is answered meanwhile."""
    probe = _Probe()
    server = _tool_server({"slow": probe.wait_for_release})
    async with _served(server) as url, _sdk_session(url) as session:
        call = asyncio.create_task(session.call_tool("slow", {}))
        await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
        # Several request timeouts pass with the call in flight.
        await asyncio.sleep(_REQUEST_TIMEOUT_S * 4)
        assert not call.done(), call
        listed = await asyncio.wait_for(session.list_tools(), _HANG_GUARD_S)
        assert [tool.name for tool in listed.tools] == ["slow"]
        assert not call.done(), call
        probe.release.set()
        result = await asyncio.wait_for(call, _HANG_GUARD_S)
    assert _text(result) == "released"
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 1, 0)


async def test_a_modern_call_that_answers_in_json_outlives_the_request_timeout() -> (
    None
):
    """A 2026-07-28 request sends nothing before its result when the handler
    is silent (the SDK defers its SSE commit for 15 seconds, then answers in
    plain JSON). "Started" therefore cannot mean "bytes were sent": the
    handler running is what starts the request, and the call returns 200
    with its result after `--request-timeout` has passed."""
    probe = _Probe()
    server = _tool_server({"slow": probe.wait_for_release})
    headers, body = _modern_call("slow")
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        call = asyncio.create_task(client.post(url, headers=headers, json=body))
        await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
        await asyncio.sleep(_REQUEST_TIMEOUT_S * 4)
        assert not call.done(), call
        probe.release.set()
        response = await asyncio.wait_for(call, _HANG_GUARD_S)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    message = response.json()
    assert message["result"]["content"][0]["text"] == "released", message
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 1, 0)


async def test_a_gateway_local_tool_outlives_the_request_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A gateway-local tool: `gateway.health` through the real
    `GatewayServer` handler (policy gate, schema gate, error wrapper), with a
    body that runs past `--request-timeout`. No downstream server is
    involved, so nothing but the HTTP layer bounds it."""
    probe = _Probe()
    gateway = GatewayServer()
    gateway._create_server()
    assert gateway._server is not None

    async def slow_health() -> dict[str, Any]:
        return {"ok": True, "marker": await probe.wait_for_release({})}

    monkeypatch.setattr(gateway._gateway_tools, "health", slow_health)
    async with _served(gateway._server) as url, _sdk_session(url) as session:
        call = asyncio.create_task(session.call_tool("gateway.health", {}))
        await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
        await asyncio.sleep(_REQUEST_TIMEOUT_S * 4)
        assert not call.done(), call
        probe.release.set()
        result = await asyncio.wait_for(call, _HANG_GUARD_S)
    assert json.loads(_text(result)) == {"ok": True, "marker": "released"}
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 1, 0)


# ---------------------------------------------------------------------------
# Expiry after the request started: one typed answer, handler stopped
# ---------------------------------------------------------------------------


def _assert_cap_error(code: int, message: str, cap_s: float) -> None:
    assert code == REQUEST_TIMEOUT, (code, message)
    margin_s = lifetimes.HTTP_CAP_MARGIN_S
    assert message == lifetimes.request_cap_message(cap_s, margin_s), message
    # The bound that really applied (the ceiling and its margin), and both
    # settings that raise it.
    assert f"limit of {cap_s + margin_s:g} seconds" in message
    assert "PMCP_REQUEST_CEILING_MS" in message
    assert "--request-timeout" in message


async def test_the_cap_answers_a_legacy_call_once_and_stops_its_handler(
    short_cap: float,
) -> None:
    """A started call that never finishes: at the cap the SDK client receives
    one JSON-RPC error naming the limit (not a broken stream), the handler
    has been cancelled, and the session answers its next request."""
    stuck = _Probe()
    quick = _Probe()
    quick.release.set()
    server = _tool_server(
        {"quick": quick.wait_for_release, "stuck": stuck.wait_for_release}
    )
    async with _served(server) as url, _sdk_session(url) as session:
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(session.call_tool("stuck", {}), _HANG_GUARD_S)
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
        assert (stuck.calls, stuck.completed, stuck.cancelled) == (1, 0, 1)
        after = await asyncio.wait_for(session.call_tool("quick", {}), _HANG_GUARD_S)
        assert _text(after) == "released"


async def test_the_cap_is_per_request(
    short_cap: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Request isolation: of two calls in flight on one session, the one that
    reaches its cap is answered with the cap error and cancelled; the other,
    still inside its own lifetime, is untouched and returns its result.

    Each request's deadline is fixed when the request arrives, so the second
    call is given a ten-minute ceiling of its own: the outcome then does not
    depend on how close together the two calls started."""
    stuck = _Probe()
    healthy = _Probe()
    server = _tool_server(
        {"healthy": healthy.wait_for_release, "stuck": stuck.wait_for_release}
    )
    async with _served(server) as url, _sdk_session(url) as session:
        doomed = asyncio.create_task(session.call_tool("stuck", {}))
        await asyncio.wait_for(stuck.entered.wait(), _HANG_GUARD_S)
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
        survivor = asyncio.create_task(session.call_tool("healthy", {}))
        await asyncio.wait_for(healthy.entered.wait(), _HANG_GUARD_S)
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(doomed, _HANG_GUARD_S)
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
        # The first call's expiry cancelled only the first call.
        assert (healthy.calls, healthy.completed, healthy.cancelled) == (1, 0, 0)
        healthy.release.set()
        result = await asyncio.wait_for(survivor, _HANG_GUARD_S)
    assert _text(result) == "released"
    assert (stuck.calls, stuck.completed, stuck.cancelled) == (1, 0, 1)
    assert (healthy.calls, healthy.completed, healthy.cancelled) == (1, 1, 0)


@pytest.mark.parametrize("framing", ["json", "sse"])
async def test_the_cap_answers_a_modern_call_once(
    monkeypatch: pytest.MonkeyPatch, short_cap: float, framing: str
) -> None:
    """The same expiry on the 2026-07-28 wire, in both framings: before the
    SDK committed to SSE the answer is a complete JSON body; after it, one
    SSE frame on a stream that then ends properly (the body reads to its end,
    where #491 saw an incomplete chunked read)."""
    if framing == "sse":
        from mcp.server import _streamable_http_modern

        # Commit to SSE (and start pinging) almost at once instead of after
        # 15 seconds, so the cap fires on an open event stream.
        monkeypatch.setattr(_streamable_http_modern, "_SSE_PING_INTERVAL", 0.05)
    stuck = _Probe()
    server = _tool_server({"stuck": stuck.wait_for_release})
    headers, body = _modern_call("stuck", request_id=7)
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        response = await asyncio.wait_for(
            client.post(url, headers=headers, json=body), _HANG_GUARD_S
        )
    expected_type = "text/event-stream" if framing == "sse" else "application/json"
    assert response.headers["content-type"].startswith(expected_type)
    assert response.status_code == 200, response.text
    message = _decode(response)
    assert message["id"] == 7 and "result" not in message, message
    _assert_cap_error(message["error"]["code"], message["error"]["message"], short_cap)
    if framing == "sse":
        answers = [
            line for line in response.text.splitlines() if line.startswith("data:")
        ]
        assert len(answers) == 1, response.text
    assert (stuck.calls, stuck.completed, stuck.cancelled) == (1, 0, 1)


# ---------------------------------------------------------------------------
# One request's cap is not another request's cancellation
# ---------------------------------------------------------------------------


class _SharedStart:
    """A real `ClientManager` with one lazy server whose start waits for the
    test, and a tool body that waits for that server as `gateway.invoke`
    does (`ensure_connected`). Every caller shares the one start."""

    def __init__(self) -> None:
        self.manager = ClientManager()
        self.manager.register_lazy_configs(
            [
                ResolvedServerConfig(
                    name="lazy",
                    source="project",
                    config=LocalMcpServerConfig(command="echo"),
                )
            ]
        )
        self.manager._connect_with_retry = self._start  # type: ignore[method-assign]
        self.began = asyncio.Event()
        self.release = asyncio.Event()
        self.waiters = 0
        self.starts = 0
        self.cancelled = 0

    async def _start(self, config: ResolvedServerConfig, *secrets: Any) -> None:
        self.starts += 1
        self.began.set()
        try:
            await self.release.wait()
        except asyncio.CancelledError:
            self.cancelled += 1
            raise
        self.manager._servers[config.name].status = ServerStatusEnum.ONLINE

    async def connect(self, arguments: dict[str, Any]) -> str:
        self.waiters += 1
        online = await self.manager.ensure_connected("lazy")
        return "online" if online else "offline"


async def test_a_legacy_cap_does_not_cancel_a_start_another_session_waits_on(
    short_cap: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two sessions wait on one pending lazy start. The first reaches its
    cap: it alone is answered with the cap error. The start is not cancelled
    with it, so the second session's call completes when the start does, and
    so does an unrelated call in flight on that second session (a
    `CancelledError` that was not its own would have ended that session's
    whole task group)."""
    shared = _SharedStart()
    bystander = _Probe()
    server = _tool_server(
        {"bystander": bystander.wait_for_release, "connect": shared.connect}
    )
    async with (
        _served(server) as url,
        _sdk_session(url) as capped,
        _sdk_session(url) as other,
    ):
        doomed = asyncio.create_task(capped.call_tool("connect", {}))
        await asyncio.wait_for(shared.began.wait(), _HANG_GUARD_S)
        # The second session's requests get a ten-minute ceiling of their own.
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
        waiting = asyncio.create_task(other.call_tool("connect", {}))
        unrelated = asyncio.create_task(other.call_tool("bystander", {}))
        await asyncio.wait_for(bystander.entered.wait(), _HANG_GUARD_S)
        await eventually(lambda: shared.waiters == 2, timeout=_HANG_GUARD_S)
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(doomed, _HANG_GUARD_S)
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
        assert (shared.starts, shared.cancelled) == (1, 0)
        assert (bystander.calls, bystander.cancelled) == (1, 0)
        assert not waiting.done() and not unrelated.done()
        shared.release.set()
        assert _text(await asyncio.wait_for(waiting, _HANG_GUARD_S)) == "online"
        bystander.release.set()
        assert _text(await asyncio.wait_for(unrelated, _HANG_GUARD_S)) == "released"
        listed = await asyncio.wait_for(other.list_tools(), _HANG_GUARD_S)
        assert [tool.name for tool in listed.tools] == ["bystander", "connect"]
    assert (shared.starts, shared.cancelled) == (1, 0)
    assert (bystander.calls, bystander.completed, bystander.cancelled) == (1, 1, 0)


async def test_a_modern_cap_does_not_cancel_a_start_another_request_waits_on(
    short_cap: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same on the 2026-07-28 wire, where every request stands alone:
    the capped request is answered with the cap error, and the request that
    shares its pending start, and an unrelated one, complete."""
    shared = _SharedStart()
    bystander = _Probe()
    server = _tool_server(
        {"bystander": bystander.wait_for_release, "connect": shared.connect}
    )
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:

        def post(name: str, request_id: int) -> asyncio.Task[httpx.Response]:
            headers, body = _modern_call(name, request_id=request_id)
            return asyncio.create_task(client.post(url, headers=headers, json=body))

        doomed = post("connect", 1)
        await asyncio.wait_for(shared.began.wait(), _HANG_GUARD_S)
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
        waiting = post("connect", 2)
        unrelated = post("bystander", 3)
        await asyncio.wait_for(bystander.entered.wait(), _HANG_GUARD_S)
        await eventually(lambda: shared.waiters == 2, timeout=_HANG_GUARD_S)
        capped = _decode(await asyncio.wait_for(doomed, _HANG_GUARD_S))
        _assert_cap_error(
            capped["error"]["code"], capped["error"]["message"], short_cap
        )
        assert (shared.starts, shared.cancelled) == (1, 0)
        assert (bystander.calls, bystander.cancelled) == (1, 0)
        assert not waiting.done() and not unrelated.done()
        shared.release.set()
        joined = _decode(await asyncio.wait_for(waiting, _HANG_GUARD_S))
        assert joined["result"]["content"][0]["text"] == "online", joined
        bystander.release.set()
        other = _decode(await asyncio.wait_for(unrelated, _HANG_GUARD_S))
        assert other["result"]["content"][0]["text"] == "released", other
    assert (shared.starts, shared.cancelled) == (1, 0)


async def test_a_cancellation_that_is_not_the_requests_own_spares_the_session() -> None:
    """A handler whose work raises `CancelledError` although nothing
    cancelled that request -- it awaited something another party cancelled
    -- is answered with an error. Left alone, the SDK takes a handler task
    that ends cancelled for the session shutting down and cancels every
    other request on the session."""
    bystander = _Probe()

    async def awaits_something_cancelled(arguments: dict[str, Any]) -> str:
        gone: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        gone.cancel()
        return await gone

    server = _tool_server(
        {
            "bystander": bystander.wait_for_release,
            "stray": awaits_something_cancelled,
        }
    )
    async with _served(server) as url, _sdk_session(url) as session:
        unrelated = asyncio.create_task(session.call_tool("bystander", {}))
        await asyncio.wait_for(bystander.entered.wait(), _HANG_GUARD_S)
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(session.call_tool("stray", {}), _HANG_GUARD_S)
        assert caught.value.code == INTERNAL_ERROR
        assert caught.value.message == lifetimes.REQUEST_INTERRUPTED_MESSAGE
        assert (bystander.calls, bystander.cancelled) == (1, 0)
        bystander.release.set()
        assert _text(await asyncio.wait_for(unrelated, _HANG_GUARD_S)) == "released"


async def _joined(lifetime: lifetimes.RequestLifetime, body: ToolBody) -> str:
    """Run ``body`` as a pmcp handler of the request ``lifetime`` belongs
    to, as the SDK does: in a context that holds that lifetime."""

    async def handler() -> str:
        return await body({})

    token = lifetimes._REQUEST_LIFETIME.set(lifetime)
    try:
        return await _described_errors(handler)()
    finally:
        lifetimes._REQUEST_LIFETIME.reset(token)


@pytest.mark.parametrize("source", ["enclosing-scope", "transport-cut", "task"])
async def test_a_genuine_cancellation_is_never_turned_into_an_answer(
    source: str,
) -> None:
    """The guard above is not a blanket: the request's own cancellation --
    an enclosing scope (the client's `notifications/cancelled`, the session
    or the server shutting down), the transport cutting the request, or the
    handler's task being cancelled -- still propagates as cancellation."""
    probe = _Probe()
    lifetime = lifetimes.RequestLifetime(600.0)
    if source == "enclosing-scope":
        with anyio.move_on_after(0.05) as outer:
            await _joined(lifetime, probe.wait_for_release)
        assert outer.cancelled_caught
    else:
        if source == "task" and sys.version_info < (3, 11):
            pytest.skip(
                "a task cannot tell it is being cancelled before Python 3.11 "
                "(Task.cancelling); there the transport marks the request cut"
            )
        handler = asyncio.create_task(_joined(lifetime, probe.wait_for_release))
        await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
        if source == "transport-cut":
            lifetime.cut = True
        handler.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(handler, _HANG_GUARD_S)
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 0, 1)


@pytest.mark.parametrize("timer", ["not-yet-fired", "fired"])
async def test_a_stray_cancellation_at_the_deadline_is_answered_as_the_timeout(
    monkeypatch: pytest.MonkeyPatch, timer: str
) -> None:
    """The deadline boundary of the guard (PR 515 round 3, G6). The work
    awaited something another party cancelled, and that `CancelledError`
    arrives at or after the request's deadline: the transport did not cut
    the request, nothing cancelled the handler's task, no scope around the
    request is cancelled. It is answered with the request-timeout error. It
    must never leave the handler as a cancellation: the SDK would take that
    for the session shutting down and cancel every other request on it.

    Both orders are driven without a sleep. ``not-yet-fired``: the event
    loop was busy past the deadline, so the deadline scope's own timer has
    not run when the cancellation arrives. ``fired``: the timer ran in the
    same loop pass as the cancellation, and anyio delivers nothing of its
    own to a task that is already being woken, so the scope is cancelled but
    the error in hand is not one it will absorb."""
    monkeypatch.setattr(lifetimes, "HTTP_CAP_MARGIN_S", 0.0)
    scopes: list[anyio.CancelScope] = []
    real_scope = anyio.CancelScope

    def recording(*args: Any, **kwargs: Any) -> anyio.CancelScope:
        scope = real_scope(*args, **kwargs)
        scopes.append(scope)
        return scope

    monkeypatch.setattr(lifetimes.anyio, "CancelScope", recording)
    cap_s = 0.02
    lifetime = lifetimes.RequestLifetime(cap_s)
    timer_had_fired: list[bool] = []

    async def stray_at_the_deadline(arguments: dict[str, Any]) -> str:
        loop = asyncio.get_running_loop()
        gone: asyncio.Future[str] = loop.create_future()
        if timer == "fired":
            # Runs in the next loop pass, ahead of the timer that is due.
            loop.call_soon(gone.cancel)
        else:
            gone.cancel()
        while loop.time() < lifetime.deadline:
            pass  # hold the loop: no timer can run before the await below
        try:
            return await gone
        except asyncio.CancelledError:
            (own,) = [s for s in scopes if s.deadline == lifetime.deadline]
            timer_had_fired.append(own.cancel_called)
            raise

    with pytest.raises(MCPError) as caught:
        await asyncio.wait_for(_joined(lifetime, stray_at_the_deadline), _HANG_GUARD_S)
    _assert_cap_error(caught.value.code, caught.value.message, cap_s)
    assert timer_had_fired == [timer == "fired"]
    assert not lifetime.cut


async def test_a_spawn_abandoned_at_shutdown_is_answered_as_an_interruption() -> None:
    """Current behaviour, written down rather than changed (PR 515 round 3,
    G6). At shutdown `pmcp.child_output.abandon_pending_spawns` marks every
    spawn in flight abandoned, and `spawn_owned` then raises a bare
    `CancelledError` in whoever was waiting for that spawn. When that is a
    request handler (a lazy start inside `gateway.invoke`), nothing has
    cancelled the request itself yet -- no scope, no cut, no `cancel()` of
    its task -- so the guard cannot tell it from any other cancellation that
    is not the request's own, and answers `INTERNAL_ERROR`. The request then
    ends with the rest of the shutdown. The guard is deliberately not
    widened to recognise shutdown."""
    lifetime = lifetimes.RequestLifetime(600.0)

    async def waited_for_an_abandoned_spawn(arguments: dict[str, Any]) -> str:
        # What `spawn_owned` does once its spawn was abandoned.
        raise asyncio.CancelledError

    with pytest.raises(MCPError) as caught:
        await asyncio.wait_for(
            _joined(lifetime, waited_for_an_abandoned_spawn), _HANG_GUARD_S
        )
    assert caught.value.code == INTERNAL_ERROR
    assert caught.value.message == lifetimes.REQUEST_INTERRUPTED_MESSAGE


@pytest.mark.skipif(
    sys.version_info >= (3, 11),
    reason="from Python 3.11 a task knows it is being cancelled (Task.cancelling)"
    " and the cancellation propagates: the `task` case above",
)
async def test_before_python_3_11_a_direct_task_cancel_is_answered() -> None:
    """Current behaviour on Python 3.10, written down rather than changed
    (PR 515 round 3, G6). Before `Task.cancelling` a task cannot tell that
    its own `cancel()` was called. A handler whose task is cancelled
    directly -- not through an anyio scope, and not by the transport, which
    marks the request cut first -- therefore looks like work that awaited
    something another party cancelled: the work is cancelled, and the
    handler answers `INTERNAL_ERROR` instead of ending cancelled. Nothing in
    this transport cancels a handler's task that way (the SDK and the
    handler's own deadline use scopes; `serve_within_lifetime` cuts first),
    and the guard is deliberately not widened for it."""
    probe = _Probe()
    lifetime = lifetimes.RequestLifetime(600.0)
    handler = asyncio.create_task(_joined(lifetime, probe.wait_for_release))
    await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
    handler.cancel()
    with pytest.raises(MCPError) as caught:
        await asyncio.wait_for(handler, _HANG_GUARD_S)
    assert caught.value.code == INTERNAL_ERROR
    assert caught.value.message == lifetimes.REQUEST_INTERRUPTED_MESSAGE
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 0, 1)


# ---------------------------------------------------------------------------
# No orphan downstream work, and the manager's ceiling error comes first
# ---------------------------------------------------------------------------


class _Downstream:
    """A real `ClientManager` request to a downstream that never answers,
    with every frame the gateway writes to it recorded."""

    def __init__(self, manager: ClientManager | None = None) -> None:
        self.manager = manager if manager is not None else ClientManager()
        self.frames: list[dict[str, Any]] = []
        self.sent = asyncio.Event()
        write_stream = MagicMock()
        write_stream.send = AsyncMock(side_effect=self._record)
        config = MagicMock()
        config.name = "downstream"
        self.managed = ManagedClient(
            config=config,
            process=None,
            is_remote=True,
            write_stream=write_stream,
            status=ServerStatus(
                name="downstream", status=ServerStatusEnum.ONLINE, tool_count=0
            ),
        )

    async def _record(self, session_message: Any) -> None:
        self.frames.append(
            session_message.message.model_dump(by_alias=True, exclude_none=True)
        )
        self.sent.set()

    async def invoke(self, arguments: dict[str, Any]) -> str:
        """What `gateway.invoke` does with a downstream call: the manager's
        own request helper, and the manager's timeout as a typed result."""
        try:
            await self.manager._send_request(
                self.managed,
                "tools/call",
                {"name": "never", "arguments": {}},
                tool_id="downstream::never",
                # Idle timeout far above every ceiling in these tests.
                timeout_ms=300_000,
            )
        except TimeoutError:
            return "E303 manager ceiling"
        return "answered"

    def methods(self) -> list[str]:
        return [frame["method"] for frame in self.frames]


async def test_the_cap_leaves_no_downstream_call_running(short_cap: float) -> None:
    """After the HTTP cap the downstream call is not orphaned: the manager's
    caller-cancel path tells the downstream to stop that request id and
    forgets it. `PMCP_REQUEST_CEILING_MS` is the same value for the manager,
    which checks it once a second, so the HTTP cap (ceiling plus a 100 ms
    margin here) is what fires."""
    downstream = _Downstream()
    server = _tool_server({"invoke": downstream.invoke})
    async with _served(server) as url, _sdk_session(url) as session:
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(session.call_tool("invoke", {}), _HANG_GUARD_S)
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
        await eventually(
            lambda: "notifications/cancelled" in downstream.methods(),
            timeout=_HANG_GUARD_S,
            message=f"downstream was never told to stop: {downstream.frames}",
        )
    assert downstream.methods() == ["tools/call", "notifications/cancelled"]
    request, cancelled = downstream.frames
    assert cancelled["params"]["requestId"] == request["id"]
    assert downstream.managed.pending_requests == {}


async def test_the_manager_ceiling_error_wins_over_the_http_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Both ceilings read `PMCP_REQUEST_CEILING_MS`, and the HTTP timer
    starts first. The HTTP cap waits `HTTP_CAP_MARGIN_S` (its shipped value
    here) beyond it, so a downstream call that reaches the ceiling is
    answered by the manager's typed timeout, as a tool result, not by the
    HTTP cap's JSON-RPC error."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "400")
    # How often the manager checks; the outcome does not depend on it.
    monkeypatch.setattr(client_manager, "IDLE_POLL_SLICE_S", 0.05)
    assert lifetimes.HTTP_CAP_MARGIN_S >= 5 * 1.0, (
        "the margin must cover the manager's shipped 1-second check interval"
    )
    downstream = _Downstream()
    server = _tool_server({"invoke": downstream.invoke})
    async with _served(server) as url, _sdk_session(url) as session:
        result = await asyncio.wait_for(session.call_tool("invoke", {}), _HANG_GUARD_S)
        assert _text(result) == "E303 manager ceiling"
        await eventually(
            lambda: "notifications/cancelled" in downstream.methods(),
            timeout=_HANG_GUARD_S,
        )
    assert downstream.methods() == ["tools/call", "notifications/cancelled"]
    assert downstream.managed.pending_requests == {}


def _gateway_with_downstream() -> tuple[GatewayServer, _Downstream]:
    """A real `GatewayServer` whose manager holds one online downstream
    server with one tool, `downstream::never`, that never answers. Nothing is
    spawned or connected: the downstream's wire is `_Downstream`'s recorder."""
    gateway = GatewayServer()
    gateway._create_server()
    manager = gateway._client_manager
    downstream = _Downstream(manager)
    manager._clients["downstream"] = downstream.managed
    manager._tools["downstream::never"] = ToolInfo(
        tool_id="downstream::never",
        server_name="downstream",
        tool_name="never",
        description="never answers",
        short_description="never answers",
        input_schema={"type": "object"},
        tags=[],
        risk_hint=RiskHint.LOW,
    )
    return gateway, downstream


_INVOKE_NEVER = {
    "tool_id": "downstream::never",
    "arguments": {},
    # The inactivity timeout at its maximum, as in the #491 report: far above
    # every ceiling in these tests, so it is never what ends the call.
    "options": {"timeout_ms": 300_000},
}


async def test_gateway_invoke_reports_the_manager_ceiling_as_e303(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The whole path of the #491 report: the SDK client, `tools/call`
    `gateway.invoke` through the real `GatewayServer` handler, the real
    manager request. A downstream call that reaches `PMCP_REQUEST_CEILING_MS`
    is answered as it is over stdio, by the gateway's `E303` tool result,
    because the HTTP cap waits its (shipped) margin beyond the same value."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "400")
    monkeypatch.setattr(client_manager, "IDLE_POLL_SLICE_S", 0.05)
    gateway, downstream = _gateway_with_downstream()
    assert gateway._server is not None
    async with _served(gateway._server) as url, _sdk_session(url) as session:
        result = await asyncio.wait_for(
            session.call_tool("gateway.invoke", _INVOKE_NEVER), _HANG_GUARD_S
        )
        await eventually(
            lambda: "notifications/cancelled" in downstream.methods(),
            timeout=_HANG_GUARD_S,
        )
    output = json.loads(_text(result))
    assert output["ok"] is False, output
    assert "E303" in json.dumps(output), output
    assert downstream.methods() == ["tools/call", "notifications/cancelled"]
    assert downstream.managed.pending_requests == {}


async def test_gateway_invoke_cut_by_the_http_cap_stops_the_downstream_call(
    short_cap: float,
) -> None:
    """The same path when the HTTP cap is what fires (the manager checks its
    ceiling once a second; the cap is 500 ms away here): the caller gets the
    cap's JSON-RPC error and the downstream is told to stop that request."""
    gateway, downstream = _gateway_with_downstream()
    assert gateway._server is not None
    async with _served(gateway._server) as url, _sdk_session(url) as session:
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(
                session.call_tool("gateway.invoke", _INVOKE_NEVER), _HANG_GUARD_S
            )
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
        await eventually(
            lambda: "notifications/cancelled" in downstream.methods(),
            timeout=_HANG_GUARD_S,
            message=f"downstream was never told to stop: {downstream.frames}",
        )
    assert downstream.methods() == ["tools/call", "notifications/cancelled"]
    request, cancelled = downstream.frames
    assert request["params"]["name"] == "never"
    assert cancelled["params"]["requestId"] == request["id"]
    assert downstream.managed.pending_requests == {}


# ---------------------------------------------------------------------------
# Client disconnect
# ---------------------------------------------------------------------------


async def test_a_modern_disconnect_cancels_the_call_and_its_downstream() -> None:
    """On the 2026-07-28 wire closing the response is how a client cancels.
    It reaches the handler without waiting for any timer, the downstream is
    told to stop, and another request in flight is untouched."""
    downstream = _Downstream()
    bystander = _Probe()
    server = _tool_server(
        {"bystander": bystander.wait_for_release, "invoke": downstream.invoke}
    )
    headers, body = _modern_call("invoke")
    other_headers, other_body = _modern_call("bystander", request_id=2)
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        other = asyncio.create_task(
            client.post(url, headers=other_headers, json=other_body)
        )
        await asyncio.wait_for(bystander.entered.wait(), _HANG_GUARD_S)
        async with httpx.AsyncClient(timeout=None) as leaving:
            call = asyncio.create_task(leaving.post(url, headers=headers, json=body))
            await asyncio.wait_for(downstream.sent.wait(), _HANG_GUARD_S)
            call.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await call
        await eventually(
            lambda: "notifications/cancelled" in downstream.methods(),
            timeout=_HANG_GUARD_S,
            message=f"the disconnect never reached downstream: {downstream.frames}",
        )
        assert downstream.managed.pending_requests == {}
        assert (bystander.calls, bystander.cancelled) == (1, 0)
        bystander.release.set()
        response = await asyncio.wait_for(other, _HANG_GUARD_S)
    assert _decode(response)["result"]["content"][0]["text"] == "released"
    assert downstream.methods() == ["tools/call", "notifications/cancelled"]


async def test_a_legacy_disconnect_is_not_a_cancellation() -> None:
    """Unchanged for 2025-11-25 and earlier: that revision says a dropped
    connection is not a cancellation (a client cancels with
    `notifications/cancelled`), so the call runs on, once, and the session
    keeps answering. The call is still inside its HTTP lifetime."""
    probe = _Probe()
    server = _tool_server({"slow": probe.wait_for_release})
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        session = await _raw_legacy_session(client, url)
        call_body = _legacy_call("slow", 2)
        async with httpx.AsyncClient(timeout=None) as leaving:
            call = asyncio.create_task(
                leaving.post(url, headers=session, json=call_body)
            )
            await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
            call.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await call
        # Past the request timeout too: neither it nor the disconnect
        # cancels the handler.
        await asyncio.sleep(_REQUEST_TIMEOUT_S * 4)
        assert (probe.calls, probe.completed, probe.cancelled) == (1, 0, 0)
        probe.release.set()
        await eventually(lambda: probe.completed == 1, timeout=_HANG_GUARD_S)
        listed = await client.post(
            url,
            headers=session,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert _decode(listed)["result"]["tools"][0]["name"] == "slow"
    assert (probe.calls, probe.completed, probe.cancelled) == (1, 1, 0)


async def test_a_legacy_handler_that_begins_after_its_post_ended_has_the_deadline(
    created: list[lifetimes.RequestLifetime], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The client drops the connection before pmcp's handler begins. The
    request was not cut, so the handler still runs (a 2025-11-25 disconnect
    is not a cancellation) -- and still under its request's deadline, where
    it used to run with no bound at all once its POST was over.

    The deadline is the request's own (ten minutes away); the test moves it
    close once the POST has ended, so the wait is a fraction of a second."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
    probe = _Probe()
    dispatched = asyncio.Event()
    begin = asyncio.Event()

    async def hold() -> None:
        dispatched.set()
        await begin.wait()

    server = _tool_server({"slow": probe.wait_for_release}, before_call=hold)
    loop = asyncio.get_running_loop()
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        session = await _raw_legacy_session(client, url)
        async with httpx.AsyncClient(timeout=None) as leaving:
            call = asyncio.create_task(
                leaving.post(url, headers=session, json=_legacy_call("slow", 2))
            )
            await asyncio.wait_for(dispatched.wait(), _HANG_GUARD_S)
            call.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await call
        lifetime = created[-1]
        await eventually(
            lambda: lifetime.closed,
            timeout=_HANG_GUARD_S,
            message="the POST never ended after its client left",
        )
        assert not lifetime.cut
        assert probe.calls == 0
        lifetime.deadline = loop.time() + 0.3
        begin.set()
        await asyncio.wait_for(probe.entered.wait(), _HANG_GUARD_S)
        await eventually(
            lambda: probe.cancelled == 1,
            timeout=_HANG_GUARD_S,
            message="the deadline never reached the handler that began late",
        )
        assert loop.time() >= lifetime.deadline
        assert (probe.calls, probe.completed, probe.cancelled) == (1, 0, 1)
        listed = await client.post(
            url,
            headers=session,
            json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
        )
        assert _decode(listed)["result"]["tools"][0]["name"] == "slow"


async def test_a_handler_dispatched_after_the_deadline_is_refused_before_its_body(
    short_cap: float, created: list[lifetimes.RequestLifetime]
) -> None:
    """Work that reaches pmcp's handler at or after its request's deadline
    is not begun and then cancelled at its first await: it is refused, with
    the cap error, before its body runs."""
    probe = _Probe()

    async def until_the_deadline_has_passed() -> None:
        lifetime = created[-1]
        loop = asyncio.get_running_loop()
        while (remaining := lifetime.deadline - loop.time()) > 0:
            await asyncio.sleep(remaining)

    server = _tool_server(
        {"slow": probe.wait_for_release}, before_call=until_the_deadline_has_passed
    )
    async with _served(server) as url, _sdk_session(url) as session:
        with pytest.raises(MCPError) as caught:
            await asyncio.wait_for(session.call_tool("slow", {}), _HANG_GUARD_S)
        _assert_cap_error(caught.value.code, caught.value.message, short_cap)
    assert (probe.calls, probe.cancelled) == (0, 0)


@pytest.mark.parametrize("child", ["spawned-by-a-handler", "session-opener"])
async def test_a_lifetime_does_not_reach_long_lived_children(child: str) -> None:
    """A task inherits the context of the task that created it, and with it
    the request's lifetime. Two kinds of task outlive their request: what a
    handler starts (a lazy server start and that server's loops) and the
    task that serves a session, which the SDK creates inside the POST that
    opens it. A handler run by either, later, is not that request's handler:
    it is neither refused for the request's passed deadline nor bound by
    it."""
    lifetime = lifetimes.RequestLifetime(
        600.0, may_open_session=(child == "session-opener")
    )
    begin = asyncio.Event()
    children: list[asyncio.Task[str]] = []

    async def later() -> str:
        await asyncio.sleep(0.05)
        return "ran"

    async def long_lived() -> str:
        await begin.wait()
        return await _described_errors(later)()

    async def handler() -> str:
        children.append(asyncio.create_task(long_lived()))
        return "done"

    async def serve() -> None:
        if child == "session-opener":
            children.append(asyncio.create_task(long_lived()))
        else:
            assert await _described_errors(handler)() == "done"

    await lifetimes.serve_within_lifetime(serve, lifetime, 60)
    assert lifetime.closed and not lifetime.cut
    lifetime.deadline = asyncio.get_running_loop().time()
    begin.set()
    assert await asyncio.wait_for(children[0], _HANG_GUARD_S) == "ran"


# ---------------------------------------------------------------------------
# The transport's own waits, driven at the ASGI boundary
# ---------------------------------------------------------------------------


class _Wire:
    """One POST to `/mcp` driven directly at the ASGI boundary, recording
    every message the app sends."""

    def __init__(
        self,
        method: str = "tools/call",
        *,
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> None:
        self.sent: list[dict[str, Any]] = []
        if body is None:
            body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}
        self._body = json.dumps(body).encode()
        self._headers = headers or {"content-type": "application/json"}
        self._delivered = False
        self._never = asyncio.Event()

    @property
    def scope(self) -> dict[str, Any]:
        return {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"127.0.0.1"),
                *(
                    (name.lower().encode(), value.encode())
                    for name, value in self._headers.items()
                ),
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 80),
        }

    async def receive(self) -> dict[str, Any]:
        if not self._delivered:
            self._delivered = True
            return {"type": "http.request", "body": self._body, "more_body": False}
        await self._never.wait()
        raise AssertionError("unreachable")

    async def send(self, message: dict[str, Any]) -> None:
        self.sent.append(dict(message))

    def kinds(self) -> list[str]:
        return [message["type"] for message in self.sent]

    def statuses(self) -> list[int]:
        return [
            message["status"]
            for message in self.sent
            if message["type"] == "http.response.start"
        ]


def _app_over(handle_request: Callable[..., Awaitable[None]], **kwargs: Any) -> Any:
    """`create_http_app` over a stand-in for the SDK's `handle_request`."""
    with patch(
        "pmcp.transport.http.StreamableHTTPSessionManager", autospec=True
    ) as manager_class:
        instance = manager_class.return_value
        instance.handle_request = handle_request
        return create_http_app(MagicMock(), **kwargs)


_START = {"type": "http.response.start", "status": 200, "headers": []}


@pytest.mark.parametrize("ending", ["cancelled", "returns", "raises"])
async def test_a_request_that_never_starts_gets_504_at_the_request_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, ending: str
) -> None:
    """Expiry before the request started: nothing was sent and no handler
    ran, so `--request-timeout` answers 504 and the ceiling (ten minutes
    here) does not extend the wait. The stuck work is cancelled, and however
    it then ends -- cancelled, returning quietly, raising -- the answer is
    that one 504 and the cut is logged exactly once."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
    outcome: list[str] = []

    async def never_starts(scope: Any, receive: Any, send: Any) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            if ending == "cancelled":
                raise
            if ending == "raises":
                raise RuntimeError("unwinding failed") from None

    wire = _Wire()
    app = _app_over(never_starts, request_timeout=_REQUEST_TIMEOUT_S)
    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert wire.statuses() == [504], wire.sent
    assert outcome == ["cancelled"]
    assert _transport_warnings(caplog) == [
        "handle_mcp [%s]: request timed out after %ss"
    ]


@pytest.mark.parametrize("cut_at", ["control-timeout", "ceiling"])
async def test_a_handler_that_would_begin_after_the_cut_is_refused(
    monkeypatch: pytest.MonkeyPatch, cut_at: str
) -> None:
    """No work begins for a request the transport already ended, at either
    of its waits (the 504, or the cut of a started request). On the
    handshake-era path a handler runs in the session's task, which cutting
    the POST does not cancel; the SDK starts it in the context of the POST
    that carried its request, as done here. Such a handler is refused before
    its body runs, so nothing is left running with nobody to answer."""
    if cut_at == "ceiling":
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "400")
        monkeypatch.setattr(lifetimes, "HTTP_CAP_MARGIN_S", 0.1)
        monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.1)
    else:
        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
    posted: list[contextvars.Context] = []
    ran: list[str] = []

    async def queued_forever(scope: Any, receive: Any, send: Any) -> None:
        if cut_at == "ceiling":
            await send(_START)
        posted.append(contextvars.copy_context())
        await asyncio.Event().wait()

    async def handler() -> str:
        ran.append("ran")
        return "done"

    wire = _Wire()
    app = _app_over(queued_forever, request_timeout=_REQUEST_TIMEOUT_S)
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert wire.statuses() == ([504] if cut_at == "control-timeout" else [200])
    late = posted[0].run(asyncio.ensure_future, _described_errors(handler)())
    with pytest.raises(MCPError) as caught:
        await asyncio.wait_for(late, _HANG_GUARD_S)
    assert caught.value.code == REQUEST_TIMEOUT
    assert caught.value.message == lifetimes.REQUEST_CUT_MESSAGE
    assert caught.value.message == (
        "Request was closed by the gateway before it was served."
    )
    assert ran == []


async def test_a_started_request_that_will_not_stop_is_cut_without_a_second_send(
    short_cap: float,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The last resort. A started request whose work does not end at the cap
    (here it never joined the lifetime at all) is cut `HTTP_CUT_GRACE_S`
    later. The response had started, so nothing more is written: no second
    response start, no 504 on top, no error invented on a stream whose state
    the transport does not know."""
    monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.1)
    outcome: list[str] = []

    async def starts_then_hangs(scope: Any, receive: Any, send: Any) -> None:
        await send(_START)
        await send({"type": "http.response.body", "body": b"x", "more_body": True})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise

    wire = _Wire()
    app = _app_over(starts_then_hangs, request_timeout=_REQUEST_TIMEOUT_S)
    loop = asyncio.get_running_loop()
    began = loop.time()
    with caplog.at_level(logging.WARNING):
        await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    # Not at --request-timeout: at the cap, its margin and the grace.
    assert loop.time() - began >= short_cap
    assert wire.kinds() == ["http.response.start", "http.response.body"], wire.sent
    assert wire.statuses() == [200]
    assert outcome == ["cancelled"]
    # Logged once, with the bound that applied.
    assert _transport_warnings(caplog) == [
        "request [%s] did not stop at its %ss limit; closed by the transport"
    ]


# ---------------------------------------------------------------------------
# Work that will not stop: the transport stops waiting, and it never writes
# ---------------------------------------------------------------------------


@pytest.fixture
def short_waits(short_cap: float, monkeypatch: pytest.MonkeyPatch) -> float:
    """`short_cap`, with the transport's grace and its wait for cancelled
    work to unwind shortened to 100 ms each."""
    monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.1)
    monkeypatch.setattr(lifetimes, "HTTP_UNWIND_WAIT_S", 0.1)
    return short_cap


async def _refuse_to_stop(kind: str, release: asyncio.Event) -> int:
    """Wait for ``release`` through every cancellation, the way stubborn
    work does; return how many cancellations were ignored."""
    ignored = 0
    if kind == "resistant":
        # Catches the cancellation and carries on.
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                ignored += 1
    else:
        # Shields what it waits on, and goes back to waiting on it.
        inner = asyncio.ensure_future(release.wait())
        while not inner.done():
            try:
                await asyncio.shield(inner)
            except asyncio.CancelledError:
                ignored += 1
    return ignored


@pytest.mark.parametrize("kind", ["resistant", "shielded"])
@pytest.mark.parametrize("phase", ["not-started", "started"])
async def test_work_that_will_not_stop_is_left_behind_and_never_writes_again(
    short_waits: float, caplog: pytest.LogCaptureFixture, phase: str, kind: str
) -> None:
    """Both transport waits, with work that ignores its cancellation. The
    transport waits a bounded time for cancelled work to unwind and then
    stops waiting: the request is answered (504) or closed, and its task is
    kept only so it is not lost -- a strong reference until it ends, its
    outcome retrieved. Whatever that work sends afterwards goes nowhere: no
    second response, no bytes after the cut."""
    release = asyncio.Event()
    ignored: list[int] = []
    unretrieved: list[dict[str, Any]] = []
    loop = asyncio.get_running_loop()
    previous = loop.get_exception_handler()
    loop.set_exception_handler(lambda _loop, context: unretrieved.append(context))

    async def stubborn(scope: Any, receive: Any, send: Any) -> None:
        if phase == "started":
            await send(_START)
            await send({"type": "http.response.body", "body": b"x", "more_body": True})
        ignored.append(await _refuse_to_stop(kind, release))
        if phase == "not-started":
            await send(_START)
        await send({"type": "http.response.body", "body": b"late", "more_body": False})
        raise RuntimeError("and then it failed")

    wire = _Wire()
    app = _app_over(stubborn, request_timeout=_REQUEST_TIMEOUT_S)
    try:
        with caplog.at_level(logging.WARNING):
            await asyncio.wait_for(
                app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S
            )
        left_behind = (
            "request [%s] was still running %ss after it was cancelled; the"
            " transport stopped waiting for it"
        )
        # Each wait's expiry is logged once (the 504 by the caller, once the
        # wait for the work is over), and so is leaving the work behind.
        if phase == "started":
            assert wire.kinds() == ["http.response.start", "http.response.body"]
            assert wire.statuses() == [200]
            assert _transport_warnings(caplog) == [
                "request [%s] did not stop at its %ss limit; closed by the transport",
                left_behind,
            ]
        else:
            assert wire.statuses() == [504], wire.sent
            assert _transport_warnings(caplog) == [
                left_behind,
                "handle_mcp [%s]: request timed out after %ss",
            ]
        answered = list(wire.sent)
        assert len(lifetimes._DETACHED) == 1
        release.set()
        await eventually(
            lambda: not lifetimes._DETACHED,
            timeout=_HANG_GUARD_S,
            message="the detached work was never forgotten",
        )
        assert ignored == [1]
        assert wire.sent == answered
        gc.collect()
        await asyncio.sleep(0)
    finally:
        release.set()  # a failure above must not leave the work waiting
        loop.set_exception_handler(previous)
    assert unretrieved == []


@pytest.mark.parametrize("phase", ["not-started", "started"])
async def test_work_that_sends_while_it_unwinds_from_the_cut_writes_nothing(
    short_waits: float, phase: str
) -> None:
    """The request is over at the moment the transport cuts it, not when the
    wait for its cancelled work ends (PR 515 round 3, G2). Work that sends
    from inside its cancellation unwind -- an `except CancelledError` that
    writes a last event, a `finally` that closes its stream -- writes
    nothing: a request that never started is answered by exactly one 504
    (not by the response its work began while unwinding), and a started one
    gets no bytes after the cut."""
    unwound: list[str] = []

    async def sends_as_it_unwinds(scope: Any, receive: Any, send: Any) -> None:
        if phase == "started":
            await send(_START)
            await send({"type": "http.response.body", "body": b"x", "more_body": True})
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            if phase == "not-started":
                await send(_START)
            await send(
                {"type": "http.response.body", "body": b"late", "more_body": False}
            )
            unwound.append("sent")
            raise

    wire = _Wire()
    app = _app_over(sends_as_it_unwinds, request_timeout=_REQUEST_TIMEOUT_S)
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert unwound == ["sent"]
    bodies = [m.get("body") for m in wire.sent if m["type"] == "http.response.body"]
    if phase == "started":
        assert wire.kinds() == ["http.response.start", "http.response.body"], wire.sent
        assert wire.statuses() == [200]
        assert bodies == [b"x"]
    else:
        assert wire.statuses() == [504], wire.sent
        assert b"late" not in bodies
    assert not lifetimes._DETACHED


@pytest.mark.parametrize(
    ("session_header", "may_open"),
    [(None, True), ("", True), ("session-1", False)],
    ids=["absent", "empty", "present"],
)
async def test_only_a_request_without_a_session_id_may_open_a_session(
    created: list[lifetimes.RequestLifetime],
    session_header: str | None,
    may_open: bool,
) -> None:
    """`RequestLifetime.may_open_session` is decided from whether the request
    carries a session id, and an EMPTY ``mcp-session-id`` header counts as
    none (PR 515 round 3, G4: the decision is written as a comparison, and
    this is the semantics it keeps)."""

    async def answered(scope: Any, receive: Any, send: Any) -> None:
        await send(_START)
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    headers = {"content-type": "application/json"}
    if session_header is not None:
        headers["mcp-session-id"] = session_header
    wire = _Wire(headers=headers)
    app = _app_over(answered, request_timeout=_REQUEST_TIMEOUT_S)
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert wire.statuses() == [200], wire.sent
    assert [lifetime.may_open_session for lifetime in created] == [may_open]


@pytest.mark.parametrize("kind", ["resistant", "shielded"])
@pytest.mark.parametrize("framing", ["json", "sse"])
async def test_a_modern_handler_that_will_not_stop_does_not_hold_its_request(
    short_waits: float, monkeypatch: pytest.MonkeyPatch, framing: str, kind: str
) -> None:
    """The real 2026-07-28 path, at the ASGI boundary so every byte is seen.
    The handler ignores its deadline, and then the transport's cut; the
    request ends anyway -- 504 while nothing had been sent, a closed stream
    once the SDK had committed to SSE -- and nothing is written when the
    handler finally returns."""
    if framing == "sse":
        from mcp.server import _streamable_http_modern

        monkeypatch.setattr(_streamable_http_modern, "_SSE_PING_INTERVAL", 0.05)
    release = asyncio.Event()
    returned: list[str] = []

    async def stubborn(arguments: dict[str, Any]) -> str:
        if kind == "resistant":
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    pass
        else:
            with anyio.CancelScope(shield=True):
                await release.wait()
        returned.append("returned")
        return "late"

    server = _tool_server({"stuck": stubborn})
    headers, body = _modern_call("stuck")
    app = create_http_app(server, request_timeout=_REQUEST_TIMEOUT_S)  # type: ignore[arg-type]
    wire = _Wire(headers=headers, body=body)
    async with app.router.lifespan_context(app):
        try:
            await asyncio.wait_for(
                app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S
            )
            assert wire.statuses() == ([504] if framing == "json" else [200]), wire.sent
            answered = list(wire.sent)
            assert returned == []
            assert len(lifetimes._DETACHED) == 1
            release.set()
            await eventually(
                lambda: not lifetimes._DETACHED,
                timeout=_HANG_GUARD_S,
                message="the detached work was never forgotten",
            )
            assert wire.sent == answered
        finally:
            release.set()  # a failure above must not leave the handler waiting
    assert returned == ["returned"]


async def test_a_legacy_handler_that_will_not_stop_does_not_hold_its_post(
    short_waits: float,
) -> None:
    """On the handshake-era path the handler runs in the session's task, not
    the POST's. A handler that ignores its deadline is not waited for: the
    POST is cut after the grace and ends at once (it only carried the
    stream), and the session goes on answering. That an outer cancellation
    of a POST does not reach a running handler here is unchanged from before
    Consiliency/pmcp#491; the handler's deadline is what bounds it."""
    release = asyncio.Event()
    entered = asyncio.Event()
    returned: list[str] = []

    async def stubborn(arguments: dict[str, Any]) -> str:
        entered.set()
        with anyio.CancelScope(shield=True):
            await release.wait()
        returned.append("returned")
        return "late"

    server = _tool_server({"stuck": stubborn})
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        session = await _raw_legacy_session(client, url)
        try:
            try:
                cut = await asyncio.wait_for(
                    client.post(url, headers=session, json=_legacy_call("stuck", 2)),
                    _HANG_GUARD_S,
                )
            except httpx.RemoteProtocolError:
                pass  # the stream was closed mid-body, which is what a cut is
            else:
                assert '"result"' not in cut.text, cut.text
            assert entered.is_set() and returned == []
            listed = await client.post(
                url,
                headers=session,
                json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"},
            )
            assert _decode(listed)["result"]["tools"][0]["name"] == "stuck"
        finally:
            release.set()
        await eventually(lambda: returned == ["returned"], timeout=_HANG_GUARD_S)


async def test_a_listen_stream_is_exempt_from_every_http_timer(
    short_cap: float,
    monkeypatch: pytest.MonkeyPatch,
    created: list[lifetimes.RequestLifetime],
) -> None:
    """`subscriptions/listen` keeps its exemption: a stream that outlives the
    request timeout, the cap, its margin and the grace is never cut. It has
    no lifetime at all -- none is created for it, and none is in its
    context."""
    monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.1)
    finish = asyncio.Event()
    in_context: list[lifetimes.RequestLifetime | None] = []

    async def listen(scope: Any, receive: Any, send: Any) -> None:
        in_context.append(lifetimes._REQUEST_LIFETIME.get())
        await send(_START)
        await finish.wait()
        await send({"type": "http.response.body", "body": b"", "more_body": False})

    wire = _Wire(method="subscriptions/listen")
    app = _app_over(listen, request_timeout=_REQUEST_TIMEOUT_S)
    request = asyncio.create_task(app(wire.scope, wire.receive, wire.send))
    await asyncio.sleep((short_cap + 0.1 + 0.1) * 3)
    assert not request.done(), request
    finish.set()
    await asyncio.wait_for(request, _HANG_GUARD_S)
    assert wire.kinds() == ["http.response.start", "http.response.body"]
    assert created == [] and in_context == [None]


@pytest.mark.parametrize("phase", ["before-start", "after-start"])
async def test_a_cancelled_request_does_not_wait_for_its_work(phase: str) -> None:
    """Caller cancellation (in practice, server shutdown) is not expiry: the
    request's own task ends at once, without waiting for work that is slow
    to unwind, and that work is cancelled and finishes later on its own."""
    entered = asyncio.Event()
    unwinding = asyncio.Event()
    let_unwind = asyncio.Event()
    unwound = asyncio.Event()

    async def slow_to_unwind(scope: Any, receive: Any, send: Any) -> None:
        if phase == "after-start":
            await send(_START)
        entered.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            unwinding.set()
            with anyio.CancelScope(shield=True):
                await let_unwind.wait()
            unwound.set()
            raise

    wire = _Wire()
    app = _app_over(slow_to_unwind, request_timeout=60)
    request = asyncio.create_task(app(wire.scope, wire.receive, wire.send))
    await asyncio.wait_for(entered.wait(), _HANG_GUARD_S)
    request.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(request, _HANG_GUARD_S)
    # The request is over while its work is still unwinding.
    await asyncio.wait_for(unwinding.wait(), _HANG_GUARD_S)
    assert not unwound.is_set()
    let_unwind.set()
    await asyncio.wait_for(unwound.wait(), _HANG_GUARD_S)
    assert wire.statuses() == ([200] if phase == "after-start" else [])


# ---------------------------------------------------------------------------
# Outside HTTP, and what the cap error may say
# ---------------------------------------------------------------------------


async def test_a_handler_outside_http_has_no_lifetime(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """stdio is unchanged: with no HTTP request around it, a wrapped handler
    runs with no deadline, whatever the ceiling says."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "1")

    async def handler() -> str:
        await asyncio.sleep(0.2)
        return "done"

    assert await _described_errors(handler)() == "done"


def test_the_cap_message_is_fixed_text_and_the_real_bound() -> None:
    """Redaction: the terminal error is pmcp's own sentence and numbers of
    seconds. Nothing of the request can be in it. The number it leads with is
    the bound that applied -- the ceiling plus its margin -- not the setting
    alone."""
    assert lifetimes.request_cap_message(600.0, 5.0) == (
        "Request exceeded its HTTP time limit of 605 seconds (the "
        "600-second request ceiling plus a 5-second margin) and was "
        "cancelled. Raise PMCP_REQUEST_CEILING_MS (milliseconds) or "
        "--request-timeout / PMCP_REQUEST_TIMEOUT (seconds) to allow longer "
        "requests; the larger of the two is the ceiling."
    )
    assert "limit of 0.5 seconds" in lifetimes.request_cap_message(0.4, 0.1)
    assert lifetimes.REQUEST_INTERRUPTED_MESSAGE == (
        "Request was interrupted inside the gateway before it completed."
    )
