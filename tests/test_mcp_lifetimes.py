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
import json
import socket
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
from pmcp.transport import lifetimes
from pmcp.transport.http import create_http_app
from pmcp.types import RiskHint, ServerStatus, ServerStatusEnum, ToolInfo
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


def _tool_server(tools: dict[str, ToolBody]) -> Server:
    """A real SDK server whose handlers are wrapped as `GatewayServer` wraps
    its own (`_create_server`): the wrapper is where a handler joins its HTTP
    request's lifetime."""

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

    return Server(
        "lifetimes",
        on_list_tools=_described_errors(list_tools),
        on_call_tool=_described_errors(call_tool),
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
    assert message == lifetimes.request_cap_message(cap_s), message
    # The limit that fired, and both settings that raise it.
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
    base = {
        "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "lifetimes", "version": "0"},
        },
    }
    async with _served(server) as url, httpx.AsyncClient(timeout=None) as client:
        opened = await client.post(url, headers=base, json=initialize)
        assert opened.status_code == 200, opened.text
        session = {
            **base,
            "Mcp-Session-Id": opened.headers["mcp-session-id"],
            MCP_PROTOCOL_VERSION_HEADER: "2025-11-25",
        }
        ready = await client.post(
            url,
            headers=session,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        assert ready.status_code == 202, ready.text
        call_body = {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "slow", "arguments": {}},
        }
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


# ---------------------------------------------------------------------------
# The transport's own waits, driven at the ASGI boundary
# ---------------------------------------------------------------------------


class _Wire:
    """One POST to `/mcp` driven directly at the ASGI boundary, recording
    every message the app sends."""

    def __init__(self, method: str = "tools/call") -> None:
        self.sent: list[dict[str, Any]] = []
        self._body = json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": method, "params": {}}
        ).encode()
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
                (b"content-type", b"application/json"),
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


async def test_a_request_that_never_starts_gets_504_at_the_request_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Expiry before the request started: nothing was sent and no handler
    ran, so `--request-timeout` answers 504 and the ceiling (ten minutes
    here) does not extend the wait. The stuck work is cancelled."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
    outcome: list[str] = []

    async def never_starts(scope: Any, receive: Any, send: Any) -> None:
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            outcome.append("cancelled")
            raise

    wire = _Wire()
    app = _app_over(never_starts, request_timeout=_REQUEST_TIMEOUT_S)
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert wire.statuses() == [504], wire.sent
    assert outcome == ["cancelled"]


async def test_a_handler_that_would_begin_after_the_cut_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No work begins for a request the transport already answered. On the
    handshake-era path a handler runs in the session's task, which cutting
    the POST does not cancel; the SDK starts it in the context of the POST
    that carried its request, as done here. Such a handler is refused before
    its body runs, so nothing is left running with nobody to answer."""
    monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "600000")
    posted: list[contextvars.Context] = []
    ran: list[str] = []

    async def queued_forever(scope: Any, receive: Any, send: Any) -> None:
        posted.append(contextvars.copy_context())
        await asyncio.Event().wait()

    async def handler() -> str:
        ran.append("ran")
        return "done"

    wire = _Wire()
    app = _app_over(queued_forever, request_timeout=_REQUEST_TIMEOUT_S)
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    assert wire.statuses() == [504], wire.sent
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
    short_cap: float, monkeypatch: pytest.MonkeyPatch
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
    await asyncio.wait_for(app(wire.scope, wire.receive, wire.send), _HANG_GUARD_S)
    # Not at --request-timeout: at the cap, its margin and the grace.
    assert loop.time() - began >= short_cap
    assert wire.kinds() == ["http.response.start", "http.response.body"], wire.sent
    assert wire.statuses() == [200]
    assert outcome == ["cancelled"]


async def test_a_listen_stream_is_exempt_from_every_http_timer(
    short_cap: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`subscriptions/listen` keeps its exemption: a stream that outlives the
    request timeout, the cap, its margin and the grace is never cut."""
    monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.1)
    finish = asyncio.Event()

    async def listen(scope: Any, receive: Any, send: Any) -> None:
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


def test_the_cap_message_is_fixed_text_and_a_number() -> None:
    """Redaction: the terminal error is pmcp's own sentence and the limit in
    seconds. Nothing of the request can be in it."""
    assert lifetimes.request_cap_message(600.0) == (
        "Request exceeded the HTTP request ceiling of 600 seconds. Raise "
        "PMCP_REQUEST_CEILING_MS (milliseconds) or --request-timeout / "
        "PMCP_REQUEST_TIMEOUT (seconds) to allow longer requests; the larger "
        "of the two applies."
    )
    assert "0.4 seconds" in lifetimes.request_cap_message(0.4)
