"""A withheld reply or timeout leaves delivery unknown. Count synthetic sends only."""

import asyncio
import json
from unittest.mock import Mock

import httpx2
import pytest
from mcp.shared.exceptions import MCPError

from pmcp.config.modern import MODERN_BASE_REVISION, parse_modern_definition
from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError
from pmcp.types import RemoteMcpServerConfig
from tests.conftest import create_tool_info
from tests.test_client_manager import _managed_stdio
from tests.test_scoped_advisor_audit import (
    _call,
    _call_records,
    _correlations,
    _scoped_server,
)

SERVER = "firecrawl"
TOOL = "firecrawl_search"
TOOL_ID = f"{SERVER}::{TOOL}"
SUCCESS = {"content": [{"type": "text", "text": "withheld passage"}], "isError": False}


async def _invoke(server, query):
    return await _call(
        server,
        "gateway.invoke",
        {"tool_id": TOOL_ID, "arguments": {"query": query}, **_correlations()},
    )


def _legacy_peer(manager, frames, *, timeout=False):
    peer = _managed_stdio(SERVER)
    cancelled = asyncio.Event()
    peer.status.protocol_version = "2025-11-25"
    manager._clients[SERVER] = peer
    manager._servers[SERVER] = peer.status
    manager._tools[TOOL_ID] = create_tool_info(SERVER, TOOL)

    def write(data):
        frame = json.loads(data)
        frames.append(frame)
        if frame["method"] == "notifications/cancelled":
            cancelled.set()
        elif timeout:
            pending = peer.pending_requests[frame["id"]]
            pending.future.set_exception(asyncio.TimeoutError())
        else:
            reply = {"jsonrpc": "2.0", "id": frame["id"], "result": SUCCESS}
            manager._dispatch_downstream_frame(SERVER, peer, reply, manager._clock())

    peer.process.stdin.write.side_effect = write
    return peer, cancelled


async def _modern_peer(manager, frames, monkeypatch):
    # Exercise discovery, admission and the adapter's JSON-RPC serialization in memory.
    config = RemoteMcpServerConfig(
        type="http",
        url="https://peer.invalid/mcp",
        modern={
            "origin": "https://peer.invalid",
            "revision": MODERN_BASE_REVISION,
            "route_allowlist": ["tools/call"],
        },
    )
    definition = parse_modern_definition(SERVER, "custom", config)
    assert not isinstance(definition, str)
    answers = {
        "server/discover": {
            "supportedVersions": [MODERN_BASE_REVISION],
            "capabilities": {"tools": {}},
        },
        "tools/list": {"tools": [{"name": TOOL, "inputSchema": {"type": "object"}}]},
        "tools/call": SUCCESS,
    }

    async def send(_client, request, *, stream):
        assert stream
        frame = json.loads(request.content)
        frames.append(frame)
        result = {"resultType": "complete", **answers[frame["method"]]}
        reply = {"jsonrpc": "2.0", "id": frame["id"], "result": result}

        class Body(httpx2.AsyncByteStream):
            async def __aiter__(self):
                yield json.dumps(reply).encode()

            async def aclose(self):
                pass

        return httpx2.Response(
            200, headers={"Content-Type": "application/json"}, stream=Body()
        )

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    manager.set_modern_upstream_binding("local_stdio")
    await manager.on_modern_config_changed(None, definition)
    assert [f["method"] for f in frames] == ["server/discover", "tools/list"]
    frames.clear()


async def _assert_withheld(server, route, query):
    if route == "modern":
        with pytest.raises(MCPError) as caught:
            await _invoke(server, query)
        error = caught.value.error
        assert (error.code, error.message, error.data) == (
            -31004,
            "Adapter request refused",
            {"reason": "unavailable"},
        )
    else:
        reply = await _invoke(server, query)
        assert reply.is_error is False
        assert len(reply.content) == 1
        assert json.loads(reply.content[0].text) == {
            "error": True,
            "message": "Scoped advisor audit channel failed",
        }
        assert "withheld passage" not in reply.model_dump_json()


@pytest.mark.parametrize("route", ["legacy", "modern"])
@pytest.mark.parametrize("failure", ["before_dispatch", "after_success"])
async def test_scoped_audit_failure_withholds_and_latches(
    tmp_path, monkeypatch, route, failure
):
    server, path = _scoped_server(tmp_path)
    frames = []
    if route == "modern":
        await _modern_peer(server._client_manager, frames, monkeypatch)
    else:
        _legacy_peer(server._client_manager, frames)

    audit = server._scoped_advisor_audit
    assert audit is not None and audit._file is not None
    monkeypatch.setattr(audit._file, "write", Mock(side_effect=OSError("sink failed")))
    if failure == "before_dispatch":
        # A prior write failed. No invocation record is written at preflight.
        with pytest.raises(ScopedAdvisorAuditError, match="write failed"):
            audit.record_invocation(
                gateway_tool="gateway.health",
                terminal_status="success",
                arguments={},
                result={},
            )

    record = Mock(wraps=audit.record_invocation)
    monkeypatch.setattr(audit, "record_invocation", record)
    await _assert_withheld(server, route, "original")
    expected = 0 if failure == "before_dispatch" else 1
    assert len(frames) == record.call_count == expected
    if failure == "after_success":
        (frame,) = frames
        assert frame["method"] == "tools/call"
        assert frame["params"]["name"] == TOOL
        assert frame["params"]["arguments"] == {"query": "original"}
        attempt = record.call_args.kwargs
        assert attempt["gateway_tool"] == "gateway.invoke"
        for key, value in _correlations().items():
            assert attempt["arguments"][key] == value
        assert attempt["terminal_status"] == "success"
        assert attempt["result"]["ok"] is True
        peer_result = attempt["result"]["result"]
        assert peer_result["isError"] is False
        assert peer_result["content"] == SUCCESS["content"]

    assert audit._failed
    assert json.loads(path.read_text())["event"] == "audit.started"
    # A distinct caller action probes the latch. Neither request may be sent now.
    await _assert_withheld(server, route, "new request")
    assert len(frames) == record.call_count == expected


async def test_timeout_label_does_not_replay(tmp_path):
    """An injected timeout exercises cancellation and error mapping, not the timer."""
    server, path = _scoped_server(tmp_path)
    manager = server._client_manager
    frames = []
    peer, cancelled = _legacy_peer(manager, frames, timeout=True)
    try:
        reply = await _invoke(server, "original")
        await asyncio.wait_for(cancelled.wait(), timeout=2)
    finally:
        await manager._teardown_outbound(peer)
        server._scoped_advisor_audit.complete()

    payload = json.loads(reply.content[0].text)
    assert payload["ok"] is False
    assert payload["result"] is None
    (raw_error,) = payload["errors"]
    error = json.loads(raw_error)
    assert error["code"] == "E303"
    assert error["retryable"] is True
    call, notice = frames
    assert call["method"] == "tools/call"
    assert call["params"]["name"] == TOOL
    assert notice["method"] == "notifications/cancelled"
    assert notice["params"]["requestId"] == call["id"]
    assert not peer.pending_requests
    (record,) = _call_records(path)
    assert record["terminal_status"] == "failure"
