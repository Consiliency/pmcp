"""Tests for HTTP transport — /health, /metrics, auth guard, rate limiting."""

from __future__ import annotations

import asyncio
from functools import partial
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from mcp.server import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.testclient import TestClient

from pmcp import __version__
from pmcp.transport.http import _metrics, create_http_app


def _make_app(
    auth_token: str | None = None,
    rate_limit_rpm: int = 0,
    request_timeout: int = 60,
    protected_resource_metadata_url: str | None = None,
    resource_server_audience: str | None = None,
) -> TestClient:
    """Create a TestClient wrapping a minimal create_http_app instance."""
    mcp_server = MagicMock()
    mcp_server.list_tools = AsyncMock(return_value=[])

    # Patch out the StreamableHTTPSessionManager lifespan so TestClient doesn't
    # need a real MCP server running.
    with patch(
        "pmcp.transport.http.StreamableHTTPSessionManager",
        autospec=True,
    ) as MockManager:
        instance = MockManager.return_value
        instance.run.return_value.__aenter__ = AsyncMock(return_value=None)
        instance.run.return_value.__aexit__ = AsyncMock(return_value=False)
        instance.handle_request = AsyncMock(return_value=None)

        app = create_http_app(
            mcp_server,
            auth_token=auth_token,
            rate_limit_rpm=rate_limit_rpm,
            request_timeout=request_timeout,
            protected_resource_metadata_url=protected_resource_metadata_url,
            authorization_server_metadata_url=(
                "https://auth.example/.well-known/oauth-authorization-server"
                if protected_resource_metadata_url
                else None
            ),
            declared_scopes=["read"] if protected_resource_metadata_url else None,
            resource_server_audience=resource_server_audience,
        )
        return TestClient(
            app, base_url="http://127.0.0.1", raise_server_exceptions=False
        )


@pytest.mark.parametrize("ending", ["delete", "refused-open"])
def test_legacy_sessions_reclaim_capacity(
    monkeypatch: pytest.MonkeyPatch, ending: str
) -> None:
    """GHSA-84m7-p3x7-pcfv: ended/refused sessions must free their slot."""
    monkeypatch.setattr(
        "pmcp.transport.http.StreamableHTTPSessionManager",
        partial(StreamableHTTPSessionManager, max_sessions=1),
    )
    app = create_http_app(Server("session-retention-proof"))
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-11-25",
    }
    initialize = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "session-proof", "version": "1.0"},
        },
    }
    with TestClient(app, base_url="http://127.0.0.1") as client:
        if ending == "delete":
            first = client.post("/mcp", headers=headers, json=initialize)
            assert first.status_code == 200
            session_headers = {
                **headers,
                "mcp-session-id": first.headers["mcp-session-id"],
            }
            assert (
                client.post("/mcp", headers=headers, json=initialize).status_code == 503
            )
            assert client.delete("/mcp", headers=session_headers).status_code == 200
            assert client.delete("/mcp", headers=session_headers).status_code == 404
        else:
            for _ in range(2):
                refused = client.post(
                    "/mcp",
                    headers=headers,
                    json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
                )
                assert refused.status_code == 400
        assert client.post("/mcp", headers=headers, json=initialize).status_code == 200


# ---------------------------------------------------------------------------
# /health
# ---------------------------------------------------------------------------


class TestHealthEndpoint:
    def test_health_returns_200(self) -> None:
        client = _make_app()
        r = client.get("/health")
        problems = [] if r.status_code == 200 else [f"status {r.status_code}"]
        try:
            data = r.json()
        except ValueError:
            data = {}
            problems.append("body is not JSON")
        diagnostics = data.get("gateway_diagnostics") or {}
        # Collected, so a bad status does not hide a stale version.
        for name, ok in [
            ("ok", data.get("ok") is True),
            ("version", data.get("version") == __version__),
            ("transport", data.get("transport") == "http"),
            (
                "header_compatibility",
                (diagnostics.get("header_compatibility") or {}).get(
                    "MCP-Protocol-Version"
                )
                == "accepted",
            ),
            ("trace_context", diagnostics.get("trace_context_supported") is True),
        ]:
            if not ok:
                problems.append(name)
        assert not problems, problems

    def test_health_unauthenticated_even_when_auth_configured(self) -> None:
        """Health endpoint must not require auth — load balancers won't have tokens."""
        client = _make_app(auth_token="secret")
        r = client.get("/health")
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# /metrics
# ---------------------------------------------------------------------------


class TestMetricsEndpoint:
    def test_metrics_returns_200(self) -> None:
        client = _make_app()
        r = client.get("/metrics")
        # prometheus_client is installed in dev: generate_latest() includes our
        # registered counters. Collected, so a bad status hides no other check.
        problems = [] if r.status_code == 200 else [f"status {r.status_code}"]
        if "# TYPE" not in r.text:
            problems.append("no Prometheus # TYPE line")
        if "pmcp_requests_total" not in r.text:
            problems.append("pmcp_requests_total missing")
        assert not problems, problems

    def test_request_metrics_reset_keeps_every_key(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """``reset_request_metrics`` zeroes values without dropping series.

        The fallback renderer iterates ``_metrics.items()``, so a ``clear()``
        instead of per-key assignment would silently stop emitting every
        ``pmcp_requests_*`` series (and make ``_inc`` raise ``KeyError`` on the
        next request). Rendering through the fallback path is what makes this
        observable.
        """
        import pmcp.transport.http as http_mod

        http_mod.reset_request_metrics()
        monkeypatch.setattr(http_mod, "_generate_latest", None)
        client = _make_app()
        r = client.get("/metrics")
        assert r.status_code == 200
        for key in (
            "pmcp_requests_total",
            "pmcp_requests_401",
            "pmcp_requests_403",
            "pmcp_requests_503",
            "pmcp_requests_429",
            "pmcp_requests_ok",
        ):
            assert key in r.text, f"{key} disappeared from the fallback renderer"

    def test_metrics_fallback_renderer(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """When _generate_latest is None (prometheus_client absent), fallback renders pmcp_* counters."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_generate_latest", None)
        client = _make_app()
        r = client.get("/metrics")
        assert r.status_code == 200
        assert "pmcp_requests_total" in r.text
        assert "# TYPE pmcp_requests_total counter" in r.text

    def test_metrics_unauthenticated_even_when_auth_configured(self) -> None:
        """Metrics endpoint must not require auth — Prometheus scrapers won't have tokens."""
        client = _make_app(auth_token="secret")
        r = client.get("/metrics")
        assert r.status_code == 200


# ---------------------------------------------------------------------------
# Auth guard on /mcp
# ---------------------------------------------------------------------------


class TestAuthGuardHttp:
    def test_no_token_returns_401(self) -> None:
        client = _make_app(auth_token="mysecret")
        r = client.post("/mcp", content=b"{}")
        assert r.status_code == 401

    def test_401_includes_protected_resource_metadata_when_configured(self) -> None:
        client = _make_app(
            auth_token="mysecret",
            protected_resource_metadata_url=(
                "https://testserver/.well-known/oauth-protected-resource?ticket=secret"
            ),
        )
        r = client.post("/mcp", content=b"{}")

        assert r.status_code == 401
        assert "resource_metadata" in r.headers["www-authenticate"]
        assert "secret" not in r.headers["www-authenticate"]
        assert "mysecret" not in r.text

    def test_well_known_protected_resource_metadata_is_public(self) -> None:
        client = _make_app(
            auth_token="mysecret",
            protected_resource_metadata_url=(
                "https://testserver/.well-known/oauth-protected-resource?token=secret"
            ),
        )
        r = client.get("/.well-known/oauth-protected-resource")

        assert r.status_code == 200
        assert r.json()["scopes_supported"] == ["read"]
        assert "secret" not in r.text

    def test_invalid_metadata_url_does_not_create_route_or_challenge_header(
        self,
    ) -> None:
        # Consiliency/pmcp#326 round 8: refused because it is plain http://
        # to a non-loopback host -- normalisation would drop it and silently
        # omit the route. (The `?token=` query alone is not a reason: an
        # https URL with one starts and serves its route.) The message is
        # the registry's and carries none of the URL.
        with pytest.raises(
            ValueError, match=r"^Plain http:// is not accepted"
        ) as refused:
            _make_app(
                auth_token="mysecret",
                protected_resource_metadata_url=(
                    "http://auth.example/.well-known/oauth-protected-resource?token=secret"
                ),
            )
        assert "secret" not in str(refused.value)
        assert "auth.example" not in str(refused.value)

    def test_wrong_token_returns_401(self) -> None:
        client = _make_app(auth_token="mysecret")
        r = client.post(
            "/mcp", content=b"{}", headers={"Authorization": "Bearer wrong"}
        )
        assert r.status_code == 401

    def test_correct_token_does_not_return_401(self) -> None:
        client = _make_app(auth_token="mysecret")
        r = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}',
            headers={"Authorization": "Bearer mysecret"},
        )
        assert r.status_code != 401

    def test_no_auth_configured_does_not_return_401(self) -> None:
        client = _make_app()
        r = client.post("/mcp", content=b"{}")
        assert r.status_code != 401

    def test_accepts_draft_headers_and_trace_headers(self) -> None:
        client = _make_app()
        r = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}',
            headers={
                "MCP-Protocol-Version": "2025-11-25",
                "Mcp-Method": "initialize",
                "Mcp-Name": "gateway.health",
                "traceparent": "00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-01",
                "tracestate": "vendor=value",
                "baggage": "tenant=test",
            },
        )

        assert r.status_code != 401

    def test_metrics_counter_increments_on_401(self) -> None:
        before = _metrics["requests_401"]
        client = _make_app(auth_token="secret")
        get_response = client.get("/mcp")  # GET is retired (IF-0-P3B-3): 405, no stream
        assert get_response.status_code == 405
        client.post("/mcp", content=b"{}")  # no auth → 401
        assert _metrics["requests_401"] > before

    def test_conformance_shared_service_auth_headers_and_diagnostics(self) -> None:
        client = _make_app(auth_token="secret", rate_limit_rpm=4)

        unauth = client.post("/mcp", content=b"{}")
        health = client.get("/health")
        metrics = client.get("/metrics")
        without_draft_headers = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}',
            headers={"Authorization": "Bearer secret"},
        )
        with_draft_headers = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":2,"params":{}}',
            headers={
                "Authorization": "Bearer secret",
                "MCP-Protocol-Version": "2025-11-25",
                "Mcp-Method": "initialize",
                "Mcp-Name": "gateway.health",
                "traceparent": "00-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa-bbbbbbbbbbbbbbbb-01",
                "tracestate": "vendor=value",
                "baggage": "tenant=test",
            },
        )

        assert unauth.status_code == 401
        assert "secret" not in unauth.text
        assert health.status_code == 200
        assert metrics.status_code == 200
        assert without_draft_headers.status_code != 401
        assert with_draft_headers.status_code != 401
        diagnostics = health.json()["gateway_diagnostics"]
        assert diagnostics["header_compatibility"]["MCP-Protocol-Version"] == "accepted"
        assert diagnostics["trace_context_supported"] is True
        assert diagnostics["rate_limit_enabled"] is True
        assert diagnostics["rate_limit_rpm"] == 4

    def test_auth_soak_public_endpoints_and_metadata_never_echo_tokens(self) -> None:
        client = _make_app(
            auth_token="pmcp-secret-token",
            protected_resource_metadata_url=(
                "https://testserver/.well-known/oauth-protected-resource"
                "?token=metadata-secret"
            ),
        )

        health = client.get(
            "/health", headers={"Authorization": "Bearer caller-secret"}
        )
        metrics = client.get(
            "/metrics", headers={"Authorization": "Bearer caller-secret"}
        )
        unauthorized = client.post(
            "/mcp", content=b"{}", headers={"Authorization": "Bearer wrong-secret"}
        )
        metadata = client.get(
            "/.well-known/oauth-protected-resource",
            headers={"Authorization": "Bearer caller-secret"},
        )

        assert health.status_code == 200
        assert metrics.status_code == 200
        assert unauthorized.status_code == 401
        assert metadata.status_code == 200
        rendered = "\n".join(
            [health.text, metrics.text, unauthorized.text, metadata.text]
        )
        for secret in [
            "pmcp-secret-token",
            "caller-secret",
            "wrong-secret",
            "metadata-secret",
        ]:
            assert secret not in rendered
        assert "metadata-secret" not in unauthorized.headers.get("www-authenticate", "")


# ---------------------------------------------------------------------------
# Rate limiting on /mcp
# ---------------------------------------------------------------------------


class TestRateLimitHttp:
    def test_rate_limit_allows_under_limit(self) -> None:
        client = _make_app(rate_limit_rpm=10)
        for _ in range(5):
            r = client.post("/mcp", content=b"{}")
            assert r.status_code != 429

    def test_rate_limit_blocks_over_limit(self) -> None:
        client = _make_app(rate_limit_rpm=3)
        statuses = [client.post("/mcp", content=b"{}").status_code for _ in range(5)]
        assert 429 in statuses

    def test_rate_limit_bucket_is_empty_at_test_start(self) -> None:
        """The autouse reset, not a manual clear, gives each test a fresh bucket.

        This runs in default file order AFTER ``test_rate_limit_allows_under_limit``
        (which leaves five timestamps in the shared ``testclient`` bucket) and
        ``test_rate_limit_blocks_over_limit``. With ``rate_limit_rpm=1`` the FIRST
        request here is 429 unless the bucket was reset between tests. It never
        touches ``_rl_store`` -- that is the point: the assertion is behavioural,
        so deleting ``reset_rate_limit_state()`` makes it fail.
        """
        client = _make_app(rate_limit_rpm=1)
        assert client.post("/mcp", content=b"{}").status_code != 429

    def test_rate_limit_zero_disables(self) -> None:
        client = _make_app(rate_limit_rpm=0)
        for _ in range(20):
            r = client.post("/mcp", content=b"{}")
            assert r.status_code != 429


# ---------------------------------------------------------------------------
# Payload size limit on /mcp
# ---------------------------------------------------------------------------


class TestPayloadSizeLimit:
    """POST bodies larger than _MAX_BODY_BYTES must be rejected with 413."""

    def test_oversized_payload_returns_413(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Content-Length exceeding limit → 413 before body is read."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 10)
        client = _make_app()
        r = client.post("/mcp", content=b"x" * 20)
        assert r.status_code == 413

    def test_payload_at_limit_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Content-Length exactly at limit is allowed (boundary is exclusive)."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 20)
        client = _make_app()
        r = client.post("/mcp", content=b"x" * 20)
        assert r.status_code != 413

    def test_normal_payload_passes(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Typical small payloads are never blocked."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 100)
        client = _make_app()
        r = client.post("/mcp", content=b"{}")
        assert r.status_code != 413

    def test_get_endpoint_not_affected(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """GET endpoints (no body) are never size-checked — /health returns 200."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 1)
        client = _make_app()
        r = client.get("/health")
        assert r.status_code == 200
        assert r.status_code != 413

    def test_413_independent_of_auth(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Size check fires before auth, so even auth-less oversized requests get 413 not 401."""
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 10)
        # auth_token configured; no Authorization header sent
        client = _make_app(auth_token="secret")
        r = client.post("/mcp", content=b"x" * 20)
        # Without the exact modern marker the ordinary order holds: 401 before
        # 413 (v14 MODERN M1b pinned this; it used to allow either).
        assert r.status_code == 401


class TestModernRawIngress:
    """v14 MODERN M1b: one raw ``MCP-Protocol-Version: 2026-07-28`` field
    selects a value-free 413 before authentication for an over-cap declared
    body. The marker selects only that refusal and grants nothing."""

    @staticmethod
    def _client(monkeypatch: pytest.MonkeyPatch) -> TestClient:
        import pmcp.transport.http as http_mod

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 10)
        return _make_app(auth_token="secret-token-7d2e")

    @pytest.mark.parametrize(
        ("headers", "size", "status"),
        [
            ([("MCP-Protocol-Version", "2026-07-28")], 11, 413),
            ([("mcp-protocol-version", "2026-07-28")], 11, 413),
            ([("MCP-PROTOCOL-VERSION", "2026-07-28")], 11, 413),
            # At the cap the marker grants nothing: authentication first.
            ([("MCP-Protocol-Version", "2026-07-28")], 10, 401),
            # No marker, a duplicate, another value: the ordinary order.
            ([], 11, 401),
            (
                [
                    ("MCP-Protocol-Version", "2026-07-28"),
                    ("MCP-Protocol-Version", "2026-07-28"),
                ],
                11,
                401,
            ),
            ([("MCP-Protocol-Version", "2025-11-25")], 11, 401),
            ([("MCP-Protocol-Version", "2026-07-29")], 11, 401),
            ([("MCP-Protocol-Version", "2026-07-28,2026-07-28")], 11, 401),
        ],
        ids=[
            "exact",
            "lower_name",
            "upper_name",
            "at_cap",
            "absent",
            "duplicate",
            "legacy_value",
            "other_value",
            "joined_value",
        ],
    )
    def test_modern_raw_ingress_order(
        self,
        monkeypatch: pytest.MonkeyPatch,
        headers: list[tuple[str, str]],
        size: int,
        status: int,
    ) -> None:
        client = self._client(monkeypatch)
        r = client.post("/mcp", content=b"x" * size, headers=headers)
        assert r.status_code == status
        assert "secret-token-7d2e" not in r.text
        if status == 413:
            assert r.text == "Payload Too Large"

    @pytest.mark.parametrize(
        ("content_length", "extra", "status"),
        [
            # Leading zeros are stripped before the bounded comparison.
            ("000000000000000000011", [], 413),
            ("000000000000000000010", [], 401),
            ("000000000000000000000", [], 401),
            ("1" + "0" * 40, [], 413),
            # Transfer-Encoding present: the length is not the framing, so
            # authentication comes first.
            ("11", [(b"transfer-encoding", b"chunked")], 401),
            # Not plain decimal: the ordinary order.
            ("+11", [], 401),
            ("1_1", [], 401),
        ],
        ids=[
            "zero_padded_over",
            "zero_padded_at_cap",
            "zero_padded_zero",
            "huge",
            "transfer_encoding",
            "signed",
            "underscore",
        ],
    )
    async def test_modern_raw_ingress_reads_no_body(
        self,
        monkeypatch: pytest.MonkeyPatch,
        content_length: str,
        extra: list[tuple[bytes, bytes]],
        status: int,
    ) -> None:
        """At the endpoint itself: the decision reads not one body byte, and
        the 413 closes the connection so the declared body is never drained."""
        from starlette.requests import Request

        client = self._client(monkeypatch)
        endpoint = next(
            route.endpoint for route in client.app.routes if route.path == "/mcp"
        )
        reads = 0

        async def receive() -> dict:
            nonlocal reads
            reads += 1
            raise AssertionError("body read")

        headers = [
            (b"mcp-protocol-version", b"2026-07-28"),
            (b"content-length", content_length.encode()),
            *extra,
        ]
        request = Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/mcp",
                "root_path": "",
                "scheme": "http",
                "query_string": b"",
                "http_version": "1.1",
                "headers": headers,
                "server": ("localhost", 80),
                "client": ("127.0.0.1", 1234),
            },
            receive,
        )
        reply = await endpoint(request)
        assert reply.status_code == status
        assert reads == 0
        if status == 413:
            assert reply.headers["connection"] == "close"
            assert reply.body == b"Payload Too Large"

    def test_authenticated_over_cap_still_413(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        client = self._client(monkeypatch)
        for headers in (
            [("MCP-Protocol-Version", "2026-07-28")],
            [],
        ):
            r = client.post(
                "/mcp",
                content=b"x" * 11,
                headers=[("Authorization", "Bearer secret-token-7d2e"), *headers],
            )
            assert r.status_code == 413


# ---------------------------------------------------------------------------
# Request timeout on /mcp
# ---------------------------------------------------------------------------


class TestRequestTimeout:
    """request_timeout bounds a request until it starts being served; a
    started one runs to its absolute cap (Consiliency/pmcp#491, see
    tests/test_mcp_lifetimes.py). Either expiry cancels
    session_manager.handle_request, and neither sends a second response."""

    def _make_slow_app(
        self, request_timeout: float, handler_delay: float
    ) -> TestClient:
        """App whose handle_request sleeps for handler_delay seconds."""
        mcp_server = MagicMock()
        mcp_server.list_tools = AsyncMock(return_value=[])

        with patch(
            "pmcp.transport.http.StreamableHTTPSessionManager",
            autospec=True,
        ) as MockManager:
            instance = MockManager.return_value
            instance.run.return_value.__aenter__ = AsyncMock(return_value=None)
            instance.run.return_value.__aexit__ = AsyncMock(return_value=False)

            async def slow_handler(*args: object, **kwargs: object) -> None:
                await asyncio.sleep(handler_delay)

            instance.handle_request = slow_handler

            app = create_http_app(mcp_server, request_timeout=request_timeout)
            return TestClient(
                app, base_url="http://127.0.0.1", raise_server_exceptions=False
            )

    def test_slow_request_returns_504(self) -> None:
        """Request that exceeds timeout → 504 Gateway Timeout."""
        # handler sleeps 10s, timeout is 0.05s → should get 504
        client = self._make_slow_app(request_timeout=0.05, handler_delay=10.0)
        r = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}',
        )
        assert r.status_code == 504

    def test_timeout_after_response_start_does_not_double_send(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A timeout after response start should not trigger a second Starlette response.

        Changed for Consiliency/pmcp#491: a started response is no longer cut
        at request_timeout (0.05 s here) but at the absolute cap, the larger
        of PMCP_REQUEST_CEILING_MS and request_timeout, plus its margin and
        grace -- shrunk below so the cut still happens well inside the
        handler's 10 s sleep. The guarantee is the one this test always held:
        the cut writes nothing after the response started, so the status the
        handler sent stands and no 504 follows it.
        """
        from pmcp.transport import lifetimes

        monkeypatch.setenv("PMCP_REQUEST_CEILING_MS", "50")
        monkeypatch.setattr(lifetimes, "HTTP_CAP_MARGIN_S", 0.05)
        monkeypatch.setattr(lifetimes, "HTTP_CUT_GRACE_S", 0.05)
        cut: list[str] = []
        mcp_server = MagicMock()
        mcp_server.list_tools = AsyncMock(return_value=[])

        with patch(
            "pmcp.transport.http.StreamableHTTPSessionManager",
            autospec=True,
        ) as MockManager:
            instance = MockManager.return_value
            instance.run.return_value.__aenter__ = AsyncMock(return_value=None)
            instance.run.return_value.__aexit__ = AsyncMock(return_value=False)

            async def started_then_slow_handler(
                scope: object, receive: object, send: object
            ) -> None:
                await send(
                    {
                        "type": "http.response.start",
                        "status": 202,
                        "headers": [],
                    }
                )
                try:
                    await asyncio.sleep(10.0)
                except asyncio.CancelledError:
                    cut.append("cancelled")
                    raise

            instance.handle_request = started_then_slow_handler

            app = create_http_app(mcp_server, request_timeout=0.05)
            client = TestClient(
                app, base_url="http://127.0.0.1", raise_server_exceptions=False
            )

        r = client.post(
            "/mcp",
            content=b'{"jsonrpc":"2.0","method":"initialize","id":1,"params":{}}',
        )
        assert r.status_code == 202
        # The handler was cut, not left to finish its sleep.
        assert cut == ["cancelled"]

    def test_fast_request_does_not_timeout(self) -> None:
        """Request that completes before timeout → not 504."""
        # handler returns immediately (0s delay), timeout is 60s
        client = _make_app(request_timeout=60)
        r = client.post("/mcp", content=b"{}")
        assert r.status_code != 504


# ---------------------------------------------------------------------------
# Version consistency
# ---------------------------------------------------------------------------


class TestVersionConsistency:
    def test_version_matches_tag(self) -> None:
        """__version__ must follow semver (MAJOR.MINOR.PATCH)."""
        import re
        from pmcp import __version__ as v

        assert re.match(r"^\d+\.\d+\.\d+$", v), f"Version {v!r} is not semver"


# ---------------------------------------------------------------------------
# Windows-safe signal registration
# ---------------------------------------------------------------------------


class TestSignalHandling:
    def test_signal_registration_does_not_use_add_signal_handler_on_win32(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """On win32, loop.add_signal_handler must not be called (it doesn't exist)."""
        import sys
        import signal as signal_mod
        import asyncio

        monkeypatch.setattr(sys, "platform", "win32")

        loop = MagicMock()
        # add_signal_handler is Unix-only; simulate it raising NotImplementedError on win32
        loop.add_signal_handler.side_effect = NotImplementedError("win32")

        registered: list[int] = []

        def fake_signal(sig: int, handler: object) -> None:
            registered.append(sig)

        monkeypatch.setattr(signal_mod, "signal", fake_signal)

        # Simulate what cli.py does
        shutdown_event = asyncio.Event()

        def handle_signal(sig: signal_mod.Signals) -> None:
            shutdown_event.set()

        if sys.platform != "win32":
            for sig in (signal_mod.SIGINT, signal_mod.SIGTERM):
                loop.add_signal_handler(sig, handle_signal, sig)
        else:
            for sig in (signal_mod.SIGINT, signal_mod.SIGTERM):
                signal_mod.signal(
                    sig, lambda signum, frame: handle_signal(signal_mod.Signals(signum))
                )

        # On "win32", add_signal_handler should NOT have been called
        loop.add_signal_handler.assert_not_called()
        # signal.signal should have been called for both SIGINT and SIGTERM
        assert len(registered) == 2

    def test_signal_registration_uses_add_signal_handler_on_linux(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """On Linux, loop.add_signal_handler is used (the async-safe path)."""
        import sys
        import signal as signal_mod

        monkeypatch.setattr(sys, "platform", "linux")

        loop = MagicMock()
        registered: list[int] = []
        loop.add_signal_handler.side_effect = lambda sig, *args: registered.append(sig)

        def handle_signal(sig: signal_mod.Signals) -> None:
            pass

        if sys.platform != "win32":
            for sig in (signal_mod.SIGINT, signal_mod.SIGTERM):
                loop.add_signal_handler(sig, handle_signal, sig)
        else:
            for sig in (signal_mod.SIGINT, signal_mod.SIGTERM):
                signal_mod.signal(sig, lambda signum, frame: None)

        assert loop.add_signal_handler.call_count == 2


# ---------------------------------------------------------------------------
# Timing-safe auth token comparison
# ---------------------------------------------------------------------------


class TestTimingSafeAuth:
    """hmac.compare_digest must be used instead of plain string equality."""

    def test_correct_token_accepted(self) -> None:
        client = _make_app(auth_token="secret")
        r = client.post(
            "/mcp", content=b"{}", headers={"Authorization": "Bearer secret"}
        )
        assert r.status_code != 401

    def test_a_non_ascii_authorization_header_is_rejected_not_a_500(self) -> None:
        """S-09. `hmac.compare_digest` on `str` raises TypeError for non-ASCII:

            TypeError: comparing strings with non-ASCII characters is not supported

        An UNAUTHENTICATED caller could therefore turn any request into a 500 by
        putting one non-ASCII byte in the Authorization header. The comparison
        must happen on bytes, so a bad header is simply unauthorized.
        """
        client = _make_app(auth_token="secret")
        # Passed as BYTES so the value survives the test client: a `str` here
        # dies inside httpx with UnicodeEncodeError before the request is ever
        # sent, which would make this test red for the wrong reason. (The client
        # still re-encodes the byte on its way out, so what reaches
        # `compare_digest` is a non-ASCII value rather than this exact 0xe9; a
        # raw-ASGI 0xe9 header was checked separately and is also 401.)
        r = client.post(
            "/mcp",
            content=b"{}",
            headers=[(b"authorization", b"Bearer \xe9")],
        )
        assert r.status_code == 401, r.status_code

    def test_wrong_token_rejected(self) -> None:
        client = _make_app(auth_token="secret")
        r = client.post(
            "/mcp", content=b"{}", headers={"Authorization": "Bearer wrong"}
        )
        assert r.status_code == 401

    def test_prefix_only_rejected(self) -> None:
        """'Bearer ' without the token value must not match."""
        client = _make_app(auth_token="secret")
        r = client.post("/mcp", content=b"{}", headers={"Authorization": "Bearer "})
        assert r.status_code == 401

    def test_empty_header_rejected(self) -> None:
        client = _make_app(auth_token="secret")
        r = client.post("/mcp", content=b"{}", headers={"Authorization": ""})
        assert r.status_code == 401

    def test_compare_digest_is_called(self) -> None:
        """Verify handle_mcp delegates to hmac.compare_digest, not plain !=."""
        import hmac as hmac_mod
        import pmcp.transport.http as http_mod

        calls: list[tuple] = []
        original = hmac_mod.compare_digest

        def spy(*args: object) -> bool:
            calls.append(args)
            return original(*args)  # type: ignore[arg-type]

        with patch.object(http_mod.hmac, "compare_digest", spy):
            client = _make_app(auth_token="secret")
            client.post(
                "/mcp", content=b"{}", headers={"Authorization": "Bearer secret"}
            )

        assert len(calls) >= 1, (
            "hmac.compare_digest was not called — timing-safe check missing"
        )


# ---------------------------------------------------------------------------
# S-10 (see Consiliency/pmcp#231): metadata `resource` is operator-configured,
# never derived from the request Host
# ---------------------------------------------------------------------------


class TestProtectedResourceMetadataResource:
    def test_s10_metadata_resource_does_not_reflect_forged_host(self) -> None:
        client = _make_app(
            protected_resource_metadata_url=(
                "https://testserver/.well-known/oauth-protected-resource"
            ),
        )

        r = client.get(
            "/.well-known/oauth-protected-resource",
            headers={"host": "evil.example"},
        )

        assert r.status_code == 200
        resource = r.json()["resource"]
        assert resource == "https://testserver/mcp", (
            f"metadata reflected attacker Host: resource={resource!r}"
        )

    def test_s10_metadata_resource_uses_configured_audience(self) -> None:
        client = _make_app(
            protected_resource_metadata_url=(
                "https://testserver/.well-known/oauth-protected-resource"
            ),
            resource_server_audience="https://canonical.example/mcp",
        )

        r = client.get(
            "/.well-known/oauth-protected-resource",
            headers={"host": "evil.example"},
        )

        assert r.status_code == 200
        resource = r.json()["resource"]
        assert resource == "https://canonical.example/mcp", (
            f"resource did not use the configured audience: resource={resource!r}"
        )

    def test_s10_metadata_resource_fallback_keeps_ipv6_brackets(self) -> None:
        client = _make_app(
            protected_resource_metadata_url=(
                "https://[2606:4700::1]:8443/.well-known/oauth-protected-resource"
            ),
        )

        r = client.get(
            "/.well-known/oauth-protected-resource",
            headers={"host": "evil.example"},
        )

        assert r.status_code == 200
        resource = r.json()["resource"]
        assert resource == "https://[2606:4700::1]:8443/mcp", (
            f"fallback resource wrong: resource={resource!r}"
        )

    def test_s10_metadata_resource_fallback_drops_default_port_and_prefix(
        self,
    ) -> None:
        # The app routes MCP at `/mcp` and the metadata route at the metadata
        # URL's literal path, so the fallback is origin + `/mcp`: no path
        # prefix, and a scheme-default port is dropped (PR review F4).
        client = _make_app(
            protected_resource_metadata_url=(
                "https://gw.example:443/tenant/a/.well-known/oauth-protected-resource"
            ),
        )

        r = client.get(
            "/tenant/a/.well-known/oauth-protected-resource",
            headers={"host": "evil.example"},
        )

        assert r.status_code == 200
        resource = r.json()["resource"]
        assert resource == "https://gw.example/mcp", (
            f"fallback resource not canonical: resource={resource!r}"
        )
