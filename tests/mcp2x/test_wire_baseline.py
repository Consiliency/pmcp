"""Streamable HTTP wire controls for PMCP as both gateway and downstream client."""

from __future__ import annotations

import json
import time
from functools import partial
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.testclient import TestClient

from pmcp.client.manager import ClientManager, UnsupportedProtocolVersion
from pmcp.server import GatewayServer
from pmcp.transport.http import create_http_app
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig, ServerStatusEnum
from tests.fixtures.mcp_wire.peer import MODERN, RESOURCE_URI, WirePeer


LEGACY = "2025-11-25"
LEGACY_REVISIONS = (LEGACY, "2025-06-18", "2025-03-26", "2024-11-05")
ACCEPT = {"Accept": "application/json, text/event-stream"}


def _rpc(method: str, params: dict, request_id: int) -> dict:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def _result(response: httpx2.Response, request_id: int) -> dict:
    assert response.status_code == 200
    if response.headers["content-type"].startswith("text/event-stream"):
        # The SDK can prime the SSE stream with an empty data frame.
        (message,) = [
            json.loads(line[5:])
            for line in response.iter_lines()
            if line.startswith("data:") and line[5:].strip()
        ]
    else:
        message = response.json()
    assert message["jsonrpc"] == "2.0"
    assert message["id"] == request_id
    return message["result"]


def _open_session(client: TestClient, version: str) -> dict[str, str]:
    headers = {**ACCEPT, "MCP-Protocol-Version": version}
    params = {
        "protocolVersion": version,
        "capabilities": {},
        "clientInfo": {"name": "wire-client", "version": "1"},
    }
    response = client.post("/mcp", headers=headers, json=_rpc("initialize", params, 1))
    assert _result(response, 1)["protocolVersion"] == version
    headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert client.post("/mcp", headers=headers, json=initialized).status_code == 202
    return headers


@pytest.fixture
def gateway(tmp_path: Path) -> GatewayServer:
    return GatewayServer(project_root=tmp_path, cache_dir=tmp_path)


def _gateway_client(gateway: GatewayServer) -> TestClient:
    gateway._create_server()
    assert gateway._server is not None
    return TestClient(create_http_app(gateway._server), base_url="http://127.0.0.1")


def _modern_request(method: str, **params: Any) -> tuple[dict[str, str], dict]:
    headers = {**ACCEPT, "MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    return headers, _rpc(method, params, 1)


@pytest.mark.parametrize("method", ["server/discover", "tools/list"])
def test_gateway_modern_discovery_and_cache_defaults(gateway, method):
    with _gateway_client(gateway) as client:
        headers, body = _modern_request(method)
        response = client.post("/mcp", headers=headers, json=body)
        assert "Mcp-Session-Id" not in response.headers
        result = _result(response, 1)
        assert result["cacheScope"] == "private"
        assert result["ttlMs"] == 0
        if method == "server/discover":
            assert MODERN in result["supportedVersions"]
        else:
            assert "gateway.health" in {tool["name"] for tool in result["tools"]}


@pytest.mark.parametrize(
    ("header", "mismatch"),
    [
        ("MCP-Protocol-Version", "2099-01-01"),
        ("Mcp-Method", "tools/list"),
        ("Mcp-Name", "gateway.list_pending"),
    ],
)
def test_gateway_modern_header_mismatch(gateway, mocker, header, mismatch):
    dispatch = mocker.spy(gateway._gateway_tools, "health")
    headers, body = _modern_request("tools/call", name="gateway.health", arguments={})
    with _gateway_client(gateway) as client:
        refused = client.post("/mcp", headers={**headers, header: mismatch}, json=body)
        assert refused.status_code == 400
        error = refused.json()
        assert error["jsonrpc"] == "2.0"
        assert error["id"] == body["id"]
        assert error["error"]["code"] == -32020
        dispatch.assert_not_awaited()

        result = _result(client.post("/mcp", headers=headers, json=body), body["id"])
        assert json.loads(result["content"][0]["text"])["servers"] == []
        dispatch.assert_awaited_once()


@pytest.mark.parametrize("version", LEGACY_REVISIONS)
def test_gateway_legacy_initialize_and_list(gateway, version):
    with _gateway_client(gateway) as client:
        headers = _open_session(client, version)
        result = _result(
            client.post("/mcp", headers=headers, json=_rpc("tools/list", {}, 2)), 2
        )
        assert "gateway.health" in {tool["name"] for tool in result["tools"]}
        assert "cacheScope" not in result and "ttlMs" not in result


def test_gateway_legacy_idle_expiry_and_fresh_read(gateway, mocker, monkeypatch):
    idle_seconds = 1
    monkeypatch.setattr(
        "pmcp.transport.http.StreamableHTTPSessionManager",
        partial(StreamableHTTPSessionManager, session_idle_timeout=idle_seconds),
    )
    dispatch = mocker.spy(gateway, "_handle_list_tools")
    with _gateway_client(gateway) as client:
        first = _open_session(client, LEGACY)
        read = _rpc("tools/list", {}, 2)
        assert _result(client.post("/mcp", headers=first, json=read), 2)["tools"]
        assert dispatch.await_count == 1

        time.sleep(idle_seconds + 2)
        expired = client.post("/mcp", headers=first, json=_rpc("tools/list", {}, 3))
        assert expired.status_code == 404
        body = expired.json()
        assert (body["jsonrpc"], body["id"], body["error"]["code"]) == (
            "2.0",
            None,
            -32600,
        )
        # Either side of the SDK's expiry cleanup: the session is already
        # discarded, or the request lands while it is being terminated.
        assert body["error"]["message"] in {
            "Session not found",
            "Not Found: Session has been terminated",
        }
        assert dispatch.await_count == 1

        fresh = _open_session(client, LEGACY)
        assert fresh["Mcp-Session-Id"] != first["Mcp-Session-Id"]
        result = _result(client.post("/mcp", headers=fresh, json=read), 2)
        assert "gateway.health" in {tool["name"] for tool in result["tools"]}
        assert dispatch.await_count == 2


@pytest.fixture
def downstream(monkeypatch):
    client_factory = httpx2.AsyncClient
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="streamable-http", url="https://wire.invalid/mcp"
        ),
    )

    def install(selected_version):
        peer = WirePeer(selected_version)
        # Replace only HTTP I/O. The SDK serializes and parses each POST and
        # ClientManager owns initialization, capability indexing and reads.
        monkeypatch.setattr(
            "pmcp.client.manager.httpx2.AsyncClient",
            partial(client_factory, transport=httpx2.MockTransport(peer.respond)),
        )
        return peer, config

    return install


@pytest.mark.asyncio
@pytest.mark.parametrize("version", LEGACY_REVISIONS)
async def test_downstream_legacy_initialize_and_read(downstream, version):
    peer, config = downstream(version)
    manager = ClientManager()
    try:
        assert await manager.connect_server(config, retry=False) == []
        status = manager.get_server_status(config.name)
        assert status.status == ServerStatusEnum.ONLINE
        assert status.protocol_version == version
        result = await manager.read_resource(f"peer::{RESOURCE_URI}")
        assert result["contents"] == [{"uri": RESOURCE_URI, "text": "fresh read"}]
        assert peer.offers == [LEGACY]
        assert peer.methods[:2] == ["initialize", "notifications/initialized"]
        assert peer.methods.count("resources/read") == 1
        assert "server/discover" not in peer.methods
    finally:
        await manager.disconnect_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("public", [False, True])
async def test_downstream_modern_only_negotiation_unsupported(downstream, public):
    peer, config = downstream(None)
    headers, body = _modern_request("server/discover")
    with httpx2.Client(transport=httpx2.MockTransport(peer.respond)) as control:
        result = _result(control.post(config.config.url, headers=headers, json=body), 1)
        assert result["supportedVersions"] == [MODERN]
    manager = ClientManager()
    try:
        if public:
            assert await manager.connect_server(config) == [
                f"Failed to connect to {config.name}: "
                "UnsupportedProtocolVersion: downstream protocol is unsupported"
            ]
        else:
            with pytest.raises(UnsupportedProtocolVersion):
                await manager._connect_streamable_http(config)
        assert manager.get_server_status(config.name).status == ServerStatusEnum.ERROR
        assert peer.offers == [LEGACY]
        assert peer.methods == ["server/discover", "initialize"]
        assert config.name not in manager._clients
    finally:
        await manager.disconnect_all()


@pytest.mark.asyncio
@pytest.mark.parametrize("public", [False, True])
async def test_downstream_unknown_selection_refused(downstream, public):
    peer, config = downstream("2099-01-01")
    manager = ClientManager()
    try:
        if public:
            assert await manager.connect_server(config) == [
                f"Failed to connect to {config.name}: "
                "UnsupportedProtocolVersion: downstream protocol is unsupported"
            ]
        else:
            with pytest.raises(UnsupportedProtocolVersion):
                await manager._connect_streamable_http(config)
        assert manager.get_server_status(config.name).status == ServerStatusEnum.ERROR
        assert peer.offers == [LEGACY]
        assert peer.methods == ["initialize"]
        assert config.name not in manager._clients
        assert not manager.get_all_tools()
    finally:
        await manager.disconnect_all()
