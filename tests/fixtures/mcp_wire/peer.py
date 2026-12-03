"""A scriptable downstream peer at the HTTP boundary of the real MCP transport."""

from __future__ import annotations

import json

import httpx2
from mcp.shared.inbound import (
    ERROR_CODE_HTTP_STATUS,
    InboundLadderRejection,
    classify_inbound_request,
)


MODERN = "2026-07-28"
RESOURCE_URI = "wire://catalog/item"
SERVER_INFO = {"name": "wire-peer", "version": "1"}


class WirePeer:
    """A legacy handshake selects the configured revision. None is modern-only."""

    def __init__(self, selected_version: str | None):
        self.selected_version = selected_version
        self.methods: list[str] = []
        self.offers: list[str] = []

    def respond(self, request: httpx2.Request) -> httpx2.Response:
        if request.method != "POST":
            return httpx2.Response(405)
        body = json.loads(request.content)
        method = body["method"]
        self.methods.append(method)
        reply = {"jsonrpc": "2.0", "id": body.get("id")}
        headers = {}
        if method == "initialize":
            offered = body["params"]["protocolVersion"]
            self.offers.append(offered)
            if self.selected_version is None:
                error = {
                    "code": -32022,
                    "message": "Unsupported protocol version",
                    "data": {"supported": [MODERN], "requested": offered},
                }
                return httpx2.Response(400, json={**reply, "error": error})
            result = {
                "protocolVersion": self.selected_version,
                "capabilities": {"tools": {}, "resources": {}},
                "serverInfo": SERVER_INFO,
            }
            headers["Mcp-Session-Id"] = "wire-session"
        elif method == "server/discover" and self.selected_version is None:
            # The SDK's own ladder: the per-request envelope, then the
            # version and method headers against the body.
            verdict = classify_inbound_request(body, headers=request.headers)
            if isinstance(verdict, InboundLadderRejection):
                error = {"code": verdict.code, "message": verdict.message}
                if verdict.data is not None:
                    error["data"] = verdict.data
                status = ERROR_CODE_HTTP_STATUS.get(verdict.code, 200)
                return httpx2.Response(status, json={**reply, "error": error})
            result = {
                "supportedVersions": [MODERN],
                "capabilities": {},
                "ttlMs": 0,
                "cacheScope": "private",
                "resultType": "complete",
                "_meta": {"io.modelcontextprotocol/serverInfo": SERVER_INFO},
            }
        elif self.selected_version is None:
            return httpx2.Response(404)
        elif "Mcp-Session-Id" not in request.headers:
            # 2025-11-25: a session-requiring server returns 400 when the
            # header is missing; 404 is reserved for an unknown session ID.
            return httpx2.Response(400)
        elif request.headers["Mcp-Session-Id"] != "wire-session":
            return httpx2.Response(404)
        elif method == "notifications/initialized":
            return httpx2.Response(202)
        elif method == "resources/list":
            result = {"resources": [{"name": "item", "uri": RESOURCE_URI}]}
        elif method in ("tools/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        elif method == "resources/read" and body["params"]["uri"] == RESOURCE_URI:
            result = {"contents": [{"uri": RESOURCE_URI, "text": "fresh read"}]}
        else:
            # Inside a legacy session a JSON-RPC error is an ordinary reply:
            # 404 is kept for a session the peer does not know.
            error = {"code": -32601, "message": "Method not found"}
            return httpx2.Response(200, json={**reply, "error": error})
        return httpx2.Response(200, headers=headers, json={**reply, "result": result})
