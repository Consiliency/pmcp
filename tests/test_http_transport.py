"""Tests for HTTP transport (Phase 1)."""

from __future__ import annotations

import ast
import os
from copy import copy
from textwrap import indent
from typing import TYPE_CHECKING, get_args
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from starlette.testclient import TestClient

from pmcp import __version__

if TYPE_CHECKING:
    pass


def _make_contract_client(
    auth_token: str | None = None,
    rate_limit_rpm: int = 0,
    **kwargs: object,
) -> TestClient:
    """Create a minimal HTTP app client for route contract tests."""
    from pmcp.transport.http import create_http_app

    mock_server = MagicMock()
    mock_server.create_initialization_options = MagicMock(return_value={})

    with patch(
        "pmcp.transport.http.StreamableHTTPSessionManager",
        autospec=True,
    ) as mock_manager:
        instance = mock_manager.return_value
        instance.run.return_value.__aenter__ = AsyncMock(return_value=None)
        instance.run.return_value.__aexit__ = AsyncMock(return_value=False)
        instance.handle_request = AsyncMock(return_value=None)

        app = create_http_app(
            mock_server,
            auth_token=auth_token,
            rate_limit_rpm=rate_limit_rpm,
            **kwargs,
        )
        # Loopback base URL so the request Host header is always allow-listed;
        # keeps Origin/Host tests deterministic regardless of TestClient defaults.
        return TestClient(
            app, base_url="http://127.0.0.1", raise_server_exceptions=False
        )


class TestGatewayTransportType:
    """Test GatewayTransport type definition."""

    def test_transport_type_rejects_invalid(self) -> None:
        """GatewayTransport should only allow 'stdio' and 'http'."""
        from pmcp.types import GatewayTransport

        valid_values = get_args(GatewayTransport)
        assert set(valid_values) == {"stdio", "http"}


class TestGatewayServerHttpParams:
    """Test GatewayServer constructor accepts HTTP parameters."""

    def test_constructor_accepts_host_parameter(self) -> None:
        """GatewayServer should accept host parameter."""
        from pmcp.server import GatewayServer

        server = GatewayServer(host="0.0.0.0")
        assert server._host == "0.0.0.0"

    def test_constructor_accepts_port_parameter(self) -> None:
        """GatewayServer should accept port parameter."""
        from pmcp.server import GatewayServer

        server = GatewayServer(port=8080)
        assert server._port == 8080

    def test_default_host_is_localhost(self) -> None:
        """Default host should be 127.0.0.1."""
        from pmcp.server import GatewayServer

        server = GatewayServer()
        assert server._host == "127.0.0.1"

    def test_default_port_is_3344(self) -> None:
        """Default port should be 3344."""
        from pmcp.server import GatewayServer

        server = GatewayServer()
        assert server._port == 3344


class TestCliHttpArguments:
    """Test CLI argument parsing for HTTP transport."""

    def test_parse_transport_stdio(self) -> None:
        """CLI should parse --transport stdio."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp", "--transport", "stdio"]):
            args = parse_args()
        assert args.transport == "stdio"

    def test_parse_transport_http(self) -> None:
        """CLI should parse --transport http."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp", "--transport", "http"]):
            args = parse_args()
        assert args.transport == "http"

    def test_parse_host_argument(self) -> None:
        """CLI should parse --host argument."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp", "--host", "0.0.0.0"]):
            args = parse_args()
        assert args.host == "0.0.0.0"

    def test_parse_port_argument(self) -> None:
        """CLI should parse --port argument."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp", "--port", "8080"]):
            args = parse_args()
        assert args.port == 8080

    def test_default_transport_is_stdio(self) -> None:
        """Default transport should be stdio."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp"]):
            args = parse_args()
        assert args.transport == "stdio"

    def test_default_host(self) -> None:
        """Default host should be 127.0.0.1."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp"]):
            args = parse_args()
        assert args.host == "127.0.0.1"

    def test_default_port(self) -> None:
        """Default port should be 3344."""
        from pmcp.cli import parse_args

        with patch("sys.argv", ["pmcp"]):
            args = parse_args()
        assert args.port == 3344

    async def _run_server_with_env(
        self,
        monkeypatch: pytest.MonkeyPatch,
        env_var: str,
        value: str,
    ) -> MagicMock:
        from pmcp.cli import parse_args, run_server

        # Clear every PMCP_* setting so an operator's environment cannot make
        # run_server exit for an unrelated reason.
        for var in [k for k in os.environ if k.startswith("PMCP_")]:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv(env_var, value)
        monkeypatch.setattr("sys.argv", ["pmcp"])
        monkeypatch.setattr(
            "pmcp.cli.install_shutdown_signals", lambda loop, handle: None
        )
        args = parse_args()

        with patch("pmcp.server.GatewayServer") as gs:
            gs.return_value.run = AsyncMock()
            await run_server(args)
        return gs

    @pytest.mark.asyncio
    async def test_env_override_transport(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """PMCP_TRANSPORT env var should override default via run_server."""
        gs = await self._run_server_with_env(monkeypatch, "PMCP_TRANSPORT", "http")
        gs.return_value.run.assert_awaited_once_with(transport="http")

    @pytest.mark.asyncio
    async def test_env_override_host(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PMCP_HOST env var should override default via run_server."""
        gs = await self._run_server_with_env(monkeypatch, "PMCP_HOST", "0.0.0.0")
        assert gs.call_args.kwargs["host"] == "0.0.0.0"
        gs.return_value.run.assert_awaited_once_with(transport="stdio")

    @pytest.mark.asyncio
    async def test_env_override_port(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """PMCP_PORT env var should override default and convert to int via run_server."""
        gs = await self._run_server_with_env(monkeypatch, "PMCP_PORT", "8080")
        assert gs.call_args.kwargs["port"] == 8080
        assert type(gs.call_args.kwargs["port"]) is int
        gs.return_value.run.assert_awaited_once_with(transport="stdio")

    @pytest.mark.parametrize(
        ("variable", "setting", "kind"),
        [
            ("PMCP_PORT", "port", "a port number"),
            ("PMCP_MAX_SPAWNS", "max_concurrent_spawns", "a whole number of servers"),
            (
                "PMCP_RATE_LIMIT",
                "rate_limit_rpm",
                "a whole number of requests per minute",
            ),
            ("PMCP_REQUEST_TIMEOUT", "request_timeout", "a whole number of seconds"),
        ],
    )
    @pytest.mark.asyncio
    async def test_env_number_is_refused_without_its_value(
        self,
        monkeypatch: pytest.MonkeyPatch,
        capsys: pytest.CaptureFixture[str],
        variable: str,
        setting: str,
        kind: str,
    ) -> None:
        """A bad number ends the start with a message that names the variable and
        does not repeat the value (Consiliency/pmcp#315), nor does the exit
        carry it. What int() reads is kept."""
        gs = await self._run_server_with_env(monkeypatch, variable, " 1_0 ")
        assert gs.call_args.kwargs[setting] == 10

        for bad in ("s3cret-value", "2.5"):
            capsys.readouterr()
            with pytest.raises(SystemExit) as stopped:
                await self._run_server_with_env(monkeypatch, variable, bad)
            assert stopped.value.code == 1
            assert stopped.value.__context__ is None
            assert stopped.value.__cause__ is None
            err = capsys.readouterr().err
            assert f"error: {variable} must be {kind}" in err
            assert bad not in err

    @pytest.mark.parametrize(
        ("variable", "setting", "default"),
        [
            ("PMCP_PORT", "port", 3344),
            ("PMCP_MAX_SPAWNS", "max_concurrent_spawns", 8),
            ("PMCP_RATE_LIMIT", "rate_limit_rpm", 0),
            ("PMCP_REQUEST_TIMEOUT", "request_timeout", 60),
        ],
    )
    @pytest.mark.asyncio
    async def test_env_zero_is_a_value_and_empty_is_unset(
        self,
        monkeypatch: pytest.MonkeyPatch,
        variable: str,
        setting: str,
        default: int,
    ) -> None:
        gs = await self._run_server_with_env(monkeypatch, variable, "0")
        assert gs.call_args.kwargs[setting] == 0
        gs = await self._run_server_with_env(monkeypatch, variable, "")
        assert gs.call_args.kwargs[setting] == default


class TestHttpTransportRoutes:
    """Test HTTP transport route creation."""

    def test_creates_mcp_endpoint(self) -> None:
        """HTTP app should have /mcp endpoint (streamable-HTTP transport)."""
        from pmcp.transport.http import create_http_app

        # Create a mock MCP server
        mock_server = MagicMock()
        mock_server.create_initialization_options = MagicMock(return_value={})

        app = create_http_app(mock_server)

        # Check routes — new transport uses a single /mcp endpoint
        route_paths = [route.path for route in app.routes]
        assert "/mcp" in route_paths

    def test_routes_use_correct_methods(self) -> None:
        """/mcp endpoint accepts POST and DELETE only -- GET is retired
        (IF-0-P3B-3): it now 405s instead of opening a keep-alive stream."""
        from pmcp.transport.http import create_http_app

        mock_server = MagicMock()
        mock_server.create_initialization_options = MagicMock(return_value={})

        app = create_http_app(mock_server)

        # Find the /mcp route and check it accepts POST/DELETE, not GET.
        for route in app.routes:
            if hasattr(route, "path") and route.path == "/mcp":
                if hasattr(route, "methods"):
                    assert "GET" not in route.methods
                    assert "POST" in route.methods
                    assert "DELETE" in route.methods


class TestHttpObservabilityContracts:
    """Operational HTTP route contracts for shared-service mode."""

    def test_health_is_unauthenticated_with_auth_token(self) -> None:
        client = _make_contract_client(auth_token="secret")

        response = client.get("/health")

        assert response.status_code == 200
        payload = response.json()
        assert payload["ok"] is True
        assert payload["version"] == __version__
        assert payload["transport"] == "http"
        assert payload["gateway_diagnostics"]["transport"] == "http"
        assert (
            payload["gateway_diagnostics"]["header_compatibility"][
                "MCP-Protocol-Version"
            ]
            == "accepted"
        )

    def test_metrics_is_unauthenticated_with_auth_token(self) -> None:
        client = _make_contract_client(auth_token="secret")

        response = client.get("/metrics")

        assert response.status_code == 200
        assert "pmcp_requests_total" in response.text

    def test_auth_token_applies_to_mcp_only(self) -> None:
        client = _make_contract_client(auth_token="secret")

        response = client.post("/mcp", content=b"{}")

        assert response.status_code == 401

    def test_smoke_health_metrics_and_authenticated_mcp_initialized(self) -> None:
        client = _make_contract_client(auth_token="secret")
        headers = {"Authorization": "Bearer secret"}

        health = client.get("/health")
        metrics = client.get("/metrics")
        initialized = client.post(
            "/mcp",
            headers=headers,
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert health.status_code == 200
        assert health.json()["ok"] is True
        assert metrics.status_code == 200
        assert "pmcp_requests_total" in metrics.text
        assert initialized.status_code == 202

    def test_rate_limit_uses_one_bucket_for_same_client_ip(self) -> None:
        client = _make_contract_client(rate_limit_rpm=2)

        statuses = [client.post("/mcp", content=b"{}").status_code for _ in range(3)]

        assert 429 in statuses

    def test_shared_secret_auth_mode_preserves_static_bearer_behavior(self) -> None:
        client = _make_contract_client(auth_token="secret", auth_mode="shared-secret")

        rejected = client.post("/mcp", content=b"{}")
        accepted = client.post(
            "/mcp",
            headers={"Authorization": "Bearer secret"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert rejected.status_code == 401
        assert accepted.status_code == 202

    def test_resource_server_valid_token_reaches_mcp_handler(self) -> None:
        from pmcp.auth import ResourceServerTokenClaims

        # Real claims: the principal bridge (v14 C5) accepts nothing else.
        claims = ResourceServerTokenClaims(
            issuer="https://issuer.example",
            subject="subject-1",
            audience=["https://pmcp.example/mcp"],
            scopes=["read"],
            claims={"sub": "subject-1"},
        )
        with (
            patch(
                "pmcp.transport.http.AsyncJWKS.get_for_token",
                new=AsyncMock(return_value={"keys": [{"kid": "test-key"}]}),
            ),
            patch(
                "pmcp.transport.http.validate_resource_server_token",
                return_value=claims,
            ) as validate,
        ):
            client = _make_contract_client(
                auth_mode="resource-server",
                resource_server_issuer="https://issuer.example",
                resource_server_jwks_url="https://issuer.example/jwks.json",
                resource_server_audience="https://pmcp.example/mcp",
            )
            response = client.post(
                "/mcp",
                headers={
                    "Authorization": "Bearer signed-token",
                    "Host": "spoofed.example",
                },
                json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            )

        assert response.status_code == 202
        validate.assert_called_once()
        assert validate.call_args.kwargs["audience"] == "https://pmcp.example/mcp"

    def test_resource_server_requires_configured_canonical_audience(self) -> None:
        with pytest.raises(ValueError, match="audience"):
            _make_contract_client(
                auth_mode="resource-server",
                resource_server_issuer="https://issuer.example",
                resource_server_jwks_url="https://issuer.example/jwks.json",
            )

    def test_resource_server_missing_bearer_gets_challenge(self) -> None:
        client = _make_contract_client(
            auth_mode="resource-server",
            resource_server_issuer="https://issuer.example",
            resource_server_jwks_url="https://issuer.example/jwks.json",
            resource_server_audience="https://pmcp.example/mcp",
        )

        response = client.post("/mcp", content=b"{}")

        assert response.status_code == 401
        # v14 C4: normal startup derives and advertises the metadata URL.
        assert (
            'resource_metadata="https://pmcp.example/.well-known/'
            'oauth-protected-resource/mcp"' in response.headers["www-authenticate"]
        )

    def test_resource_server_insufficient_scope_gets_403_challenge(self) -> None:
        from pmcp.auth import AuthMessage, ResourceServerAuthError

        with (
            patch(
                "pmcp.transport.http.AsyncJWKS.get_for_token",
                new=AsyncMock(return_value={"keys": [{"kid": "test-key"}]}),
            ),
            patch(
                "pmcp.transport.http.validate_resource_server_token",
                side_effect=ResourceServerAuthError(
                    "insufficient_scope", AuthMessage.MISSING_SCOPES, scopes="write"
                ),
            ),
        ):
            client = _make_contract_client(
                auth_mode="resource-server",
                resource_server_issuer="https://issuer.example",
                resource_server_jwks_url="https://issuer.example/jwks.json",
                resource_server_audience="https://pmcp.example/mcp",
                required_scopes=["write"],
            )
            response = client.post(
                "/mcp",
                headers={"Authorization": "Bearer signed-token"},
                content=b"{}",
            )

        assert response.status_code == 403
        assert 'error="insufficient_scope"' in response.headers["www-authenticate"]
        assert 'scope="write"' in response.headers["www-authenticate"]

    @pytest.mark.parametrize(
        "jwks_url",
        [
            "http://issuer.example/jwks.json",
            "https://127.0.0.1/jwks.json",
            "https://10.0.0.1/jwks.json",
            "https://169.254.1.1/jwks.json",
            "https://224.0.0.1/jwks.json",
            "https://0.0.0.0/jwks.json",
            "not-a-url",
        ],
    )
    def test_resource_server_rejects_non_public_jwks_urls(self, jwks_url: str) -> None:
        with pytest.raises(ValueError):
            _make_contract_client(
                auth_mode="resource-server",
                resource_server_issuer="https://issuer.example",
                resource_server_jwks_url=jwks_url,
                resource_server_audience="https://pmcp.example/mcp",
            )

    def test_resource_server_jwks_failure_gets_503_challenge(self) -> None:
        from pmcp.auth import AuthMessage, ResourceServerJWKSUnavailable

        with patch(
            "pmcp.transport.http.AsyncJWKS.get_for_token",
            side_effect=ResourceServerJWKSUnavailable(
                AuthMessage.JWKS_FETCH_FAILED,
                url="https://issuer.example/jwks.json?token=secret",
            ),
        ):
            client = _make_contract_client(
                auth_mode="resource-server",
                resource_server_issuer="https://issuer.example",
                resource_server_jwks_url="https://issuer.example/jwks.json?token=secret",
                resource_server_audience="https://pmcp.example/mcp",
            )
            response = client.post(
                "/mcp",
                headers={"Authorization": "Bearer signed-token"},
                content=b"{}",
            )

        assert response.status_code == 503
        assert "secret" not in response.text
        assert "secret" not in response.headers["www-authenticate"]

    def test_allowed_origins_rejects_invalid_origin_before_mcp_handler(self) -> None:
        client = _make_contract_client(allowed_origins=["https://app.example"])

        response = client.post(
            "/mcp",
            headers={"Origin": "https://evil.example"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert response.status_code == 403

    def test_cross_origin_rejected_by_default_without_allowlist(self) -> None:
        """DNS-rebinding defense runs even when allowed_origins is unset."""
        client = _make_contract_client()

        foreign = client.post(
            "/mcp",
            headers={"Origin": "https://evil.example"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert foreign.status_code == 403

    @pytest.mark.parametrize(
        "client_kwargs",
        [
            {},
            {"allowed_origins": ["https://app.example"]},
            {"auth_token": "gateway-token"},
        ],
        ids=["default", "allowlist", "shared-secret"],
    )
    def test_malformed_origin_port_is_rejected_without_echo(
        self,
        client_kwargs: dict[str, object],
        capfd: pytest.CaptureFixture[str],
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """An unauthenticated Origin whose port is not a number is a 403, not a
        500 whose log line quotes the port (Consiliency/pmcp#297, rev 7 B2)."""
        import logging

        # ASCII: an Origin header is Latin-1 on the wire.
        sentinel = "Q7portSentinel" + "x" * 20
        client = _make_contract_client(**client_kwargs)  # type: ignore[arg-type]
        caplog.set_level(logging.DEBUG)

        response = client.post(
            "/mcp",
            headers={"Origin": f"http://evil.example:{sentinel}"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert response.status_code == 403
        out, err = capfd.readouterr()
        observed = "\n".join(
            [
                response.text,
                str(dict(response.headers)),
                out,
                err,
                *(record.getMessage() for record in caplog.records),
                *(str(record.exc_info) for record in caplog.records),
            ]
        )
        assert len(sentinel) == 34
        assert sentinel not in observed
        assert sentinel.encode("utf-8").hex() not in observed.encode("utf-8").hex()

    def test_no_origin_and_loopback_and_same_origin_pass_by_default(self) -> None:
        """Normal MCP clients (no Origin) and loopback/same-origin browsers pass."""
        client = _make_contract_client()

        no_origin = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        loopback = client.post(
            "/mcp",
            headers={"Origin": "http://localhost:8080"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        same_origin = client.post(
            "/mcp",
            headers={"Origin": "http://127.0.0.1"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert no_origin.status_code == 202
        assert loopback.status_code == 202
        assert same_origin.status_code == 202

    def test_a_listed_origin_lists_its_host(self) -> None:
        """A foreign Host is rejected and the listed origin's host is served."""
        client = _make_contract_client(allowed_origins=["https://app.example"])

        foreign_host = client.post(
            "/mcp",
            headers={"Host": "evil.example"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )
        allowlisted_host = client.post(
            "/mcp",
            headers={"Host": "app.example"},
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert foreign_host.status_code == 403
        assert allowlisted_host.status_code == 202

    def test_host_not_validated_with_a_login_and_no_allowlist(self) -> None:
        """With a login and no allowed_origins, an arbitrary Host still works
        (proxy-friendly); tests/test_http_host_without_login.py has the rest."""
        client = _make_contract_client(auth_token="gateway-token")

        response = client.post(
            "/mcp",
            headers={
                "Host": "pmcp.public.example",
                "Authorization": "Bearer gateway-token",
            },
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        )

        assert response.status_code == 202


class TestHttpTransportIntegration:
    """Integration tests for HTTP transport."""

    @pytest.mark.asyncio
    async def test_run_method_accepts_transport_parameter(self) -> None:
        """GatewayServer.run() should accept transport parameter."""
        from pmcp.server import GatewayServer

        server = GatewayServer()

        # Mock the internal methods
        with (
            patch.object(server, "_run_stdio", new_callable=AsyncMock) as mock_stdio,
            patch.object(server, "_run_http", new_callable=AsyncMock) as mock_http,
        ):
            # Test stdio transport
            await server.run(transport="stdio")
            mock_stdio.assert_called_once()
            mock_http.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_dispatches_to_http(self) -> None:
        """GatewayServer.run(transport='http') should call _run_http."""
        from pmcp.server import GatewayServer

        server = GatewayServer()

        with (
            patch.object(server, "_run_stdio", new_callable=AsyncMock) as mock_stdio,
            patch.object(server, "_run_http", new_callable=AsyncMock) as mock_http,
        ):
            await server.run(transport="http")
            mock_http.assert_called_once()
            mock_stdio.assert_not_called()

    @pytest.mark.asyncio
    async def test_run_default_is_stdio(self) -> None:
        """GatewayServer.run() without args should use stdio."""
        from pmcp.server import GatewayServer

        server = GatewayServer()

        with (
            patch.object(server, "_run_stdio", new_callable=AsyncMock) as mock_stdio,
            patch.object(server, "_run_http", new_callable=AsyncMock) as mock_http,
        ):
            await server.run()
            mock_stdio.assert_called_once()
            mock_http.assert_not_called()


# --- rev 19: the SDK's transport rejections are value-free (round-17 grok F001,
# claude N1). The MCP SDK answers a /mcp request it cannot accept before any
# pmcp handler runs; three of its rejections were built from the request.

_GRID_SENTINELS = {
    "long": "sk-live-" + "Zq" * 12 + "SECRETVALUE",
    "short": "Qx7",
}
_MCP_HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}


def _envelope_shapes(s: str) -> dict[str, bytes]:
    """Every way a /mcp body can fail the SDK's envelope parse or validation,
    with the sentinel in a position the caller controls (the request id is
    excluded: JSON-RPC requires a reply to carry it)."""
    import json

    def body(value: object) -> bytes:
        return json.dumps(value).encode()

    call = {"name": "gateway.invoke", "arguments": {"token": s, s: [s]}}
    return {
        "jsonrpc-version": body(
            {"jsonrpc": "1.0", "id": 1, "method": "tools/call", "params": call}
        ),
        "jsonrpc-missing": body({"id": 1, "method": "tools/call", "params": call}),
        "method-object": body({"jsonrpc": "2.0", "id": 1, "method": {"m": s}}),
        "method-number-params": body(
            {"jsonrpc": "2.0", "id": 1, "method": 5, "params": call}
        ),
        "params-scalar": body(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": s}
        ),
        "params-list": body(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": [s]}
        ),
        "response-shaped": body({"jsonrpc": "2.0", "id": 1, "error": s}),
        "result-and-error": body(
            {"jsonrpc": "2.0", "id": 1, "result": {"k": s}, "error": {"m": s}}
        ),
        "batch": body([{"jsonrpc": "2.0", "id": 1, "method": s}]),
        "scalar": body(s),
        "number-key": body({s: s}),
        "truncated": b'{"jsonrpc":"2.0","method":"' + s.encode(),
        "bad-escape": b'{"jsonrpc":"2.0","method":"' + s.encode() + b'\\q"}',
        "not-utf8": b'{"jsonrpc":"2.0","method":"' + s.encode() + b'\xff"}',
        "trailing": b'{"jsonrpc":"2.0","method":"x"} ' + s.encode(),
    }


def _modern_version_shape(s: str) -> tuple[bytes, dict[str, str]]:
    """A per-request-envelope call naming an unsupported protocol version."""
    import json

    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {
            "_meta": {
                "io.modelcontextprotocol/protocolVersion": s,
                "io.modelcontextprotocol/clientCapabilities": {},
            }
        },
    }
    headers = {**_MCP_HEADERS, "mcp-protocol-version": s, "mcp-method": "tools/list"}
    return json.dumps(body).encode(), headers


def _post_all(
    cases: list[tuple[str, bytes, dict[str, str]]],
) -> dict[str, tuple[int, str, str]]:
    """POST each body to a real `create_http_app` /mcp."""
    from mcp.server.lowlevel import Server

    from pmcp.transport.http import create_http_app

    out: dict[str, tuple[int, str, str]] = {}
    with TestClient(create_http_app(Server("grid")), base_url="http://127.0.0.1") as c:
        for name, body, headers in cases:
            response = c.post("/mcp", content=body, headers=headers)
            out[name] = (
                int(response.status_code),
                response.text,
                str(dict(response.headers)),
            )
    return out


@pytest.mark.parametrize("sentinel", sorted(_GRID_SENTINELS))
@pytest.mark.parametrize("era", ["handshake", "per-request-envelope"])
def test_a_rejected_envelope_echoes_nothing_of_the_request(
    era: str, sentinel: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Every malformed-envelope shape, on both SDK request paths, gets a 4xx
    JSON-RPC error whose body, headers and the log carry no form of the
    sentinel; a parse or validation rejection says why from its structure."""
    import json
    import logging

    from mcp_types.version import MODERN_PROTOCOL_VERSIONS

    from tests.test_argument_error_echo import _forbidden, _record_text

    s = _GRID_SENTINELS[sentinel]
    headers = dict(_MCP_HEADERS)
    if era == "per-request-envelope":
        headers["mcp-protocol-version"] = MODERN_PROTOCOL_VERSIONS[0]
    cases = [(name, body, headers) for name, body in _envelope_shapes(s).items()]
    if era == "per-request-envelope":
        body, version_headers = _modern_version_shape(s)
        cases.append(("unsupported-version", body, version_headers))
    caplog.set_level(logging.DEBUG)
    observed = _post_all(cases)
    logs = "\n".join(_record_text(record) for record in caplog.records)

    def leaked(text: str) -> bool:
        if sentinel == "short":
            return s in text
        return any(form in text for form in _forbidden(s))

    failures = []
    for name, (status, text, response_headers) in observed.items():
        if not 400 <= status < 500:
            failures.append((name, "status", status))
        payload = json.loads(text)
        error = payload.get("error") or {}
        if not isinstance(error.get("code"), int) or not isinstance(
            error.get("message"), str
        ):
            failures.append((name, "not a JSON-RPC error", text[:200]))
        if leaked(text) or leaked(response_headers):
            failures.append((name, "response", text[:300]))
        if error.get("code") == -32602 and payload.get("id") is None:
            if not error["message"].startswith("Validation error: "):
                failures.append((name, "validation text", error["message"]))
    assert not failures, failures
    assert not leaked(logs), [line for line in logs.splitlines() if leaked(line)][:5]


def test_envelope_rejection_does_not_echo_caller_value() -> None:
    """Round-17 grok F001's falsifier, through the gateway's own /mcp (the
    filed form drove the SDK's transport class directly, which pmcp serves
    only behind this app): a `tools/call` the SDK's envelope adapter rejects
    omits the argument."""
    secret = "sk-live-SECRETVALUE"
    body = (
        b'{"jsonrpc":"1.0","id":1,"method":"tools/call","params":'
        b'{"name":"gateway.invoke","arguments":{"token":"' + secret.encode() + b'"}}}'
    )
    status, text, headers = _post_all([("grok", body, _MCP_HEADERS)])["grok"]
    assert status == 400
    assert secret not in text and secret not in headers
    assert '"code":-32602' in text and "Validation error: " in text


def test_value_free_rejection_rewrites_only_request_built_parts() -> None:
    """A result, any id-bearing error and an SDK literal pass unchanged; the
    two request-built out-of-session rejections are rewritten."""
    import json

    from pmcp.transport.http import value_free_rejection

    request = b'{"jsonrpc":"1.0","id":1,"method":"m","params":{"k":"SECRETzz"}}'
    unchanged = [
        b'{"jsonrpc":"2.0","id":1,"result":{"k":"SECRETzz"}}',
        b'{"jsonrpc":"2.0","id":1,"error":{"code":-32602,"message":"bad: SECRETzz"}}',
        b'{"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"Session not found"}}',
        b"Request body too large",
    ]
    for body in unchanged:
        assert value_free_rejection(body, request) == body, body
    validation = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32602, "message": "Validation error: SECRETzz"},
        }
    ).encode()
    parse = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32700, "message": "Parse error: SECRETzz"},
        }
    ).encode()
    version = json.dumps(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "error": {
                "code": -32022,
                "message": "Unsupported protocol version",
                "data": {"supported": ["2026-07-28"], "requested": "SECRETzz"},
            },
        }
    ).encode()
    for body in (validation, parse):
        rewritten = value_free_rejection(body, request)
        assert b"SECRETzz" not in rewritten, rewritten
        assert (
            json.loads(rewritten)["error"]["code"] == json.loads(body)["error"]["code"]
        )
    # Each says why from the body's structure, not a bare phrase (rev 20).
    assert json.loads(value_free_rejection(validation, request))["error"][
        "message"
    ].startswith("Validation error: 6 validation errors for "), validation
    assert json.loads(value_free_rejection(parse, b'{"jsonrpc": '))["error"][
        "message"
    ] == (
        "Parse error: could not parse JSON request body at line 1, column 13 "
        "(JSONDecodeError)"
    )
    # An id-bearing error is the write side's (`pmcp.sdk_rejections`): this
    # layer forwards it as sent.
    assert value_free_rejection(version, request) == version


# --- rev 20: the SDK's rejections are rebuilt where they are made, for every
# transport (round-18 claude F001); its server-side logs are masked (N2). -----

_MODERN = "2026-07-28"
_META = {
    "io.modelcontextprotocol/protocolVersion": _MODERN,
    "io.modelcontextprotocol/clientCapabilities": {},
}


def _sdk_rejection_frames(s: str) -> dict[str, dict[str, object]]:
    """Requests the SDK itself refuses on a modern connection, each with the
    sentinel where the caller controls the content (never in the id)."""
    meta_bad_version = {**_META, "io.modelcontextprotocol/protocolVersion": s}
    return {
        "unknown-method": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": s,
            "params": {"_meta": _META},
        },
        "unknown-method-path": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": f"tools/{s}",
            "params": {"_meta": _META},
        },
        "unsupported-version": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {"_meta": meta_bad_version},
        },
        "initialize-on-modern": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {
                "protocolVersion": s,
                "capabilities": {},
                "clientInfo": {"name": s, "version": s},
            },
        },
        "envelope-missing-key": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {
                "_meta": {"io.modelcontextprotocol/protocolVersion": _MODERN, s: s}
            },
        },
        "invalid-params": {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"_meta": _META, "name": {s: s}, "arguments": s},
        },
        "unknown-notification": {
            "jsonrpc": "2.0",
            "method": f"notifications/{s}",
            "params": {"_meta": _META},
        },
    }


def _stdio_exchange(
    tmp_path: object, frames: list[dict[str, object]]
) -> tuple[str, str]:
    """Drive the real `pmcp` entry point over stdio at DEBUG: send `frames`,
    read until every request among them is answered, then close stdin."""
    import json
    import subprocess
    import sys
    import threading
    from pathlib import Path

    root = Path(str(tmp_path))
    home = root / "home"
    home.mkdir(exist_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PMCP_", "npm_config_", "pnpm_config_"))
    }
    env["HOME"] = str(home)
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from pmcp.cli import main; main()",
            "--log-level",
            "debug",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=root,
        env=env,
    )
    assert process.stdin and process.stdout and process.stderr
    err_chunks: list[bytes] = []
    stderr = process.stderr
    reader = threading.Thread(target=lambda: err_chunks.append(stderr.read()))
    reader.start()
    waiting = {frame["id"] for frame in frames if "id" in frame}
    out_lines: list[str] = []
    try:
        for frame in frames:
            process.stdin.write((json.dumps(frame) + "\n").encode())
        process.stdin.flush()
        while waiting:
            line = process.stdout.readline().decode()
            if not line:
                break
            out_lines.append(line)
            try:
                waiting.discard(json.loads(line).get("id"))
            except ValueError:
                pass
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=60)
        except subprocess.TimeoutExpired:  # pragma: no cover
            process.kill()
        reader.join(timeout=60)
    assert not waiting, ("unanswered", waiting, "".join(out_lines)[-400:])
    return "".join(out_lines), b"".join(err_chunks).decode(errors="replace")


@pytest.mark.parametrize("sentinel", sorted(_GRID_SENTINELS))
def test_an_sdk_rejection_over_stdio_echoes_nothing_of_the_request(
    tmp_path: object, sentinel: str
) -> None:
    """pmcp's default transport, at DEBUG: every request the SDK refuses on a
    modern connection is answered with its id and an error, and neither the
    answers nor stderr carry any form of the sentinel."""
    import json

    from tests.test_argument_error_echo import _forbidden

    s = _GRID_SENTINELS[sentinel]
    opening = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"_meta": _META},
    }
    frames: list[dict[str, object]] = [opening]
    for index, frame in enumerate(_sdk_rejection_frames(s).values()):
        frame = dict(frame)
        if "id" in frame:
            frame["id"] = 100 + index
        frames.append(frame)
    out, err = _stdio_exchange(tmp_path, frames)
    replies = {
        reply["id"]: reply
        for reply in map(json.loads, out.splitlines())
        if isinstance(reply, dict) and "id" in reply
    }
    for frame in frames[1:]:
        if "id" in frame:
            assert "error" in replies[frame["id"]], replies[frame["id"]]

    def leaked(text: str) -> bool:
        if sentinel == "short":
            return s in text
        return any(form in text for form in _forbidden(s))

    assert not leaked(out), [line for line in out.splitlines() if leaked(line)]
    assert not leaked(err), [line for line in err.splitlines() if leaked(line)][:5]
    assert "[DEBUG]" in err  # the logs were on


def test_a_round_18_stdio_rejection_echoes_nothing_of_the_request(
    tmp_path: object,
) -> None:
    """Round-18 claude F001's three stdio cases as filed, with stdin held open
    until each is answered (closing it at once races the answer)."""
    secret = "sk-live-SECRETREJECTEDVALUE_31"
    opening = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/list",
        "params": {"_meta": _META},
    }
    for frame in (
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/list",
            "params": {
                "_meta": {**_META, "io.modelcontextprotocol/protocolVersion": secret}
            },
        },
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "initialize",
            "params": {
                "protocolVersion": secret,
                "capabilities": {},
                "clientInfo": {"name": "c", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "id": 2, "method": secret, "params": {"_meta": _META}},
    ):
        out, _ = _stdio_exchange(tmp_path, [opening, frame])
        assert '"id":2' in out.replace(" ", ""), out[-500:]
        assert secret not in out


@pytest.mark.parametrize("sentinel", sorted(_GRID_SENTINELS))
def test_an_sdk_rejection_over_http_echoes_nothing_of_the_request(
    sentinel: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The same requests on `/mcp`, both SDK paths, at DEBUG: the modern
    per-request path (a 4xx JSON body) and the legacy session path (an SSE
    frame after the initialize handshake). Body, headers and every log
    record carry no form of the sentinel."""
    import json
    import logging

    from mcp.server.lowlevel import Server

    from pmcp.transport.http import create_http_app
    from tests.test_argument_error_echo import _forbidden, _record_text

    s = _GRID_SENTINELS[sentinel]
    caplog.set_level(logging.DEBUG)
    seen: list[str] = []
    app = create_http_app(Server("rev20"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for name, frame in _sdk_rejection_frames(s).items():
            if name == "unknown-notification":
                continue
            headers = {
                **_MCP_HEADERS,
                "mcp-protocol-version": _MODERN,
                "mcp-method": str(frame["method"]),
            }
            if name == "unsupported-version":
                headers["mcp-protocol-version"] = s
            response = client.post("/mcp", content=json.dumps(frame), headers=headers)
            seen.append(
                f"{name} {response.status_code} {response.text} {dict(response.headers)}"
            )
        legacy = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "c", "version": "1"},
            },
        }
        opened = client.post("/mcp", content=json.dumps(legacy), headers=_MCP_HEADERS)
        session = opened.headers.get("mcp-session-id")
        assert session, opened.text
        session_headers = {
            **_MCP_HEADERS,
            "mcp-session-id": session,
            "mcp-protocol-version": "2025-06-18",
        }
        client.post(
            "/mcp",
            content=json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ),
            headers=session_headers,
        )
        for frame in (
            {"jsonrpc": "2.0", "id": 7, "method": s, "params": {}},
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": {s: s}},
            },
            {"jsonrpc": "2.0", "method": f"notifications/{s}"},
        ):
            response = client.post(
                "/mcp", content=json.dumps(frame), headers=session_headers
            )
            seen.append(f"legacy {response.status_code} {response.text}")
    logs = "\n".join(_record_text(record) for record in caplog.records)

    def leaked(text: str) -> bool:
        if sentinel == "short":
            return s in text
        return any(form in text for form in _forbidden(s))

    assert not [item for item in seen if leaked(item)], [
        item for item in seen if leaked(item)
    ]
    assert not leaked(logs), [line for line in logs.splitlines() if leaked(line)][:5]
    assert sum("-32601" in item for item in seen) >= 3, seen
    assert any(record.name.startswith("sse_starlette") for record in caplog.records)


def test_a_pmcp_handler_error_passes_the_write_side_unchanged() -> None:
    """The rewrite never touches what pmcp's own handler raised: it carries
    `PMCP_HANDLER_MARK` and is mapped as the SDK maps it. An unmarked error
    keeps its code; its message only if reviewed; its `data` only in a
    reviewed shape."""
    import mcp.shared.jsonrpc_dispatcher as dispatcher
    from mcp.shared.exceptions import MCPError

    from pmcp.sdk_rejections import PMCP_HANDLER_MARK

    mapping = dispatcher.handler_exception_to_error_data
    mine = MCPError(code=-32602, message="Unknown tool: x", data={"k": "v"})
    setattr(mine, PMCP_HANDLER_MARK, True)
    error = mapping(mine)
    assert (error.code, error.message, error.data) == (
        -32602,
        "Unknown tool: x",
        {"k": "v"},
    )
    error = mapping(MCPError(code=-32601, message="Method not found", data="SECRETzz"))
    assert (error.code, error.message, error.data) == (-32601, "Method not found", None)
    error = mapping(MCPError(code=-32602, message="bad SECRETzz", data="SECRETzz"))
    assert (error.code, error.message, error.data) == (-32602, "Invalid params", None)
    error = mapping(
        MCPError(
            code=-32022,
            message="Unsupported protocol version",
            data={"supported": ["2026-07-28"], "requested": "SECRETzz"},
        )
    )
    assert error.data == {"supported": ["2026-07-28"], "requested": ""}
    error = mapping(
        MCPError(
            code=-32022,
            message="Unsupported protocol version",
            data={"supported": ["2026-07-28"], "requested": "2099-01-01"},
        )
    )
    assert error.data["requested"] == "2099-01-01"


#: Every construction anywhere in the installed `mcp` package that can put a
#: non-literal message or `data` into a JSON-RPC error, and how pmcp treats
#: it. Keyed by (module, call, argument, source). Derived by AST from the
#: whole package (round-18 ruling), exact both ways: an SDK upgrade that adds
#: one fails here until it is classified.
_WRITE = "server, in an exchange: rebuilt by pmcp.sdk_rejections"
_PRE = "server, out of session (id null): rewritten by value_free_rejection"
_PLUMB = "plumbing: carries an error classified where it is built"
_CLIENT = (
    "client side: withheld by origin unless a literal; a relayed peer message "
    "is kept unless it matches a template the SDK builds (rev 26)"
)
_UNUSED = "unreachable: pmcp serves the low-level Server over JSONRPCDispatcher"
_SDK_ERROR_CONSTRUCTIONS: dict[tuple[str, str, str, str], str] = {
    ("mcp.client.session", "MCPError", "data", "method"): _CLIENT,
    (
        "mcp.client.session_group",
        "MCPError",
        "message",
        "f'{matching_prompts} already exist in group prompts.'",
    ): _CLIENT,
    (
        "mcp.client.session_group",
        "MCPError",
        "message",
        "f'{matching_resources} already exist in group resources.'",
    ): _CLIENT,
    (
        "mcp.client.session_group",
        "MCPError",
        "message",
        "f'{matching_tools} already exist in group tools.'",
    ): _CLIENT,
    ("mcp.client.streamable_http", "ErrorData", "message", "message"): _CLIENT,
    (
        "mcp.client.streamable_http",
        "ErrorData",
        "message",
        "f'Failed to parse JSON response: {exc}'",
    ): _CLIENT,
    (
        "mcp.client.streamable_http",
        "ErrorData",
        "message",
        "f'Failed to parse SSE message: {exc}'",
    ): _CLIENT,
    (
        "mcp.client.streamable_http",
        "ErrorData",
        "message",
        "f'Unexpected content type: {content_type}'",
    ): _CLIENT,
    (
        "mcp.client.subscriptions",
        "MCPError",
        "message",
        "f'subscription backlog exceeded {_MAX_PENDING_EVENTS} unconsumed events; "
        "re-listen and refetch'",
    ): _CLIENT,
    ("mcp.client.subscriptions", "MCPError", "message", "str(error)"): _CLIENT,
    (
        "mcp.server._streamable_http_modern",
        "ErrorData",
        "message",
        "rejection.message",
    ): _WRITE,
    (
        "mcp.server._streamable_http_modern",
        "ErrorData",
        "data",
        "rejection.data",
    ): _WRITE,
    (
        "mcp.server._streamable_http_modern",
        "InboundLadderRejection",
        "message",
        "f'{duplicated} header appears more than once'",
    ): _WRITE,
    (
        "mcp.server.mcpserver.resolve",
        "MCPError",
        "message",
        "f'Client did not declare the {name} capability required by resolver {key!r}'",
    ): _UNUSED,
    (
        "mcp.server.mcpserver.resolve",
        "MCPError",
        "data",
        "data.model_dump(by_alias=True, mode='json', exclude_none=True)",
    ): _UNUSED,
    (
        "mcp.server.mcpserver.server",
        "MCPError",
        "message",
        "f'Client did not declare required extension {identifier!r}'",
    ): _UNUSED,
    (
        "mcp.server.mcpserver.server",
        "MCPError",
        "data",
        "data.model_dump(by_alias=True, mode='json', exclude_none=True)",
    ): _UNUSED,
    ("mcp.server.mcpserver.server", "MCPError", "data", "method.method"): _UNUSED,
    ("mcp.server.mcpserver.server", "MCPError", "message", "str(err)"): _UNUSED,
    (
        "mcp.server.mcpserver.server",
        "MCPError",
        "message",
        "f'Error completing argument {params.argument.name}'",
    ): _UNUSED,
    (
        "mcp.server.mcpserver.server",
        "MCPError",
        "data",
        "{'uri': str(params.uri)}",
    ): _UNUSED,
    (
        "mcp.server.request_state",
        "MCPError",
        "data",
        "{'reason': 'invalid_request_state'}",
    ): _WRITE,
    (
        "mcp.server.runner",
        "MCPError",
        "data",
        "_initialize_after_modern_data(params)",
    ): _WRITE,
    ("mcp.server.runner", "MCPError", "message", "route.message"): _WRITE,
    ("mcp.server.runner", "MCPError", "data", "route.data"): _WRITE,
    ("mcp.server.runner", "MCPError", "data", "method"): _WRITE,
    ("mcp.server.runner", "MCPError", "message", "error.message"): _WRITE,
    ("mcp.server.runner", "MCPError", "data", "error.data"): _WRITE,
    ("mcp.server.streamable_http", "ErrorData", "message", "error_message"): _PLUMB,
    (
        "mcp.server.streamable_http",
        "_create_error_response",
        "error_message",
        "f'Parse error: {str(e)}'",
    ): _PRE,
    (
        "mcp.server.streamable_http",
        "_create_error_response",
        "error_message",
        "f'Validation error: {str(e)}'",
    ): _PRE,
    (
        "mcp.server.streamable_http_manager",
        "ErrorData",
        "message",
        "message",
    ): _PLUMB,
    (
        "mcp.shared.direct_dispatcher",
        "MCPError",
        "message",
        "f\"Timed out after {opts.get('timeout')}s waiting for {method!r}\"",
    ): _UNUSED,
    ("mcp.shared.direct_dispatcher", "MCPError", "message", "str(e)"): _UNUSED,
    ("mcp.shared.exceptions", "ErrorData", "message", "message"): _PLUMB,
    ("mcp.shared.exceptions", "ErrorData", "data", "data"): _PLUMB,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f'params._meta must be an object carrying the required "
        "{PROTOCOL_VERSION_META_KEY!r} and {CLIENT_CAPABILITIES_META_KEY!r} "
        "envelope keys'",
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f\"params._meta is missing the required envelope key(s): {', '.join(missing)}\"",
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "data",
        "UnsupportedProtocolVersionErrorData(supported=list(supported_modern_versions), "
        "requested=requested).model_dump(mode='json')",
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        'f"{MCP_PROTOCOL_VERSION_HEADER} header does not match the request '
        "envelope's protocol version\"",
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        'f"{MCP_METHOD_HEADER} header does not match the request body\'s method"',
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f\"{MCP_NAME_HEADER} header does not match the request body's {name_key!r} "
        'parameter"',
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f'{header_name} header appears more than once'",
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f\"{header_name} header is present but the request body's {argument!r} "
        'argument is absent"',
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f\"{header_name} header does not match the request body's {argument!r} "
        'argument"',
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f\"{header_name} header is missing but the request body's {argument!r} "
        'argument is present"',
    ): _WRITE,
    (
        "mcp.shared.inbound",
        "InboundLadderRejection",
        "message",
        "f'{header_name} header carries a malformed base64 sentinel value'",
    ): _WRITE,
    (
        "mcp.shared.jsonrpc_dispatcher",
        "MCPError",
        "message",
        "outcome.message",
    ): _CLIENT,
    ("mcp.shared.jsonrpc_dispatcher", "MCPError", "data", "outcome.data"): _CLIENT,
    (
        "mcp.shared.jsonrpc_dispatcher",
        "MCPError",
        "message",
        "f'Request {method!r} timed out'",
    ): _CLIENT,
    ("mcp.shared.jsonrpc_dispatcher", "ErrorData", "message", "str(e)"): _WRITE,
}
#: SDK 2.4 (2.4.0 and 2.4.1, read in full against 2.3.0): what it adds and what
#: it no longer builds. Its new server-side text is all literal, except in the
#: extensions it ships, which pmcp does not apply.
_EXTENSION = (
    "unreachable: pmcp applies no SDK extension; its text would leave through "
    "handler_exception_to_error_data, rebuilt by pmcp.sdk_rejections"
)
_SDK_24_ERROR_CONSTRUCTIONS: dict[tuple[str, str, str, str], str] = {
    (
        "mcp.client.session",
        "ErrorData",
        "message",
        "f'Elicitation mode {p.mode!r} not supported'",
    ): _CLIENT,
    (
        "mcp.client.sse",
        "ErrorData",
        "message",
        "f'HTTP request failed: {type(exc).__name__}'",
    ): _CLIENT,
    (
        "mcp.client.streamable_http",
        "_resolve_abandoned_request",
        "message",
        "f'HTTP request failed: {type(exc).__name__}'",
    ): _CLIENT,
    (
        "mcp.client.streamable_http",
        "_resolve_abandoned_request",
        "message",
        "reason",
    ): _CLIENT,
    ("mcp.extensions.skills.server", "MCPError", "data", "{'uri': uri}"): _EXTENSION,
    (
        "mcp.extensions.skills.server",
        "MCPError",
        "message",
        "_INVALID_RESULT",
    ): _EXTENSION,
    (
        "mcp.extensions.skills.server",
        "MCPError",
        "message",
        "f'Unknown {kind}: {uri}'",
    ): _EXTENSION,
    ("mcp.extensions.skills.server", "MCPError", "message", "str(exc)"): _EXTENSION,
    (
        "mcp.server._apply_extensions",
        "MCPError",
        "data",
        "{'uri': params.uri}",
    ): _EXTENSION,
    (
        "mcp.server._apply_extensions",
        "MCPError",
        "message",
        "f'Unknown resource: {params.uri}'",
    ): _EXTENSION,
    ("mcp.server._extensions", "MCPError", "data", "ctx.method"): _EXTENSION,
    ("mcp.server.mcpserver._resources", "MCPError", "data", "{'uri': uri}"): _EXTENSION,
    ("mcp.server.mcpserver._resources", "MCPError", "message", "str(err)"): _EXTENSION,
    (
        "mcp.shared.direct_dispatcher",
        "RequestTimeoutError",
        "message",
        "f\"Timed out after {opts.get('timeout')}s waiting for {method!r}\"",
    ): _UNUSED,
    (
        "mcp.shared.jsonrpc_dispatcher",
        "RequestTimeoutError",
        "message",
        "f'Request {method!r} timed out'",
    ): _CLIENT,
}
_SDK_24_REMOVED_ERROR_CONSTRUCTIONS: frozenset[tuple[str, str, str, str]] = frozenset(
    {
        ("mcp.server.mcpserver.server", "MCPError", "data", "method.method"),
        ("mcp.server.mcpserver.server", "MCPError", "data", "{'uri': str(params.uri)}"),
        (
            "mcp.server.streamable_http",
            "_create_error_response",
            "error_message",
            "f'Parse error: {str(e)}'",
        ),
        (
            "mcp.server.streamable_http",
            "_create_error_response",
            "error_message",
            "f'Validation error: {str(e)}'",
        ),
        (
            "mcp.shared.direct_dispatcher",
            "MCPError",
            "message",
            "f\"Timed out after {opts.get('timeout')}s waiting for {method!r}\"",
        ),
        ("mcp.shared.jsonrpc_dispatcher", "MCPError", "data", "outcome.data"),
        (
            "mcp.shared.jsonrpc_dispatcher",
            "MCPError",
            "message",
            "f'Request {method!r} timed out'",
        ),
        ("mcp.shared.jsonrpc_dispatcher", "MCPError", "message", "outcome.message"),
    }
)
#: `MCPError` and the subclasses that keep its signature (SDK 2.4's four).
_MCP_ERROR_CALLS = {
    "MCPError",
    "McpError",
    "ConnectionClosedError",
    "RequestTimeoutError",
    "SessionNotFoundError",
    "_SessionNotFoundError",
}
_DATA_CALLS = _MCP_ERROR_CALLS | {"ErrorData", "InboundLadderRejection"}


def _sdk_minor() -> tuple[int, int]:
    from importlib.metadata import version

    minor = tuple(map(int, version("mcp").split(".")[:2]))
    assert minor in {(2, 2), (2, 3), (2, 4)}, (
        f"Review the MCP {version('mcp')} construction and direct-plumbing "
        "inventories and add explicit minor-version deltas before admitting it"
    )
    return minor


def _sdk_error_inventory() -> set[tuple[str, str, str, str]]:
    # SDK 2.2 already relays redirects through the resolver. SDK 2.3 also
    # formats the SSE exception there instead of using a benign literal.
    expected = set(_SDK_ERROR_CONSTRUCTIONS) | {
        (
            "mcp.client.streamable_http",
            "_resolve_abandoned_request",
            "message",
            "redirect",
        )
    }
    if _sdk_minor() >= (2, 3):
        expected.add(
            (
                "mcp.client.streamable_http",
                "_resolve_abandoned_request",
                "message",
                "f'SSE stream failed: {exc}'",
            )
        )
    if _sdk_minor() == (2, 4):
        assert _SDK_24_REMOVED_ERROR_CONSTRUCTIONS <= expected
        expected -= _SDK_24_REMOVED_ERROR_CONSTRUCTIONS
        expected |= set(_SDK_24_ERROR_CONSTRUCTIONS)
    return expected


def _direct_message_plumbing(
    module: str, tree: ast.AST
) -> set[tuple[str, str, str, int | None]]:
    """Direct parameter forwarding only, with sink signatures independent of
    pmcp's runtime registry. Indirect forwarding needs separate coverage."""
    sinks = {
        "ErrorData": ("message", None),
        "MCPError": ("message", 1),
        "McpError": ("message", 1),
        "ConnectionClosedError": ("message", 1),
        "RequestTimeoutError": ("message", 1),
        "SessionNotFoundError": ("message", 1),
        "_SessionNotFoundError": ("message", 1),
        "_create_error_response": ("error_message", 0),
        "_error_response": ("message", 0),
    }
    found: set[tuple[str, str, str, int | None]] = set()

    def visit(node: ast.AST, owners: tuple[str, ...] = ()) -> None:
        if isinstance(node, ast.ClassDef):
            for child in node.body:
                visit(child, (*owners, node.name))
            return
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            owner = (*owners, node.name)
            positional = [*node.args.posonlyargs, *node.args.args]
            bound = bool(positional and positional[0].arg in {"self", "cls"})
            parameters = {
                arg.arg: index - int(bound) for index, arg in enumerate(positional)
            }
            parameters.update({arg.arg: None for arg in node.args.kwonlyargs})
            pending = list(node.body)
            while pending:
                child = pending.pop()
                if isinstance(
                    child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
                ):
                    visit(child, owner)
                    continue
                if isinstance(child, ast.Call):
                    name = getattr(child.func, "attr", getattr(child.func, "id", ""))
                    if name in sinks:
                        keyword, index = sinks[name]
                        values = [k.value for k in child.keywords if k.arg == keyword]
                        if index is not None:
                            values += child.args[index : index + 1]
                        for value in values:
                            if isinstance(value, ast.Name) and value.id in parameters:
                                found.add(
                                    (
                                        module,
                                        ".".join(owner),
                                        value.id,
                                        parameters[value.id],
                                    )
                                )
                pending.extend(ast.iter_child_nodes(child))
            return
        for child in ast.iter_child_nodes(node):
            visit(child, owners)

    visit(tree)
    return found


def test_every_sdk_direct_message_plumbing_is_registered() -> None:
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import _MESSAGE_ARGUMENTS

    root = Path(mcp.__file__).parent
    found = set()
    for path in sorted(root.rglob("*.py")):
        module = (
            path.relative_to(root.parent).with_suffix("").as_posix().replace("/", ".")
        )
        found |= _direct_message_plumbing(module, ast.parse(path.read_text()))
    # Reviewed exact inventories for SDK 2.2, 2.3 and 2.4 have no plumbing delta.
    _sdk_minor()
    assert found == {
        (
            "mcp.client.streamable_http",
            "StreamableHTTPTransport._resolve_abandoned_request",
            "message",
            2,
        ),
        (
            "mcp.server.streamable_http",
            "StreamableHTTPServerTransport._create_error_response",
            "error_message",
            0,
        ),
        ("mcp.server.streamable_http_manager", "_error_response", "message", 0),
        ("mcp.shared.exceptions", "MCPError.__init__", "message", 1),
    }
    for module, owner, parameter, index in found:
        names = owner.split(".")
        callee = names[-2] if names[-1] == "__init__" else names[-1]
        assert _MESSAGE_ARGUMENTS.get(callee) == (parameter, index), (module, owner)


@pytest.mark.parametrize(
    ("source", "owner", "index"),
    [
        (
            "def renamed(code, message):\n    return MCPError(code, message)",
            "renamed",
            1,
        ),
        (
            "class C:\n    def renamed(self, writer, request, message):\n        return ErrorData(message=message)",
            "C.renamed",
            2,
        ),
        (
            "class C:\n    def renamed(cls, *, message):\n        return _error_response(message=message)",
            "C.renamed",
            None,
        ),
        (
            "def renamed(*, message):\n    return _create_error_response(message)",
            "renamed",
            None,
        ),
        *(
            (
                f"def renamed(code, message):\n    raise {subclass}(code, message)",
                "renamed",
                1,
            )
            for subclass in (
                "ConnectionClosedError",
                "RequestTimeoutError",
                "SessionNotFoundError",
                "_SessionNotFoundError",
            )
        ),
    ],
)
def test_sdk_direct_plumbing_finds_unregistered_wrappers(source, owner, index) -> None:
    from pmcp.sdk_rejections import _MESSAGE_ARGUMENTS

    assert _direct_message_plumbing("synthetic", ast.parse(source)) == {
        ("synthetic", owner, "message", index)
    }
    assert owner.split(".")[-1] not in _MESSAGE_ARGUMENTS


@pytest.mark.parametrize(
    "call",
    [
        "self._resolve_abandoned_request(writer, request, f'SSE stream failed: {exc}')",
        "self._resolve_abandoned_request(writer, request, message=f'SSE stream failed: {exc}')",
    ],
)
def test_sdk_message_collectors_include_resolver_plumbing(call: str) -> None:
    from pmcp.sdk_rejections import error_message_arguments, message_arguments

    tree = ast.parse(call)
    expected = "f'SSE stream failed: {exc}'"
    assert [ast.unparse(value) for value in message_arguments(tree)] == [expected]
    assert [
        (name, ast.unparse(value)) for name, value in error_message_arguments(tree)
    ] == [("_resolve_abandoned_request", expected)]


def _sdk_error_constructions() -> set[tuple[str, str, str, str]]:
    """Every non-literal message or `data` argument of a JSON-RPC error
    construction in the installed `mcp` package."""
    import ast
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import _MESSAGE_ARGUMENTS

    root = Path(mcp.__file__).parent
    found: set[tuple[str, str, str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        module = (
            path.relative_to(root.parent).with_suffix("").as_posix().replace("/", ".")
        )
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", None)
            )
            if name not in _MESSAGE_ARGUMENTS:
                continue
            keyword, index = _MESSAGE_ARGUMENTS[name]
            arguments: list[tuple[str, ast.expr]] = [
                (str(item.arg), item.value)
                for item in node.keywords
                if item.arg == keyword or (item.arg == "data" and name in _DATA_CALLS)
            ]
            if index is not None and len(node.args) > index:
                arguments.append((keyword, node.args[index]))
            if name in _MCP_ERROR_CALLS and len(node.args) > 2:
                arguments.append(("data", node.args[2]))
            for label, value in arguments:
                if isinstance(value, ast.Constant):
                    continue
                found.add((module, name, label, ast.unparse(value)))
    return found


def test_every_sdk_error_construction_is_classified() -> None:
    """The whole `mcp` package, exact both ways (round-18 ruling)."""
    found = _sdk_error_constructions()
    expected = _sdk_error_inventory()
    assert found == expected, (
        sorted(found - expected),
        sorted(expected - found),
    )


#: Every other exception and registered message helper the SDK builds from
#: non-literal text -- `ValueError`,
#: `RuntimeError`, its own error classes -- anywhere in the package, client
#: transports included (rev 26, round-24 ruling). Each is withheld by origin
#: (`pmcp.sdk_rejections.withheld_sdk_error`): raised from the SDK's frames,
#: it renders as its class (and code), never its text. Exact both ways.
_SDK_EXCEPTION_CONSTRUCTIONS: frozenset[tuple[str, str, str]] = frozenset(
    {
        (
            "mcp.client._input_required",
            "InputRequiredRoundsExceededError",
            "max_rounds",
        ),
        (
            "mcp.client.auth.extensions.identity_assertion",
            "OAuthFlowError",
            "f'No authorization server metadata at configured issuer {self._issuer}'",
        ),
        (
            "mcp.client.auth.extensions.identity_assertion",
            "OAuthFlowError",
            "f'Token endpoint {token_endpoint} is not on the configured issuer origin {self._issuer}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthFlowError",
            "f'Protected Resource Metadata request failed: {response.status_code}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthFlowError",
            "f'Protected resource {prm_resource} does not match expected {default_resource}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthFlowError",
            "f'State parameter mismatch: {result.state} != {state}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthRegistrationError",
            "f'Authorization server registered the client for {method!r} but issued no client_secret'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthRegistrationError",
            "f'Authorization server registered the client with unsupported token_endpoint_auth_method {method!r}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthTokenError",
            "f'Registered client uses unsupported token_endpoint_auth_method {auth_method!r}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "ValueError",
            "f'client_metadata_url must be a valid HTTPS URL with a non-root pathname, got: {client_metadata_url}'",
        ),
        (
            "mcp.client.auth.utils",
            "OAuthFlowError",
            "f'Authorization response iss mismatch: {iss} != {expected}'",
        ),
        (
            "mcp.client.auth.utils",
            "OAuthFlowError",
            "f'Authorization server metadata issuer mismatch: {oauth_metadata.issuer} != {expected_issuer}'",
        ),
        (
            "mcp.client.auth.utils",
            "OAuthRegistrationError",
            "f'Invalid registration response: {e}'",
        ),
        ("mcp.client.auth.utils", "OAuthTokenError", "f'Invalid token response: {e}'"),
        (
            "mcp.client.caching",
            "ValueError",
            "f'default_ttl_ms must be >= 0, got {self.default_ttl_ms}'",
        ),
        (
            "mcp.client.caching",
            "ValueError",
            "f'max_entries must be >= 0, got {max_entries}'",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f\"mode must be 'legacy', 'auto', or one of {list(MODERN_PROTOCOL_VERSIONS)}; got {self.mode!r}{hint}\"",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f'extension identifier {identifier!r} is passed more than once'",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f'{both} notification method {binding.method!r}; a method can have only one observer'",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f'{both} resultType {tag!r}; a wire tag can have only one resolver'",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f'{type(extension).__name__} has no `identifier`; a ClientExtension must set the `identifier` class attribute (or assign one in `__init__`) before it can be used'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'claims attach to {sorted(_CLAIM_METHODS)} only; got method {self.method!r}'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'protocol_versions {unrecognized} are not modern protocol revisions; claimed shapes cannot be delivered on a legacy wire (None means every modern version)'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'resultType {self.result_type!r} is core protocol vocabulary'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'{self.model.__name__} must subclass mcp_types.Result'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'{self.model.__name__}.result_type must be Literal[{self.result_type!r}]'",
        ),
        (
            "mcp.client.extension",
            "ValueError",
            "f'{self.model.__name__}.{name} aliases {clash!r}, a typed field of the core result surface; a colliding value would fail core validation before the claim adapter runs'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Invalid schema for tool {name}: {e}'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Invalid structured content returned by tool {name}: {error}'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'No mutually supported modern protocol version (server: {result.supported_versions}, client: {list(MODERN_PROTOCOL_VERSIONS)})'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Server returned InputRequiredResult; pass allow_input_required=True to receive it and retry {method}(..., input_responses=..., request_state=result.request_state).'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Tool {name} has an output schema but did not return structured content'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Unsupported protocol version from the server: {result.protocol_version}'",
        ),
        (
            "mcp.client.session",
            "ValueError",
            'f"result_claims key {identifier!r} has no extensions entry; a claim is only advertised through its extension\'s capability ad"',
        ),
        (
            "mcp.client.session",
            "ValueError",
            "f'duplicate notification binding for method {binding.method!r}'",
        ),
        (
            "mcp.client.session",
            "ValueError",
            "f'duplicate result claim for resultType {claim.result_type!r}'",
        ),
        (
            "mcp.client.session",
            "ValueError",
            "f'result_claims[{identifier!r}] is empty and would drop the extension from the capability ad at every version. Omit the key instead'",
        ),
        (
            "mcp.client.session",
            "ValueError",
            "f'{method} requires params[{key!r}] for Mcp-Name'",
        ),
        ("mcp.client.sse", "ValueError", "error_msg"),
        (
            "mcp.client.subscriptions",
            "ListenNotSupportedError",
            "session.protocol_version",
        ),
        ("mcp.os.win32.utilities", "OSError", "f'SetStdHandle failed for fd {fd}'"),
        ("mcp.server._streamable_http_modern", "NoBackChannelError", "method"),
        (
            "mcp.server.apps",
            "ValueError",
            "f'Apps tool {tool.fn.__name__!r} binds resource_uri {uri!r}, but no such resource is registered; add it with add_html_resource() or add_resource()'",
        ),
        (
            "mcp.server.apps",
            "ValueError",
            "f'MCP Apps URIs must use the ui:// scheme, got {uri!r}'",
        ),
        (
            "mcp.server.apps",
            "ValueError",
            "f'MCP Apps resources are served as {APP_MIME_TYPE!r}, got {resource.mime_type!r}'",
        ),
        (
            "mcp.server.auth.middleware.client_auth",
            "AuthenticationError",
            "f'Unsupported auth method: {client.token_endpoint_auth_method}'",
        ),
        (
            "mcp.server.caching",
            "TypeError",
            "f'cache_hints[{method!r}] must be a CacheHint, got {type(hint).__name__}'",
        ),
        (
            "mcp.server.caching",
            "ValueError",
            "f\"cache_hints keys must be cacheable methods (see CacheableMethod); got: {', '.join(unknown)}\"",
        ),
        (
            "mcp.server.caching",
            "ValueError",
            "f\"scope must be 'public' or 'private', got {self.scope!r}\"",
        ),
        (
            "mcp.server.caching",
            "ValueError",
            "f'ttl_ms must be >= 0, got {self.ttl_ms}'",
        ),
        ("mcp.server.connection", "NoBackChannelError", "method"),
        (
            "mcp.server.elicitation",
            "TypeError",
            "f'Elicitation schema field {field_name!r} rendered as {prop!r}, which is not a valid PrimitiveSchemaDefinition'",
        ),
        (
            "mcp.server.elicitation",
            "ValueError",
            "f'Unexpected elicitation action: {result.action}'",
        ),
        (
            "mcp.server.extension",
            "ValueError",
            "f'MethodBinding cannot bind spec method {self.method!r}; extension methods are additive — use Extension.intercept_tool_call or Server.middleware to wrap core behaviour'",
        ),
        (
            "mcp.server.extension",
            "ValueError",
            "f'MethodBinding for {self.method!r} has an empty protocol_versions set, so it could never be served; use None to admit every version'",
        ),
        (
            "mcp.server.mcpserver.prompts.base",
            "ValueError",
            "f'Missing required arguments: {missing}'",
        ),
        (
            "mcp.server.mcpserver.prompts.manager",
            "ValueError",
            "f'Unknown prompt: {name}'",
        ),
        (
            "mcp.server.mcpserver.resolve",
            "ToolError",
            "f'Resolver for parameter {name!r} could not resolve: elicitation was {outcome.action}'",
        ),
        (
            "mcp.server.mcpserver.resolve",
            "ToolError",
            "f'Resolver {key!r} received a non-elicitation response'",
        ),
        (
            "mcp.server.mcpserver.resolve",
            "ToolError",
            "f'Resolver {key!r} received a response of the wrong kind'",
        ),
        (
            "mcp.server.mcpserver.resolve",
            "ToolError",
            "f'Resolver {key!r} received an accepted elicitation whose content does not match the requested schema'",
        ),
        (
            "mcp.server.mcpserver.resolve",
            "ToolError",
            "f'Resolver {key!r} received an accepted elicitation with no content'",
        ),
        (
            "mcp.server.mcpserver.resources.resource_manager",
            "ResourceNotFoundError",
            "f'Unknown resource: {uri}'",
        ),
        (
            "mcp.server.mcpserver.resources.templates",
            "ResourceSecurityError",
            "self.uri_template",
        ),
        (
            "mcp.server.mcpserver.resources.types",
            "FileNotFoundError",
            "f'Directory not found: {self.path}'",
        ),
        (
            "mcp.server.mcpserver.resources.types",
            "NotADirectoryError",
            "f'Not a directory: {self.path}'",
        ),
        ("mcp.server.mcpserver.resources.types", "ValueError", "str(e)"),
        ("mcp.server.mcpserver.server", "ValueError", "_MISSING_AUDIENCE"),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Extension {identifier!r} binds method {method.method!r}, which is already registered; extension methods are additive and cannot replace another handler'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Extension {identifier!r} is already registered'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Mismatch between URI parameters {uri_params} and function parameters {func_params}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Resource {uri!r} has no URI template variables, but the handler declares a Context parameter. Context injection for static resources is not supported. Add a template variable to the URI or remove the Context parameter.'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Resource {uri!r} has no URI template variables, but the handler declares parameters {func_params}. Add matching {{...}} variables to the URI or remove the parameters.'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Resource {uri!r}: query parameter(s) {missing_defaults} have no default value. A client may omit a {{?...}}/{{&...}} query parameter, so the matching handler parameter must declare a default.'",
        ),
        ("mcp.server.mcpserver.server", "ValueError", "f'Unknown prompt: {name}'"),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Unknown transport: {transport}'",
        ),
        ("mcp.server.mcpserver.server", "ValueError", "str(e)"),
        (
            "mcp.server.mcpserver.tools.tool_manager",
            "ToolError",
            "f'Unknown tool: {name}'",
        ),
        (
            "mcp.server.mcpserver.utilities.func_metadata",
            "ValueError",
            "f'JSON schema warning: {kind} - {detail}'",
        ),
        (
            "mcp.server.request_state",
            "TypeError",
            "f'request-state keys must be bytes, bytearray, or str; keys[{i}] is {type(key).__name__}'",
        ),
        (
            "mcp.server.request_state",
            "ValueError",
            "f'keys[{i}] duplicates an earlier ring key'",
        ),
        (
            "mcp.server.request_state",
            "ValueError",
            "f'request-state keys must be at least 32 bytes of secret randomness; keys[{i}] is {len(k)} bytes. Generate one with: python -c \"import secrets; print(secrets.token_hex(32))\"'",
        ),
        (
            "mcp.server.request_state",
            "ValueError",
            "f'request-state ttl must be a positive finite number, got {ttl!r}'",
        ),
        ("mcp.server.runner", "NoBackChannelError", "method"),
        (
            "mcp.server.runner",
            "TypeError",
            "f'handler returned {type(result).__name__}; expected BaseModel, dict, or None'",
        ),
        (
            "mcp.server.sse",
            "ValueError",
            "f\"Given endpoint: {endpoint} is not a relative path (e.g., '/messages/'), expecting a relative path (e.g., '/messages/').\"",
        ),
        (
            "mcp.server.stdio",
            "OSError",
            "f'duplicate of fd {fd} landed in the standard range'",
        ),
        (
            "mcp.server.stdio",
            "RuntimeError",
            "f'another stdio_server() in this process has already claimed fd {fd}'",
        ),
        ("mcp.server.streamable_http", "Exception", "err"),
        (
            "mcp.shared.auth",
            "InvalidRedirectUriError",
            "f\"Redirect URI '{redirect_uri}' not registered for client\"",
        ),
        (
            "mcp.shared.auth",
            "InvalidScopeError",
            "f'Client was not registered with scope {scope}'",
        ),
        ("mcp.shared.direct_dispatcher", "NoBackChannelError", "method"),
        (
            "mcp.shared.direct_dispatcher",
            "ValueError",
            "f'request id {request_id!r} is already in flight'",
        ),
        (
            "mcp.shared.exceptions",
            "ValueError",
            "f'Expected error code {URL_ELICITATION_REQUIRED}, got {error.code}'",
        ),
        (
            "mcp.shared.extension",
            "TypeError",
            "f'{owner}.identifier must be a `vendor-prefix/name` string (reverse-DNS prefix required), got {identifier!r}'",
        ),
        ("mcp.shared.jsonrpc_dispatcher", "NoBackChannelError", "method"),
        (
            "mcp.shared.jsonrpc_dispatcher",
            "ValueError",
            "f'request id {request_id!r} is already in flight'",
        ),
        (
            "mcp.shared.path_security",
            "PathEscapeError",
            "f'Path component contains a null byte; refusing to join onto {base_resolved}'",
        ),
        (
            "mcp.shared.path_security",
            "PathEscapeError",
            "f'Path component {part!r} is absolute; refusing to join onto {base_resolved}'",
        ),
        (
            "mcp.shared.path_security",
            "PathEscapeError",
            "f'Path {target} escapes base {base_resolved}'",
        ),
        (
            "mcp.shared.uri_template",
            "TypeError",
            "f'Variable {var.name!r} must be str or a sequence of str, got {type(value).__name__}'",
        ),
        (
            "mcp.client.auth.extensions.client_credentials",
            "OAuthFlowError",
            "f'Authorization server metadata issuer mismatch: {metadata.issuer} != {issuer}'",
        ),
        (
            "mcp.client.auth.extensions.client_credentials",
            "OAuthFlowError",
            "f'No authorization server metadata discovered for configured issuer {issuer}'",
        ),
        (
            "mcp.client.auth.extensions.client_credentials",
            "ValueError",
            'f"issuer must be the authorization server\'s http(s) issuer URL, got {issuer!r}"',
        ),
        (
            "mcp.client.auth.extensions.identity_assertion",
            "OAuthTokenError",
            "f'Token exchange failed ({token_response.status_code}){redirect_note(token_response)}: {body}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthFlowError",
            "f'Protected resource metadata request failed: HTTP {prm_request_failed}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthTokenError",
            "f'Token exchange failed ({response.status_code}){redirect_note(response)}: {body_text}'",
        ),
        (
            "mcp.client.auth.utils",
            "OAuthRegistrationError",
            "f'Registration failed: {response.status_code}{redirect_note(response)} {response.text}'",
        ),
        (
            "mcp.client.streamable_http",
            "_unfollowed_redirect",
            "f\"Redirect to {location} not followed: it would downgrade this HTTPS endpoint to plain HTTP.\\nThe server is likely behind a TLS-terminating proxy whose forwarded headers it does not trust,\\noften combined with a trailing-slash difference. Try {location.copy_with(scheme='https')} instead, or fix the proxy settings.\"",
        ),
        (
            "mcp.client.streamable_http",
            "_unfollowed_redirect",
            "f'Redirect to {location} not followed; use that URL as the endpoint if it is the intended server'",
        ),
        ("mcp.server.fastmcp", "ModuleNotFoundError", "_MESSAGE"),
        (
            "mcp.server.mcpserver.prompts.base",
            "ValueError",
            "f'Error rendering prompt {self.name}'",
        ),
        ("mcp.server.mcpserver.resolve", "ToolError", "f'Resolver {key!r}: {detail}'"),
        (
            "mcp.server.mcpserver.resources.templates",
            "UnexpectedResourceError",
            "f'Error creating resource from template {uri}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "TypeError",
            "f'Resource.read() must return str or bytes, not {type(content).__name__}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "UnexpectedResourceError",
            "f'Error reading resource {uri}'",
        ),
        (
            "mcp.server.mcpserver.tools.base",
            "ToolError",
            "f'Error executing tool {self.name}: {exc}'",
        ),
        (
            "mcp.server.mcpserver.tools.base",
            "UnexpectedToolError",
            "f'Error executing tool {self.name}'",
        ),
        (
            "mcp.server.mcpserver.tools.base",
            "UnexpectedToolError",
            "f'Error executing tool {self.name}: {exc}'",
        ),
    }
)


#: SDK 2.4's delta. Each is withheld by origin like the rest: among them are the
#: token endpoint's response text (`_token_request`), an authorization server's
#: `error` value, skill URIs and SKILL.md frontmatter.
_SDK_24_EXCEPTION_CONSTRUCTIONS: frozenset[tuple[str, str, str]] = frozenset(
    {
        (
            "mcp._method",
            "TypeError",
            "f'{self.name!r} is a request, not a notification'",
        ),
        (
            "mcp._method",
            "ValueError",
            "f'{self.name!r} is a core method; use middleware to change what it does'",
        ),
        (
            "mcp.client.auth._token_request",
            "OAuthTokenError",
            "f'Token exchange failed ({first.status_code}): {first.text}; retry without client_id in the body failed ({retry.status_code}){redirect_note(retry)}: {retry.text}'",
        ),
        (
            "mcp.client.auth.oauth2",
            "OAuthRegistrationError",
            "f\"No usable authorization server metadata ({', '.join(asm_attempts)}), so registration fell back to /register on the MCP server. {e}\"",
        ),
        (
            "mcp.client.client",
            "RuntimeError",
            "f'Tool {name} was called, but its result could not be fetched: {exc}'",
        ),
        (
            "mcp.client.client",
            "ValueError",
            "f'client extension {extension_type.__name__!r} is not registered'",
        ),
        (
            "mcp.client.oauth._authorization_endpoint",
            "AuthorizationFailedError",
            "'The authorization request failed' + (f': {error_code!r}' if error_code else '')",
        ),
        (
            "mcp.client.oauth._authorization_endpoint",
            "AuthorizationFailedError",
            'f"The callback\'s iss is not {server.issuer!r:.200}"',
        ),
        (
            "mcp.client.oauth._authorization_endpoint",
            "AuthorizationFailedError",
            "f'The callback has conflicting {name} values'",
        ),
        (
            "mcp.client.oauth._authorization_endpoint",
            "AuthorizationFailedError",
            "message",
        ),
        (
            "mcp.client.oauth._authorization_endpoint",
            "OAuthError",
            "_clients.ISS_NOT_ADVERTISED",
        ),
        ("mcp.client.oauth._authorization_endpoint", "OAuthError", "message"),
        (
            "mcp.client.oauth._browser",
            "OAuthError",
            "f'Could not listen for the callback on {url.netloc}'",
        ),
        (
            "mcp.client.oauth._clients",
            "OAuthError",
            "f'The client or settings are not for {server.issuer!r:.200}'",
        ),
        ("mcp.client.oauth._clients", "OAuthError", "message"),
        ("mcp.client.oauth._code_flow", "AuthorizationFailedError", "failure.message"),
        (
            "mcp.client.oauth._discovery",
            "OAuthError",
            "f'{issuer!a:.200} is not a valid issuer URL'",
        ),
        (
            "mcp.client.oauth._discovery",
            "OAuthError",
            "f'{issuer!r:.200} publishes no authorization server metadata'",
        ),
        ("mcp.client.oauth._discovery", "OAuthError", "message"),
        ("mcp.client.oauth._http", "OAuthError", "message"),
        (
            "mcp.client.oauth._http",
            "OAuthUnavailableError",
            "f'A request to {origin(url)} failed'",
        ),
        (
            "mcp.client.oauth._http",
            "OAuthUnavailableError",
            "f'A request to {origin(url)} timed out'",
        ),
        (
            "mcp.client.oauth._httpx_auth",
            "RuntimeError",
            "f'{type(self).__name__} needs an httpx2.AsyncClient'",
        ),
        (
            "mcp.client.oauth._models",
            "ValueError",
            "f\"Unknown fields: {', '.join(model.model_extra)}\"",
        ),
        (
            "mcp.client.oauth._records",
            "OAuthError",
            "f'Refusing to store a value larger than {max_bytes} bytes'",
        ),
        (
            "mcp.client.oauth._request_authorizer",
            "AuthorizationRequiredError",
            "message",
        ),
        ("mcp.client.oauth._request_authorizer", "OAuthError", "message"),
        ("mcp.client.oauth._settings", "OAuthError", "message"),
        (
            "mcp.client.oauth._settings",
            "ValueError",
            "f'The only placeholder allowed in redirect_uri is {ISSUER_HASH}, and it must be in the path'",
        ),
        (
            "mcp.client.oauth._settings",
            "ValueError",
            "f'redirect_uri needs {ISSUER_HASH} in its path, as in /{ISSUER_HASH}/callback. If you trust the MCP server, you can use ServerSettings(redirect_uri=..., allow_fixed_redirect_uri=True)'",
        ),
        ("mcp.client.oauth._step_runner", "OAuthError", "message"),
        (
            "mcp.client.oauth._token_endpoint",
            "OAuthError",
            'f"Can\'t send a client secret with {method!r:.50}"',
        ),
        (
            "mcp.client.oauth._token_state",
            "AuthorizationRequiredError",
            "self.failure.message",
        ),
        (
            "mcp.client.oauth._urls",
            "OAuthError",
            "f'Refusing the private address {origin(url)}'",
        ),
        (
            "mcp.client.oauth._urls",
            "OAuthError",
            "f'Refusing {origin(url)} because it is not HTTPS'",
        ),
        ("mcp.client.oauth._user_auth", "OAuthError", "message"),
        (
            "mcp.client.oauth._utils",
            "ValueError",
            "f'{name}= must be a non-empty string'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Server returned an InputRequiredResult for the custom method {method.name!r}'",
        ),
        (
            "mcp.client.session",
            "RuntimeError",
            "f'Tool {name} ran, but its output schema could not be fetched: {exc}'",
        ),
        (
            "mcp.client.session",
            "TypeError",
            "f'{method.name!r} has no result_type, so it is a notification; send it with notify()'",
        ),
        (
            "mcp.client.session",
            "TypeError",
            "f'{method.name!r} is a request, not a notification'",
        ),
        (
            "mcp.client.session",
            "ValueError",
            "f'{method} requires params[{name_param!r}] for Mcp-Name'",
        ),
        (
            "mcp.extensions.skills._frontmatter",
            "ValueError",
            "f'frontmatter cannot contain {ambiguous[0]!r}'",
        ),
        (
            "mcp.extensions.skills._frontmatter",
            "ValueError",
            "f'frontmatter is longer than {_MAX_LENGTH} characters'",
        ),
        (
            "mcp.extensions.skills._frontmatter",
            "ValueError",
            "f'frontmatter is not valid YAML: {exc}'",
        ),
        (
            "mcp.extensions.skills._frontmatter",
            "ValueError",
            "f'frontmatter key {key!r} must be a unique string'",
        ),
        (
            "mcp.extensions.skills._frontmatter",
            "ValueError",
            "f'frontmatter value {text} is not a JSON number; put it in quotes'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'the entry for {skill.uri!r} lists a file twice'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{path!r} is not a file inside the skill {skill.uri!r}'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{path!r} is not listed in the entry for {skill.uri!r}'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{skill.uri!r} is dynamic and has no digests; pass allow_dynamic=True to read it'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{uri!r} does not match the digest in its entry'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{uri!r} does not match the frontmatter in its entry'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{uri!r} is invalid: {exc}'",
        ),
        (
            "mcp.extensions.skills._verification",
            "SkillVerificationError",
            "f'{uri!r} is {len(content)} bytes, but its entry says {listed.size}'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f\"name {name!r} must be 1-64 lowercase letters, digits, or hyphens, like 'stock-import'\"",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f\"{path!r} must be a relative path like 'my-skill/SKILL.md'\"",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'No SKILL.md found under {root}'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'name must be {folder.name!r}, to match its directory'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{folder} is a symlink to a directory that contains it'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{folder} is both a file and a directory'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{folder}/SKILL.md: {reason}'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{path} is a symlink; use SkillCatalog(..., follow_symlinks=True) to follow it'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{path} is in more than one source'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{path} is not a regular file'",
        ),
        (
            "mcp.extensions.skills.catalog",
            "ValueError",
            "f'{path} is not in a directory with a SKILL.md'",
        ),
        (
            "mcp.extensions.skills.client",
            "SkillVerificationError",
            "f'server did not return exactly one valid text or blob item for {uri!r}'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            'f"server does not advertise {EXTENSION_ID!r}\'s directoryRead setting"',
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'resources/directory/read has more than {_MAX_PAGES} pages'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'server does not advertise the {EXTENSION_ID!r} extension'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'server repeated resources/directory/read pagination cursor {page.next_cursor!r}'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'server repeated skills/list pagination cursor {page.next_cursor!r}'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'server returned skill {result.skill.uri!r} for requested {uri!r}'",
        ),
        (
            "mcp.extensions.skills.client",
            "ValueError",
            "f'skills/list has more than {_MAX_PAGES} pages'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f\"invalid SHA-256 digest {value!r}; expected 'sha256:' + 64 lowercase hex characters\"",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'directory URI {uri!r} must not have a trailing slash'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'directory {uri!r} contains a duplicate child {resource.uri!r}'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'resource URI {resource_uri!r} is outside the skill root {skill_uri!r}'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'resource URI {resource_uri!r} names a directory, not a file'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'resource {resource.uri!r} is not a child of directory {uri!r}'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'resource {resource.uri!r} is not a direct child of directory {uri!r}'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill URI {uri!r} has no skill name'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill URI {uri!r} must end in /SKILL.md'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill {self.uri!r} frontmatter description must contain 1 to 1024 characters'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill {self.uri!r} frontmatter name must be 1-64 lowercase letters, digits, or hyphens'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill {self.uri!r} frontmatter name {frontmatter_name!r} does not match URI name {name!r}'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill {self.uri!r} lists resource {resource.uri!r} more than once'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skill {self.uri!r} resources does not include its own SKILL.md'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'skills/list result lists skill {skill.uri!r} more than once'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'{role} is longer than {DEFAULT_MAX_URI_LENGTH} characters'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'{role} {uri!r} contains a traversal segment'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'{role} {uri!r} contains an empty segment'",
        ),
        (
            "mcp.extensions.skills.types",
            "ValueError",
            "f'{role} {uri!r} is not a valid absolute resource URI'",
        ),
        ("mcp.os.win32.utilities", "RtlNtStatusToDosError", "status"),
        ("mcp.os.win32.utilities", "WinError", "exc.winerror"),
        ("mcp.os.win32.utilities", "WinError", "ntdll.RtlNtStatusToDosError(status)"),
        (
            "mcp.server._apply_extensions",
            "TypeError",
            "f'Extension {extension.identifier!r} contributes tools, so it needs an MCPServer'",
        ),
        (
            "mcp.server._apply_extensions",
            "ValueError",
            "f'Extensions contribute the resource {binding.resource.uri!r} more than once'",
        ),
        (
            "mcp.server._extensions",
            "ValueError",
            "f'Extension {extension.identifier!r} binds method {method!r}, which is already registered; extension methods are additive and cannot replace another handler'",
        ),
        (
            "mcp.server._extensions",
            "ValueError",
            "f'Extension {extension.identifier!r} is already registered'",
        ),
        (
            "mcp.server._method_middleware",
            "TypeError",
            "f'{cls.__name__}.{name} is not a hook. The hooks are {hooks}. To wrap any other method, or every message, use an async (ctx, call_next) function.'",
        ),
        (
            "mcp.server._results",
            "TypeError",
            "f'{ctx.method!r} is a custom method, so it cannot return an InputRequiredResult'",
        ),
        (
            "mcp.server.context",
            "ValueError",
            "f'The server is not running a lifespan for the extension {name!r}'",
        ),
        (
            "mcp.server.lowlevel.server",
            "ValueError",
            "f'{method.name!r} is a core method; use add_request_handler or add_notification_handler'",
        ),
        (
            "mcp.server.mcpserver._resources",
            "TypeError",
            "f'Resource.read() must return str or bytes, not {type(content).__name__}'",
        ),
        (
            "mcp.server.mcpserver._resources",
            "UnexpectedResourceError",
            "f'Error reading resource {uri}'",
        ),
        (
            "mcp.server.mcpserver.prompts.base",
            "InvalidPromptParamsError",
            "f'Missing required arguments: {missing}'",
        ),
        (
            "mcp.server.mcpserver.prompts.manager",
            "InvalidPromptParamsError",
            "f'Unknown prompt: {name}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "InvalidPromptParamsError",
            "f'Unknown prompt: {name}'",
        ),
        (
            "mcp.server.session",
            "TypeError",
            "f'{method.name!r} is a request, not a notification'",
        ),
        (
            "mcp.shared._extensions",
            "RuntimeError",
            "f'Extension {extension.identifier!r} requires the {name!r} {kind}'",
        ),
        (
            "mcp.shared._extensions",
            "TypeError",
            "f'Extension {extension.identifier!r} must give its dependencies as a list: [{names!r}]'",
        ),
        (
            "mcp.shared._middleware",
            "RuntimeError",
            "f'Middleware cannot change the method from {before!r} to {after!r}'",
        ),
        (
            "mcp.shared._middleware",
            "TypeError",
            "f'Middleware returned None for the request {method!r}; return the result of call_next'",
        ),
        (
            "mcp.shared._middleware",
            "TypeError",
            "f'handler or middleware returned {type(result).__name__}; expected BaseModel, dict, or None'",
        ),
    }
)
_SDK_24_REMOVED_EXCEPTION_CONSTRUCTIONS: frozenset[tuple[str, str, str]] = frozenset(
    {
        (
            "mcp.client.session",
            "ValueError",
            "f'{method} requires params[{key!r}] for Mcp-Name'",
        ),
        (
            "mcp.server.mcpserver.prompts.base",
            "ValueError",
            "f'Missing required arguments: {missing}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "TypeError",
            "f'Resource.read() must return str or bytes, not {type(content).__name__}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "UnexpectedResourceError",
            "f'Error reading resource {uri}'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Extension {identifier!r} binds method {method.method!r}, which is already registered; extension methods are additive and cannot replace another handler'",
        ),
        (
            "mcp.server.mcpserver.server",
            "ValueError",
            "f'Extension {identifier!r} is already registered'",
        ),
        ("mcp.server.mcpserver.server", "ValueError", "f'Unknown prompt: {name}'"),
        (
            "mcp.server.runner",
            "TypeError",
            "f'handler returned {type(result).__name__}; expected BaseModel, dict, or None'",
        ),
    }
)


def _sdk_exception_inventory() -> set[tuple[str, str, str]]:
    # SDK 2.2 and 2.3 have the same reviewed exception inventory.
    expected = set(_SDK_EXCEPTION_CONSTRUCTIONS)
    if _sdk_minor() == (2, 4):
        assert _SDK_24_REMOVED_EXCEPTION_CONSTRUCTIONS <= expected
        expected -= _SDK_24_REMOVED_EXCEPTION_CONSTRUCTIONS
        expected |= _SDK_24_EXCEPTION_CONSTRUCTIONS
    return expected


def test_every_sdk_exception_construction_is_withheld() -> None:
    """The whole `mcp` package, exact both ways (rev 26)."""
    import ast
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import _MESSAGE_ARGUMENTS, error_message_arguments

    expected = _sdk_exception_inventory()
    root = Path(mcp.__file__).parent
    found: set[tuple[str, str, str]] = set()
    for path in sorted(root.rglob("*.py")):
        module = (
            path.relative_to(root.parent).with_suffix("").as_posix().replace("/", ".")
        )
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for name, argument in error_message_arguments(tree):
            if name in _MESSAGE_ARGUMENTS or isinstance(argument, ast.Constant):
                continue
            found.add((module, name, ast.unparse(argument)))
    assert found == expected, (
        sorted(found - expected),
        sorted(expected - found),
    )


def test_the_received_error_sites_are_the_sdks_relays() -> None:
    """`RECEIVED_ERROR_SITES` is exactly the SDK's raises of an `MCPError`
    that relays an `ErrorData` built elsewhere -- a peer's response, or
    pmcp's own handler or callback result -- and not one that formats
    `str(e)` (rev 26). A site is reviewed per SDK minor. One that also
    formats is not in the set, and nor is one that raises a module constant:
    that is a literal by another name."""
    import ast
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import RECEIVED_ERROR_SITES

    root = Path(mcp.__file__).parent
    relays: set[str] = set()
    formats: set[str] = set()
    constants: set[str] = set()
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = [
            n
            for n in ast.walk(tree)
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))
        ]
        fixed = {
            target.id
            for n in tree.body
            if isinstance(n, ast.Assign) and isinstance(n.value, ast.Constant)
            for target in n.targets
            if isinstance(target, ast.Name)
        }
        for node in ast.walk(tree):
            if not (isinstance(node, ast.Raise) and isinstance(node.exc, ast.Call)):
                continue
            call = node.exc
            func = call.func
            name = (
                func.attr
                if isinstance(func, ast.Attribute)
                else getattr(func, "id", "")
            )
            message: ast.expr | None = None
            if name in ("from_error_data", "from_jsonrpc_error"):
                message = call.args[0] if call.args else None
            elif name in _MCP_ERROR_CALLS:
                message = next(
                    (k.value for k in call.keywords if k.arg == "message"),
                    call.args[1] if len(call.args) > 1 else None,
                )
            if message is None or isinstance(message, (ast.Constant, ast.JoinedStr)):
                continue
            owner = min(
                (
                    f
                    for f in functions
                    if f.lineno <= node.lineno <= (f.end_lineno or f.lineno)
                ),
                key=lambda f: (f.end_lineno or f.lineno) - f.lineno,
            )
            site = f"{path.relative_to(root).as_posix()}::{owner.name}"
            if isinstance(message, ast.Call):  # `str(e)`: the SDK formats it
                formats.add(site)
            elif isinstance(message, ast.Name) and message.id in fixed:
                constants.add(site)
            else:  # a received `ErrorData`, or its `.message`
                relays.add(site)
    before_24 = {"server/runner.py::_dump_result"}
    since_24 = {"shared/_middleware.py::dump_result"}
    assert before_24 | since_24 <= RECEIVED_ERROR_SITES
    if _sdk_minor() == (2, 4):
        absent = before_24
        mixed = {"shared/direct_dispatcher.py::_dispatch_request"}
        assert constants == {
            "extensions/skills/server.py::_handle_get",
            "extensions/skills/server.py::_handle_read_directory",
        }
    else:
        absent, mixed = since_24, set()
        assert not constants, constants
    assert relays - mixed == RECEIVED_ERROR_SITES - absent, (relays, formats)
    assert relays & formats == mixed, relays & formats
    assert not mixed & RECEIVED_ERROR_SITES


def test_the_sdk_relay_sites_raise_nothing_else_unreviewed() -> None:
    """A relay site keeps text, so everything else it raises matters. In SDK
    2.4 `send_raw_request` raises the transport's own exception as it is
    (`raise outcome.cause`); the runtime guard is
    `test_an_sdk_relay_site_keeps_only_an_mcp_error`."""
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import RECEIVED_ERROR_SITES

    root = Path(mcp.__file__).parent
    found: set[tuple[str, str]] = set()
    for site in RECEIVED_ERROR_SITES:
        path, function = site.split("::")
        if not (root / path).exists():
            continue
        for owner in ast.walk(ast.parse((root / path).read_text(encoding="utf-8"))):
            if (
                isinstance(owner, (ast.FunctionDef, ast.AsyncFunctionDef))
                and owner.name == function
            ):
                found |= {
                    (site, ast.unparse(node.exc))
                    for node in ast.walk(owner)
                    if isinstance(node, ast.Raise)
                    and node.exc is not None
                    and not isinstance(node.exc, ast.Call)
                }
    expected = (
        {("shared/jsonrpc_dispatcher.py::send_raw_request", "outcome.cause")}
        if _sdk_minor() == (2, 4)
        else set()
    )
    assert found == expected


def test_every_sdk_mcp_error_subclass_is_reviewed() -> None:
    """An `MCPError` subclass carries wire text too. One with `MCPError`'s own
    signature is registered, so its message argument is found; the two that
    build their own message are not."""
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import _MESSAGE_ARGUMENTS

    root = Path(mcp.__file__).parent
    bases = [
        (node.name, {ast.unparse(base).split(".")[-1] for base in node.bases})
        for path in sorted(root.rglob("*.py"))
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.ClassDef)
    ]
    found = {"MCPError"}
    while more := {name for name, over in bases if over & found} - found:
        found |= more
    own_message = {"NoBackChannelError", "UrlElicitationRequiredError"}
    since_24 = _MCP_ERROR_CALLS - {"MCPError", "McpError"}
    expected = {"MCPError"} | own_message
    if _sdk_minor() == (2, 4):
        expected |= since_24
    assert found == expected
    assert all(_MESSAGE_ARGUMENTS[name] == ("message", 1) for name in _MCP_ERROR_CALLS)


def test_an_sdk_relay_site_keeps_only_an_mcp_error() -> None:
    """The text kept at a relay site is a peer's, carried by an `MCPError`.
    Any other exception raised there is the transport's own failure (SDK
    2.4's `raise outcome.cause`), whose text can quote a token endpoint's
    answer: withheld."""
    from mcp.shared.exceptions import MCPError

    from pmcp.argument_errors import exception_text
    from pmcp.sdk_rejections import withheld_sdk_error
    from tests.test_parse_error_echo import _raised_at

    class TransportFailure(Exception):
        """Stands for SDK 2.4's `PerRequestError`, on every SDK."""

    site = "shared/jsonrpc_dispatcher.py::send_raw_request"
    failure = _raised_at(site, TransportFailure("the token was refused: SECRETzz"))
    assert withheld_sdk_error(failure)
    assert "SECRETzz" not in exception_text(failure)
    relayed = _raised_at(site, MCPError(-32000, "the peer's own words"))
    assert not withheld_sdk_error(relayed)
    assert exception_text(relayed) == "the peer's own words"


async def _relayed_error(message: str, metadata: object = None) -> Exception:
    """What the SDK's real dispatcher raises for a request that ends with an
    error of ``message``, delivered on its read stream with ``metadata``."""
    import anyio
    from mcp.shared.jsonrpc_dispatcher import JSONRPCDispatcher
    from mcp.shared.message import SessionMessage
    from mcp_types import ErrorData, JSONRPCError

    async def unused(*_args: object) -> None:
        raise AssertionError("the peer sent nothing but the error")

    to_client, from_peer = anyio.create_memory_object_stream(1)
    to_peer, from_client = anyio.create_memory_object_stream(1)
    dispatcher = JSONRPCDispatcher(from_peer, to_peer)
    caught: Exception | None = None

    async def answer() -> None:
        sent = await from_client.receive()
        error = ErrorData(code=-32000, message=message)
        reply = JSONRPCError(jsonrpc="2.0", id=sent.message.id, error=error)
        await to_client.send(SessionMessage(reply, metadata))

    async with to_client, from_client, anyio.create_task_group() as tasks:
        await tasks.start(dispatcher.run, unused, unused)
        tasks.start_soon(answer)
        try:
            await dispatcher.send_raw_request("tools/list", None)
        except Exception as error:  # noqa: BLE001 -- returned
            caught = error
        await to_client.aclose()  # the dispatcher's loop ends
    assert caught is not None
    return caught


async def test_the_sdk_dispatcher_relays_a_peers_words() -> None:
    """The real `send_raw_request`: a peer's own message is kept."""
    from pmcp.argument_errors import exception_text
    from pmcp.sdk_rejections import raise_site, withheld_sdk_error

    relayed = await _relayed_error("the peer's own words")
    assert raise_site(relayed) == "shared/jsonrpc_dispatcher.py::send_raw_request"
    assert not withheld_sdk_error(relayed)
    assert exception_text(relayed) == "the peer's own words"


@pytest.mark.parametrize("raised_before", [False, True])
async def test_the_sdk_dispatcher_raises_a_transport_failure_withheld(
    raised_before: bool,
) -> None:
    """The real path behind `test_an_sdk_relay_site_keeps_only_an_mcp_error`.
    SDK 2.4's `send_raw_request` raises a transport's `PerRequestError` as it
    is (`raise outcome.cause`), and any other transport failure as the cause
    of an `MCPError`. Neither one's text is shown. SDK 2.2 and 2.3 carry no
    cause."""
    import importlib.util

    if _sdk_minor() < (2, 4):
        assert importlib.util.find_spec("mcp.shared._error_metadata") is None
        return
    import httpx2
    from mcp.shared._error_metadata import ErrorMetadata
    from mcp.shared._per_request_error import PerRequestError
    from mcp.shared.exceptions import ConnectionClosedError

    from pmcp.argument_errors import exception_text
    from pmcp.sdk_rejections import withheld_sdk_error
    from tests.test_parse_error_echo import _raised_at

    class TokenRefused(PerRequestError):
        """As the SDK's OAuth errors are."""

    text = "HTTP request failed: TokenRefused"
    refused: Exception = TokenRefused("the token endpoint answered SECRETzz")
    if raised_before:  # as in a transport: raised, caught, handed on
        raised = _raised_at("client/streamable_http.py::post_writer", refused)
        assert raised is refused
    failure = await _relayed_error(
        text, ErrorMetadata(error_type=ConnectionClosedError, cause=refused)
    )
    assert failure is refused
    assert withheld_sdk_error(failure)
    assert "SECRETzz" not in exception_text(failure)

    network = httpx2.ConnectError("no route to SECRETzz")
    failure = await _relayed_error(
        "HTTP request failed: ConnectError",
        ErrorMetadata(error_type=ConnectionClosedError, cause=network),
    )
    assert type(failure) is ConnectionClosedError
    assert failure.__cause__ is network
    assert "SECRETzz" not in exception_text(failure)


#: A downstream's ordinary words, each of which a template of SDK 2.4's
#: optional packages matches, and a module that holds the template.
_ORDINARY_DOWNSTREAM_WORDS = [
    ("Unknown project: acme", "mcp.extensions.skills.server"),
    ("'acme' is invalid: no such project", "mcp.extensions.skills._verification"),
    ("A request to the billing service failed", "mcp.client.oauth._http"),
]


#: SDK packages pmcp does not load, written out apart from its own list.
_UNUSED_SDK_PACKAGES = ("mcp.extensions", "mcp.client.oauth")


def _unload_optional_sdk_packages(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    for name in list(sys.modules):
        if name.startswith(tuple(f"{package}." for package in _UNUSED_SDK_PACKAGES)):
            monkeypatch.delitem(sys.modules, name)


@pytest.mark.parametrize(("words", "module"), _ORDINARY_DOWNSTREAM_WORDS)
def test_a_downstreams_ordinary_words_are_shown(
    words: str, module: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A template of an SDK module this process never loaded does not claim a
    downstream's message: the SDK cannot have built it here. Once the module
    is loaded the message is withheld again."""
    import sys
    import types

    from pmcp.client.manager import _downstream_error

    _unload_optional_sdk_packages(monkeypatch)
    answered = {"code": -32602, "message": words, "data": {"id": 1}}
    shown = _downstream_error(answered)
    assert (str(shown), shown.code, shown.data) == (words, -32602, {"id": 1})

    monkeypatch.setitem(sys.modules, module, types.ModuleType(module))
    withheld = _downstream_error(answered)
    if _sdk_minor() == (2, 4):
        assert (str(withheld), withheld.data) == ("Invalid params", None)
    else:  # no such module, so no such template
        assert str(withheld) == words


@pytest.mark.parametrize(
    ("message", "since"),
    [
        ("Unexpected content type: text/SECRETzz", (2, 2)),
        ("SSE stream failed: got 'text/SECRETzz'", (2, 3)),
        ("HTTP request failed: SECRETzz", (2, 4)),
        ("Unknown resource: x://SECRETzz", (2, 2)),
    ],
)
def test_text_a_loaded_sdk_module_formats_stays_withheld(
    message: str, since: tuple[int, int], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The narrowing is by module: what the SDK's transports and servers, and
    every other module pmcp may load, can format is still withheld."""
    from pmcp.client.manager import _downstream_error

    _unload_optional_sdk_packages(monkeypatch)
    error = _downstream_error({"code": -32600, "message": message, "data": message})
    if _sdk_minor() >= since:
        assert (str(error), error.data) == ("Invalid request", None)


def test_pmcp_loads_no_optional_sdk_package() -> None:
    """In a fresh interpreter, with every pmcp module that uses the SDK
    imported, so those packages' templates are out of play in a gateway."""
    import subprocess
    import sys

    from pmcp.sdk_rejections import OPTIONAL_SDK_PACKAGES

    assert OPTIONAL_SDK_PACKAGES == _UNUSED_SDK_PACKAGES
    code = (
        "import sys, pmcp.cli, pmcp.server, pmcp.client.manager\n"
        "import pmcp.client.modern_adapter, pmcp.transport.http\n"
        f"packages = {OPTIONAL_SDK_PACKAGES!r}\n"
        "print([n for n in sys.modules if n in packages\n"
        "       or n.startswith(tuple(p + '.' for p in packages))])\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == "[]"


@pytest.mark.parametrize(
    ("message", "data"),
    [
        ("Unknown skill: skill://SECRETzz/SKILL.md", {"uri": "skill://SECRETzz"}),
        ("Unknown resource: x://SECRETzz", {"uri": "x://SECRETzz"}),
        ("skill URI 'x://SECRETzz' must end in /SKILL.md", None),
    ],
)
def test_sdk_extension_errors_are_rebuilt_on_the_wire(
    message: str, data: dict[str, str] | None
) -> None:
    """SDK 2.4's extensions answer with the caller's URI, in the message and
    in `data`. pmcp applies none; were one applied, neither would be sent."""
    import mcp.shared.jsonrpc_dispatcher as dispatcher
    from mcp.shared.exceptions import MCPError

    import pmcp  # noqa: F401 - installs the write-side rewrite

    error = dispatcher.handler_exception_to_error_data(
        MCPError(code=-32602, message=message, data=data)
    )
    assert error is not None
    assert (error.code, error.message, error.data) == (-32602, "Invalid params", None)


@pytest.mark.parametrize(
    ("raw", "code", "message", "request_id"),
    [
        (
            '{"jsonrpc":"2.0","id":7,"method":{"SECRETzz":1}}',
            -32600,
            "Invalid request",
            7,
        ),
        (
            '{"jsonrpc":"2.0","id":{"SECRETzz":1},"method":"ping"}',
            -32600,
            "Invalid request",
            None,
        ),
        (
            '{"jsonrpc":"2.0","id":7,"method":"SECRETzz\\ud800"}',
            -32700,
            "Parse error",
            7,
        ),
    ],
)
def test_sdk_malformed_request_replies_carry_no_request_text(
    raw: str, code: int, message: str, request_id: int | None
) -> None:
    """SDK 2.4's stdio server answers a malformed request itself, on the write
    stream, past the exception mapping pmcp wraps. Its reply is fixed text and
    the request's id if valid. SDK 2.2 and 2.3 have no such reply."""
    import importlib.util

    if _sdk_minor() < (2, 4):
        assert importlib.util.find_spec("mcp.server._malformed") is None
        return
    from mcp.server._malformed import check_request_id, error_reply
    from mcp_types import jsonrpc_message_adapter
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as caught:
        # As `stdio_server` reads a line.
        check_request_id(jsonrpc_message_adapter.validate_json(raw, by_name=False), raw)
    reply = error_reply(raw, caught.value)
    assert reply is not None
    assert reply.model_dump(exclude_none=True) == {
        "jsonrpc": "2.0",
        "error": {"code": code, "message": message},
        **({} if request_id is None else {"id": request_id}),
    }


def test_no_sdk_template_is_too_general_to_recognise() -> None:
    """A relayed message is recognised as the SDK's by its template's
    literal text; a template with less than that would match anything."""
    from pmcp.sdk_rejections import (
        _MIN_TEMPLATE_LITERAL,
        _literal_length,
        _sdk_message_texts,
    )

    _literals, patterns = _sdk_message_texts()
    assert patterns
    short = [p.pattern for p in patterns if _literal_length(p) < _MIN_TEMPLATE_LITERAL]
    assert not short, short


def test_every_sdk_logger_is_masked() -> None:
    """Each logger the SDK creates -- by `__name__` (under `mcp`) or by a
    literal name (`"client"`) -- is one :func:`scrub_sdk_record` masks
    (rev 26: the client's loggers too)."""
    import ast
    from pathlib import Path

    import mcp

    from pmcp.sdk_rejections import is_sdk_logger, logger_name_arguments

    root = Path(mcp.__file__).parent
    unmasked = []
    for path in sorted(root.rglob("*.py")):
        module = (
            path.relative_to(root.parent).with_suffix("").as_posix().replace("/", ".")
        )
        for argument in logger_name_arguments(
            ast.parse(path.read_text(encoding="utf-8"))
        ):
            if isinstance(argument, ast.Name) and argument.id == "__name__":
                name = module
            elif isinstance(argument, ast.Constant) and isinstance(argument.value, str):
                name = argument.value
            elif isinstance(argument, ast.Name) and argument.id == "name":
                continue  # `get_logger(name)`'s own body: its callers are checked
            else:
                unmasked.append((module, ast.unparse(argument)))
                continue
            if not is_sdk_logger(name):
                unmasked.append((module, name))
    assert not unmasked, unmasked
    assert is_sdk_logger("client") and is_sdk_logger("mcp.client.streamable_http")
    assert not is_sdk_logger("pmcp.client.manager")


def test_the_reviewed_templates_are_the_ones_the_sdk_builds() -> None:
    """Each reviewed message template exists in the SDK as written, so none
    is a dead entry; and each is one this table classifies as written inside
    an exchange."""
    from pmcp.sdk_rejections import REVIEWED_MESSAGE_TEMPLATES

    built = {
        source
        for (_module, _call, label, source), how in _SDK_ERROR_CONSTRUCTIONS.items()
        if label == "message" and how == _WRITE
    }
    assert set(REVIEWED_MESSAGE_TEMPLATES) <= built


@pytest.mark.parametrize(
    ("logger_name", "msg", "args"),
    [
        ("mcp.server.runner", "no handler for notification %s", ("SECRETzz",)),
        ("mcp.shared.jsonrpc_dispatcher", "handler for %r raised", ("SECRETzz",)),
        ("sse_starlette.sse", "chunk: %s", (b"data: SECRETzz",)),
        (
            "mcp.server.streamable_http_manager",
            "Rejected request with unknown or expired session ID: SECRETzz",
            (),
        ),
        (
            "mcp.server.streamable_http",
            "Session terminated with request SECRETzz in flight; no response to send",
            (),
        ),
    ],
)
def test_an_sdk_server_log_record_carries_no_request_text(
    logger_name: str, msg: str, args: tuple[object, ...]
) -> None:
    """An SDK server-side or sse_starlette record (rev 20, round-18 N2): text
    arguments are masked, and an f-string message the SDK pre-formatted has
    its placeholders masked -- whatever level it is logged at."""
    import logging

    import pmcp  # noqa: F401 - installs the record scrubber

    record = logging.getLogRecordFactory()(
        logger_name, logging.DEBUG, __file__, 1, msg, args, None
    )
    assert "SECRETzz" not in record.getMessage(), record.getMessage()
    other = logging.getLogRecordFactory()(
        "pmcp.server", logging.DEBUG, __file__, 1, msg, args, None
    )
    assert "SECRETzz" in other.getMessage()  # pmcp's own loggers are not masked


def test_a_pmcp_handler_error_reaches_the_caller_as_pmcp_wrote_it(
    tmp_path: object,
) -> None:
    """End to end over stdio, on a handshake-era connection (the modern era
    sends `Internal server error` for any non-MCP error, as it always has):
    a refusal pmcp's own handler raises keeps its text and code on every SDK
    (it carries `PMCP_REASON_ATTRIBUTE`; SDK 2.4 would send `Internal server
    error`); an SDK rejection on the same connection is rebuilt (rev 20)."""
    import json

    frames = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "c", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "resources/read",
            "params": {"uri": "x://no-such-resource"},
        },
        {"jsonrpc": "2.0", "id": 3, "method": "SECRETzzMETHOD", "params": {}},
    ]
    out, _ = _stdio_exchange(tmp_path, frames)
    replies = {reply.get("id"): reply for reply in map(json.loads, out.splitlines())}
    assert replies[2]["error"]["message"] == "Unknown resource: x://no-such-resource", (
        replies[2]
    )
    assert replies[2]["error"]["code"] == 0
    assert replies[3]["error"] == {"code": -32601, "message": "Method not found"}, (
        replies[3]
    )


def _wire_answers(error: Exception) -> tuple[object, object]:
    """How the handshake era and the modern era answer ``error`` once a pmcp
    handler raised it: pmcp's (code, message), or ``None`` where the SDK is
    left to answer."""
    import asyncio

    import mcp.server.runner as runner
    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.server import _described_errors

    async def handler() -> None:
        raise error

    with pytest.raises(type(error)) as caught:
        asyncio.run(_described_errors(handler)())
    assert caught.value is error  # its class and identity are kept
    answers = []
    for module in (dispatcher, runner):
        data = module.handler_exception_to_error_data(error)
        answers.append(None if data is None else (data.code, data.message, data.data))
    return answers[0], answers[1]


def test_every_reviewed_reason_reaches_a_handshake_era_caller() -> None:
    """Each kind of exception whose text pmcp reviewed is answered with that
    text and code 0, whatever SDK is installed. The modern era's answer stays
    the SDK's own."""
    from pmcp.client.manager import DownstreamError
    from pmcp.client.result_guard import UnsupportedResult
    from pmcp.client.sse_limits import SseEventLimitExceeded
    from pmcp.errors import StdioLineLimitExceeded
    from pmcp.resource_routing import ResourceReadRefused, UnknownResource
    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError
    from pmcp.server import _REVIEWED_REASONS, _GatewayFault, _RequestRefused

    errors: list[Exception] = [
        _RequestRefused("Resource blocked by policy"),
        _GatewayFault("Code execution guide not found"),
        DownstreamError("Unknown project: acme", code=-32602, data={"id": 1}),
        ResourceReadRefused("not_connected"),
        ScopedAdvisorAuditError("scoped advisor audit sink is unavailable"),
        SseEventLimitExceeded(1048576),
        StdioLineLimitExceeded(10485760),
        UnknownResource("Unknown resource"),
        UnsupportedResult("interaction_required"),
    ]
    assert {type(error) for error in errors} == set(_REVIEWED_REASONS)
    for error in errors:
        assert _wire_answers(error) == ((0, str(error), None), None)


@pytest.mark.parametrize(
    "error",
    [
        RuntimeError("SECRETzz"),
        ValueError("Unknown thing: SECRETzz"),
        KeyError("SECRETzz"),
        FileNotFoundError(2, "No such file or directory", "/home/SECRETzz"),
        ConnectionError("SECRETzz"),
        TimeoutError("SECRETzz"),
        Exception("SECRETzz"),
    ],
    ids=lambda error: type(error).__name__,
)
async def test_an_unexpected_exception_gains_no_text(error: Exception) -> None:
    """An exception pmcp did not review is left to the SDK in both eras, also
    when it leaves a downstream request: SDK 2.4 answers it with fixed text."""
    import mcp.server.runner as runner
    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.server import _described_errors, _proxied

    async def request() -> None:
        raise error

    async def handler() -> None:
        await _proxied(request(), "acme", "prompts/get", prompt_id="acme::p")

    with pytest.raises(type(error)) as caught:
        await _described_errors(handler)()
    for module in (dispatcher, runner):
        assert module.handler_exception_to_error_data(caught.value) is None


def _answer_records(caplog: pytest.LogCaptureFixture) -> list[tuple[int, str]]:
    """The level and formatted text of every record that reports a request's
    error, by pmcp or by the SDK in its place."""
    import logging

    formatter = logging.Formatter("%(message)s")
    return [
        (record.levelno, formatter.format(record))
        for record in caplog.records
        if record.name in ("pmcp.sdk_rejections", "mcp.shared.jsonrpc_dispatcher")
    ]


def test_a_wrapped_decode_error_is_logged_as_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unexpected failure over a rejected value: one ERROR record, with
    what the caller was told and the original exception's traceback, and
    nothing of the value."""
    import asyncio
    import logging

    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.server import _described_errors

    def decode_the_file() -> None:
        try:
            b"SECRETzz\xff".decode("utf-8")
        except UnicodeDecodeError as error:
            raise RuntimeError(f"could not read SECRETzz: {error}") from error

    async def handler() -> None:
        decode_the_file()

    caplog.set_level(logging.DEBUG)
    with pytest.raises(ValueError) as caught:
        asyncio.run(_described_errors(handler)())
    answer = dispatcher.handler_exception_to_error_data(caught.value)
    described = "RuntimeError: could not decode utf-8 text (UnicodeDecodeError)"
    assert (answer.code, answer.message) == (0, described)
    [(level, text)] = _answer_records(caplog)
    assert level == logging.ERROR
    assert text.startswith(f"request failed: {described}\n")
    assert "Traceback (most recent call last):" in text
    assert "in decode_the_file" in text
    # The frames quote this test's source line, so look for the value only in
    # the lines that are not source.
    shown = [line for line in text.splitlines() if not line.startswith("    ")]
    assert not [line for line in shown if "SECRETzz" in line], text


def test_a_refusal_is_logged_as_one_quiet_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A deliberate refusal, a caller's unknown prompt and a downstream's own
    error: one INFO line with the class. The text is not logged: it can name
    what the caller asked for."""
    import logging

    from pmcp.client.manager import DownstreamError
    from pmcp.resource_routing import ResourceReadRefused
    from pmcp.server import _RequestRefused

    caplog.set_level(logging.DEBUG)
    for error in (
        _RequestRefused("Unknown resource: x://SECRETzz"),
        ResourceReadRefused("invalid_uri"),
        DownstreamError("no SECRETzz here", code=-32602),
    ):
        caplog.clear()
        _wire_answers(error)
        line = f"request answered with an error: {type(error).__name__}"
        assert _answer_records(caplog) == [(logging.INFO, line)]


def test_a_gateway_fault_is_logged_as_an_error(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A missing packaged file and a failed audit sink are pmcp's own
    failures: ERROR, with the reason and a traceback that shows every chained
    exception by its class alone."""
    import logging

    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError
    from pmcp.server import _GatewayFault

    audit = ScopedAdvisorAuditError("scoped advisor audit write failed")
    audit.__cause__ = OSError(28, "No space left", "/home/SECRETzz")
    caplog.set_level(logging.DEBUG)
    for error in (_GatewayFault("Code execution guide not found"), audit):
        caplog.clear()
        assert _wire_answers(error)[0] == (0, str(error), None)
        [(level, text)] = _answer_records(caplog)
        assert level == logging.ERROR
        assert text.startswith(f"request failed: {error}\n")
        assert "Traceback (most recent call last):" in text
        assert "SECRETzz" not in text


@pytest.mark.parametrize(
    ("error", "level"),
    [
        (TimeoutError("Request prompts/get timed out"), "WARNING"),
        (ConnectionError("Server acme disconnected"), "WARNING"),
        (RuntimeError("Server acme is offline"), "WARNING"),
        (ValueError("Unknown prompt: acme::p"), "INFO"),
    ],
    ids=lambda value: value if isinstance(value, str) else type(value).__name__,
)
def test_a_downstream_failure_is_logged_with_its_reason(
    error: Exception, level: str, caplog: pytest.LogCaptureFixture
) -> None:
    """A timeout or a lost connection is the downstream's failure: one WARNING
    with the reason. An unknown prompt is the caller's, and stays quiet."""
    import asyncio
    import logging

    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.server import _described_errors, _proxied

    async def request() -> None:
        raise error

    async def handler() -> None:
        await _proxied(request(), "acme", "prompts/get", prompt_id="acme::p")

    caplog.set_level(logging.DEBUG)
    with pytest.raises(type(error)):
        asyncio.run(_described_errors(handler)())
    dispatcher.handler_exception_to_error_data(error)
    kind = type(error).__name__
    line = (
        f"request failed: {error} ({kind})"
        if level == "WARNING"
        else f"request answered with an error: {kind}"
    )
    assert _answer_records(caplog) == [(getattr(logging, level), line)]


async def test_the_packaged_guide_is_read_as_utf_8(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Where the default encoding is not UTF-8 (cp1252 on Windows) the guide
    still reads as written. The default is forced here for `pmcp.server`."""
    from pathlib import Path

    from mcp.types import ReadResourceRequestParams

    import pmcp.server
    from pmcp.resource_routing import GUIDANCE_RESOURCE_URI

    def windows_open(file: object, mode: str = "r", **options: object) -> object:
        options.setdefault("encoding", "cp1252")
        return open(file, mode, **options)  # type: ignore[call-overload]

    monkeypatch.setattr(pmcp.server, "open", windows_open, raising=False)
    gateway = pmcp.server.GatewayServer()
    result = await gateway._handle_read_resource(
        MagicMock(), ReadResourceRequestParams(uri=GUIDANCE_RESOURCE_URI)
    )
    guide = Path(pmcp.server.__file__).parent / "resources" / "code_execution_guide.md"
    text = guide.read_text(encoding="utf-8")
    assert not text.isascii()  # else this test shows nothing
    assert result.contents[0].text == text


def test_a_subclass_of_a_reviewed_exception_is_not_reviewed() -> None:
    """pmcp reviewed the text of its own classes, not of one derived from
    them elsewhere: that is unexpected, and is left to the SDK."""
    from pmcp.client.manager import DownstreamError
    from pmcp.server import _RequestRefused

    class EmbedderRefused(_RequestRefused):
        pass

    class EmbedderError(DownstreamError):
        pass

    assert _wire_answers(EmbedderRefused("SECRETzz")) == (None, None)
    assert _wire_answers(EmbedderError("SECRETzz")) == (None, None)


@pytest.mark.parametrize(
    ("cause", "described"),
    [
        ("validation", "1 validation error for McpTaskInfo: $.task_id: "),
        ("parse", "could not parse JSON (JSONDecodeError) at line 1, column 7"),
        ("http", "an HTTP request failed (HTTPStatusError, status 503)"),
    ],
)
async def test_an_unexpected_exception_over_a_rejected_value_is_described(
    cause: str, described: str
) -> None:
    """An unexpected exception whose chain holds a validation, parse or HTTP
    error is answered, in the handshake era, with pmcp's description of that
    error and code 0 on every SDK. The exception's own words, which can quote
    the rejected value, are never sent. The modern era's answer stays the
    SDK's."""
    import json

    import httpx2
    import mcp.server.runner as runner
    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.server import _described_errors
    from pmcp.types import McpTaskInfo

    def reject() -> None:
        if cause == "validation":
            McpTaskInfo.model_validate({"task_id": {"v": "SECRETzz"}})
        elif cause == "parse":
            json.loads('{"a": SECRETzz}')
        else:
            request = httpx2.Request("GET", "http://SECRETzz.example/")
            httpx2.Response(503, request=request).raise_for_status()

    async def handler() -> None:
        try:
            reject()
        except Exception as error:
            raise RuntimeError(f"could not use SECRETzz: {error}") from error

    with pytest.raises(ValueError) as caught:
        await _described_errors(handler)()
    answer = dispatcher.handler_exception_to_error_data(caught.value)
    assert (answer.code, answer.data) == (0, None)
    assert answer.message.startswith(f"RuntimeError: {described}"), answer.message
    assert "SECRETZZ" not in answer.message.upper()
    assert runner.handler_exception_to_error_data(caught.value) is None


async def test_an_unknown_prompts_name_is_sent_escaped_and_redacted() -> None:
    """The manager's text is recognised as it wrote it. What is sent is the
    rendered text, so a name that rendering changes keeps its reason too."""
    import mcp.shared.jsonrpc_dispatcher as dispatcher

    from pmcp.client.manager import ClientManager
    from pmcp.secret_registry import register_secret_value, reset_registered_secrets
    from pmcp.server import _described_errors, _proxied

    manager = ClientManager()
    secret = "SECRETzz-registered-0001"

    async def answer(name: str) -> tuple[int, str]:
        async def handler() -> None:
            await _proxied(
                manager.get_prompt(name), "acme", "prompts/get", prompt_id=name
            )

        with pytest.raises(ValueError) as caught:
            await _described_errors(handler)()
        error = dispatcher.handler_exception_to_error_data(caught.value)
        assert error is not None, "left to the SDK"
        return error.code, error.message

    assert await answer("acme::a\x1b[31m") == (0, "Unknown prompt: acme::a\\x1b[31m")
    register_secret_value(secret)
    try:
        assert await answer(f"acme::{secret}") == (
            0,
            "Unknown prompt: acme::[REDACTED]",
        )
    finally:
        reset_registered_secrets()


async def test_the_managers_own_failures_keep_their_reason() -> None:
    """`ClientManager` reports some failures as builtin exceptions. Each is
    raised here by the manager itself, so a change of its text is noticed."""
    import asyncio

    from pmcp.client.manager import ClientManager
    from pmcp.errors import StdioLineLimitExceeded
    from pmcp.server import _REVIEWED_REASONS, _proxied
    from pmcp.sdk_rejections import PMCP_REASON_ATTRIBUTE
    from pmcp.types import PromptInfo, ServerStatusEnum

    manager = ClientManager()

    async def reason(name: str) -> object:
        try:
            await _proxied(
                manager.get_prompt(name, timeout_ms=1),
                "acme",
                "prompts/get",
                prompt_id=name,
            )
        except Exception as error:  # noqa: BLE001 -- inspected
            marked = getattr(error, PMCP_REASON_ATTRIBUTE, None)
            assert marked in (None, str(error))
            return marked
        raise AssertionError("did not raise")

    assert await reason("acme::absent") == "Unknown prompt: acme::absent"
    manager._prompts = {
        "acme::p": PromptInfo(
            prompt_id="acme::p", server_name="acme", name="p", description=""
        )
    }
    assert await reason("acme::p") == "Server acme is not connected"

    managed = MagicMock(
        is_remote=True, sse_overflow_limit=None, pending_requests={}, answered=None
    )
    managed.config.name = "acme"
    manager._clients["acme"] = managed
    managed.status.status = ServerStatusEnum.OFFLINE
    assert await reason("acme::p") == "Server acme is offline"

    managed.status.status = ServerStatusEnum.ONLINE
    managed.write_stream.send = AsyncMock()
    assert await reason("acme::p") == "Request prompts/get timed out"

    async def oversized(_message: object) -> None:
        manager._fail_oversized_line("acme", managed, 4096)

    managed.write_stream.send = oversized
    # Not a builtin: `_described_errors` marks it by its class.
    assert await reason("acme::p") is None
    with pytest.raises(StdioLineLimitExceeded, match="4096-byte stdout line limit"):
        await manager.get_prompt("acme::p", timeout_ms=1)
    assert StdioLineLimitExceeded in _REVIEWED_REASONS

    managed.write_stream.send = AsyncMock(side_effect=OSError("/home/SECRETzz"))
    assert await reason("acme::p") is None
    await asyncio.sleep(0)


def test_a_refusal_reaches_a_legacy_http_caller_on_every_sdk(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """End to end on `/mcp`: a handshake-era session gets pmcp's reasons and a
    downstream's words with code 0, from a read, a prompt and a listing. A
    modern request for the same resource gets `Internal server error`, as on
    every SDK; so does an unexpected exception once SDK 2.4 is installed."""
    import json

    from pmcp.client.manager import DownstreamError
    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError
    from pmcp.server import GatewayServer
    from pmcp.transport.http import create_http_app

    gateway = GatewayServer()
    gateway._create_server(instructions="test")
    assert gateway._server is not None
    manager = gateway._client_manager
    session_headers = {**_MCP_HEADERS, "mcp-protocol-version": "2025-06-18"}

    def answer(response: object) -> dict[str, object]:
        text = str(getattr(response, "text"))
        lines = [line[6:] for line in text.splitlines() if line.startswith("data: ")]
        for body in [line for line in lines if line.strip()] or [text]:
            error = json.loads(body).get("error")
            if error is not None:
                return error
        raise AssertionError(text)

    with TestClient(
        create_http_app(gateway._server), base_url="http://127.0.0.1"
    ) as client:

        def ask(method: str, params: dict[str, object]) -> dict[str, object]:
            frame = {"jsonrpc": "2.0", "id": 7, "method": method, "params": params}
            return answer(
                client.post("/mcp", content=json.dumps(frame), headers=session_headers)
            )

        opened = client.post(
            "/mcp",
            content=json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-06-18",
                        "capabilities": {},
                        "clientInfo": {"name": "c", "version": "1"},
                    },
                }
            ),
            headers=_MCP_HEADERS,
        )
        session_headers["mcp-session-id"] = opened.headers["mcp-session-id"]
        client.post(
            "/mcp",
            content=json.dumps(
                {"jsonrpc": "2.0", "method": "notifications/initialized"}
            ),
            headers=session_headers,
        )
        missing = {"uri": "x://no-such-resource"}
        assert ask("resources/read", missing) == {
            "code": 0,
            "message": "Unknown resource: x://no-such-resource",
        }
        assert ask("prompts/get", {"name": "acme::p"}) == {
            "code": 0,
            "message": "Unknown prompt: acme::p",
        }
        assert ask("prompts/get", {"name": "acme::a\x1b[31m"}) == {
            "code": 0,
            "message": "Unknown prompt: acme::a\\x1b[31m",
        }
        words = DownstreamError("Unknown project: acme", code=-32602)
        with patch.object(manager, "get_prompt", AsyncMock(side_effect=words)):
            assert ask("prompts/get", {"name": "acme::p"}) == {
                "code": 0,
                "message": "Unknown project: acme",
            }
        broken = OSError("/home/SECRETzz")
        with patch.object(manager, "get_prompt", AsyncMock(side_effect=broken)):
            unexpected = ask("prompts/get", {"name": "acme::p"})
        if _sdk_minor() == (2, 4):
            assert unexpected == {"code": -32603, "message": "Internal server error"}

        async def undecodable(*_args: object) -> None:
            b"\xff".decode("utf-8")

        caplog.clear()
        with patch.object(manager, "get_prompt", undecodable):
            assert ask("prompts/get", {"name": "acme::p"}) == {
                "code": 0,
                "message": "could not decode utf-8 text (UnicodeDecodeError)",
            }
        # Logged once, whoever logs it.
        [(level, _text)] = [r for r in _answer_records(caplog) if r[0] >= 30]
        assert level == 40
        modern = {
            "jsonrpc": "2.0",
            "id": 8,
            "method": "resources/read",
            "params": {**missing, "_meta": _META},
        }
        modern_headers = {
            **_MCP_HEADERS,
            "mcp-protocol-version": _MODERN,
            "mcp-method": "resources/read",
            "mcp-name": str(missing["uri"]),
        }
        assert answer(
            client.post("/mcp", content=json.dumps(modern), headers=modern_headers)
        ) == {"code": -32603, "message": "Internal server error"}

        audit = MagicMock()
        audit.require_available.side_effect = ScopedAdvisorAuditError(
            "scoped advisor audit sink is unavailable"
        )
        with patch.object(gateway, "_scoped_advisor_audit", audit):
            for method in ("tools/list", "resources/list", "prompts/list"):
                assert ask(method, {}) == {
                    "code": 0,
                    "message": "scoped advisor audit sink is unavailable",
                }


def test_a_reviewed_template_is_bound_to_its_code_and_vocabulary() -> None:
    """Round-19 claude N2: a template keeps a message only under the code its
    site raises, and each placeholder only as one of its reviewed words (an
    SDK constant, a routing-header name, an envelope key, pmcp's own
    `x-mcp-header` token). Anything else falls back to the code's phrase."""
    from mcp_types import ErrorData

    from pmcp.sdk_rejections import value_free_error_data

    def kept(code: int, message: str) -> str:
        return value_free_error_data(ErrorData(code=code, message=message)).message

    assert (
        kept(-32020, "mcp-method header appears more than once")
        == "mcp-method header appears more than once"
    )
    assert kept(-32020, "SECRETzz header appears more than once") == "Header mismatch"
    assert kept(-32602, "mcp-method header appears more than once") == "Invalid params"
    key = "io.modelcontextprotocol/clientCapabilities"
    assert kept(
        -32602, f"params._meta is missing the required envelope key(s): {key}"
    ) == (f"params._meta is missing the required envelope key(s): {key}")
    assert (
        kept(-32602, "params._meta is missing the required envelope key(s): SECRETzz")
        == "Invalid params"
    )
    # pmcp declares no x-mcp-header token, so these templates match nothing.
    assert (
        kept(
            -32020,
            "Mcp-Param-SECRETzz header carries a malformed base64 sentinel value",
        )
        == "Header mismatch"
    )


# --- request headers are caller content (rev 29, round-27 codex F001) --------

_HEADER_S = "callerheadersentinelvaluezulu"

#: Every request header pmcp's transport or the SDK's reads, plus one it
#: does not, each carrying the sentinel in a shape the reader accepts or
#: rejects.
_SENTINEL_HEADERS: dict[str, str] = {
    "accept": f"text/{_HEADER_S}",
    "content-type": f"application/{_HEADER_S}",
    "mcp-session-id": _HEADER_S,
    "mcp-protocol-version": _HEADER_S,
    "last-event-id": _HEADER_S,
    "origin": f"http://{_HEADER_S}.example",
    "host": f"{_HEADER_S}.example",
    "authorization": f"Bearer {_HEADER_S}",
    "x-extra-header": _HEADER_S,
    # A header whose *name* is the caller's choice (rev 29).
    f"x-{_HEADER_S}": "1",
}

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "grid", "version": "1"},
    },
}


@pytest.mark.parametrize(
    "config",
    ["none", "shared-secret", "allowed-origins", "rate-limited"],
)
@pytest.mark.parametrize("header", sorted(_SENTINEL_HEADERS))
def test_no_request_header_reaches_any_output(
    header: str, config: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Each header the transport reads, and one it does not, with the
    sentinel as its value, on an `initialize` POST, a session POST, a GET
    and a DELETE, under each auth and origin configuration: no form of it
    in any log record at DEBUG (traceback included), response body or
    response header (rev 29)."""
    import logging
    from typing import Any

    import pmcp  # noqa: F401 - installs the scrubbers
    from mcp.server.lowlevel import Server
    from starlette.testclient import TestClient

    from pmcp.transport.http import create_http_app
    from tests.test_argument_error_echo import _forbidden, _record_text

    caplog.set_level(logging.DEBUG)
    kwargs: dict[str, Any] = {}
    base = {"accept": "application/json, text/event-stream"}
    if config == "shared-secret":
        kwargs = {"auth_token": "configured-secret", "auth_mode": "shared-secret"}
        base["authorization"] = "Bearer configured-secret"
    elif config == "allowed-origins":
        kwargs = {"allowed_origins": ["https://allowed.example"]}
    elif config == "rate-limited":
        kwargs = {"rate_limit_rpm": 1}
    app = create_http_app(Server("header-grid"), **kwargs)
    headers = {**base, header: _SENTINEL_HEADERS[header]}
    outputs: list[str] = []
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for method, body in (
            ("POST", _INITIALIZE),
            ("POST", {"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
            ("GET", None),
            ("DELETE", None),
        ):
            request_headers = dict(headers)
            if method == "GET" and header != "accept":
                request_headers["accept"] = "text/event-stream"
            try:
                response = client.request(
                    method, "/mcp", headers=request_headers, json=body
                )
            except Exception as error:  # noqa: BLE001 -- inspected
                from pmcp.argument_errors import exception_text, safe_traceback_text

                outputs.append(exception_text(error) + safe_traceback_text(error))
                continue
            outputs.append(response.text)
            outputs.append(repr(sorted(response.headers.items())))
    outputs.append("\n".join(_record_text(record) for record in caplog.records))
    # No vacuous pass: the transport saw each request.
    assert any(
        r.name == "pmcp.transport.http" and "handle_mcp" in r.getMessage()
        for r in caplog.records
    )
    # Every 8-character window too: rev 28's entry log kept a session id's
    # first 8 characters, below `_forbidden`'s 12-character windows.
    forbidden = _forbidden(_HEADER_S) | {
        _HEADER_S[i : i + 8] for i in range(len(_HEADER_S) - 7)
    }
    leaked = [text[:400] for text in outputs if any(f in text for f in forbidden)]
    assert not leaked, leaked


def test_a_rejected_accept_header_is_not_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Round 27 codex F001, as filed: an `initialize` offering
    `Accept: text/<S>` is refused 406, and the transport's entry log does not
    carry the value."""
    import logging

    from mcp.server.lowlevel import Server
    from starlette.testclient import TestClient

    from pmcp.transport.http import create_http_app

    sentinel = "rejectedacceptvaluezulu"
    caplog.set_level(logging.DEBUG)
    app = create_http_app(Server("accept-header-review"))
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.post(
            "/mcp", headers={"accept": f"text/{sentinel}"}, json=_INITIALIZE
        )
    assert response.status_code == 406, response.text
    messages = "\n".join(
        record.getMessage()
        for record in caplog.records
        if record.name == "pmcp.transport.http"
    )
    assert "accept=other" in messages, messages
    assert sentinel not in messages, messages


#: The types whose parameters are request objects (rev 30, round-28 claude
#: N1): a parameter annotated with one of these, and an ASGI callable's
#: `scope` and `receive` (by position), are taint sources -- by type and
#: position, never by variable name.
_REQUEST_TYPES = frozenset(
    {"Request", "HTTPConnection", "WebSocket", "Scope", "Receive", "Message"}
)

#: Callees whose result carries no caller value (a decision or a fixed
#: classification), each reviewed (rev 30). Passing request metadata to one
#: is not a sink, and its result is not tainted.
_REQUEST_CLASSIFIERS: dict[str, str] = {
    "validate_incoming_mirrors": "returns None or raises a fixed, value-free mirror refusal",
    "check_accept_headers": "SDK Accept classification: two booleans",
    "security.validate_request": "SDK transport check: None or a fixed error response; "
    "the result is used only as an admission decision",
    "modern_http_preflight": "gateway adapter admission context: yields None or "
    "a closed, audited error containing fixed code/message/reason only",
    "_method_class": "the method from a fixed set, else 'other'",
    "_accept_class": "how Accept classifies, from a fixed set",
    "_header_names": "known header names, else 'other'",
    "_origin_rejected": "a bool: the Origin check",
    "_host_rejected": "a bool: the Host check",
    # v14 MODERN M1b: the pre-authentication modern size refusal's two
    # decisions, each a bool from fixed comparisons.
    "_modern_marker": "a bool: exactly one MCP-Protocol-Version equal to the marker",
    "_declared_over_cap": "a bool: a decimal Content-Length over the body cap",
    "hmac.compare_digest": "a bool: the shared-secret check",
    "type": "the type used for an exact scalar-id validation decision",
    "bool": "a bool",
    "len": "a count",
    "isinstance": "a bool",
    "_jwks_has_kid": "a bool: whether the issuer's keys hold the token's key id",
    "value_free_rejection": "the SDK's rejection rebuilt from the body's structure (rev 19)",
}

#: Callees that receive request metadata and are not sinks, each reviewed:
#: their result stays tainted (rev 30).
_REQUEST_PROPAGATORS: dict[str, str] = {
    "getattr": "attribute lookup; result retains request taint",
    "_HTTP_REQUEST.set": "request-local scope/principal binding",
    "_HTTP_REQUEST.reset": "restores the previous request context",
    "bound_principal": "binds a caller identity without rendering it",
    "_PRINCIPAL.set": "request-local caller binding",
    "_PRINCIPAL.reset": "restores the previous caller context",
    "self._modern_partitions.pop": "drops a caller cache",
    "self._reclaim_partition_lock": "removes an unused caller lock",
    "self._modern_partition_locks.get": "looks up the caller lock",
    "SimpleNamespace": "request context wrapper used only to select the principal",
    "principal_of": "selects the authenticated caller partition; never rendered",
    "bound_http_request": "binds the request principal for preflight and dispatch",
    "self._client_manager.drop_modern_partition": "drops the request-local caller cache",
    "_request_body_method": "reads the method for transport decisions",
    "_validated_jsonrpc_id": "validates an exact int/string body id; stays tainted "
    "except in a JSON-RPC envelope with proven parsed-body provenance",
    "next": "selects the first raw protocol version for the SDK era decision; "
    "the result remains tainted",
    "modern_refusal_response": "ASGI send of the closed preflight refusal; "
    "scope and receive are transport plumbing, not response fields",
    "_bearer_token": "returns the token, used only for validation",
    "_split_host_port": "splits a Host for the comparison above",
    "_requested_host_name": "parses the Host fields for the comparison above",
    "_HOST_VALUE.fullmatch": "matches a Host against its fixed shape",
    "_origin_host_port": "parses an Origin for the comparison above",
    "_is_loopback_host": "a bool on a parsed host",
    "int": "a Content-Length for the cap comparison",
    "str": "text for a comparison",
    "_check_rate_limit": "keys a per-client counter; never logged",
    "_read_body_capped": "reads the body against the cap",
    "bounded_wait": "awaits the body read or the SDK under a timeout",
    "load_json": "parses the body for its method (a decision)",
    "resource_jwks.get_for_token": "fetches the issuer's keys for the token",
    "validate_resource_server_token": "validates the token; its errors are pmcp's",
    "session_manager.handle_request": "the SDK's own handling (revs 20, 26)",
    "dict": "a copy of a header mapping, for a decision",
    # Calls inside the propagators' own bodies, scanned since rev 31:
    "ip_address": "parses a host for the loopback decision; its error is caught",
    "ipaddress.ip_address": "parses a host for the loopback decision",
    "urlparse": "splits an Origin for the comparison",
    "b''.join": "joins the chunks read under the cap",
    "original_send": "the ASGI send of the SDK's response, passed through",
    "asyncio.ensure_future": "schedules the awaited read under the timeout",
    "asyncio.wait": "awaits it under the timeout",
    "_retrieve": "retrieves a finished task's outcome, discarding it",
    "jwt.get_unverified_header": "PyJWT's header parse, for the key id",
    "_select_jwk_key": "picks the issuer's key for the token",
    "_decode_with_key": "PyJWT's signature check; its errors are pmcp's",
    "_claim_scopes": "the validated token's scopes, for the scope decision",
    "ResourceServerTokenClaims": "the validated claims, kept for decisions",
    "list": "a copy, for the decision it feeds",
    "bytes": "the body bytes, for the parse",
    "json.loads": "the body parse, classified by `load_json`",
    "PyJWKSet.from_dict": "the issuer's published key set",
    "sorted": "an ordered copy, for the decision it feeds",
    "jwt.decode": "PyJWT's verification; the caller maps its errors",
    # v14 C5: the verified claims become the SDK's session owner.
    "principal_from_claims": "the SDK user for the validated claims: a fixed "
    "placeholder token, the gateway client id, the configured issuer and the "
    "encoded principal; its errors are fixed AuthMessage members",
    "attach_principal": "stores that user and its scopes in the request's own "
    "scope for the SDK session manager",
    "encode_principal": "canonical JSON of (issuer, claim name, value)",
    "json.dumps": "that canonical JSON, kept only in the SDK user",
    "AccessToken": "the SDK's token model, built from validated fields only",
    "AuthenticatedUser": "the SDK's user wrapper of that token",
    "AuthCredentials": "Starlette's scope list for the same user",
}


def _callee(node: ast.Call) -> str:
    return ast.unparse(node.func)


def _taint_sources(function: ast.AST) -> set[str]:
    """The parameters of ``function`` that are request objects: annotated
    with a request type, or an ASGI callable's `scope` and `receive` (its
    first two positional parameters after `self`, when it takes three)."""
    assert isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
    params = [
        *function.args.posonlyargs,
        *function.args.args,
        *function.args.kwonlyargs,
    ]
    sources = {
        p.arg
        for p in params
        if p.annotation is not None
        and ast.unparse(p.annotation).split(".")[-1].strip("'\"") in _REQUEST_TYPES
    }
    positional = [
        p for p in [*function.args.posonlyargs, *function.args.args] if p.arg != "self"
    ]
    if (
        isinstance(function, ast.AsyncFunctionDef)
        and len(positional) == 3
        and (
            function.name == "__call__" or all(p.annotation is None for p in positional)
        )
    ):
        sources |= {positional[0].arg, positional[1].arg}
    return sources


#: Marks a wide taint set (`_request_metadata_sinks`): one that decides what is a
#: request value, and never what a store into one is excused by.
_WIDE = "()"


def _tainted(node: ast.AST | None, names: set[str]) -> bool:
    """Whether ``node`` carries a request value, given the tainted names."""
    if node is None or isinstance(node, (ast.Constant, ast.Lambda)):
        return False
    if isinstance(node, ast.Name):
        return node.id in names
    if isinstance(node, ast.Compare):
        return False  # a decision
    if isinstance(node, ast.Attribute) and ast.unparse(node) in names:
        return True  # a request held as an attribute (`self._request`)
    if (
        isinstance(node, ast.Subscript)
        and isinstance(node.slice, ast.Constant)
        and isinstance(node.slice.value, str)
        and node.slice.value.startswith("pmcp.")
        and isinstance(node.ctx, ast.Load)
    ):
        return True  # a value pmcp stored into the ASGI scope from the request
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "get"
        and node.args
        and isinstance(node.args[0], ast.Constant)
        and isinstance(node.args[0].value, str)
        and node.args[0].value.startswith("pmcp.")
    ):
        return True
    if isinstance(node, ast.IfExp):
        return _tainted(node.body, names) or _tainted(node.orelse, names)
    if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
        # A comprehension's targets are its own scope: they shadow an
        # enclosing name, and are tainted only by their iterable.
        local = set(names)
        for generator in node.generators:
            bound: set[str] = set()
            _bind(generator.target, bound)
            iter_tainted = _tainted(generator.iter, local)
            local -= bound
            if iter_tainted:
                local |= bound
        parts = [node.key, node.value] if isinstance(node, ast.DictComp) else [node.elt]
        return any(_tainted(part, local) for part in parts)
    if isinstance(node, ast.Call):
        callee = _callee(node)
        if (
            callee in _REQUEST_CLASSIFIERS
            or callee.split(".")[-1] in _REQUEST_CLASSIFIERS
        ):
            return False
        if isinstance(node.func, ast.Attribute) and _tainted(node.func.value, names):
            return True
        if _WIDE in names and callee in names:
            return True  # a saved getter, or `receive()`
        return any(
            _tainted(value, names)
            for value in [*node.args, *(k.value for k in node.keywords)]
        )
    return any(_tainted(child, names) for child in ast.iter_child_nodes(node))


def _bind(target: ast.AST, names: set[str]) -> None:
    if isinstance(target, ast.Name):
        names.add(target.id)
    elif isinstance(target, (ast.Tuple, ast.List)):
        for element in target.elts:
            _bind(element, names)
    elif isinstance(target, ast.Starred):
        _bind(target.value, names)


def _own_nodes(function: ast.AST) -> list[ast.AST]:
    """The nodes of ``function``'s body, without nested functions'."""
    out: list[ast.AST] = []
    pending = list(ast.iter_child_nodes(function))
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            continue
        out.append(node)
        pending.extend(ast.iter_child_nodes(node))
    return out


#: Container methods that put a value into the object they are called on: a
#: request value passed to one taints the container instead (rev 31).
_CONTAINER_STORES = frozenset(
    {"append", "extend", "add", "update", "insert", "setdefault", "appendleft"}
)


def _route_endpoints(tree: ast.AST) -> set[str]:
    """Every function registered as a route endpoint in ``tree``: Starlette's
    `Route`/`WebSocketRoute` (`endpoint=` or the second positional), `Mount`
    (`app=`), and `add_route`/`add_api_route`/`add_websocket_route` (rev 31,
    round-29 ruling: the endpoint's first parameter is the request, typed or
    not)."""
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _callee(node).split(".")[-1]
        values: list[ast.expr] = []
        if name in ("Route", "WebSocketRoute"):
            values = [k.value for k in node.keywords if k.arg == "endpoint"]
            values += node.args[1:2]
        elif name == "Mount":
            values = [k.value for k in node.keywords if k.arg == "app"]
        elif name in ("add_route", "add_api_route", "add_websocket_route"):
            values = [
                *node.args[1:2],
                *(k.value for k in node.keywords if k.arg in ("route", "endpoint")),
            ]
        for value in values:
            if isinstance(value, ast.Name):
                found.add(value.id)
            elif isinstance(value, ast.Attribute):
                found.add(value.attr)
    return found


def _bound_name(node: ast.AST) -> str | None:
    """One Python binding site, including those represented by a string in the AST."""
    match node:
        case ast.Name(id=name, ctx=ast.Store() | ast.Del()) | ast.arg(arg=name):
            return name
        case (
            ast.FunctionDef(name=name)
            | ast.AsyncFunctionDef(name=name)
            | ast.ClassDef(name=name)
        ):
            return name
        case (
            ast.ExceptHandler(name=name)
            | ast.MatchAs(name=name)
            | ast.MatchStar(name=name)
            | ast.MatchMapping(rest=name)
        ):
            return name
        case ast.alias(name=name, asname=alias):
            return alias or name.split(".")[0]
    return None


def _simple_target(node: ast.AST) -> ast.Name | None:
    match node:
        case (
            ast.Assign(targets=[ast.Name() as target])
            | ast.AnnAssign(target=ast.Name() as target)
        ):
            return target
    return None


def _bounded_body_inputs(
    scope: ast.AST,
    bindings: dict[str, list[ast.AST]],
    protected: set[str],
) -> set[str]:
    """Follow the single bindings from request._receive to the capped byte read."""
    if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
        return set()
    receivers = set()
    inputs = set()
    nodes = _own_nodes(scope)
    request_params = _taint_sources(scope)
    for node in nodes:
        match node:
            case ast.Assign(
                targets=[ast.Name(id=name)],
                value=ast.Attribute(value=ast.Name(id=req), attr="_receive"),
            ) if req in request_params:
                protected.update((req, name))
                if len(bindings[req]) == len(bindings[name]) == 1:
                    receivers.add(name)
    for node in nodes:
        match node:
            case ast.Assign(
                targets=[ast.Tuple(elts=[ast.Name(id=name), _])],
                value=ast.Await(
                    value=ast.Call(
                        func=ast.Name(id="bounded_wait"),
                        args=[
                            ast.Call(
                                func=ast.Name(id="_read_body_capped"),
                                args=[ast.Name(id=recv), _],
                            )
                        ],
                    )
                ),
            ):
                protected.update((recv, name))
                if recv in receivers and len(bindings[name]) == 1:
                    inputs.add(name)
    return inputs


# Threat model (#553): catch accidental changes to our transport and hook.
# The guard closes whole classes cheaply rather than listing attacks: both
# modules are free of introspection (frames, namespaces, eval/exec, dunder
# attributes, computed setattr names, getattr) except the exact (scope,
# expression) uses allowlisted below; http.py never binds the builtins its
# readers rely on; nothing but the one replay writes request._receive; the
# hook's binding, decorator and classifier are pinned.
# Out of scope (deliberate attack, not accident): code in another module or
# package reached from here (an imported helper that walks frames, patches
# builtins or mutates the body), builtins shadowed in server.py or patched
# from elsewhere, object graphs reached through allowed reads (a pydantic
# model's internals, a str subclass), operator.attrgetter-style indirection,
# and edits to this oracle, star-unpacked setattr/delattr arguments, coroutine
# or generator frames (cr_frame/gi_frame/ag_frame, f_globals), rebinding len or
# callable, and a changed replay_receive body or SDK hand-off (handle_request
# with a substitute receiver). This is a source guard, not a Python sandbox.
# Review the full scalar readers, including their identity and signature, at
# the boundary that allows an id into the refusal. The other trusted handoff
# is the hook installed on the SDK server by GatewayServer: http.py fetches
# _pmcp_modern_http_scope with getattr; the guard also checks its implementation
# in server.py. A replacement supplied by an external SDK host is trusted code.
_BODY_SCALAR_READERS = {
    "_request_body_method": """\
def _request_body_method(body: Any) -> str | None:
    method = body.get('method') if isinstance(body, dict) else None
    return method if isinstance(method, str) else None
""",
    "_validated_jsonrpc_id": """\
def _validated_jsonrpc_id(body: Any) -> int | str | None:
    value = body.get('id') if isinstance(body, dict) else None
    return value if type(value) in (int, str) else None
""",
}

_CAPPED_READER = """\
async def _read_body_capped(receive: Callable[[], Any], max_bytes: int) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    more_body = True
    while more_body:
        message = await receive()
        if message["type"] == "http.disconnect":
            break
        chunk = message.get("body", b"")
        if chunk:
            total += len(chunk)
            if total > max_bytes:
                return b"", True
            chunks.append(chunk)
        more_body = message.get("more_body", False)
    return b"".join(chunks), False
"""
_NEVER_BOUND_IN_HTTP = {"isinstance", "type", "dict", "int", "str", "getattr"}

_TRUSTED_IMPORTS = {"load_json": "pmcp.parsing", "bounded_wait": "pmcp.waits"}


def _trusted_body_bindings(
    tree: ast.Module, parents: dict[ast.AST, ast.AST]
) -> list[int]:
    expected = {
        name: ast.parse(source).body[0] for name, source in _BODY_SCALAR_READERS.items()
    }
    expected["_read_body_capped"] = ast.parse(_CAPPED_READER).body[0]
    trusted = (
        expected.keys()
        | _TRUSTED_IMPORTS.keys()
        | {"modern_http_preflight"}
        | _NEVER_BOUND_IN_HTTP
    )
    seen: set[str] = set()
    found = []
    for node, parent in parents.items():
        name = _bound_name(node)
        if (
            name == "*"
            or isinstance(node, (ast.Nonlocal, ast.Global))
            and trusted.intersection(node.names)
        ):
            found.append(node.lineno)
        if name not in trusted:
            continue
        valid = False
        if (
            name in expected
            and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and parent is tree
        ):
            # Strip just the optional docstring from a shallow copy.
            reader = copy(node)
            if ast.get_docstring(reader) is not None:
                reader.body = reader.body[1:]
            valid = ast.dump(reader) == ast.dump(expected[name])
        elif (
            name in _TRUSTED_IMPORTS
            and isinstance(node, ast.alias)
            and isinstance(parent, ast.ImportFrom)
        ):
            valid = (
                parents[parent] is tree
                and not parent.level
                and parent.module == _TRUSTED_IMPORTS[name]
                and node.name == name
                and node.asname is None
            )
        elif name == "modern_http_preflight" and _simple_target(parent) is node:
            valid = (
                parent.value is not None
                and ast.unparse(parent.value)
                == "getattr(mcp_server, '_pmcp_modern_http_scope', None)"
            )
        if not valid or name in seen:
            found.append(node.lineno)
        seen.add(name)
    if expected.keys() - seen:
        found.append(1)  # missing module-level reader
    return found


def _call_aliases(tree: ast.AST, originals: set[str]) -> set[str]:
    """Resolve imports and simple aliases conservatively, independent of order."""
    names = originals.copy()
    references = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            names.update(
                alias.asname or alias.name
                for alias in node.names
                if alias.name in originals
            )
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and isinstance(
            node.value, (ast.Name, ast.Attribute)
        ):
            source = (
                node.value.id if isinstance(node.value, ast.Name) else node.value.attr
            )
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            references.extend(
                (target.id, source)
                for target in targets
                if isinstance(target, ast.Name)
            )
    while True:
        before = len(names)
        names.update(target for target, source in references if source in names)
        if len(names) == before:
            return names


# Existing reflection is confined to these qualified scopes and exact operations.
# Consume each exception once so copying an allowed statement is reviewed too.
_PREFLIGHT_GETATTR = "getattr(mcp_server, '_pmcp_modern_http_scope', None)"
_HTTP_REFLECTION = {("create_http_app.handle_mcp.serve", _PREFLIGHT_GETATTR)}
_SERVER_REFLECTION = {
    ("", "import inspect"),
    ("_described_errors", "import inspect"),
    ("_described_errors", "inspect.isasyncgenfunction(handler)"),
    ("_ensure_modern", "inspect.isawaitable(pending)"),
    ("_described_errors.wrapper", "getattr(handler, '__self__', None)"),
    ("_described_errors.wrapper", "getattr(owner, '_client_manager', None)"),
    (
        "_described_errors.wrapper",
        "getattr(manager, 'modern_loopback_unauthenticated', None)",
    ),
    ("_described_errors.wrapper", "getattr(manager, '_modern_binding', None)"),
    ("_described_errors.wrapper", "getattr(manager, 'drop_modern_partition', None)"),
    ("_ensure_modern", "getattr(manager, 'ensure_modern_partition', None)"),
    ("_is_modern_target", "getattr(manager, 'is_modern_tool', None)"),
    (
        "_described_errors._described",
        "setattr(error, PMCP_HANDLER_MARK, True)",
    ),
    (
        "_described_errors._described",
        "setattr(replacement, PMCP_HANDLER_MARK, True)",
    ),
    # The answer and log marks `pmcp.sdk_rejections` reads: constant names, set
    # on an exception, holding a log level or text that `exception_text` or
    # `safe_traceback_text` has already rendered. Never the request object.
    (
        "_described_errors._described",
        "setattr(error, PMCP_REASON_ATTRIBUTE, exception_text(error))",
    ),
    (
        "_described_errors._described",
        "setattr(error, PMCP_LOG_LEVEL_ATTRIBUTE, level)",
    ),
    (
        "_described_errors._described",
        "setattr(replacement, PMCP_REASON_ATTRIBUTE, described)",
    ),
    (
        "_described_errors._described",
        "setattr(replacement, PMCP_LOG_LEVEL_ATTRIBUTE, logging.ERROR)",
    ),
    (
        "_described_errors._described",
        "setattr(replacement, PMCP_TRACEBACK_ATTRIBUTE, frames)",
    ),
    (
        "_proxied",
        "setattr(error, PMCP_REASON_ATTRIBUTE, exception_text(error))",
    ),
    (
        "_proxied",
        "setattr(error, PMCP_LOG_LEVEL_ATTRIBUTE, logging.WARNING)",
    ),
}
#: Imports neither guarded module needs; each reaches frames, objects or
#: the builtins namespace by another route.
_REFLECTION_MODULES = {"inspect", "gc", "builtins", "importlib", "ctypes"}
#: The only dunder names either module reads: logger and resource lookups,
#: the package version, and exception type names.
_PLAIN_DUNDER_NAMES = {
    "__name__",
    "__file__",
    "__version__",
    "__all__",
    "__slots__",
    "__qualname__",
    "__module__",
}
_FRAME_NAMES = {
    "_getframe",
    "currentframe",
    "_current_frames",
    "f_locals",
    "f_back",
    "tb_frame",
    "__traceback__",
    "__code__",
    "__dict__",
}
_DYNAMIC_BODY_NAMES = {
    "locals",
    "vars",
    "globals",
    "eval",
    "exec",
    "getattr",
} | _FRAME_NAMES


def _scope_path(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str:
    parts = []
    while node in parents:
        node = parents[node]
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            parts.append(node.name)
    return ".".join(reversed(parts))


def _attribute_write(node: ast.AST) -> str | None:
    match node:
        case ast.Attribute(attr=name, ctx=ast.Store() | ast.Del()):
            return name
        case ast.Call(args=[_, ast.Constant(value=str() as name), *_]) if _callee(
            node
        ).split(".")[-1] in {"setattr", "delattr", "__setattr__", "__delattr__"}:
            return name
    return None


def _reflection_operation(
    node: ast.AST, parents: dict[ast.AST, ast.AST], dynamic: set[str]
) -> ast.AST | None:
    parent = parents.get(node)
    called = isinstance(parent, ast.Call) and parent.func is node
    match node:
        case ast.Import(names=aliases) if any(
            a.name.split(".")[0] in _REFLECTION_MODULES for a in aliases
        ):
            return node
        case ast.ImportFrom(module=module, names=aliases) if module and (
            module.split(".")[0] in _REFLECTION_MODULES
            or module == "sys"
            and any(a.name == "modules" or a.name in _FRAME_NAMES for a in aliases)
        ):
            return node
        case ast.Name(id="setattr" | "delattr") if not called:
            return node  # an alias would hide the attribute name below
        case ast.Call(args=[_, name, *_]) if _callee(node) in {
            "setattr",
            "delattr",
        } and not (isinstance(name, ast.Constant) and isinstance(name.value, str)):
            return node  # a computed attribute name
        case ast.Attribute(attr=name) if (
            name.startswith("__")
            and name.endswith("__")
            and name != "__name__"
            and not (
                name == "__init__" and called and ast.unparse(node.value) == "super()"
            )
        ):
            # __dict__, __setattr__, __globals__, __class__, __subclasses__ ...
            return parent if called else node
        case ast.Name(id=name) if (
            name.startswith("__")
            and name.endswith("__")
            and name not in _PLAIN_DUNDER_NAMES
        ):
            return parent if called else node  # __import__, __builtins__ ...
        case ast.Name(id="inspect"):
            # Audit uses of the two existing inspect imports too.
            attr = parents[node]
            return (
                parents[attr]
                if isinstance(attr, ast.Attribute)
                and isinstance(parents[attr], ast.Call)
                else node
            )
        case ast.Name(id=name) | ast.Attribute(attr=name) if name in dynamic:
            return parent if called else node
        case ast.Attribute(attr="modules"):
            # No legitimate .modules lookup in either guarded module; this
            # also covers an arbitrary local alias for sys.
            return node
    return None


def _approved_replay_write(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> bool:
    stmt = parents[node]
    branch = parents.get(stmt)
    return (
        isinstance(stmt, ast.Assign)
        and ast.unparse(stmt) == "request._receive = replay_receive"
        and isinstance(branch, ast.If)
        and ast.unparse(branch.test) == "request.method == 'POST'"
        and branch.body[-1] is stmt
        and isinstance(parents[branch], ast.AsyncFunctionDef)
        and _scope_path(node, parents) == "create_http_app.handle_mcp"
        and any(
            isinstance(s, ast.Assign)
            and ast.unparse(s) == "original_receive = request._receive"
            for s in branch.body
        )
    )


def _reflection_uses(
    tree: ast.Module, parents: dict[ast.AST, ast.AST]
) -> list[tuple[tuple[str, str], int]]:
    """Every introspection operation in the module, keyed by (scope, expression)."""
    # Resolve aliases across the whole module: a sibling helper's frame or
    # namespace lookup reaches a parse scope as easily as an inline one.
    dynamic = _call_aliases(tree, _DYNAMIC_BODY_NAMES)
    uses = []
    for node in parents:
        operation = _reflection_operation(node, parents, dynamic)
        if operation is not None:
            key = (_scope_path(operation, parents), ast.unparse(operation))
            uses.append((key, operation.lineno))
    return uses


def _module_body_boundary(tree: ast.Module, *, server: bool) -> list[int]:
    """Check sibling functions, imports, the SDK hook registration and its reader."""
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    allowed = (_SERVER_REFLECTION if server else _HTTP_REFLECTION).copy()
    hook = "GatewayServer._modern_http_scope"
    registration = "self._server._pmcp_modern_http_scope = self._modern_http_scope"
    required = {
        "_modern_http_scope",
        "_pmcp_modern_http_scope",
        "classify_inbound_request",
        "asynccontextmanager",
    }
    seen: set[str] = set()  # names bound
    written: set[str] = set()  # attributes written
    found = []
    for key, line in _reflection_uses(tree, parents):
        if key in allowed:
            allowed.remove(key)  # each allowance covers one occurrence
        else:
            found.append(line)
    for node, parent in parents.items():
        attr = _attribute_write(node)
        if attr and attr.startswith("__") and attr.endswith("__"):
            found.append(node.lineno)
        if attr == "_receive":
            # The SDK reads request.receive after the hook returns, so the
            # hook in server.py may not substitute it either: the only write
            # allowed is http.py's replay, installed after the capped read.
            if attr in written or not _approved_replay_write(node, parents):
                found.append(node.lineno)
            written.add(attr)
        name = _bound_name(node)
        if attr == "_pmcp_modern_http_scope":
            if not (
                server
                and attr not in written
                and isinstance(parent, ast.Assign)
                and ast.unparse(parent) == registration
                and _scope_path(node, parents) == "GatewayServer._create_server"
            ):
                found.append(node.lineno)
            written.add(attr)
        if not server:
            continue
        if (
            attr == "_modern_http_scope"
            or name == "*"
            or (
                isinstance(node, (ast.Global, ast.Nonlocal))
                and required.intersection(node.names)
            )
        ):
            found.append(node.lineno)
        if name not in required:
            continue
        valid = False
        if name == "_modern_http_scope" and isinstance(node, ast.AsyncFunctionDef):
            valid = _scope_path(node, parents) == "GatewayServer" and [
                ast.unparse(d) for d in node.decorator_list
            ] == ["asynccontextmanager"]
        elif (
            name in {"asynccontextmanager", "classify_inbound_request"}
            and isinstance(node, ast.alias)
            and isinstance(parent, ast.ImportFrom)
        ):
            module, scope = (
                ("contextlib", "")
                if name == "asynccontextmanager"
                else ("mcp.shared.inbound", hook)
            )
            valid = (
                parent.module == module
                and not parent.level
                and not node.asname
                and node.name == name
                and _scope_path(node, parents) == scope
            )
        if not valid or name in seen:
            found.append(node.lineno)
        seen.add(name)
    if server and required - seen - written:
        found.append(1)
    return sorted(set(found))


def _none_check(node: ast.AST, use: ast.Name) -> bool:
    return (
        isinstance(node, ast.Compare)
        and node.left is use
        and len(node.ops) == 1
        and isinstance(node.ops[0], (ast.Is, ast.IsNot))
        and isinstance(node.comparators[0], ast.Constant)
        and node.comparators[0].value is None
    )


def _parsed_body_uses(tree: ast.Module) -> tuple[list[int], set[ast.Call]]:
    """Reject the first escape, including from a closure or a cross-scope declaration."""
    validated_ids: set[ast.Call] = set()
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    found = _trusted_body_bindings(tree, parents)
    parser_names = _call_aliases(tree, {"loads", "load_json"})
    protected = {"raw", "receive"}
    for parse in parents:
        if (
            not isinstance(parse, ast.Call)
            or _callee(parse).split(".")[-1] not in parser_names
        ):
            continue
        scope = parents[parse]
        while scope is not tree and not isinstance(
            scope, (ast.FunctionDef, ast.AsyncFunctionDef)
        ):
            scope = parents[scope]
        if (
            isinstance(scope, ast.FunctionDef)
            and parents[scope] is tree
            and scope.name == "value_free_rejection"
            and ast.unparse(parse) == "load_json(body, source='transport rejection')"
        ):
            continue  # SDK response bytes, not the request
        assignment = parents[parse]
        target = _simple_target(assignment)
        if target is None or assignment.value is not parse:
            found.append(parse.lineno)
            continue
        name = target.id
        protected.add(name)
        bindings: dict[str, list[ast.AST]] = {}
        for node in ast.walk(scope):
            if (bound := _bound_name(node)) is not None:
                bindings.setdefault(bound, []).append(node)
        stores = list(bindings[name])
        stores.remove(target)
        for stmt in scope.body:
            if stmt.lineno >= parse.lineno:
                break
            initial = _simple_target(stmt)
            if (
                initial
                and initial.id == name
                and isinstance(stmt.value, ast.Constant)
                and stmt.value.value is None
            ):
                stores.remove(initial)
                break
        found.extend(node.lineno for node in stores)
        inputs = _bounded_body_inputs(scope, bindings, protected)
        # Only the pinned load_json implementation can authorize the id echo.
        bounded = (
            _callee(parse) == "load_json"
            and len(parse.args) == 1
            and isinstance(parse.args[0], ast.Name)
            and parse.args[0].id in inputs
        )
        requests = (
            _taint_sources(scope)
            if isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef))
            else set()
        )
        reads = {
            f"_request_body_method({name})",
            f"jsonrpc_message_adapter.validate_python({name}, by_name=False)",
        }
        reads.update(
            f"modern_http_preflight({req}, {name})"
            for req in requests
            if len(bindings[req]) == 1
        )
        for use in ast.walk(scope):
            if (
                not isinstance(use, ast.Name)
                or use.id != name
                or not isinstance(use.ctx, ast.Load)
            ):
                continue
            parent = parents[use]
            if _none_check(parent, use):
                continue
            if isinstance(parent, ast.Call):
                expression = ast.unparse(parent)
                if expression == f"_validated_jsonrpc_id({name})" and bounded:
                    validated_ids.add(parent)
                    continue
                if expression in reads:
                    continue
            found.append(use.lineno)
    found.extend(
        node.lineno
        for node in parents
        if isinstance(node, (ast.Global, ast.Nonlocal))
        and protected.intersection(node.names)
    )
    return found, validated_ids


def _view_of(value: ast.AST | None, names: set[str]) -> bool:
    """Could the expression reuse an object from one of these bindings?"""
    match value:
        case ast.Name(id=name):
            return name in names
        case ast.Attribute(value=base) | ast.Subscript(value=base):
            return _view_of(base, names)
        case ast.Call(
            func=ast.Attribute(
                value=base, attr="get" | "values" | "items" | "setdefault"
            )
        ):
            return _view_of(base, names)
        case ast.Call(
            func=ast.Name(id="enumerate" | "iter" | "next" | "reversed" | "zip"),
            args=parts,
        ):  # new iterators over the same elements
            return any(_view_of(part, names) for part in parts)
        case ast.IfExp(body=left, orelse=right):
            return _view_of(left, names) or _view_of(right, names)
        case ast.BoolOp(values=parts) | ast.Tuple(elts=parts) | ast.List(elts=parts):
            return any(_view_of(part, names) for part in parts)
    return False


def _view_names(nodes: list[ast.AST], origins: set[str]) -> set[str]:
    """Follow local aliases and names bound to elements of the original container."""
    views = origins.copy()
    bindings = []
    for node in nodes:
        match node:
            case ast.Assign(targets=targets, value=value):
                bindings.extend((target, value) for target in targets)
            case (
                ast.AnnAssign(target=target, value=value)
                | ast.NamedExpr(target=target, value=value)
            ):
                bindings.append((target, value))
            case (
                ast.For(target=target, iter=value)
                | ast.AsyncFor(target=target, iter=value)
                | ast.comprehension(target=target, iter=value)
            ):
                bindings.append((target, value))
    while True:
        before = len(views)
        for target, value in bindings:
            if _view_of(value, views):
                _bind(target, views)
        if len(views) == before:
            return views


_READ_ONLY_METHODS = {
    "get",
    "items",
    "keys",
    "values",
    "count",
    "index",
    "startswith",
    "endswith",
    "lower",
    "upper",
    "casefold",
    "strip",
    "lstrip",
    "rstrip",
    "split",
    "rsplit",
    "partition",
    "rpartition",
    "removeprefix",
    "removesuffix",
    "find",
    "rfind",
    "isdigit",
    "isidentifier",
}


def _writes_body_view(node: ast.AST, views: set[str]) -> bool:
    match node:
        case (
            ast.Attribute(value=base, ctx=ast.Store() | ast.Del())
            | ast.Subscript(value=base, ctx=ast.Store() | ast.Del())
        ):
            return _view_of(base, views)
        case ast.AugAssign(target=target):
            return _view_of(target, views)
        case ast.Call(func=ast.Attribute(value=base, attr=method), args=args):
            # The hook only reads JSON values: an allowlist of methods that
            # return new objects or views and never change the receiver.
            receiver = (
                args[0]
                if args and isinstance(base, ast.Name) and base.id in {"dict", "list"}
                else base
            )
            return _view_of(receiver, views) and method not in _READ_ONLY_METHODS
        case ast.Call(func=ast.Name(id="setattr" | "delattr"), args=[base, *_]):
            return _view_of(base, views)
    return False


def _preflight_body_uses(function: ast.AsyncFunctionDef | ast.FunctionDef) -> list[int]:
    """The SDK hook can inspect fixed fields and pass the envelope to its classifier."""
    positional = [*function.args.posonlyargs, *function.args.args]
    if len(positional) != 3:
        return [function.lineno]
    body = positional[2]
    name = body.arg
    reads = {f"isinstance({name}, dict)", f"classify_inbound_request({name})"}
    # Match how a getter result is consumed as well: a getter used as the
    # receiver of a mutating call is not a read.
    field_reads = {
        f"params = {name}.get('params') if isinstance({name}, dict) else None",
        f"{name}.get('jsonrpc') != '2.0'",
        f"type({name}.get('id'))",
        f"method = {name}.get('method')",
    }
    parents = {
        child: node
        for node in ast.walk(function)
        for child in ast.iter_child_nodes(node)
    }
    views = _view_names(list(parents), {name})
    found = [node.lineno for node in parents if _writes_body_view(node, views)]
    for node, parent in parents.items():
        if node is body:
            continue
        if (
            _bound_name(node) == name
            or isinstance(node, (ast.Global, ast.Nonlocal))
            and name in node.names
        ):
            found.append(node.lineno)
        elif isinstance(node, ast.Name) and node.id == name:
            if _none_check(parent, node):
                continue
            if isinstance(parent, ast.Call) and ast.unparse(parent) in reads:
                continue
            if isinstance(parent, ast.Attribute) and isinstance(
                call := parents[parent], ast.Call
            ):
                consumer = parents[call]
                if isinstance(consumer, ast.IfExp):
                    consumer = parents[consumer]
                if ast.unparse(consumer) in field_reads:
                    continue
            found.append(node.lineno)
    return found


#: The context variable holding the current HTTP request's scope and principal
#: (`pmcp.client.modern_partitions`): request metadata without a parameter.
_REQUEST_CONTEXT = "_HTTP_REQUEST"


def _bindings(node: ast.AST) -> list[tuple[ast.expr, ast.expr | None]]:
    """The (target, value) pairs that ``node`` binds."""
    match node:
        case ast.Assign(targets=targets, value=value):
            return [(target, value) for target in targets]
        case (
            ast.AnnAssign(target=target, value=value)
            | ast.AugAssign(target=target, value=value)
            | ast.NamedExpr(target=target, value=value)
            | ast.For(target=target, iter=value)
            | ast.AsyncFor(target=target, iter=value)
            | ast.comprehension(target=target, iter=value)
        ):
            return [(target, value)]
        case ast.With(items=items) | ast.AsyncWith(items=items):
            return [
                (item.optional_vars, item.context_expr)
                for item in items
                if item.optional_vars is not None
            ]
    return []


def _outer_declarations(nodes: list[ast.AST]) -> set[str]:
    """The names a function declares `global` or `nonlocal`."""
    return {
        name
        for node in nodes
        if isinstance(node, (ast.Global, ast.Nonlocal))
        for name in node.names
    }


def _defaults(
    arguments: ast.arguments,
) -> list[tuple[ast.arg, ast.expr | None]]:
    """The parameters that have a default value, each with it."""
    positional = [*arguments.posonlyargs, *arguments.args]
    first = len(positional) - len(arguments.defaults)
    return [
        *zip(positional[first:], arguments.defaults),
        *zip(arguments.kwonlyargs, arguments.kw_defaults),
    ]


def _header_nodes(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> set[ast.AST]:
    """The nodes of ``function``'s decorators, defaults and annotations. They
    run in the enclosing scope, so ``function``'s own names mean nothing there."""
    roots = [
        *function.decorator_list,
        *function.args.defaults,
        *(default for default in function.args.kw_defaults if default),
        *(
            node.annotation
            for node in ast.iter_child_nodes(function.args)
            if isinstance(node, ast.arg) and node.annotation
        ),
        *([function.returns] if function.returns else []),
    ]
    return {node for root in roots for node in ast.walk(root)}


def _foreign_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef, nodes: list[ast.AST]
) -> set[str]:
    """The names in ``function`` whose object outlives it or is shared with
    other code: parameters, imports, `global`/`nonlocal` names, names it never
    assigns (a module's or an enclosing function's), and local views of any of
    them. A comprehension target is its comprehension's, not the function's, a
    `:=` in a lambda is the lambda's, and one in the function's header is the
    enclosing scope's. A lambda's parameter is its caller's object."""
    not_its_own = _header_nodes(function) | {
        name
        for node in nodes
        if isinstance(node, (ast.comprehension, ast.Lambda))
        for name in ast.walk(
            node.target if isinstance(node, ast.comprehension) else node.body
        )
    }
    used = {node.id for node in nodes if isinstance(node, ast.Name)}
    assigned = {
        node.id
        for node in nodes
        if isinstance(node, ast.Name)
        and isinstance(node.ctx, ast.Store)
        and node not in not_its_own
    }
    parameters = {node.arg for node in nodes if isinstance(node, ast.arg)}
    # An import counts even when the function also assigns the name, as in
    # `try: from m import SEEN` / `except ImportError: SEEN = []`.
    imported = {
        name
        for node in nodes
        if isinstance(node, ast.alias) and (name := _bound_name(node))
    }
    outer = parameters | imported | _outer_declarations(nodes)
    return _view_names(nodes, (used - assigned) | outer)


def _request_context_names(tree: ast.Module) -> set[str]:
    """Every spelling of the request context variable in ``tree``: its name,
    import and assignment aliases, `module._HTTP_REQUEST`, and a saved getter
    (`read = _HTTP_REQUEST.get`). A method of a tainted name is tainted, so a
    wide set seeded with these makes `.get()` a source."""
    names = _call_aliases(tree, {_REQUEST_CONTEXT}) | {
        ast.unparse(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Attribute) and node.attr == _REQUEST_CONTEXT
    }
    return names | {
        target.id
        for node in ast.walk(tree)
        for target, value in _bindings(node)
        if isinstance(target, ast.Name)
        and isinstance(value, ast.Attribute)
        and value.attr == "get"
        and ast.unparse(value.value) in names
    }


def _stored_into(node: ast.AST, bound: set[str]) -> ast.expr | None:
    """The container a `name.append(...)`-like call puts its arguments into:
    `name`, or the first argument of a builtin's unbound method, as in
    `dict.update(container, ...)`. A builtin's name counts as one only where
    the module binds it nowhere (``bound``). A call with more arguments than
    the method takes may be an unbound one on another type's name: the call
    itself is returned, which no function owns."""
    if not (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _CONTAINER_STORES
        and isinstance(node.func.value, ast.Name)
    ):
        return None
    if node.args and node.func.value.id in {"dict", "list", "set"} - bound:
        return node.args[0]
    takes = 2 if node.func.attr in {"insert", "setdefault"} else 1
    if node.func.value.id in {"dict", "list", "set"}:
        takes = 1 - bool(node.keywords)
    if len(node.args) > takes:
        return node
    return node.func.value


def _request_metadata_sinks(
    tree: ast.Module, *, transport: bool = True, server: bool = False
) -> list[int]:
    """Every place a request value reaches a call, a store or a raise that is
    not a reviewed classifier or propagator: a log, `print`, a response, a
    header assignment, a metric label, an exception, a helper (rev 30:
    fail-closed taint walk, flow-insensitive, through assignments,
    attributes, `.get`, subscripts, f-strings, `+=`, walrus, `for` targets,
    and nested functions). The request sources are typed or positional
    parameters and `_HTTP_REQUEST.get()`. A container call may store a value
    only into the function's own container: a module's, an enclosing function's
    or a caller's outlives the walk.

    Two taint sets are followed. The wide one decides what is a request value;
    it also holds what comes from the request context, from calling a tainted
    name, from a tainted default and out of a container. The narrow one decides
    what is the request itself, which may be stored into and called. So a wider
    source can add findings but never excuse a store."""
    found, validated_ids = _parsed_body_uses(tree) if transport else ([], set())
    if transport or server:
        found.extend(_module_body_boundary(tree, server=server))
    endpoints = _route_endpoints(tree)
    propagators = {name.split(".")[-1] for name in _REQUEST_PROPAGATORS}
    #: `self.<attr>` (or `cls.<attr>`) assigned a request value anywhere in
    #: the module: tracked in every function (rev 31), by taint set.
    held_wide: set[str] = set()
    held_narrow: set[str] = set()
    bound_names = {name for node in ast.walk(tree) if (name := _bound_name(node))}
    report = False

    def sources(function: ast.AST) -> set[str]:
        assert isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        out = _taint_sources(function)
        positional = [
            p.arg
            for p in [*function.args.posonlyargs, *function.args.args]
            if p.arg not in ("self", "cls")
        ]
        if function.name in endpoints and positional:
            out.add(positional[0])  # a route endpoint's request
        if function.name in propagators:
            # A reviewed propagator's own body is scanned with every
            # positional parameter a request value (rev 31, round-29 ruling;
            # its keyword-only parameters are pmcp's labels and limits).
            out |= set(positional)
        return out

    def spread(function: ast.AST, inherited: set[str]) -> set[str]:
        """``inherited`` and every name the function taints from it."""
        nodes = _own_nodes(function)
        wide = _WIDE in inherited
        held = held_wide if wide else held_narrow
        names = inherited | sources(function) | held
        changed = True
        while changed:
            before = len(names)
            for node in nodes:
                for target, value in _bindings(node):
                    if not _tainted(value, names):
                        continue
                    _bind(target, names)
                    if (
                        isinstance(node, (ast.Assign, ast.AnnAssign))
                        and isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id in ("self", "cls")
                    ):
                        key = ast.unparse(target)
                        names.add(key)
                        held.add(key)
                if not wide:
                    continue
                if isinstance(node, ast.arguments):
                    names |= {p.arg for p, v in _defaults(node) if _tainted(v, names)}
                container = _stored_into(node, bound_names)
                if isinstance(container, ast.Name) and any(
                    _tainted(v, names)
                    for v in [*node.args, *(k.value for k in node.keywords)]
                ):
                    names.add(container.id)
            changed = len(names) != before
        return names

    def visit(function: ast.AST, wide: set[str], narrow: set[str]) -> None:
        assert isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        nodes = _own_nodes(function)
        names = spread(function, wide)
        request_names = spread(function, narrow)
        if report and function.name == "_modern_http_scope":
            found.extend(_preflight_body_uses(function))
        if not report:
            for node in ast.walk(function):
                if (
                    node is not function
                    and isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
                    and node in _own_children(function)
                ):
                    visit(node, names, request_names)
            return
        foreign = _foreign_names(function, nodes)
        header = _header_nodes(function)
        declared = _outer_declarations(nodes)
        for node in nodes:
            if isinstance(node, ast.Call):
                callee = _callee(node)
                short = callee.split(".")[-1]
                values = [*node.args, *(k.value for k in node.keywords)]
                # JSON-RPC must echo its request id. This one preflight
                # envelope carries only that body field plus fixed protocol
                # text and the reviewed, value-free refusal. Keep every other
                # argument (including status/headers) subject to the walk.
                if (
                    callee == "JSONResponse"
                    and len(node.args) == 1
                    and isinstance(node.args[0], ast.Dict)
                ):
                    envelope = node.args[0]
                    if (
                        [ast.unparse(key) if key else None for key in envelope.keys]
                        == ["'jsonrpc'", "'id'", "'error'"]
                        and ast.unparse(envelope.values[0]) == "'2.0'"
                        and envelope.values[1] in validated_ids
                    ):
                        values = [envelope.values[2], *(k.value for k in node.keywords)]
                if not any(_tainted(v, names) for v in values):
                    continue
                container = _stored_into(node, bound_names)
                if container is not None:
                    if (
                        not isinstance(container, ast.Name)
                        or container.id in foreign
                        or node in header
                    ):
                        found.append(node.lineno)
                    continue  # only the function's own container may hold it
                if isinstance(node.func, ast.Attribute) and _tainted(
                    node.func.value, request_names
                ):
                    continue  # a method of the request value itself
                if (
                    callee in _REQUEST_CLASSIFIERS
                    or short in _REQUEST_CLASSIFIERS
                    or callee in _REQUEST_PROPAGATORS
                ):
                    continue
                found.append(node.lineno)
            elif isinstance(node, (ast.Assign, ast.AugAssign, ast.AnnAssign)):
                value = node.value
                if (
                    isinstance(node, ast.AugAssign)
                    and _view_of(node.target, foreign)
                    and _tainted(value, names)
                ):
                    found.append(node.lineno)
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                for target in targets:
                    held_attribute = (
                        isinstance(target, ast.Attribute)
                        and isinstance(target.value, ast.Name)
                        and target.value.id in ("self", "cls")
                    )
                    if (
                        isinstance(target, (ast.Subscript, ast.Attribute))
                        and not held_attribute
                        and _tainted(value, names)
                        and not _tainted(target.value, request_names)
                    ):
                        found.append(node.lineno)  # stored into another object
            elif isinstance(node, ast.Raise) and _tainted(node.exc, names):
                found.append(node.lineno)
            if isinstance(node, (ast.AugAssign, ast.comprehension)):
                continue  # reported above; a comprehension's own target
            for target, value in _bindings(node):
                bound: set[str] = set()
                _bind(target, bound)
                if bound & declared and _tainted(value, names):
                    found.append(target.lineno)  # rebinds an outer variable
        for node in ast.walk(function):
            if node is not function and isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ):
                if node in _own_children(function):
                    visit(node, names, request_names)

    def _own_children(function: ast.AST) -> list[ast.AST]:
        out: list[ast.AST] = []
        pending = list(ast.iter_child_nodes(function))
        while pending:
            node = pending.pop()
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                out.append(node)
                continue
            if isinstance(node, ast.ClassDef):
                pending.extend(ast.iter_child_nodes(node))
                continue
            pending.extend(ast.iter_child_nodes(node))
        return out

    wide_sources = _request_context_names(tree) | {_WIDE}
    # Collect the held attributes to a fixed point, then report.
    while True:
        before = len(held_wide) + len(held_narrow)
        for top in _own_children(tree):
            visit(top, wide_sources, set())
        if len(held_wide) + len(held_narrow) == before:
            break
    report = True
    for top in _own_children(tree):
        visit(top, wide_sources, set())
    return found


def test_no_request_metadata_reaches_a_log_or_a_response() -> None:
    """No request value -- a header, the query, path, method, client
    address, a cookie, the URL, the ASGI scope or a received message --
    reaches a call, a store into another object, or a raise in `src/pmcp`,
    outside the reviewed classifiers and propagators (rev 29; fail-closed
    taint walk since rev 30)."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "pmcp"
    found = []
    for path in sorted(src.rglob("*.py")):
        if "baml_client" in path.parts:
            continue
        for line in _request_metadata_sinks(
            ast.parse(path.read_text()),
            transport=path == src / "transport/http.py",
            server=path == src / "server.py",
        ):
            found.append(f"{path.relative_to(src)}:{line}")
    assert not found, found


def _transport_snippet(source: str) -> ast.Module:
    # Append the reviewed definitions so findings refer to the snippet's own
    # lines and a missing reader cannot satisfy a negative control.
    return ast.parse(
        source + "\n" + "\n".join(_BODY_SCALAR_READERS.values()) + _CAPPED_READER
    )


_R = "from starlette.requests import Request\n"

#: Round-28 claude N1's 22 shapes, and a comprehension (rev 30): each must
#: be flagged.
_REQUEST_SINK_SHAPES: dict[str, str] = {
    "forged validated body id": _R
    + "def f(request: Request):\n    body_payload = {'id': request.headers['authorization']}\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(body_payload), 'error': None})\n",
    "header parsed as body": _R
    + "def f(request: Request):\n    parsed = load_json(request.headers['authorization'], source='request body')\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "overwritten parsed body": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    parsed = load_json(raw, source='request body')\n    parsed = {'id': request.headers['authorization']}\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "mutated parsed body": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    parsed = load_json(raw, source='request body')\n    parsed['id'] = request.headers['authorization']\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "unvalidated parsed id": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    body_payload = load_json(raw, source='request body')\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': body_payload['id'], 'error': None})\n",
    "aliased parsed body": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    parsed = load_json(raw, source='request body')\n    alias = parsed\n    alias['id'] = request.headers['authorization']\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "shadowed parsed body": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    parsed = load_json(raw, source='request body')\n"
    + "    def render(parsed):\n"
    + "        return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "forged body id": _R
    + "def f(request: Request):\n    body_payload = {'id': request.headers['authorization']}\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': body_payload['id'], 'error': None})\n",
    "refusal error": _R
    + "def f(request: Request):\n    body_payload = request.json()\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': body_payload['id'], 'error': request.headers['x']})\n",
    "refusal headers": _R
    + "def f(request: Request):\n    body_payload = request.json()\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': body_payload['id'], 'error': None}, headers={'x': request.headers['x']})\n",
    "refusal arbitrary id": _R
    + "def f(request: Request):\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': request.headers['x'], 'error': None})\n",
    "f-string": _R
    + "def f(request: Request):\n    logger.debug(f\"{request.headers['a']}\")\n",
    "two hops": _R
    + "def f(request: Request):\n    a = request.headers\n    b = a.get('x')\n    logger.info(b)\n",
    "any name": _R + "def f(r: Request):\n    logger.info(r.headers['a'])\n",
    "attribute": _R
    + "class C:\n    def f(self, http_request: Request):\n        logger.info(http_request.headers.get('a'))\n",
    "self attr": _R
    + "class C:\n    def f(self, req: Request):\n        self._request = req\n        logger.info(self._request.headers)\n",
    "scope.get": "async def app(scope, receive, send):\n    logger.info(scope.get('headers'))\n",
    "Headers(scope)": "async def app(scope, receive, send):\n    h = Headers(scope=scope)\n",
    "state across": _R
    + "def g(request: Request):\n    logger.info(request.state.origin)\n",
    "items loop": _R
    + "def f(request: Request):\n    for k, v in request.headers.items():\n        logger.info('%s=%s', k, v)\n",
    "helper returns": _R + "def f(request: Request):\n    v = pick(request)\n",
    "helper logs": _R + "def f(request: Request):\n    log_it(request.headers['a'])\n",
    "walrus": _R
    + "def f(request: Request):\n    if (v := request.headers.get('a')):\n        logger.info(v)\n",
    "aug-assign": _R
    + "def f(request: Request):\n    s = ''\n    s += request.headers['a']\n    logger.info(s)\n",
    "logger alias": _R + "def f(request: Request):\n    LOG.info(request.url)\n",
    "bound method": _R
    + "def f(request: Request):\n    log_it = logger.debug\n    log_it(request.url)\n",
    "raise": _R
    + "def f(request: Request):\n    raise ValueError(f\"bad {request.headers['origin']}\")\n",
    "HTTPException": _R
    + "def f(request: Request):\n    raise HTTPException(400, detail=request.headers['a'])\n",
    "CORS echo": _R
    + "def f(request: Request, response):\n    response.headers['access-control-allow-origin'] = request.headers['origin']\n",
    "redirect": _R
    + "def f(request: Request):\n    return RedirectResponse(str(request.url))\n",
    "print": _R + "def f(request: Request):\n    print(request.headers)\n",
    "stderr": _R
    + "def f(request: Request):\n    sys.stderr.write(request.headers['a'])\n",
    "metric": _R
    + "def f(request: Request):\n    _inc(f\"requests_{request.headers['a']}\")\n",
    "comprehension": _R
    + "def f(request: Request):\n    logger.info([v for _, v in request.headers.items()])\n",
    # Round-29 ruling (rev 31): a route endpoint's untyped request, a value
    # read back from `scope["pmcp.*"]`, a request held as an attribute and
    # used in another method, and a reviewed propagator's own body.
    "route endpoint": "async def handle(req):\n    logger.info(req.headers)\n"
    + "routes = [Route('/x', endpoint=handle)]\n",
    "scope read": "def f(scope):\n    logger.info(scope['pmcp.trace_context'])\n",
    "scope get": "def f(ctx):\n    logger.info(ctx.scope.get('pmcp.auth'))\n",
    "held attribute": _R
    + "class C:\n    def keep(self, request: Request):\n        self._req = request\n"
    + "    def use(self):\n        logger.info(self._req.url)\n",
    "propagator body": "def _split_host_port(host, default):\n    logger.info(host)\n",
}

#: Shapes that must not be flagged: decisions and reviewed classifiers.
_REQUEST_SAFE_SHAPES: dict[str, str] = {
    "refusal request id": _R
    + "async def f(request: Request):\n    receive = request._receive\n"
    + "    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)\n"
    + "    parsed = load_json(raw, source='request body')\n"
    + "    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})\n",
    "classifier": _R
    + "def f(request: Request):\n    logger.debug('%s', _accept_class(request.headers.get('accept', '')))\n",
    "presence": _R
    + "def f(request: Request):\n    logger.debug('%s', 'present' if request.headers.get('x') else 'absent')\n",
    "comparison": _R
    + "def f(request: Request):\n    if request.headers.get('a') == 'b':\n        logger.debug('fixed')\n",
    "store into request": _R
    + "def f(request: Request):\n    request.scope['k'] = request.headers.get('x')\n",
    "unrelated": "def f(request):\n    logger.debug('%s', request)\n",
    "comprehension shadow": _R
    + "def f(request: Request, other):\n    if (value := request.headers.get('a')):\n"
    + "        pass\n    logger.debug('%s', [value for value in other])\n",
}


# Use a genuine bounded read and no response sink: each violation has to be
# reported where the parsed object is used, even if nobody later echoes its id.
_PARSED_REQUEST = """\
async def handler(request: Request):
    receive = request._receive
    raw, large = await bounded_wait(_read_body_capped(receive, 100), timeout=1)
    parsed = load_json(raw, source='request body')
"""

_PARSED_BODY_VIOLATIONS = {
    "direct alias": "alias = parsed",
    "pop": "parsed.pop('id')",
    "starred": "items = [*parsed]",
    "comprehension": "items = [key for key in parsed]",
    "lambda": "read = lambda: parsed",
    "match": "match 1:\n        case parsed: pass",
    "delete": "del parsed",
    "yield": "yield parsed",
    "attribute chain": "parsed.items.__call__()",
    "subscript chain": "parsed['a']['b'] = 42",
    "tuple subscript": "alias = (parsed,)[0]",
    "boolean fallback": "alias = parsed or {}",
    "unpacking": "alias, other = parsed, None",
    "for rebinding": "for parsed in [{}]: pass",
    "walrus alias": "if (alias := parsed): pass",
    "walrus rebinding": "if (parsed := {}): pass",
    "augmented assignment": "parsed |= {}",
    "item assignment": "parsed['id'] = 42",
    "setattr": "setattr(parsed, 'id', 42)",
    "dict.update": "dict.update(parsed, id=42)",
    "update": "parsed.update(id=42)",
    "setdefault": "parsed.setdefault('id', 42)",
    "unknown call": "unreviewed(parsed)",
    "wrong argument": "modern_http_preflight(parsed, request)",
    "extra argument": "_validated_jsonrpc_id(parsed, extra=True)",
    "closure mutation": "def inner():\n        parsed['id'] = 42",
    "closure nonlocal": "def inner():\n        nonlocal parsed\n        parsed = {}",
    "return": "return parsed",
}


@pytest.mark.parametrize("shape", sorted(_PARSED_BODY_VIOLATIONS))
def test_parsed_request_body_is_read_only(shape: str) -> None:
    source = _PARSED_REQUEST + "    " + _PARSED_BODY_VIOLATIONS[shape]
    # The last line contains the offending reference or binding, including
    # for nested functions. An unrelated finding must not satisfy this test.
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


def test_parsed_request_body_reads_in_a_closure() -> None:
    source = (
        _PARSED_REQUEST
        + """\
    def refusal():
        return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})
"""
    )
    assert not _request_metadata_sinks(_transport_snippet(source))


def test_jsonrpc_id_reader_cannot_write_to_the_body() -> None:
    source = """\
def _validated_jsonrpc_id(body: Any) -> int | str | None:
    body['id'] = 42
    value = body.get('id') if isinstance(body, dict) else None
    return value if type(value) in (int, str) else None
"""
    assert _request_metadata_sinks(
        ast.parse(
            source + _BODY_SCALAR_READERS["_request_body_method"] + _CAPPED_READER
        )
    ) == [1]


@pytest.mark.parametrize("name", ["parsed", "raw", "receive"])
def test_global_body_bindings_are_reported_at_the_declaration(name: str) -> None:
    source = _PARSED_REQUEST.replace(
        "    receive =", f"    global {name}\n    receive ="
    )
    source += """\
    alter(request)
    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})
def alter(request):
    parsed.update(id=request.headers['x'])
"""
    assert 2 in _request_metadata_sinks(_transport_snippet(source))


def test_nonlocal_parse_cannot_escape_into_an_outer_function() -> None:
    source = (
        "def outer():\n    parsed = None\n"
        + indent(
            _PARSED_REQUEST.replace(
                "    receive =", "    nonlocal parsed\n    receive ="
            ),
            "    ",
        )
        + "    return parsed\n"
    )
    assert 4 in _request_metadata_sinks(_transport_snippet(source))


def test_sibling_declaration_cannot_escape_a_nested_parse() -> None:
    source = "def outer():\n    parsed = None\n" + indent(_PARSED_REQUEST, "    ")
    source += "    def sibling():\n        nonlocal parsed\n"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


@pytest.mark.parametrize("name", ["_validated_jsonrpc_id", "_request_body_method"])
@pytest.mark.parametrize(
    "change", ["decorator", "signature", "import", "lambda", "missing", "duplicate"]
)
def test_only_the_reviewed_reader_definition_is_trusted(name: str, change: str) -> None:
    readers = _BODY_SCALAR_READERS.copy()
    reader = readers.pop(name)
    changed = {
        "decorator": "@wrap\n" + reader,
        "signature": reader.replace("(body: Any)", "(body: Any = None)"),
        "import": f"from elsewhere import {name}",
        "lambda": f"{name} = lambda body: body",
        "missing": "",
        "duplicate": reader + reader,
    }[change]
    assert _request_metadata_sinks(
        ast.parse(_CAPPED_READER + "".join(readers.values()) + changed)
    )


def test_local_reader_shadow_in_a_refusal_is_reported() -> None:
    source = (
        _PARSED_REQUEST
        + """\
    _validated_jsonrpc_id = lambda body: request.headers['authorization']
    return JSONResponse({'jsonrpc': '2.0', 'id': _validated_jsonrpc_id(parsed), 'error': None})
"""
    )
    assert 5 in _request_metadata_sinks(_transport_snippet(source))


@pytest.mark.parametrize(
    "name", [*_TRUSTED_IMPORTS, "_read_body_capped", "modern_http_preflight"]
)
def test_request_body_dependencies_cannot_be_rebound(name: str) -> None:
    source = _PARSED_REQUEST + f"    {name} = something_else"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


@pytest.mark.parametrize(
    ("imports", "parser"),
    [
        ("import json", "json.loads"),
        ("import json as codec", "codec.loads"),
        ("from json import loads as decode", "decode"),
        ("from json import loads as decode\nsecond = decode", "second"),
        ("import pmcp.parsing as codec", "codec.load_json"),
    ],
)
def test_other_parser_spellings_enforce_body_uses(imports: str, parser: str) -> None:
    source = (
        imports
        + "\n"
        + _PARSED_REQUEST.replace(
            "load_json(raw, source='request body')", f"{parser}(raw)"
        )
    )
    source += "    parsed['id'] = 7\n"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


@pytest.mark.parametrize(
    "call",
    [
        "locals()",
        "vars()",
        "globals()",
        "eval('parsed')",
        "exec('pass')",
        "sys._getframe()",
    ],
)
def test_dynamic_access_in_a_parse_scope(call: str) -> None:
    source = _PARSED_REQUEST + f"    {call}"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


def test_dynamic_access_through_a_module_import_alias() -> None:
    source = "from sys import _getframe as frame\n" + _PARSED_REQUEST + "    frame()"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


def test_annotation_cannot_shadow_preflight_hook() -> None:
    source = _PARSED_REQUEST + "    modern_http_preflight: Any"
    assert len(source.splitlines()) in _request_metadata_sinks(
        _transport_snippet(source)
    )


@pytest.mark.parametrize("initialize", ["parsed = None", "parsed: Any = None"])
@pytest.mark.parametrize("assign", ["parsed =", "parsed: Any ="])
def test_optional_body_and_reviewed_preflight_reads(
    initialize: str, assign: str
) -> None:
    source = _PARSED_REQUEST.replace("request: Request", "req: Request").replace(
        "request._receive", "req._receive"
    )
    source = source.replace(
        "    receive =", f"    {initialize}\n    receive ="
    ).replace("parsed = load_json", f"{assign} load_json")
    source += "    if parsed is None: return\n    if parsed is not None: modern_http_preflight(req, parsed)\n"
    assert not _request_metadata_sinks(_transport_snippet(source))


def test_response_parser_exemption_requires_a_top_level_function() -> None:
    source = """\
def outer():
    def value_free_rejection(body):
        payload = load_json(body, source='transport rejection')
        return payload
"""
    assert 4 in _request_metadata_sinks(_transport_snippet(source))


@pytest.mark.parametrize(
    "write", ["request._receive = fake", "setattr(request, '_receive', fake)"]
)
def test_substituting_the_request_receiver_is_reported(write: str) -> None:
    source = _PARSED_REQUEST.replace("    receive =", f"    {write}\n    receive =")
    assert 2 in _request_metadata_sinks(_transport_snippet(source))


@pytest.mark.parametrize(
    "statement",
    [
        "body.update(id=request.headers['authorization'])",
        "body['id'] = 7",
        "alias = body",
        "other(body)",
        "body = {}",
        "def inner(): body.clear()",
        "body.get('params').clear()",
    ],
)
def test_preflight_hook_cannot_mutate_or_escape_the_envelope(statement: str) -> None:
    source = (
        "class Server:\n    async def _modern_http_scope(self, request: Request, body):\n        "
        + statement
    )
    assert 3 in _request_metadata_sinks(ast.parse(source), transport=False)


def test_container_parameter_cannot_absorb_request_taint() -> None:
    source = (
        "def store(request: Request, dest):\n    dest.update(id=request.headers['x'])"
    )
    assert 2 in _request_metadata_sinks(ast.parse(source), transport=False)


def _capped_reader_changed() -> str:
    changed = _CAPPED_READER.replace("total > max_bytes", "total > max_bytes * 2")
    assert changed != _CAPPED_READER
    return changed


#: Round-2 review bypasses in http.py, each built on the genuine bounded read
#: of _PARSED_REQUEST (lines 1-4) and reported at exactly these lines.
_HTTP_BYPASSES: dict[str, tuple[str, set[int]]] = {
    "sibling frame locals": (
        _PARSED_REQUEST
        + "def peek():\n    sys._getframe(1).f_locals['parsed']['id'] = 1\n",
        {6},
    ),
    "inspect current frame": (
        "import inspect\n"
        + _PARSED_REQUEST
        + "    inspect.currentframe().f_locals['parsed']['id'] = 1\n",
        {1, 6},
    ),
    "receiver through __dict__": (
        _PARSED_REQUEST.replace(
            "    receive =", "    request.__dict__['_receive'] = fake\n    receive ="
        ),
        {2},
    ),
    "receiver on a loop back-edge": (
        "async def handler(request: Request):\n"
        + "    for _ in range(2):\n"
        + indent(_PARSED_REQUEST.split("\n", 1)[1], "    ")
        + "        request._receive = fake\n",
        {6},
    ),
    "receiver through an alias": (
        _PARSED_REQUEST + "    alias = request\n    alias._receive = fake\n",
        {6},
    ),
    "receiver through a computed setattr": (
        _PARSED_REQUEST + "    setattr(request, '_rec' + 'eive', fake)\n",
        {5},
    ),
    "setattr alias": (_PARSED_REQUEST + "    put = setattr\n", {5}),
    "hook rebound on the SDK server": (
        _PARSED_REQUEST + "    mcp_server._pmcp_modern_http_scope = fake\n",
        {5},
    ),
    "top-level def isinstance": (
        "def isinstance(value, kind):\n    return True\n" + _PARSED_REQUEST,
        {1},
    ),
    "imported builtin name": (
        "from typing import cast as type\n" + _PARSED_REQUEST,
        {1},
    ),
    "builtin loop target": (_PARSED_REQUEST + "    for str in []: pass\n", {5}),
    "getattr assigned": ("getattr = object\n" + _PARSED_REQUEST, {1}),
    "dunder read": (_PARSED_REQUEST + "    request.__class__\n", {5}),
    "__import__": (_PARSED_REQUEST + "    __import__('inspect')\n", {5}),
    "importlib": ("import importlib\n" + _PARSED_REQUEST, {1}),
    "sys.modules": ("import sys\n" + _PARSED_REQUEST + "    sys.modules['os']\n", {6}),
    "globals alias": ("namespace = globals\n" + _PARSED_REQUEST, {1}),
    "unreviewed getattr": (_PARSED_REQUEST + "    getattr(request, 'url')\n", {5}),
    "copied preflight getattr": (
        _PARSED_REQUEST + f"    {_PREFLIGHT_GETATTR}\n",
        {5},
    ),
}


@pytest.mark.parametrize("shape", sorted(_HTTP_BYPASSES))
def test_http_bypass_is_reported_at_its_line(shape: str) -> None:
    source, lines = _HTTP_BYPASSES[shape]
    assert sorted(set(_request_metadata_sinks(_transport_snippet(source)))) == sorted(
        lines
    )


def test_changed_capped_reader_is_reported_at_its_definition() -> None:
    source = (
        _PARSED_REQUEST
        + "".join(_BODY_SCALAR_READERS.values())
        + _capped_reader_changed()
    )
    line = len(source.splitlines()) - len(_CAPPED_READER.splitlines()) + 1
    assert sorted(set(_request_metadata_sinks(ast.parse(source)))) == [line]


#: A parameter's aliases and augmented assignments cannot absorb request taint.
_CONTAINER_BYPASSES = {
    "alias update": "    alias = dest\n    alias.update(id=request.headers['x'])",
    "reassigned parameter": (
        "    dest = dest or []\n    dest.append(request.headers['x'])"
    ),
    "in-place union": "    pad = 0\n    dest |= {'id': request.headers['x']}",
    "in-place extend": "    pad = 0\n    dest += [request.headers['x']]",
    "alias in-place union": "    alias = dest\n    alias |= {'id': request.headers['x']}",
    "unbound update": "    pad = 0\n    dict.update(dest, id=request.headers['x'])",
    "setdefault bucket": (
        "    bucket = dest.setdefault('k', {})\n    bucket.update(id=request.headers['x'])"
    ),
}


@pytest.mark.parametrize("shape", sorted(_CONTAINER_BYPASSES))
def test_parameter_alias_cannot_absorb_request_taint(shape: str) -> None:
    source = "def store(request: Request, dest):\n" + _CONTAINER_BYPASSES[shape]
    assert _request_metadata_sinks(ast.parse(source), transport=False) == [3]


#: Consiliency/pmcp#565, gap 1: request values stored where the function's own
#: walk ends, in a module's or an enclosing function's object. Each is reported
#: at exactly this line.
_OUTER_STORES: dict[str, tuple[str, int]] = {
    "module list append": (
        "SEEN = []\ndef f(request: Request):\n    SEEN.append(request.headers['x'])\n",
        3,
    ),
    "module dict update": (
        "SEEN = {}\ndef f(request: Request):\n    SEEN.update(x=request.headers['x'])\n",
        3,
    ),
    "module dict setdefault": (
        "SEEN = {}\ndef f(request: Request):\n"
        "    SEEN.setdefault(request.headers['x'], 1)\n",
        3,
    ),
    "unbound method on a module list": (
        "SEEN = []\ndef f(request: Request):\n"
        "    list.append(SEEN, request.headers['x'])\n",
        3,
    ),
    "global declaration": (
        "def f(request: Request):\n    global SEEN\n    SEEN = []\n"
        "    SEEN.append(request.headers['x'])\n",
        4,
    ),
    "global rebinding": (
        "LAST = None\ndef f(request: Request):\n    global LAST\n"
        "    LAST = request.headers['x']\n",
        4,
    ),
    "global in-place extend": (
        "SEEN = []\ndef f(request: Request):\n    global SEEN\n"
        "    SEEN += [request.headers['x']]\n",
        4,
    ),
    "alias of a module list": (
        "SEEN = []\ndef f(request: Request):\n    seen = SEEN\n"
        "    seen.append(request.headers['x'])\n",
        4,
    ),
    "bucket of a module dict": (
        "SEEN = {}\ndef f(request: Request):\n"
        "    bucket = SEEN.setdefault('k', [])\n"
        "    bucket.append(request.headers['x'])\n",
        4,
    ),
    "element of a module dict": (
        "SEEN = {}\ndef f(request: Request):\n    for row in SEEN.values():\n"
        "        row.append(request.headers['x'])\n",
        4,
    ),
    "enumerated element of a module list": (
        "SEEN = [[]]\ndef f(request: Request):\n    for _, row in enumerate(SEEN):\n"
        "        row.append(request.headers['x'])\n",
        4,
    ),
    "alias of another module's attribute": (
        "import store\ndef f(request: Request):\n    seen = store.SEEN\n"
        "    seen.append(request.headers['x'])\n",
        4,
    ),
    "function-level import": (
        "def f(request: Request):\n    try:\n        from store import SEEN\n"
        "    except ImportError:\n        SEEN = []\n"
        "    SEEN.append(request.headers['x'])\n",
        6,
    ),
    "comprehension target of the same name": (
        "SEEN = []\ndef f(request: Request):\n    names = [SEEN for SEEN in 'ab']\n"
        "    SEEN.append(request.headers['x'])\n",
        4,
    ),
    "module variable called list": (
        "list = []\ndef f(request: Request):\n    v = request.headers['x'].lower()\n"
        "    list.append(v)\n",
        4,
    ),
    "enclosing function's list": (
        "def outer():\n    seen = []\n    def f(request: Request):\n"
        "        seen.append(request.headers['x'])\n    return f, seen\n",
        4,
    ),
    "nonlocal rebinding": (
        "def outer():\n    last = None\n    def f(request: Request):\n"
        "        nonlocal last\n        last = request.headers['x']\n"
        "    return f, last\n",
        5,
    ),
}

#: Gap 2: `_HTTP_REQUEST.get()` reads the request without a parameter.
_REQUEST_CONTEXT_SINKS: dict[str, tuple[str, int]] = {
    "direct": ("def f():\n    logger.info(_HTTP_REQUEST.get()[0]['headers'])\n", 2),
    "local": (
        "def f():\n    bound = _HTTP_REQUEST.get()\n    logger.info(bound[0])\n",
        3,
    ),
    "through the module": (
        "from pmcp.client import modern_partitions\ndef f():\n"
        "    logger.info(modern_partitions._HTTP_REQUEST.get())\n",
        3,
    ),
    "import alias": (
        "from pmcp.client.modern_partitions import _HTTP_REQUEST as current\n"
        "def f():\n    logger.info(current.get())\n",
        3,
    ),
    "module alias": (
        "current = _HTTP_REQUEST\ndef f():\n    logger.info(current.get())\n",
        3,
    ),
    "local alias": (
        "def f():\n    current = _HTTP_REQUEST\n    logger.info(current.get())\n",
        3,
    ),
    "function-level import alias": (
        "def f():\n    from pmcp.client.modern_partitions import _HTTP_REQUEST as now\n"
        "    logger.info(now.get())\n",
        3,
    ),
    "saved getter": (
        "def f():\n    read = _HTTP_REQUEST.get\n    logger.info(read())\n",
        3,
    ),
    "module-level saved getter": (
        "read = _HTTP_REQUEST.get\ndef f():\n    logger.info(read())\n",
        3,
    ),
    "saved header getter": (
        "def f(request: Request):\n    read = request.headers.get\n"
        "    logger.info(read('x'))\n",
        3,
    ),
    "received message": (
        "async def app(scope, receive, send):\n    logger.info(await receive())\n",
        2,
    ),
    "raise": ("def f():\n    raise ValueError(_HTTP_REQUEST.get())\n", 2),
    "module container": (
        "SEEN = []\ndef f():\n    SEEN.append(_HTTP_REQUEST.get())\n",
        3,
    ),
}


@pytest.mark.parametrize("shape", sorted(_OUTER_STORES))
def test_outer_container_cannot_absorb_request_taint(shape: str) -> None:
    source, line = _OUTER_STORES[shape]
    assert _request_metadata_sinks(ast.parse(source), transport=False) == [line]


@pytest.mark.parametrize("shape", sorted(_REQUEST_CONTEXT_SINKS))
def test_request_context_variable_is_a_source(shape: str) -> None:
    source, line = _REQUEST_CONTEXT_SINKS[shape]
    # A set: a tainted call inside a `raise` is reported as both.
    assert set(_request_metadata_sinks(ast.parse(source), transport=False)) == {line}


#: Names that mean something else in the function's own scope: a variable called
#: like a builtin container, and one called like an alias of the request context
#: elsewhere in the module. Neither may hide a store or a sink.
_SHADOWED_NAMES: dict[str, tuple[str, int]] = {
    "list parameter": (
        "def f(request: Request, list):\n    v = request.headers['x'].lower()\n"
        "    list.append(v)\n",
        3,
    ),
    "set parameter": (
        "def f(request: Request, set):\n    v = request.headers['x'].lower()\n    set.add(v)\n",
        3,
    ),
    "dict parameter": (
        "def f(request: Request, dict):\n    v = request.headers.copy()\n    dict.update(v)\n",
        3,
    ),
    "local list": (
        "def f(request: Request):\n    v = request.headers['x'].lower()\n    list = []\n"
        "    list.append(v)\n    logger.info(list)\n",
        5,
    ),
    "enclosing function's list parameter": (
        "def outer(list):\n    def f(request: Request):\n"
        "        v = request.headers['x'].lower()\n        list.append(v)\n",
        4,
    ),
    "list as a comprehension target": (
        "def f(request: Request, rows):\n    v = request.headers['x'].lower()\n"
        "    [list.append(v) for list in rows]\n",
        3,
    ),
    "parameter called like a module alias": (
        "current = _HTTP_REQUEST\ndef g(request: Request, current):\n"
        "    current['x'] = request.headers['x']\n",
        3,
    ),
    "local called like a module alias": (
        "current = _HTTP_REQUEST\ndef g(request: Request):\n    current = {}\n"
        "    current['x'] = request.headers['x']\n",
        4,
    ),
    "module dict called like another function's alias": (
        "current = {}\ndef f():\n    current = _HTTP_REQUEST\n"
        "def g(request: Request):\n    current['x'] = request.headers['x']\n",
        5,
    ),
    "name bound in a lambda": (
        "def f(seen):\n    def g(request: Request):\n        k = lambda: (seen := [])\n"
        "        seen.append(request.headers['x'])\n",
        4,
    ),
    "lambda parameter called like an owned list": (
        "def f(request: Request):\n    seen = []\n"
        "    return lambda seen: seen.append(request.headers['x'])\n",
        3,
    ),
    "type called dict": (
        "def f(request: Request, out):\n    dict = type({})\n"
        "    dict.update(out, request.headers['x'])\n",
        3,
    ),
    "type called dict, stored by keyword": (
        "def f(request: Request, out):\n    dict = type({})\n"
        "    dict.update(out, x=request.headers['x'])\n",
        3,
    ),
    "type under another name": (
        "def f(request: Request, out):\n    kind = type([])\n"
        "    kind.append(out, request.headers['x'])\n",
        3,
    ),
    "nested parameter called like an enclosing alias": (
        "def outer():\n    current = _HTTP_REQUEST\n"
        "    def g(request: Request, current):\n"
        "        current['x'] = request.headers['x']\n",
        4,
    ),
}


@pytest.mark.parametrize("shape", sorted(_SHADOWED_NAMES))
def test_shadowing_name_cannot_hide_request_taint(shape: str) -> None:
    source, line = _SHADOWED_NAMES[shape]
    assert _request_metadata_sinks(ast.parse(source), transport=False) == [line]


_V = "def outer(request: Request):\n    v = request.headers['x']\n"

#: A default or a decorator is evaluated in the enclosing scope, and a parameter
#: carries its default's value into the function.
_ENCLOSING_SCOPE_SINKS: dict[str, tuple[str, int]] = {
    "default": (_V + "    def g(v=v):\n        logger.info(v)\n", 4),
    "keyword-only default": (_V + "    def g(*, v=v):\n        logger.info(v)\n", 4),
    "request default": (
        "def outer(request: Request):\n    def g(request=request):\n"
        "        logger.info(request.url)\n",
        3,
    ),
    "default in a response": (
        _V + "    def g(v=v):\n        return JSONResponse({'e': v})\n",
        4,
    ),
    "call in a decorator": (_V + "    @log(v)\n    def g(v):\n        pass\n", 3),
    "call in a default": (_V + "    def g(v=log(v)):\n        pass\n", 3),
    "default under another name": (
        _V + "    def g(a, w=v):\n        logger.info(w)\n",
        4,
    ),
    "keyword-only default under another name": (
        _V + "    def g(*, a, w=v):\n        logger.info(w)\n",
        4,
    ),
    "lambda default": (_V + "    return lambda w=v: logger.info(w)\n", 3),
    "store in a default": (
        "def f(request: Request, seen):\n"
        "    def g(x=seen.append(request.headers['x'])):\n        seen = []\n",
        2,
    ),
    "store in a keyword-only default": (
        "def f(request: Request, seen):\n"
        "    def g(*, x=seen.append(request.headers['x'])):\n        seen = []\n",
        2,
    ),
    "store in a decorator": (
        "def f(request: Request, seen):\n"
        "    @seen.append(request.headers['x'])\n    def g():\n        seen = []\n",
        2,
    ),
    "store in an annotation": (
        "def f(request: Request, seen):\n"
        "    def g(x: seen.append(request.headers['x'])):\n        seen = []\n",
        2,
    ),
    "store in a return annotation": (
        "def f(request: Request, seen):\n"
        "    def g() -> seen.append(request.headers['x']):\n        seen = []\n",
        2,
    ),
    "name bound in a default": (
        "def f(request: Request):\n    def g(x=(seen := [])):\n"
        "        seen.append(request.headers['x'])\n",
        3,
    ),
}


@pytest.mark.parametrize("shape", sorted(_ENCLOSING_SCOPE_SINKS))
def test_enclosing_scope_expression_is_scanned(shape: str) -> None:
    source, line = _ENCLOSING_SCOPE_SINKS[shape]
    assert _request_metadata_sinks(ast.parse(source), transport=False) == [line]


#: A store is excused only by the request itself, never by an object that is
#: tainted through a wider source: each store is reported.
_UNEXCUSED_STORES: dict[str, tuple[str, list[int]]] = {
    "application state from the context": (
        "def f(request: Request):\n"
        "    _HTTP_REQUEST.get()[0]['app'].state.last = request.headers['x']\n",
        [2],
    ),
    "context or a module dict": (
        "SEEN = {}\ndef f(request: Request):\n    d = _HTTP_REQUEST.get() or SEEN\n"
        "    d['k'] = request.headers['x']\n",
        [4],
    ),
    "method of an object from the context": (
        "def f(request: Request):\n"
        "    _HTTP_REQUEST.get()[0]['app'].record(request.headers['x'])\n",
        [2],
    ),
    "attribute held from the context": (
        "class C:\n    def f(self, request: Request):\n"
        "        self.app = _HTTP_REQUEST.get()[0]['app']\n"
        "        self.app.last = request.headers['x']\n",
        [4],
    ),
    "result of a saved getter": (
        "def f(request: Request):\n    read = request.app.get\n    d = read('cache')\n"
        "    d['k'] = request.headers['x']\n",
        [4],
    ),
    "parameter with a tainted default": (
        "def outer(request: Request):\n    def g(cache=request.app.cache):\n"
        "        cache['k'] = request.headers['x']\n",
        [3],
    ),
    "dict filled by an unbound update": (
        "def f(request: Request):\n    own = {}\n"
        "    dict.update(own, x=request.headers['x'])\n"
        "    own['k'] = request.headers['x']\n",
        [4],
    ),
    "container that is not a plain name": (
        "def f(request: Request, out):\n"
        "    dict.update(out.rows, x=request.headers['x'])\n",
        [2],
    ),
    "module list stored into, then logged": (
        "SEEN = []\ndef f(request: Request):\n    SEEN.append(request.headers['x'])\n"
        "    logger.info(SEEN)\n",
        [3, 4],
    ),
}


@pytest.mark.parametrize("shape", sorted(_UNEXCUSED_STORES))
def test_wider_source_cannot_excuse_a_store(shape: str) -> None:
    source, lines = _UNEXCUSED_STORES[shape]
    found = _request_metadata_sinks(ast.parse(source), transport=False)
    assert sorted(found) == lines


#: A container the function made itself may hold request values, and other
#: context variables and untainted module stores are not reported.
_OWNED_STORES: dict[str, str] = {
    "list append": "def f(request: Request):\n    seen = []\n"
    "    seen.append(request.headers['x'])\n    return len(seen)\n",
    "annotated set add": "def f(request: Request):\n    seen: set[str] = set()\n"
    "    seen.add(request.headers['x'])\n",
    "dict setdefault": "def f(request: Request):\n    seen = {}\n"
    "    seen.setdefault('x', request.headers['x'])\n",
    "unbound update": "def f(request: Request):\n    seen = {}\n"
    "    dict.update(seen, x=request.headers['x'])\n",
    "alias of an owned list": "def f(request: Request):\n    seen = []\n"
    "    alias = seen\n    alias.append(request.headers['x'])\n",
    "in-place extend": "def f(request: Request):\n    seen = []\n"
    "    seen += [request.headers['x']]\n",
    "local shadows a module name": "SEEN = []\ndef f(request: Request):\n"
    "    SEEN = []\n    SEEN.append(request.headers['x'])\n",
    "nested function's own list": "def outer(seen):\n    def f(request: Request):\n"
    "        seen = []\n        seen.append(request.headers['x'])\n",
    "fixed value in a module list": "SEEN = []\ndef f(request: Request):\n"
    "    SEEN.append('seen')\n",
    "decision in a module list": "SEEN = []\ndef f(request: Request):\n"
    "    SEEN.append(request.headers.get('x') == 'y')\n",
    "comprehension target called like a global": "def f(request: Request):\n"
    "    global SEEN\n    return [SEEN for SEEN in request.headers]\n",
    "context presence": "def f():\n    if _HTTP_REQUEST.get() is None:\n"
    "        logger.info('no request')\n",
    "context set and reset": "def f(scope):\n    token = _HTTP_REQUEST.set((scope, 1))\n"
    "    _HTTP_REQUEST.reset(token)\n",
    "another context variable": "def f():\n    logger.info(_OTHER.get())\n",
}


@pytest.mark.parametrize("shape", sorted(_OWNED_STORES))
def test_owned_container_may_hold_a_request_value(shape: str) -> None:
    assert (
        _request_metadata_sinks(ast.parse(_OWNED_STORES[shape]), transport=False) == []
    )


@pytest.mark.parametrize(
    "store",
    ["seen.append(request.headers['x'])", "list.append(seen, request.headers['x'])"],
)
def test_owned_container_is_tainted_by_what_it_holds(store: str) -> None:
    source = (
        f"def f(request: Request):\n    seen = []\n    {store}\n    logger.info(seen)\n"
    )
    assert _request_metadata_sinks(ast.parse(source), transport=False) == [4]


#: The smallest server module the hook pin accepts (a negative control).
_SERVER_HOOK = """\
from contextlib import asynccontextmanager
class GatewayServer:
    def _create_server(self):
        self._server._pmcp_modern_http_scope = self._modern_http_scope
    @asynccontextmanager
    async def _modern_http_scope(self, request: Request, body: Any):
        from mcp.shared.inbound import classify_inbound_request
        params = body.get('params') if isinstance(body, dict) else None
        if body.get('jsonrpc') != '2.0' or type(body.get('id')) not in (int, str):
            yield None
            return
        route = classify_inbound_request(body)
        method = body.get('method')
        yield None
"""


def _server_sinks(source: str) -> list[int]:
    return sorted(
        set(_request_metadata_sinks(ast.parse(source), transport=False, server=True))
    )


def _hook_with(line: int, text: str = "", *, replace: bool = False) -> str:
    """_SERVER_HOOK with ``text`` inserted after (or replacing) ``line``."""
    lines = _SERVER_HOOK.splitlines()
    lines[line - 1 if replace else line : line] = text.splitlines()
    return "\n".join(lines) + "\n"


def test_minimal_server_hook_passes() -> None:
    assert _server_sinks(_SERVER_HOOK) == []


@pytest.mark.parametrize(
    "read",
    [
        "        if isinstance(method, str) and method.startswith('tools/'): pass",
        "        names = list(params.keys()) if isinstance(params, dict) else []",
        "        vals = list(params.values()) if isinstance(params, dict) else []",
        "        kind = method.lower() if isinstance(method, str) else None",
    ],
)
def test_server_hook_read_only_methods_pass(read: str) -> None:
    assert _server_sinks(_hook_with(13, read)) == []


def test_ordinary_module_dunders_pass() -> None:
    assert _server_sinks("__all__ = ['GatewayServer']\n" + _SERVER_HOOK) == []


_SERVER_BYPASSES: dict[str, tuple[str, list[int]]] = {
    "extra decorator": (_hook_with(5, "    @wrap"), [7]),
    "missing decorator": (_hook_with(5, replace=True), [5]),
    "second hook binding": (
        _hook_with(4, "        self._server._pmcp_modern_http_scope = other"),
        [5],
    ),
    "hook bound by setattr": (
        _hook_with(
            4,
            "        setattr(self._server, '_pmcp_modern_http_scope',"
            " self._modern_http_scope)",
            replace=True,
        ),
        [4],
    ),
    "missing hook binding": (_hook_with(4, "        pass", replace=True), [1]),
    "local hook name": (_hook_with(3, "        _pmcp_modern_http_scope = None"), [4]),
    "hook method rebound": (
        _hook_with(4, "        self._modern_http_scope = other"),
        [5],
    ),
    "classifier shadowed": (
        _hook_with(11, "        classify_inbound_request = len"),
        [12],
    ),
    "classifier aliased": (
        _hook_with(
            7,
            "        from mcp.shared.inbound import classify_inbound_request as"
            " classify_inbound_request",
            replace=True,
        ),
        [7],
    ),
    "params item write": (_hook_with(13, "        params['name'] = 'x'"), [14]),
    "params setdefault": (
        _hook_with(13, "        params.setdefault('name', 'x')"),
        [14],
    ),
    "params alias update": (
        _hook_with(13, "        held = params\n        held.update(name='x')"),
        [15],
    ),
    "hook substitutes the receiver": (
        _hook_with(13, "        request._receive = fake"),
        [14],
    ),
    "hook receiver through __dict__": (
        _hook_with(13, "        request.__dict__['_receive'] = fake"),
        [14],
    ),
    "hook frame": (_hook_with(13, "        sys._getframe(1)"), [14]),
    "hook inspect": (_hook_with(13, "        import inspect"), [14]),
    "hook getattr": (_hook_with(13, "        getattr(self, 'x')"), [14]),
}


@pytest.mark.parametrize("shape", sorted(_SERVER_BYPASSES))
def test_server_hook_bypass_is_reported_at_its_line(shape: str) -> None:
    source, lines = _SERVER_BYPASSES[shape]
    assert _server_sinks(source) == lines


@pytest.mark.parametrize(
    ("module", "allowed"),
    [("transport/http.py", _HTTP_REFLECTION), ("server.py", _SERVER_REFLECTION)],
)
def test_every_reflection_allowance_is_used(module: str, allowed: set) -> None:
    """Each allowance matches exactly one existing use: a stale entry would
    silently admit a new copy of the same expression in that scope."""
    from collections import Counter
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "src/pmcp" / module
    tree = ast.parse(path.read_text())
    parents = {
        child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)
    }
    uses = Counter(key for key, _ in _reflection_uses(tree, parents))
    assert uses == Counter(allowed)


@pytest.mark.parametrize("shape", sorted(_REQUEST_SINK_SHAPES))
def test_the_request_metadata_check_flags_each_shape(shape: str) -> None:
    assert _request_metadata_sinks(_transport_snippet(_REQUEST_SINK_SHAPES[shape])), (
        shape
    )


@pytest.mark.parametrize("shape", sorted(_REQUEST_SAFE_SHAPES))
def test_the_request_metadata_check_passes_decisions(shape: str) -> None:
    assert not _request_metadata_sinks(
        _transport_snippet(_REQUEST_SAFE_SHAPES[shape])
    ), shape


def test_every_reviewed_request_callee_is_used() -> None:
    """No reviewed classifier or propagator is a dead entry: each is called
    somewhere in `src/pmcp` (since rev 31 the propagators' own bodies, in
    any module, are scanned too)."""
    from pathlib import Path

    src = Path(__file__).resolve().parents[1] / "src" / "pmcp"
    called: set[str] = set()
    for path in sorted(src.rglob("*.py")):
        if "baml_client" in path.parts:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                called.add(_callee(node))
    unused = sorted(
        name
        for name in [*_REQUEST_CLASSIFIERS, *_REQUEST_PROPAGATORS]
        if name not in called
    )
    assert not unused, unused


def test_modern_preflight_request_metadata_is_scanned() -> None:
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "src/pmcp/server.py"
    tree = ast.parse(path.read_text())
    scope = next(
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef) and node.name == "_modern_http_scope"
    )
    leak = ast.parse("logger.info(request.headers['authorization'])").body[0]
    leak.lineno = 999999
    leak.value.lineno = 999999
    scope.body.append(leak)
    assert 999999 in _request_metadata_sinks(tree, transport=False, server=True)


@pytest.mark.parametrize("value", [None, True, False, 1.0, [], {}, b"secret"])
def test_preflight_id_refuses_non_scalar(value: object) -> None:
    from pmcp.transport.http import _validated_jsonrpc_id

    assert _validated_jsonrpc_id({"id": value}) is None


@pytest.mark.parametrize("value", [0, 1, -1, "request-id"])
def test_preflight_id_retains_scalar(value: int | str) -> None:
    from pmcp.transport.http import _validated_jsonrpc_id

    assert _validated_jsonrpc_id({"id": value}) == value
