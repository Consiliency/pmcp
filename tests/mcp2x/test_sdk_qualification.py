"""Released-SDK qualification: what mcp 2.2.0 and 2.3.0 each do for pmcp.

Every case is exercised on the installed SDK and compared with the outcome
recorded for that exact release in `MATRIX`. A release with no row fails; an
outcome that is unsupported on a release is asserted there, never skipped.

What is real and what is a double:

* The gateway cases drive the real gateway HTTP app with a wire client.
  `get_tool_input_schema` (SDK 2.3 only) is left unset, so every
  ``Mcp-Param-*`` result here comes from the SDK's ``tools/list`` fallback.
  pmcp's own tools declare no ``x-mcp-header``; the annotated cases add one
  annotation to copies of the real tool schemas.
* The downstream cases enter `ClientManager.connect_server` and use the
  installed SDK's own client transports over in-process HTTP: no socket is
  opened and no transport is replaced by a double.

Run the whole file: the last test fails unless every row was observed. With
``PMCP_TEST_SDK_QUALIFICATION_RECEIPT`` set to a path, that test also writes
the observed rows there as metadata-only JSON. ``PMCP_TEST_EXPECT_MCP_SDK``
names the release a run must have imported.
"""

from __future__ import annotations

import asyncio
import copy
import functools
import importlib.metadata
import inspect
import json
import logging
import os
import sys
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest
from mcp.client.sse import sse_client as real_sse_client
from mcp.client.streamable_http import (
    streamable_http_client as real_streamable_http_client,
)
from mcp.server.lowlevel.server import Server
from mcp.types import RequestParams, Tool
from starlette.testclient import TestClient

from pmcp.client import manager as manager_module
from pmcp.client import sse_limits
from pmcp.client.manager import ClientManager
from pmcp.client.sse_limits import SseEventLimitExceeded
from pmcp.server import GatewayServer
from pmcp.tools.handlers import get_gateway_tool_definitions
from pmcp.transport.http import create_http_app
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig, ServerStatusEnum
from tests.fixtures.mcp_wire.peer import MODERN, WirePeer
from tests.test_mcp_sse_limits import (
    NAME,
    SETTING,
    URL,
    WAIT,
    _Body,
    _Downstream,
    _Fixture,
    _hanging_tool,
    _pending,
    _reports,
    _text_of,
    sse_event,
    text_filling,
    text_result,
    text_result_frame,
)

SDK = importlib.metadata.version("mcp")
FLOOR = "2.2.0"
CANDIDATE = "2.3.0"
EXPECTED_SDK_ENV = "PMCP_TEST_EXPECT_MCP_SDK"
RECEIPT_ENV = "PMCP_TEST_SDK_QUALIFICATION_RECEIPT"

LEGACY = "2025-11-25"
ACCEPT = {"Accept": "application/json, text/event-stream"}
LIMIT = 4096
REPO_ROOT = Path(__file__).resolve().parents[2]
SCOPED_POLICY = REPO_ROOT / "examples" / "scoped-advisor-policy.yaml"

GATEWAY = "gateway"
DOWNSTREAM = "downstream"
MODERN_ERA = "modern"
LEGACY_ERA = "legacy"
STREAMABLE = "streamable-http"
SSE = "sse"
SUPPORTED = "supported"
UNSUPPORTED = "unsupported"

# An observation belongs to exactly one class, so a row cannot call an
# unsupported outcome supported (`test_matrix_is_well_formed`).
SUPPORTED_OBSERVATIONS = frozenset(
    {
        "served",
        "routed",
        "advertised",
        "declared_unset",
        "accepted_dispatched",
        "rejected_header_mismatch",
        "empty_object",
        "omitted",
        "declared",
        "delivered",
        "typed_failure_closed_no_replay",
    }
)
UNSUPPORTED_OBSERVATIONS = frozenset(
    {
        "absent",
        "registration_refused",
        "no_declared_header_unvalidated",
        "policy_hidden_tool_unvalidated",
        "unaudited",
        "not_advertised",
        "method_not_found",
        "delivered_unenforced",
        "refused_no_discovery",
    }
)

Key = tuple[str, str, str, str]
Outcome = tuple[str, str]


def _both(observation: str, support: str) -> dict[str, Outcome]:
    return {FLOOR: (observation, support), CANDIDATE: (observation, support)}


#: (role, peer era, transport, case) -> release -> (observation, support).
MATRIX: dict[Key, dict[str, Outcome]] = {
    # --- pmcp as gateway, 2026-07-28 per-request wire ----------------------
    (GATEWAY, MODERN_ERA, STREAMABLE, "discovery/server-discover"): _both(
        "served", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "handler/custom-request"): _both(
        "routed", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "handler/initialize-override"): _both(
        "registration_refused", UNSUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "extension/declaration"): _both(
        "advertised", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/schema-hook"): {
        FLOOR: ("absent", UNSUPPORTED),
        CANDIDATE: ("declared_unset", SUPPORTED),
    },
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/shipped-schema"): _both(
        "no_declared_header_unvalidated", UNSUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-match"): _both(
        "accepted_dispatched", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-mismatch"): _both(
        "rejected_header_mismatch", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-missing-header"): _both(
        "rejected_header_mismatch", SUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/fallback-policy-scope"): _both(
        "policy_hidden_tool_unvalidated", UNSUPPORTED
    ),
    (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/fallback-audit"): _both(
        "unaudited", UNSUPPORTED
    ),
    # --- pmcp as gateway, initialize/session wire --------------------------
    (GATEWAY, LEGACY_ERA, STREAMABLE, "handler/custom-request"): _both(
        "routed", SUPPORTED
    ),
    (GATEWAY, LEGACY_ERA, STREAMABLE, "extension/declaration"): _both(
        "not_advertised", UNSUPPORTED
    ),
    (GATEWAY, LEGACY_ERA, STREAMABLE, "discovery/server-discover"): _both(
        "method_not_found", UNSUPPORTED
    ),
    (GATEWAY, LEGACY_ERA, STREAMABLE, "initialize/experimental-capability"): {
        FLOOR: ("empty_object", SUPPORTED),
        CANDIDATE: ("omitted", SUPPORTED),
    },
    # --- pmcp as downstream client -----------------------------------------
    (DOWNSTREAM, MODERN_ERA, STREAMABLE, "negotiation/modern-only-peer"): _both(
        "refused_no_discovery", UNSUPPORTED
    ),
    (DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/keyword"): {
        FLOOR: ("absent", UNSUPPORTED),
        CANDIDATE: ("declared", SUPPORTED),
    },
    (DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/at-limit"): _both(
        "delivered", SUPPORTED
    ),
    (DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/over-limit"): {
        FLOOR: ("delivered_unenforced", UNSUPPORTED),
        CANDIDATE: ("typed_failure_closed_no_replay", SUPPORTED),
    },
    (DOWNSTREAM, LEGACY_ERA, SSE, "sse-limit/keyword"): _both("absent", UNSUPPORTED),
    (DOWNSTREAM, LEGACY_ERA, SSE, "sse-limit/over-limit"): _both(
        "delivered_unenforced", UNSUPPORTED
    ),
}

_OBSERVED: dict[Key, dict[str, str]] = {}

Observe = Callable[[Key, str], None]


def _expected(key: Key) -> Outcome:
    outcomes = MATRIX[key]
    if SDK not in outcomes:
        pytest.fail(
            f"mcp {SDK} has no qualification row for {'/'.join(key)}: only "
            f"{sorted(outcomes)} are qualified. Qualify the release and add "
            "its outcomes before installing it."
        )
    return outcomes[SDK]


@pytest.fixture
def observe(request: pytest.FixtureRequest) -> Observe:
    """Compare one observation with the installed release's row and keep it."""

    def _observe(key: Key, observation: str) -> None:
        expected, support = _expected(key)
        assert observation == expected, (
            f"{'/'.join(key)} on mcp {SDK}: observed {observation!r}, "
            f"the matrix records {expected!r}"
        )
        _OBSERVED[key] = {
            "role": key[0],
            "peer_era": key[1],
            "transport": key[2],
            "sdk": SDK,
            "case": key[3],
            "observation": observation,
            "support": support,
            "selector": request.node.nodeid,
        }

    return _observe


# --- the matrix itself ---------------------------------------------------------


def test_installed_release_is_qualified() -> None:
    """The imported SDK is one of the two qualified releases, and the one a
    run that names its release asked for."""
    assert SDK in (FLOOR, CANDIDATE), (
        f"mcp {SDK} is not a qualified release ({FLOOR}, {CANDIDATE})"
    )
    wanted = os.environ.get(EXPECTED_SDK_ENV)
    if wanted is not None:
        assert SDK == wanted, f"this run must import mcp {wanted}, not {SDK}"
    assert sse_limits.sdk_version() == SDK


def test_matrix_is_well_formed() -> None:
    assert not SUPPORTED_OBSERVATIONS & UNSUPPORTED_OBSERVATIONS
    classes = {SUPPORTED: SUPPORTED_OBSERVATIONS, UNSUPPORTED: UNSUPPORTED_OBSERVATIONS}
    for key, outcomes in MATRIX.items():
        assert set(outcomes) == {FLOOR, CANDIDATE}, key
        for release, (observation, support) in outcomes.items():
            assert observation in classes[support], (key, release)
    # A limit the caller sets is enforced on the candidate's streamable
    # transport only: never on the floor and never on legacy SSE.
    for transport, releases in (
        (STREAMABLE, {FLOOR: UNSUPPORTED, CANDIDATE: SUPPORTED}),
        (SSE, {FLOOR: UNSUPPORTED, CANDIDATE: UNSUPPORTED}),
    ):
        for case in ("sse-limit/keyword", "sse-limit/over-limit"):
            outcomes = MATRIX[(DOWNSTREAM, LEGACY_ERA, transport, case)]
            assert {r: s for r, (_, s) in outcomes.items()} == releases, case
    # Both roles and both eras are present.
    assert {(role, era) for role, era, _, _ in MATRIX} == {
        (role, era)
        for role in (GATEWAY, DOWNSTREAM)
        for era in (MODERN_ERA, LEGACY_ERA)
    }


# --- pmcp as gateway -----------------------------------------------------------


def _rpc(method: str, params: dict[str, Any], request_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def _message(response: httpx2.Response) -> dict[str, Any]:
    if response.headers["content-type"].startswith("text/event-stream"):
        # The SDK can prime the SSE stream with an empty data frame.
        (message,) = [
            json.loads(line[5:])
            for line in response.iter_lines()
            if line.startswith("data:") and line[5:].strip()
        ]
        return message
    return response.json()


def _result(response: httpx2.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    return _message(response)["result"]


def _modern(
    method: str, extra: dict[str, str] | None = None, **params: Any
) -> tuple[dict[str, str], dict[str, Any]]:
    headers = {**ACCEPT, "MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    return {**headers, **(extra or {})}, _rpc(method, params)


def _legacy_session(client: TestClient) -> tuple[dict[str, str], dict[str, Any]]:
    """Open an initialize/session connection: its headers and the result."""
    headers = {**ACCEPT, "MCP-Protocol-Version": LEGACY}
    params = {
        "protocolVersion": LEGACY,
        "capabilities": {},
        "clientInfo": {"name": "qualification-client", "version": "1"},
    }
    response = client.post("/mcp", headers=headers, json=_rpc("initialize", params))
    result = _result(response)
    assert result["protocolVersion"] == LEGACY
    headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
    initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    assert client.post("/mcp", headers=headers, json=initialized).status_code == 202
    return headers, result


def _serve(gateway: GatewayServer) -> TestClient:
    assert gateway._server is not None
    return TestClient(create_http_app(gateway._server), base_url="http://127.0.0.1")


@pytest.fixture
def gateway(tmp_path: Path) -> GatewayServer:
    return GatewayServer(project_root=tmp_path, cache_dir=tmp_path)


EXTENSION = "io.pmcp.qualification/probe"
CUSTOM_METHOD = "x-pmcp-qualification/echo"


class _EchoParams(RequestParams):
    word: str = "unset"


def test_custom_handler_extension_and_discovery(
    gateway: GatewayServer, observe: Observe
) -> None:
    """What the Skills lanes need from the upstream SDK: a handler for a
    method the SDK does not know, a declared extension, and discovery that
    reports both eras truthfully."""
    gateway._create_server()
    server = gateway._server
    assert server is not None
    heard: list[str] = []

    async def echo(ctx: Any, params: _EchoParams) -> dict[str, Any]:
        heard.append(params.word)
        return {"echo": params.word}

    server.add_request_handler(CUSTOM_METHOD, _EchoParams, echo)
    server.extensions[EXTENSION] = {"revision": "1"}
    # The handshake is the runner's own: it cannot be replaced by a handler.
    with pytest.raises(ValueError, match="initialize"):
        server.add_request_handler("initialize", _EchoParams, echo)
    observe(
        (GATEWAY, MODERN_ERA, STREAMABLE, "handler/initialize-override"),
        "registration_refused",
    )

    with _serve(gateway) as client:
        headers, body = _modern("server/discover")
        response = client.post("/mcp", headers=headers, json=body)
        assert "Mcp-Session-Id" not in response.headers
        discovered = _result(response)
        assert MODERN in discovered["supportedVersions"]
        assert discovered["capabilities"]["tools"] == {"listChanged": True}
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "discovery/server-discover"), "served"
        )
        assert discovered["capabilities"]["extensions"] == {
            EXTENSION: {"revision": "1"}
        }
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "extension/declaration"), "advertised"
        )

        headers, body = _modern(CUSTOM_METHOD, word="modern")
        assert _result(client.post("/mcp", headers=headers, json=body))["echo"] == (
            "modern"
        )
        # The control: the same request for a method nothing registered.
        headers, body = _modern(CUSTOM_METHOD + "-unregistered", word="modern")
        refused = client.post("/mcp", headers=headers, json=body)
        assert refused.status_code == 404
        assert refused.json()["error"]["code"] == -32601
        assert heard == ["modern"]
        observe((GATEWAY, MODERN_ERA, STREAMABLE, "handler/custom-request"), "routed")

        session, initialized = _legacy_session(client)
        capabilities = initialized["capabilities"]
        assert "extensions" not in capabilities
        observe(
            (GATEWAY, LEGACY_ERA, STREAMABLE, "extension/declaration"), "not_advertised"
        )
        observe(
            (GATEWAY, LEGACY_ERA, STREAMABLE, "initialize/experimental-capability"),
            "empty_object" if capabilities.get("experimental") == {} else "omitted",
        )
        assert "experimental" not in capabilities or capabilities["experimental"] == {}

        reply = client.post(
            "/mcp", headers=session, json=_rpc(CUSTOM_METHOD, {"word": "legacy"}, 2)
        )
        assert _result(reply) == {"echo": "legacy"}
        assert heard == ["modern", "legacy"]
        observe((GATEWAY, LEGACY_ERA, STREAMABLE, "handler/custom-request"), "routed")

        # Discovery is not a method of the session wire: an ordinary JSON-RPC
        # error on an open session, HTTP 200.
        reply = client.post(
            "/mcp", headers=session, json=_rpc("server/discover", {}, 3)
        )
        assert reply.status_code == 200
        assert _message(reply)["error"]["code"] == -32601
        observe(
            (GATEWAY, LEGACY_ERA, STREAMABLE, "discovery/server-discover"),
            "method_not_found",
        )


# The annotation is added to copies of two real tool schemas. `describe` is
# allowed by the scoped-advisor policy and `provision` is not.
HEADER = "Mcp-Param-Target"
ANNOTATED = {"gateway.describe": "tool_id", "gateway.provision": "server_name"}


def _annotated_definitions() -> list[Tool]:
    tools = []
    for tool in get_gateway_tool_definitions():
        if tool.name in ANNOTATED:
            schema = copy.deepcopy(tool.input_schema)
            schema["properties"][ANNOTATED[tool.name]]["x-mcp-header"] = "Target"
            tool = tool.model_copy(update={"input_schema": schema})
        tools.append(tool)
    return tools


class _Calls:
    """One gateway and its counters: listings run, `describe` dispatches and
    audit records written."""

    def __init__(self, gateway: GatewayServer, mocker: Any, audit: Path | None) -> None:
        self.listings = mocker.spy(gateway, "_handle_list_tools")
        self.describes = mocker.spy(gateway._gateway_tools, "describe")
        self._audit = audit
        gateway._create_server()
        # Left unset on purpose: no result below can come from the hook.
        assert getattr(gateway._server, "get_tool_input_schema", None) is None
        self.client = _serve(gateway)

    def audit_records(self) -> int:
        assert self._audit is not None
        return len(self._audit.read_text().splitlines())

    def call(
        self, name: str, arguments: dict[str, Any], headers: dict[str, str]
    ) -> httpx2.Response:
        request_headers, body = _modern(
            "tools/call", headers, name=name, arguments=arguments
        )
        return self.client.post("/mcp", headers=request_headers, json=body)


def _assert_header_mismatch(response: httpx2.Response) -> None:
    assert response.status_code == 400
    assert response.headers["content-type"].startswith("application/json")
    body = response.json()
    assert (body["jsonrpc"], body["id"]) == ("2.0", 1)
    assert body["error"]["code"] == -32020


def test_schema_hook_is_candidate_only(
    gateway: GatewayServer, observe: Observe
) -> None:
    """`get_tool_input_schema` exists from SDK 2.3.0, and pmcp never sets it."""
    declared = "get_tool_input_schema" in inspect.signature(Server.__init__).parameters
    gateway._create_server()
    server = gateway._server
    if declared:
        assert server.get_tool_input_schema is None  # type: ignore[union-attr]
    else:
        assert not hasattr(server, "get_tool_input_schema")
    observe(
        (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/schema-hook"),
        "declared_unset" if declared else "absent",
    )


def test_shipped_schemas_declare_no_param_header(
    gateway: GatewayServer, mocker: Any, observe: Observe
) -> None:
    """pmcp's own tool schemas carry no `x-mcp-header`, so no `Mcp-Param-*`
    header is checked against them. The listing still runs once for a call
    that has arguments or such a header, and not otherwise."""
    for tool in get_gateway_tool_definitions():
        assert "x-mcp-header" not in json.dumps(tool.input_schema), tool.name
    calls = _Calls(gateway, mocker, None)
    arguments = {"tool_id": "absent::tool"}
    with calls.client:
        for headers in ({}, {HEADER: "absent::tool"}, {HEADER: "another::tool"}):
            before = calls.listings.await_count
            _result(calls.call("gateway.describe", arguments, headers))
            assert calls.listings.await_count == before + 1
        assert calls.describes.await_count == 3
        before = calls.listings.await_count
        _result(calls.call("gateway.health", {}, {}))
        assert calls.listings.await_count == before
    observe(
        (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/shipped-schema"),
        "no_declared_header_unvalidated",
    )


def test_annotated_param_header_is_checked_through_the_listing(
    gateway: GatewayServer,
    mocker: Any,
    monkeypatch: pytest.MonkeyPatch,
    observe: Observe,
) -> None:
    """With one annotated property, a matching header is served and a
    mismatched or missing one is refused before dispatch. Each verdict costs
    one run of the gateway's own `tools/list` handler."""
    monkeypatch.setattr(
        "pmcp.server.get_gateway_tool_definitions", _annotated_definitions
    )
    calls = _Calls(gateway, mocker, None)
    arguments = {"tool_id": "absent::tool"}
    with calls.client:
        _result(calls.call("gateway.describe", arguments, {HEADER: "absent::tool"}))
        assert (calls.listings.await_count, calls.describes.await_count) == (1, 1)
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-match"),
            "accepted_dispatched",
        )

        refused = calls.call("gateway.describe", arguments, {HEADER: "another::tool"})
        _assert_header_mismatch(refused)
        assert (calls.listings.await_count, calls.describes.await_count) == (2, 1)
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-mismatch"),
            "rejected_header_mismatch",
        )

        _assert_header_mismatch(calls.call("gateway.describe", arguments, {}))
        assert (calls.listings.await_count, calls.describes.await_count) == (3, 1)
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/annotated-missing-header"),
            "rejected_header_mismatch",
        )


def test_listing_fallback_follows_policy_and_writes_no_audit(
    tmp_path: Path, mocker: Any, monkeypatch: pytest.MonkeyPatch, observe: Observe
) -> None:
    """The fallback listing is the caller's policy-filtered catalog and is
    not an audited event. A tool the policy hides has no schema there, so its
    header is not checked and dispatch refuses the call; a header refusal
    happens before dispatch and leaves no audit record."""
    monkeypatch.setattr(
        "pmcp.server.get_gateway_tool_definitions", _annotated_definitions
    )
    audit = tmp_path / "audit.jsonl"
    gateway = GatewayServer(
        project_root=tmp_path,
        cache_dir=tmp_path,
        policy_path=SCOPED_POLICY,
        audit_jsonl=audit,
    )
    calls = _Calls(gateway, mocker, audit)
    started = calls.audit_records()
    with calls.client:
        # Allowed tool, mismatched header: refused, listed once, unrecorded.
        refused = calls.call(
            "gateway.describe", {"tool_id": "absent::tool"}, {HEADER: "another::tool"}
        )
        _assert_header_mismatch(refused)
        assert calls.listings.await_count == 1
        assert calls.describes.await_count == 0
        assert calls.audit_records() == started

        # Allowed tool, matching header: dispatched, and only the invocation
        # is recorded. The listing that validated it is not.
        _result(
            calls.call(
                "gateway.describe",
                {"tool_id": "absent::tool"},
                {HEADER: "absent::tool"},
            )
        )
        assert calls.listings.await_count == 2
        assert calls.describes.await_count == 1
        assert calls.audit_records() == started + 1
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/fallback-audit"), "unaudited"
        )

        # Hidden tool, mismatched header: the listing ran and did not name
        # it, so the header passed unchecked and policy refused at dispatch.
        hidden = calls.call(
            "gateway.provision", {"server_name": "absent"}, {HEADER: "another"}
        )
        text = _result(hidden)["content"][0]["text"]
        assert json.loads(text) == {
            "error": True,
            "message": "Gateway tool blocked by policy: gateway.provision",
        }
        assert calls.listings.await_count == 3
        assert calls.audit_records() == started + 2
        observe(
            (GATEWAY, MODERN_ERA, STREAMABLE, "mcp-param/fallback-policy-scope"),
            "policy_hidden_tool_unvalidated",
        )


# --- pmcp as downstream client -------------------------------------------------


def test_wire_peer_applies_the_modern_ladder_and_session_errors() -> None:
    """The scripted peer used for the downstream rows refuses a discovery
    request whose envelope or headers are wrong, and answers an unknown
    method on an open legacy session with an ordinary JSON-RPC error."""
    modern_only = WirePeer(None)
    with httpx2.Client(transport=httpx2.MockTransport(modern_only.respond)) as wire:
        headers, body = _modern("server/discover")
        accepted = wire.post("https://wire.invalid/mcp", headers=headers, json=body)
        assert accepted.status_code == 200
        assert accepted.json()["result"]["supportedVersions"] == [MODERN]
        for broken_headers, broken_body, code in (
            ({**headers, "Mcp-Method": "tools/list"}, body, -32020),
            ({**headers, "MCP-Protocol-Version": LEGACY}, body, -32020),
            (headers, _rpc("server/discover", {}), -32602),
        ):
            refused = wire.post(
                "https://wire.invalid/mcp", headers=broken_headers, json=broken_body
            )
            assert refused.status_code == 400
            assert refused.json()["error"]["code"] == code

    legacy = WirePeer(LEGACY)
    with httpx2.Client(transport=httpx2.MockTransport(legacy.respond)) as wire:
        opened = wire.post(
            "https://wire.invalid/mcp",
            json=_rpc("initialize", {"protocolVersion": LEGACY}),
        )
        session = {"Mcp-Session-Id": opened.headers["Mcp-Session-Id"]}
        unknown = _rpc("server/discover", {}, 2)
        inside = wire.post("https://wire.invalid/mcp", headers=session, json=unknown)
        assert inside.status_code == 200
        assert inside.json() == {
            "jsonrpc": "2.0",
            "id": 2,
            "error": {"code": -32601, "message": "Method not found"},
        }
        outside = wire.post("https://wire.invalid/mcp", json=unknown)
        assert outside.status_code == 400
        stale = wire.post(
            "https://wire.invalid/mcp",
            headers={"Mcp-Session-Id": "expired-session"},
            json=unknown,
        )
        assert stale.status_code == 404


async def test_modern_only_peer_is_refused_without_discovery(
    monkeypatch: pytest.MonkeyPatch, observe: Observe
) -> None:
    """pmcp's downstream client speaks the session wire only: a peer that
    serves 2026-07-28 alone is not connected, is never sent a discovery
    request and receives no ordinary call."""
    peer = WirePeer(None)
    monkeypatch.setattr(
        "pmcp.client.manager.httpx2.AsyncClient",
        functools.partial(
            httpx2.AsyncClient, transport=httpx2.MockTransport(peer.respond)
        ),
    )
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="streamable-http", url="https://wire.invalid/mcp"
        ),
    )
    manager = ClientManager()
    try:
        errors = await asyncio.wait_for(
            manager.connect_server(config, retry=False), WAIT
        )
        assert errors
        assert manager.get_server_status("peer").status == ServerStatusEnum.ERROR
        assert peer.methods and set(peer.methods) == {"initialize"}
    finally:
        await manager.disconnect_all()
    observe(
        (DOWNSTREAM, MODERN_ERA, STREAMABLE, "negotiation/modern-only-peer"),
        "refused_no_discovery",
    )


def _at_limit(expected: dict[str, str], tool: str) -> Callable[..., _Body]:
    def reply(request_id: Any, params: dict[str, Any]) -> _Body:
        expected[tool] = text_filling(request_id, LIMIT)
        return _Body([sse_event(text_result(request_id, expected[tool]))])

    return reply


def _over_limit(expected: dict[str, str], tool: str) -> Callable[..., _Body]:
    def reply(request_id: Any, params: dict[str, Any]) -> _Body:
        expected[tool] = text_filling(request_id, LIMIT + 1)
        return _Body([sse_event(text_result(request_id, expected[tool]))])

    return reply


async def test_streamable_http_event_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, observe: Observe
) -> None:
    """The production streamable-HTTP path over the installed SDK's own
    transport, with the limit set to 4096 bytes. The candidate enforces it:
    typed failure, connection closed, next call on a new connection, nothing
    replayed. The floor cannot be given a limit, says so, and delivers the
    larger event whole."""
    monkeypatch.setenv(SETTING, str(LIMIT))
    caplog.set_level(logging.INFO)
    enforced = "max_sse_event_size" in (
        inspect.signature(real_streamable_http_client).parameters
    )
    assert sse_limits.accepts_limit_keyword(real_streamable_http_client) is enforced
    observe(
        (DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/keyword"),
        "declared" if enforced else "absent",
    )

    assert manager_module.streamable_http_client is real_streamable_http_client
    fixture = _Fixture(monkeypatch, f"mcp SDK {SDK} streamable_http_client")
    expected: dict[str, str] = {}
    # Tools are indexed at connect, so all four exist before it.
    fixture.tool("exact", _at_limit(expected, "exact"))
    fixture.tool("big", _over_limit(expected, "big"))
    fixture.tool("hang", _hanging_tool(fixture.server))
    fixture.tool("small", lambda request_id, params: text_result_frame(request_id))
    try:
        managed = await fixture.connect()
        state = "supported" if enforced else "unsupported"
        assert _reports(caplog) == [
            f"[{NAME}] SSE event limit: transport=streamable-http mcp_sdk={SDK} "
            f"limit_bytes={LIMIT} enforcement={state}"
        ]
        passed = fixture.opened[0]["kwargs"]
        assert passed.get("max_sse_event_size") == (LIMIT if enforced else None)
        assert ("max_sse_event_size" in passed) is enforced
        assert managed.sse_event_limit == (LIMIT if enforced else None)

        result = await asyncio.wait_for(fixture.call("exact"), WAIT)
        assert _text_of(result) == expected["exact"]
        observe((DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/at-limit"), "delivered")

        if enforced:
            await _overflow_is_typed_and_not_replayed(fixture, managed)
            observation = "typed_failure_closed_no_replay"
        else:
            result = await asyncio.wait_for(fixture.call("big"), WAIT)
            assert _text_of(result) == expected["big"]
            assert managed.status.status == ServerStatusEnum.ONLINE
            assert fixture.manager._clients[NAME] is managed
            assert len(fixture.opened) == 1
            assert fixture.server.calls.count("tools/call:big") == 1
            observation = "delivered_unenforced"
        observe(
            (DOWNSTREAM, LEGACY_ERA, STREAMABLE, "sse-limit/over-limit"), observation
        )
    finally:
        await fixture.close()


async def _overflow_is_typed_and_not_replayed(fixture: _Fixture, managed: Any) -> None:
    owner, reader = managed.transport_owner_task, managed.read_task
    http_client = fixture.shim.clients[0]

    waiting = [fixture.call("hang"), fixture.call("hang")]
    await _pending(managed, 2)
    outcomes = await asyncio.wait_for(
        asyncio.gather(*waiting, fixture.call("big"), return_exceptions=True), WAIT
    )
    assert [type(o) for o in outcomes] == [SseEventLimitExceeded] * 3, outcomes
    assert {o.limit_bytes for o in outcomes} == {LIMIT}
    assert managed.pending_requests == {}
    assert managed.status.status == ServerStatusEnum.OFFLINE

    await fixture.settle(managed)
    assert reader.done() and not reader.cancelled() and reader.exception() is None
    # The transport was left in the task that entered it, and its HTTP
    # client closed with it.
    assert owner.done() and not owner.cancelled() and owner.exception() is None
    opened = fixture.opened[0]
    assert opened["entered_in"] is owner and opened["exited_in"] is owner
    assert http_client.is_closed
    assert NAME not in fixture.manager._clients
    assert fixture.reconnects == []

    # The next request starts a new connection; the failed call is not sent
    # again.
    assert fixture.manager.is_lazy_server(NAME)
    assert await asyncio.wait_for(fixture.manager.ensure_connected(NAME), WAIT)
    assert fixture.manager._clients[NAME] is not managed
    assert fixture.opened[1]["before"] == [(True, True)]
    result = await asyncio.wait_for(fixture.call("small"), WAIT)
    assert _text_of(result) == "small result"
    assert fixture.server.calls.count("initialize") == 2
    assert fixture.server.calls.count("tools/call:big") == 1
    assert fixture.server.calls.count("tools/call:small") == 1
    assert fixture.reconnects == []


class _Feed(httpx2.AsyncByteStream):
    """The body of a legacy SSE stream: whatever is queued, until closed."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def __aiter__(self) -> AsyncIterator[bytes]:
        while (chunk := await self.queue.get()) is not None:
            yield chunk

    async def aclose(self) -> None:
        self.queue.put_nowait(None)


class _LegacySseServer(httpx2.AsyncBaseTransport):
    """An HTTP+SSE MCP server in process: ``GET`` opens the event stream and
    names the message endpoint, each ``POST`` there is answered on the
    stream."""

    def __init__(self) -> None:
        self.rpc = _Downstream()
        self.feed = _Feed()
        self.calls: list[str] = []

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        if request.method == "GET":
            self.feed.queue.put_nowait(
                b"event: endpoint\ndata: /messages?sessionId=q\n\n"
            )
            return httpx2.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=self.feed,
                request=request,
            )
        payload = json.loads(await request.aread())
        method = payload.get("method")
        if method == "tools/call":
            tool = payload["params"]["name"]
            self.calls.append(f"tools/call:{tool}")
            reply = self.rpc.tools[tool](payload["id"], payload["params"])
        else:
            self.calls.append(str(method))
            reply = self.rpc.control_reply(payload)
        if reply is not None:
            self.feed.queue.put_nowait(sse_event(json.dumps(reply)))
        return httpx2.Response(202, request=request)


async def test_legacy_sse_takes_no_limit(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, observe: Observe
) -> None:
    """The legacy HTTP+SSE transport is unchanged on both releases: it takes
    no limit, pmcp reports that, and an event larger than the configured
    limit arrives whole. Entered through `ClientManager`, over the installed
    SDK's own `sse_client`."""
    monkeypatch.setenv(SETTING, str(LIMIT))
    caplog.set_level(logging.INFO)
    assert "max_sse_event_size" not in inspect.signature(real_sse_client).parameters
    assert not sse_limits.accepts_limit_keyword(real_sse_client)
    observe((DOWNSTREAM, LEGACY_ERA, SSE, "sse-limit/keyword"), "absent")

    server = _LegacySseServer()
    expected: dict[str, str] = {}
    server.rpc.tools["big"] = lambda request_id, params: json.loads(
        text_result(
            request_id, expected.setdefault("big", text_filling(request_id, LIMIT + 1))
        )
    )

    def in_process(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
    ) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(
            transport=server, headers=headers, timeout=timeout, auth=auth
        )

    assert manager_module.sse_client is real_sse_client
    monkeypatch.setattr(
        manager_module,
        "sse_client",
        functools.partial(real_sse_client, httpx_client_factory=in_process),
    )
    manager = ClientManager()
    config = ResolvedServerConfig(
        name=NAME, source="user", config=RemoteMcpServerConfig(type="sse", url=URL)
    )
    try:
        errors = await asyncio.wait_for(
            manager.connect_server(config, retry=False), WAIT
        )
        assert errors == [], errors
        managed = manager._clients[NAME]
        assert _reports(caplog) == [
            f"[{NAME}] SSE event limit: transport=sse mcp_sdk={SDK} "
            f"limit_bytes={LIMIT} enforcement=unsupported"
        ]
        assert managed.sse_event_limit is None

        result = await asyncio.wait_for(
            manager.call_tool(f"{NAME}::big", {}, timeout_ms=int(WAIT * 1000)), WAIT
        )
        assert _text_of(result) == expected["big"]
        assert managed.status.status == ServerStatusEnum.ONLINE
        assert server.calls.count("tools/call:big") == 1
        assert server.calls.count("initialize") == 1
    finally:
        await asyncio.wait_for(manager.disconnect_all(), WAIT)
    observe(
        (DOWNSTREAM, LEGACY_ERA, SSE, "sse-limit/over-limit"), "delivered_unenforced"
    )


# --- the receipt -----------------------------------------------------------------


def test_every_row_was_observed() -> None:
    """Last on purpose: every row of the matrix was exercised in this run.
    A row that was skipped, deselected or never reached is a failure here,
    so run the whole file."""
    missing = sorted("/".join(key) for key in set(MATRIX) - set(_OBSERVED))
    assert not missing, f"rows not observed in this run: {missing}"
    assert set(_OBSERVED) == set(MATRIX)
    destination = os.environ.get(RECEIPT_ENV)
    if destination:
        receipt = {
            "schema_version": 1,
            "sdk": SDK,
            "python": ".".join(map(str, sys.version_info[:3])),
            "rows": [_OBSERVED[key] for key in sorted(_OBSERVED)],
        }
        Path(destination).write_text(
            json.dumps(receipt, indent=2, sort_keys=True) + "\n"
        )
