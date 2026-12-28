"""v14 REPAIR R4 (C4): authorization discovery.

Normal resource-server startup publishes protected-resource metadata, and a
client follows challenge -> metadata -> issuer with no hint: the metadata URL
is explicit or derived from the operator's audience under the public-URL rule,
`authorization_servers` holds the validating issuer identity (not a metadata
document URL), and both 401 and 403 challenges carry the configured scopes
without `offline_access`. Every app here is the real `create_http_app`; the
chain tests enter it through `GatewayServer._run_http`, and the issuer is a
local fake Starlette app -- no production provider, no network.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any
from unittest.mock import AsyncMock, patch
from urllib.parse import urlsplit

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.server import Server
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from pmcp.auth import (
    GATEWAY_ROUTE_PATHS,
    AuthMessage,
    ProtectedResourceMetadataURL,
    derive_protected_resource_metadata_url,
    has_dot_segment,
    metadata_url_servable,
    parse_www_authenticate,
    protected_resource_metadata_urls,
    resolve_protected_resource_metadata_url,
)
from pmcp.env_store import PATH_AND_TRUST_ENV_VARS, repository_may_supply
from pmcp.transport.http import create_http_app

ISSUER = "https://issuer.example"
AUDIENCE = "https://pmcp.example/mcp"
JWKS_URL = "https://issuer.example/.well-known/jwks.json"
DERIVED = "https://pmcp.example/.well-known/oauth-protected-resource/mcp"
AS_DOC = "https://issuer.example/.well-known/oauth-authorization-server"
WELL_KNOWN = "/.well-known/oauth-protected-resource"

# The fixed, value-free log lines this packet adds (exact text asserted).
DERIVED_REJECTED_WARNING = (
    "Protected-resource metadata is not advertised: the URL derived from the "
    "resource-server audience is not accepted by the public auth URL rule. Set "
    "--protected-resource-metadata-url to publish metadata."
)
DEPRECATED_AS_METADATA_WARNING = (
    "authorization_server_metadata_url is deprecated: it no longer populates "
    "authorization_servers, which now lists issuer identities "
    "(authorization_server_issuers, or the validating issuer in resource-server "
    "mode)."
)

_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-11-25",
        "capabilities": {},
        "clientInfo": {"name": "discovery-proof", "version": "1.0"},
    },
}
_MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-11-25",
}

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_JWK = {
    **jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key(), as_dict=True),
    "kid": "discovery-key",
}
_JWKS = {"keys": [_JWK]}


def _token(*, scope: str, issuer: str = ISSUER, audience: str = AUDIENCE) -> str:
    now = int(time.time())
    return jwt.encode(
        {
            "iss": issuer,
            "sub": "alice",
            "aud": audience,
            "scope": scope,
            "exp": now + 300,
            "nbf": now - 10,
        },
        _KEY,
        algorithm="RS256",
        headers={"kid": "discovery-key"},
    )


# --- a local fake issuer -----------------------------------------------------


def _fake_issuer(events: list[str], issuer: str = ISSUER) -> Starlette:
    async def as_metadata(request: Request) -> JSONResponse:
        events.append("issuer:as-metadata")
        return JSONResponse(
            {
                "issuer": issuer,
                "jwks_uri": JWKS_URL,
                "token_endpoint": issuer.rstrip("/") + "/token",
                "authorization_endpoint": issuer.rstrip("/") + "/authorize",
            }
        )

    async def jwks(request: Request) -> JSONResponse:
        events.append("issuer:jwks")
        return JSONResponse(_JWKS)

    return Starlette(
        routes=[
            Route(urlsplit(AS_DOC).path, as_metadata, methods=["GET"]),
            Route(urlsplit(JWKS_URL).path, jwks, methods=["GET"]),
        ]
    )


def _jwks_from(issuer_app: Starlette) -> Any:
    """`AsyncJWKS._fetch` served by the fake issuer over an in-process ASGI
    transport: the real key-set cache and token validator run on top."""

    async def fetch(self: Any) -> dict[str, Any]:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=issuer_app), base_url=ISSUER
        ) as client:
            response = await client.get(urlsplit(JWKS_URL).path)
            return dict(response.json())

    return fetch


# --- building the app the way the gateway does --------------------------------


def _gateway(**kwargs: Any) -> Any:
    from pmcp.server import GatewayServer

    return GatewayServer(**kwargs)


def _app_from_run_http(server: Any) -> Starlette:
    """Enter `GatewayServer._run_http` for real and return the ASGI app it
    hands uvicorn; only the singleton lock, downstream initialization and the
    listener are stubbed."""
    import uvicorn

    server._server = Server("discovery-proof")

    async def run() -> Starlette:
        with (
            patch("pmcp.server.acquire_singleton_lock", return_value=True),
            patch.object(server, "initialize", new=AsyncMock()),
            patch.object(server, "shutdown", new=AsyncMock()),
            patch.object(uvicorn, "Config") as config,
            patch.object(uvicorn, "Server") as uvicorn_server,
        ):
            uvicorn_server.return_value.serve = AsyncMock()
            await server._run_http()
        return config.call_args.args[0]

    return asyncio.run(run())


def _app(**overrides: Any) -> Starlette:
    kwargs: dict[str, Any] = {
        "auth_mode": "resource-server",
        "resource_server_issuer": ISSUER,
        "resource_server_jwks_url": JWKS_URL,
        "resource_server_audience": AUDIENCE,
    }
    kwargs.update(overrides)
    return create_http_app(Server("discovery-proof"), **kwargs)


def _challenge(client: TestClient, **headers: str) -> str:
    response = client.post("/mcp", json=_INITIALIZE, headers=headers)
    assert response.status_code == 401
    return response.headers["www-authenticate"]


def _http_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        r.getMessage()
        for r in caplog.records
        if r.name == "pmcp.transport.http" and r.levelno >= logging.WARNING
    ]


# --- V4 ----------------------------------------------------------------------


def test_normal_startup_challenge_metadata_issuer_chain() -> None:
    """Normal startup (no metadata or issuer setting): challenge -> metadata
    -> issuer -> token, followed without hints, in this order."""
    events: list[str] = []
    issuer_app = _fake_issuer(events)
    server = _gateway(
        auth_mode="resource-server",
        resource_server_issuer=ISSUER,
        resource_server_jwks_url=JWKS_URL,
        resource_server_audience=AUDIENCE,
        required_scopes=["pmcp.invoke", "offline_access"],
    )
    app = _app_from_run_http(server)
    with (
        TestClient(app, base_url="https://pmcp.example") as gateway,
        TestClient(issuer_app, base_url=ISSUER) as issuer_client,
        patch("pmcp.transport.http.AsyncJWKS._fetch", new=_jwks_from(issuer_app)),
    ):
        # 1. challenge
        first = gateway.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
        events.append(f"gateway:mcp:{first.status_code}")
        assert first.status_code == 401
        challenge = parse_www_authenticate(first.headers["www-authenticate"])
        assert challenge is not None and challenge.scheme == "Bearer"
        assert challenge.resource_metadata_url == DERIVED
        assert challenge.scope == "pmcp.invoke"
        assert challenge.error is None
        # 2. metadata, at the challenge's literal path
        meta_url = urlsplit(challenge.resource_metadata_url)
        assert (meta_url.scheme, meta_url.netloc) == ("https", "pmcp.example")
        metadata = gateway.get(meta_url.path)
        events.append(f"gateway:metadata:{metadata.status_code}")
        assert metadata.status_code == 200
        body = metadata.json()
        assert body == {
            "resource": AUDIENCE,
            "authorization_servers": [ISSUER],
            "scopes_supported": ["pmcp.invoke"],
        }
        # 3. the issuer, by its identity (RFC 8414 well-known), never a hint
        (issuer,) = body["authorization_servers"]
        as_meta = issuer_client.get(urlsplit(AS_DOC).path)
        assert as_meta.status_code == 200
        assert as_meta.json()["issuer"] == issuer
        # 4. a token from that issuer is accepted (key set from the issuer)
        token = _token(scope="pmcp.invoke offline_access")
        ok = gateway.post(
            "/mcp",
            json=_INITIALIZE,
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {token}"},
        )
        events.append(f"gateway:mcp:{ok.status_code}")
        assert ok.status_code == 200
    assert events == [
        "gateway:mcp:401",
        "gateway:metadata:200",
        "issuer:as-metadata",
        "issuer:jwks",
        "gateway:mcp:200",
    ]


def test_issuer_exact_match_and_trailing_slash() -> None:
    slash = "https://issuer.example/"
    # The default advertises the validating issuer exactly, slash preserved.
    for explicit in (None, [slash], [slash, slash]):
        client = TestClient(
            _app(resource_server_issuer=slash, authorization_server_issuers=explicit)
        )
        assert client.get(WELL_KNOWN + "/mcp").json()["authorization_servers"] == [
            slash
        ]
    client = TestClient(_app(authorization_server_issuers=[ISSUER]))
    assert client.get(WELL_KNOWN + "/mcp").json()["authorization_servers"] == [ISSUER]
    # No normalization: the slash form, host case and default port all differ.
    for advertised, validating in (
        (ISSUER, slash),
        (slash, ISSUER),
        ("https://ISSUER.example", ISSUER),
        ("https://issuer.example:443", ISSUER),
    ):
        with pytest.raises(ValueError) as raised:
            _app(
                resource_server_issuer=validating,
                authorization_server_issuers=[advertised],
            )
        assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUERS_MISMATCH


@pytest.mark.parametrize(
    "advertised",
    [
        ["https://other.example"],
        [ISSUER, "https://other.example"],
        [],
    ],
    ids=["other", "superset", "empty"],
)
def test_startup_rejects_advertised_validator_disagreement(
    advertised: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # create_http_app
    with pytest.raises(ValueError) as raised:
        _app(authorization_server_issuers=advertised)
    assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUERS_MISMATCH
    # GatewayServer._run_http
    server = _gateway(
        auth_mode="resource-server",
        resource_server_issuer=ISSUER,
        resource_server_jwks_url=JWKS_URL,
        resource_server_audience=AUDIENCE,
        authorization_server_issuers=advertised,
    )
    with pytest.raises(ValueError, match="advertised authorization server issuers"):
        _app_from_run_http(server)
    # CLI and environment refuse before anything starts
    flags = [
        a for issuer in advertised for a in ("--authorization-server-issuer", issuer)
    ]
    for argv, env in (
        (flags, {}),
        ([], {"PMCP_AUTHORIZATION_SERVER_ISSUERS": json.dumps(advertised)}),
    ):
        if not argv and not env:
            continue
        with pytest.raises(SystemExit) as exited:
            _run_cli(monkeypatch, [*_CLI_RS, *argv], env=env)
        assert exited.value.code == 1
        err = capsys.readouterr().err
        assert err == f"error: {AuthMessage.AUTHORIZATION_SERVER_ISSUERS_MISMATCH}\n"
    # Outside resource-server mode there is no validating issuer to disagree
    # with: an explicit list is advertised as configured.
    if advertised:
        client = TestClient(
            create_http_app(
                Server("discovery-proof"),
                auth_mode="none",
                protected_resource_metadata_url="https://pmcp.example" + WELL_KNOWN,
                authorization_server_issuers=advertised,
            )
        )
        assert client.get(WELL_KNOWN).json()["authorization_servers"] == list(
            dict.fromkeys(advertised)
        )


@pytest.mark.parametrize(
    "issuer",
    [
        "issuer.example",
        "urn:example:issuer",
        "ftp://issuer.example",
        "https://issuer.example/?tenant=a",
        "https://issuer.example/#frag",
        "https://user@issuer.example",
        "https://issuer.example/a b",
        "https://issuer.example:bad",
    ],
)
def test_issuer_identities_must_be_urls(issuer: str) -> None:
    """URL syntax is validated, for an explicit list and for the validating
    issuer it defaults to; the strings themselves are never rewritten."""
    for kwargs in (
        {"authorization_server_issuers": [issuer], "resource_server_issuer": issuer},
        {"resource_server_issuer": issuer},
    ):
        with pytest.raises(ValueError) as raised:
            _app(**kwargs)
        assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUER_INVALID
    with pytest.raises(ValueError) as raised:
        create_http_app(
            Server("x"),
            protected_resource_metadata_url="https://pmcp.example" + WELL_KNOWN,
            authorization_server_issuers=[issuer],
        )
    assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUER_INVALID


def test_deprecated_metadata_parameter_mapping(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    meta = "https://pmcp.example" + WELL_KNOWN
    # Outside resource-server mode: the deprecated document URL no longer
    # becomes authorization_servers; nothing is guessed from it.
    client = TestClient(
        create_http_app(
            Server("x"),
            protected_resource_metadata_url=meta,
            authorization_server_metadata_url=AS_DOC,
        )
    )
    body = client.get(WELL_KNOWN).json()
    assert "authorization_servers" not in body
    assert AS_DOC not in json.dumps(body) and ISSUER not in json.dumps(body)
    assert _http_warnings(caplog) == [DEPRECATED_AS_METADATA_WARNING]
    caplog.clear()
    # ...an explicit issuer list is what advertises there.
    client = TestClient(
        create_http_app(
            Server("x"),
            protected_resource_metadata_url=meta,
            authorization_server_metadata_url=AS_DOC,
            authorization_server_issuers=[ISSUER],
        )
    )
    assert client.get(WELL_KNOWN).json()["authorization_servers"] == [ISSUER]
    caplog.clear()
    # Resource-server mode: the validating issuer, never the document URL.
    client = TestClient(_app(authorization_server_metadata_url=AS_DOC))
    assert client.get(WELL_KNOWN + "/mcp").json()["authorization_servers"] == [ISSUER]
    assert _http_warnings(caplog) == [DEPRECATED_AS_METADATA_WARNING]
    assert AS_DOC not in caplog.text
    # Without the deprecated parameter: no warning.
    caplog.clear()
    _app()
    assert _http_warnings(caplog) == []


def test_401_403_scopes_exclude_offline_access() -> None:
    required = ["pmcp.read", "offline_access", "pmcp.write"]
    with (
        TestClient(_app(required_scopes=required)) as client,
        patch(
            "pmcp.transport.http.AsyncJWKS._fetch", new=AsyncMock(return_value=_JWKS)
        ),
    ):
        missing = client.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
        assert missing.status_code == 401
        parsed = parse_www_authenticate(missing.headers["www-authenticate"])
        assert parsed is not None
        assert parsed.resource_metadata_url == DERIVED
        assert parsed.scope == "pmcp.read pmcp.write"
        # insufficient scope: 403 with the same configured scopes
        for granted in ("pmcp.read", "pmcp.read pmcp.write"):
            response = client.post(
                "/mcp",
                json=_INITIALIZE,
                headers={
                    **_MCP_HEADERS,
                    "Authorization": f"Bearer {_token(scope=granted)}",
                },
            )
            # Still refused without offline_access: the requirement holds,
            # only the advertisement omits it.
            assert response.status_code == 403, granted
            parsed = parse_www_authenticate(response.headers["www-authenticate"])
            assert parsed is not None
            assert parsed.error == "insufficient_scope"
            assert parsed.scope == "pmcp.read pmcp.write"
            assert parsed.resource_metadata_url == DERIVED
            assert "offline_access" not in response.headers["www-authenticate"]
        full = client.post(
            "/mcp",
            json=_INITIALIZE,
            headers={
                **_MCP_HEADERS,
                "Authorization": "Bearer "
                + _token(scope="pmcp.read pmcp.write offline_access"),
            },
        )
        assert full.status_code == 200
        assert client.get(WELL_KNOWN + "/mcp").json()["scopes_supported"] == [
            "pmcp.read",
            "pmcp.write",
        ]
    # Explicitly declared scopes are advertised too, without offline_access.
    declared = TestClient(_app(declared_scopes=["a", "offline_access"]))
    assert declared.get(WELL_KNOWN + "/mcp").json()["scopes_supported"] == ["a"]
    # Only offline_access configured: no scope parameter, no scopes_supported.
    only = TestClient(_app(required_scopes=["offline_access"]))
    header = _challenge(only)
    assert "scope=" not in header
    assert "scopes_supported" not in only.get(WELL_KNOWN + "/mcp").json()


def test_downstream_discovery_path_first() -> None:
    root = "https://mcp.example" + WELL_KNOWN
    assert protected_resource_metadata_urls("https://mcp.example/v1/mcp") == [
        root + "/v1/mcp",
        root,
    ]
    for no_path in ("https://mcp.example", "https://mcp.example/"):
        assert protected_resource_metadata_urls(no_path) == [root]


def test_forged_host_cannot_change_metadata() -> None:
    client = TestClient(_app(), base_url="https://pmcp.example")
    baseline_challenge = _challenge(client)
    baseline_meta = client.get(WELL_KNOWN + "/mcp").json()
    forged = {
        "Host": "evil.example",
        "X-Forwarded-Host": "evil.example",
        "X-Forwarded-Proto": "http",
        "X-Forwarded-Prefix": "/evil",
        "Forwarded": 'host=evil.example;proto=http;for="[2001:db8::1]"',
    }
    for base in ("https://pmcp.example", "http://evil.example:8080"):
        forged_client = TestClient(_app(), base_url=base)
        challenge = _challenge(forged_client, **forged)
        metadata = forged_client.get(WELL_KNOWN + "/mcp", headers=forged)
        assert challenge == baseline_challenge
        assert metadata.json() == baseline_meta
        assert "evil" not in challenge and "evil" not in metadata.text
    assert parse_www_authenticate(baseline_challenge).resource_metadata_url == DERIVED  # type: ignore[union-attr]


# --- CLI -> constructor -> app -------------------------------------------------

_CLI_RS = [
    "--auth-mode",
    "resource-server",
    "--oauth-issuer",
    ISSUER,
    "--oauth-jwks-url",
    JWKS_URL,
    "--oauth-audience",
    AUDIENCE,
]
_CLI_ENV = (
    "PMCP_TRANSPORT",
    "PMCP_AUTH_MODE",
    "PMCP_OAUTH_ISSUER",
    "PMCP_OAUTH_JWKS_URL",
    "PMCP_OAUTH_AUDIENCE",
    "PMCP_REQUIRED_SCOPES",
    "PMCP_PROTECTED_RESOURCE_METADATA_URL",
    "PMCP_AUTHORIZATION_SERVER_ISSUERS",
)


def _run_cli(
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    *,
    env: dict[str, str] | None = None,
    transport: str = "http",
) -> Any:
    from pmcp.cli import parse_args, run_server

    for name in _CLI_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr("sys.argv", ["pmcp", "--transport", transport, *argv])
    args = parse_args()
    # `run_server` sets up logging before it checks the settings. Undo that, so
    # later requests are not logged to the stderr that a test compares.
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        with patch("pmcp.server.GatewayServer") as gs:
            gs.return_value.run = AsyncMock()
            asyncio.run(run_server(args))
    finally:
        root.setLevel(level)
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
    return gs


def test_cli_constructor_app_metadata_wiring(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    explicit = "https://pub.example/tenant" + WELL_KNOWN
    slash = ISSUER + "/"
    # Defaults: unset, so the app derives and defaults.
    gs = _run_cli(monkeypatch, _CLI_RS)
    kwargs = gs.call_args.kwargs
    assert kwargs["protected_resource_metadata_url"] is None
    assert kwargs["authorization_server_issuers"] is None
    # Flags.
    gs = _run_cli(
        monkeypatch,
        [
            *_CLI_RS,
            "--protected-resource-metadata-url",
            explicit,
            "--authorization-server-issuer",
            ISSUER,
        ],
    )
    assert gs.call_args.kwargs["protected_resource_metadata_url"] == explicit
    assert gs.call_args.kwargs["authorization_server_issuers"] == [ISSUER]
    # Environment (JSON string array), strings kept exactly.
    env = {
        "PMCP_PROTECTED_RESOURCE_METADATA_URL": explicit,
        "PMCP_AUTHORIZATION_SERVER_ISSUERS": json.dumps([ISSUER]),
    }
    gs = _run_cli(monkeypatch, _CLI_RS, env=env)
    assert gs.call_args.kwargs["protected_resource_metadata_url"] == explicit
    assert gs.call_args.kwargs["authorization_server_issuers"] == [ISSUER]
    # A flag wins over the environment.
    gs = _run_cli(
        monkeypatch,
        [
            "--auth-mode",
            "resource-server",
            "--oauth-issuer",
            slash,
            "--oauth-jwks-url",
            JWKS_URL,
            "--oauth-audience",
            AUDIENCE,
            "--authorization-server-issuer",
            slash,
        ],
        env=env,
    )
    assert gs.call_args.kwargs["authorization_server_issuers"] == [slash]
    # A malformed environment value refuses to start, value-free.
    for bad in ('"https://issuer.example"', "[1]", "not json", "{}", '["a", 2]'):
        capsys.readouterr()  # drop earlier runs' startup logging
        with pytest.raises(SystemExit) as exited:
            _run_cli(
                monkeypatch, _CLI_RS, env={"PMCP_AUTHORIZATION_SERVER_ISSUERS": bad}
            )
        assert exited.value.code == 1
        err = capsys.readouterr().err
        # Startup logging (for example asyncio's selector line, emitted at
        # DEBUG when an earlier test left the root logger there) may precede
        # the refusal; the refusal itself is the only non-log line.
        refusal = [line for line in err.splitlines() if not line.startswith("[")]
        assert refusal == [
            "error: PMCP_AUTHORIZATION_SERVER_ISSUERS must be a JSON array of "
            "issuer URL strings."
        ]
        assert bad not in err
    # Both names are operator-only gateway settings.
    for name in (
        "PMCP_PROTECTED_RESOURCE_METADATA_URL",
        "PMCP_AUTHORIZATION_SERVER_ISSUERS",
    ):
        assert name in PATH_AND_TRUST_ENV_VARS
        assert not repository_may_supply(name)
    # Constructor -> app: GatewayServer._run_http serves the explicit
    # path-scoped URL at its literal path, with the explicit issuer list.
    server = _gateway(
        auth_mode="resource-server",
        resource_server_issuer=ISSUER,
        resource_server_jwks_url=JWKS_URL,
        resource_server_audience=AUDIENCE,
        protected_resource_metadata_url=explicit,
        authorization_server_issuers=[ISSUER],
    )
    client = TestClient(_app_from_run_http(server))
    assert parse_www_authenticate(_challenge(client)).resource_metadata_url == explicit  # type: ignore[union-attr]
    response = client.get("/tenant" + WELL_KNOWN)
    assert response.status_code == 200
    assert response.json()["authorization_servers"] == [ISSUER]
    assert response.json()["resource"] == AUDIENCE
    # The derived route is not mounted when an explicit URL is set.
    assert client.get(WELL_KNOWN + "/mcp").status_code == 404


@pytest.mark.parametrize(
    ("audience", "derived", "path"),
    [
        ("https://pmcp.example", "https://pmcp.example" + WELL_KNOWN, WELL_KNOWN),
        ("https://pmcp.example/", "https://pmcp.example" + WELL_KNOWN, WELL_KNOWN),
        (AUDIENCE, DERIVED, WELL_KNOWN + "/mcp"),
        (
            "https://pmcp.example/a/b/mcp/",
            "https://pmcp.example" + WELL_KNOWN + "/a/b/mcp/",
            WELL_KNOWN + "/a/b/mcp/",
        ),
        (
            "https://pmcp.example:8443/mcp?tenant=a#frag",
            "https://pmcp.example:8443" + WELL_KNOWN + "/mcp",
            WELL_KNOWN + "/mcp",
        ),
        (
            "https://[2606:4700::1]:8443/mcp",
            "https://[2606:4700::1]:8443" + WELL_KNOWN + "/mcp",
            WELL_KNOWN + "/mcp",
        ),
        # Literal paths: braces are not route parameters (a percent-encoded
        # path is refused: test_percent_in_the_metadata_path_is_refused).
        (
            "https://pmcp.example/{tenant}/mcp",
            "https://pmcp.example" + WELL_KNOWN + "/{tenant}/mcp",
            WELL_KNOWN + "/{tenant}/mcp",
        ),
    ],
)
def test_metadata_derivation_root_and_path(
    audience: str, derived: str, path: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    client = TestClient(_app(resource_server_audience=audience))
    parsed = parse_www_authenticate(_challenge(client))
    assert parsed is not None and parsed.resource_metadata_url == derived
    response = client.get(path)
    assert response.status_code == 200
    assert response.json()["resource"] == audience
    assert response.json()["authorization_servers"] == [ISSUER]
    if path != WELL_KNOWN:
        assert client.get(WELL_KNOWN).status_code == 404
    if "{tenant}" in path:
        assert client.get(path.replace("{tenant}", "other")).status_code == 404
    assert _http_warnings(caplog) == []
    assert client.get("/health").json()["gateway_diagnostics"]["auth_metadata_present"]


@pytest.mark.parametrize(
    "audience",
    [
        "https://127.0.0.1/mcp",
        "https://localhost/mcp",
        "https://10.0.0.5:8443/mcp",
        "https://[::1]/mcp",
        "http://pmcp.example/mcp",
        "https://pmcp.example:notaport/mcp",
    ],
)
def test_nonpublic_derived_url_warns_once_without_advertisement(
    audience: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="pmcp.transport.http")
    server = _gateway(
        auth_mode="resource-server",
        resource_server_issuer=ISSUER,
        resource_server_jwks_url=JWKS_URL,
        resource_server_audience=audience,
    )
    client = TestClient(_app_from_run_http(server))
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    # value-free: no part of the audience in any record
    host = urlsplit(audience).netloc
    assert all(host not in r.getMessage() for r in caplog.records)
    # Today's behaviour: the challenge names the audience, no metadata.
    header = _challenge(client)
    assert "resource_metadata" not in header
    assert header == f'Bearer resource="{audience}"'
    path = WELL_KNOWN + urlsplit(audience).path
    assert client.get(path).status_code == 404
    assert client.get(WELL_KNOWN).status_code == 404
    assert (
        client.get("/health").json()["gateway_diagnostics"]["auth_metadata_present"]
        is False
    )
    # Requests do not repeat the warning.
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]


@pytest.mark.parametrize("auth_mode", ["resource-server", "none", "shared-secret"])
@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1" + WELL_KNOWN,
        "https://localhost" + WELL_KNOWN,
        "http://pmcp.example" + WELL_KNOWN,
        WELL_KNOWN,
        "https://pmcp.example" + WELL_KNOWN + " x",
        "",
        "https://pmcp.example",
        "https://pmcp.example/mcp",
        'https://pmcp.example/a"b',
        "https://pmcp.example/\u20ac",
        "https://pmcp.example/../x",
    ],
)
def test_explicit_invalid_metadata_url_fails(
    auth_mode: str,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    extra: dict[str, Any] = {"auth_mode": auth_mode}
    if auth_mode != "resource-server":
        extra.update(
            resource_server_issuer=None,
            resource_server_jwks_url=None,
            resource_server_audience=None,
        )
    if auth_mode == "shared-secret":
        extra["auth_token"] = "s3cret-value"
    with pytest.raises(ValueError):
        _app(protected_resource_metadata_url=url, **extra)
    argv = _CLI_RS if auth_mode == "resource-server" else ["--auth-mode", auth_mode]
    env = {"PMCP_AUTH_TOKEN": "s3cret-value"} if auth_mode == "shared-secret" else {}
    monkeypatch.delenv("PMCP_AUTH_TOKEN", raising=False)
    for cli_argv, cli_env in (
        ([*argv, "--protected-resource-metadata-url", url], env),
        (argv, {**env, "PMCP_PROTECTED_RESOURCE_METADATA_URL": url}),
    ):
        with pytest.raises(SystemExit) as exited:
            _run_cli(monkeypatch, cli_argv, env=cli_env)
        assert exited.value.code == 1
        assert capsys.readouterr().err.startswith("error: ")


def test_opaque_audience_requires_explicit_url(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for opaque in ("pmcp-gateway", "api://pmcp", "urn:example:pmcp"):
        with pytest.raises(ValueError) as raised:
            _app(resource_server_audience=opaque)
        assert str(raised.value) == AuthMessage.METADATA_URL_REQUIRED
        with pytest.raises(SystemExit) as exited:
            _run_cli(
                monkeypatch,
                [
                    "--auth-mode",
                    "resource-server",
                    "--oauth-issuer",
                    ISSUER,
                    "--oauth-jwks-url",
                    JWKS_URL,
                    "--oauth-audience",
                    opaque,
                ],
            )
        assert exited.value.code == 1
        assert (
            capsys.readouterr().err == f"error: {AuthMessage.METADATA_URL_REQUIRED}\n"
        )
        # With an explicit valid URL it starts and the chain is complete.
        meta = "https://pmcp.example" + WELL_KNOWN
        client = TestClient(
            _app(resource_server_audience=opaque, protected_resource_metadata_url=meta)
        )
        assert parse_www_authenticate(_challenge(client)).resource_metadata_url == meta  # type: ignore[union-attr]
        body = client.get(WELL_KNOWN).json()
        assert body["resource"] == opaque
        assert body["authorization_servers"] == [ISSUER]


def test_shared_secret_and_none_behavior_unchanged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Derivation and issuer defaults are resource-server only."""
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    for kwargs in (
        {"auth_mode": "none"},
        {"auth_mode": "shared-secret", "auth_token": "s3cret-value"},
        {"auth_token": "s3cret-value"},
    ):
        app = create_http_app(
            Server("x"),
            resource_server_issuer=ISSUER,
            resource_server_audience=AUDIENCE,
            required_scopes=["pmcp.read"],
            **kwargs,
        )
        with TestClient(app, base_url="http://127.0.0.1") as client:
            assert client.get(WELL_KNOWN).status_code == 404
            assert client.get(WELL_KNOWN + "/mcp").status_code == 404
            response = client.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
            if "auth_token" in kwargs:
                assert response.status_code == 401
                assert "www-authenticate" not in response.headers
            else:
                assert response.status_code == 200
    assert _http_warnings(caplog) == []


def test_challenge_never_carries_unconfigured_values() -> None:
    """EC-REPAIR-3 falsifier: the challenge holds only configured values."""
    client = TestClient(_app(required_scopes=["pmcp.read"]))
    header = _challenge(
        client, Authorization="Basic Zm9vOmJhcg==", Origin="http://localhost"
    )
    assert header == f'Bearer resource_metadata="{DERIVED}", scope="pmcp.read"'
    with patch(
        "pmcp.transport.http.AsyncJWKS._fetch", new=AsyncMock(return_value=_JWKS)
    ):
        invalid = client.post(
            "/mcp",
            json=_INITIALIZE,
            headers={**_MCP_HEADERS, "Authorization": "Bearer not.a.token"},
        )
    assert invalid.status_code == 401
    assert invalid.headers["www-authenticate"] == (
        f'Bearer resource_metadata="{DERIVED}", error="invalid_token"'
    )


def test_metadata_route_is_get_only_and_unauthenticated() -> None:
    client = TestClient(_app(required_scopes=["pmcp.read"]))
    assert client.get(WELL_KNOWN + "/mcp").status_code == 200
    assert client.post(WELL_KNOWN + "/mcp").status_code == 405


# --- PR #527 round 1 rulings ---------------------------------------------------

_PUB = "https://pub.example"


def _metadata_path(client: TestClient) -> str:
    parsed = parse_www_authenticate(_challenge(client))
    assert parsed is not None and parsed.resource_metadata_url is not None
    return urlsplit(parsed.resource_metadata_url).path


def _cli_refuses(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    url: str,
    message: str,
) -> None:
    for argv, env in (
        ([*_CLI_RS, "--protected-resource-metadata-url", url], {}),
        (_CLI_RS, {"PMCP_PROTECTED_RESOURCE_METADATA_URL": url}),
    ):
        capsys.readouterr()
        with pytest.raises(SystemExit) as exited:
            _run_cli(monkeypatch, argv, env=env)
        assert exited.value.code == 1
        assert capsys.readouterr().err == f"error: {message}\n"


# Ruling 1: what a quoted challenge and a header can carry.
_UNSERVABLE_CHARACTERS = {
    "quote": '/x"y',
    "quote-injection": '/x",error="injected',
    "emoji": "/\U0001f642",
    "euro": "/€",
    "latin1": "/café",
}


@pytest.mark.parametrize(
    "suffix", list(_UNSERVABLE_CHARACTERS.values()), ids=list(_UNSERVABLE_CHARACTERS)
)
def test_explicit_metadata_url_must_be_ascii_without_quote(
    suffix: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url = _PUB + WELL_KNOWN + suffix
    for auth_mode in ("resource-server", "none"):
        with pytest.raises(ValueError) as raised:
            _app(protected_resource_metadata_url=url, auth_mode=auth_mode)
        assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    _cli_refuses(monkeypatch, capsys, url, AuthMessage.METADATA_URL_NOT_SERVABLE)


@pytest.mark.parametrize(
    "suffix", list(_UNSERVABLE_CHARACTERS.values()), ids=list(_UNSERVABLE_CHARACTERS)
)
def test_derived_metadata_url_must_be_ascii_without_quote(
    suffix: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    audience = "https://pmcp.example" + suffix + "/mcp"
    client = TestClient(
        _app(resource_server_audience=audience), raise_server_exceptions=False
    )
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    assert (
        client.get("/health").json()["gateway_diagnostics"]["auth_metadata_present"]
        is False
    )
    response = client.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
    if suffix.isascii():
        # No metadata is advertised; the challenge is the pre-existing
        # audience fallback.
        assert response.status_code == 401
        assert "resource_metadata" not in response.headers["www-authenticate"]
    # A non-ASCII audience in that pre-existing `resource="<audience>"`
    # fallback is out of scope here (it fails the same way on main).


def test_metadata_challenge_never_500s_for_any_accepted_url() -> None:
    """Every URL the startup check accepts can be carried by the 401 and
    the 403 (ruling 1): ASCII-only, no quote, so no header encoding error."""
    with (
        TestClient(
            _app(
                resource_server_audience="https://pmcp.example/{t}/mcp;v=1",
                required_scopes=["pmcp.read"],
            ),
            raise_server_exceptions=False,
        ) as client,
        patch(
            "pmcp.transport.http.AsyncJWKS._fetch", new=AsyncMock(return_value=_JWKS)
        ),
    ):
        missing = client.post("/mcp", json=_INITIALIZE, headers=_MCP_HEADERS)
        assert missing.status_code == 401
        token = _token(scope="other", audience="https://pmcp.example/{t}/mcp;v=1")
        forbidden = client.post(
            "/mcp",
            json=_INITIALIZE,
            headers={**_MCP_HEADERS, "Authorization": f"Bearer {token}"},
        )
        assert forbidden.status_code == 403
        for response in (missing, forbidden):
            parsed = parse_www_authenticate(response.headers["www-authenticate"])
            assert parsed is not None
            assert parsed.resource_metadata_url == (
                "https://pmcp.example" + WELL_KNOWN + "/{t}/mcp;v=1"
            )


# Ruling 2: a path that is empty or a gateway route.
@pytest.mark.parametrize(
    "path", ["", "/mcp", "/health", "/metrics", "/mcp/", "/health/", "/metrics//"]
)
def test_explicit_metadata_url_cannot_be_a_gateway_route(
    path: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url = _PUB + path
    for auth_mode in ("resource-server", "none"):
        with pytest.raises(ValueError) as raised:
            _app(protected_resource_metadata_url=url, auth_mode=auth_mode)
        assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    # The resolver the CLI calls fails fast, before anything starts.
    with pytest.raises(ValueError) as raised:
        resolve_protected_resource_metadata_url(
            url, resource_server=True, audience=AUDIENCE
        )
    assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    _cli_refuses(monkeypatch, capsys, url, AuthMessage.METADATA_URL_NOT_SERVABLE)


def test_fixed_routes_precede_the_metadata_route() -> None:
    app = _app(protected_resource_metadata_url=_PUB + "/" + "x" + WELL_KNOWN)
    paths = [route.path for route in app.routes]  # type: ignore[attr-defined]
    # The fixed routes are exactly GATEWAY_ROUTE_PATHS, all before metadata.
    assert paths == [*GATEWAY_ROUTE_PATHS, "/x" + WELL_KNOWN]
    # Even a metadata path that bypassed the check cannot shadow a route.
    for fixed in GATEWAY_ROUTE_PATHS:
        with patch(
            "pmcp.transport.http.resolve_protected_resource_metadata_url",
            return_value=ProtectedResourceMetadataURL(_PUB + fixed),
        ):
            client = TestClient(_app())
        if fixed == "/health":
            assert client.get("/health").json()["ok"] is True
        elif fixed == "/metrics":
            assert "resource" not in client.get("/metrics").text
        else:
            # POST/DELETE stay with the MCP handler. A GET is only a partial
            # match for it, so Starlette would serve metadata there: which is
            # why the startup check refuses the path in the first place.
            assert client.post("/mcp").status_code == 401


# Ruling 3: the operator's path never reaches Starlette's compile_path.
@pytest.mark.parametrize(
    "segment", ["/{a:b}", "/{x}/{x}", "/{tenant}", "/{x:path}", "/{n:int}"]
)
def test_brace_paths_are_literal_routes(segment: str) -> None:
    for kwargs, path in (
        (
            {"resource_server_audience": "https://pmcp.example" + segment + "/mcp"},
            WELL_KNOWN + segment + "/mcp",
        ),
        (
            {"protected_resource_metadata_url": _PUB + segment + WELL_KNOWN},
            segment + WELL_KNOWN,
        ),
    ):
        client = TestClient(_app(**kwargs))
        assert _metadata_path(client) == path
        assert client.get(path).status_code == 200
        # Not a parameter: a value in its place is another path.
        other = path.replace(segment, "/1/2", 1)
        assert client.get(other).status_code == 404
        assert client.get(path.replace(segment, "/1", 1)).status_code == 404


def test_literal_route_never_compiles_the_operator_path() -> None:
    from starlette import routing

    seen: list[str] = []
    real = routing.compile_path

    def spy(path: str) -> Any:
        seen.append(path)
        return real(path)

    with patch.object(routing, "compile_path", side_effect=spy):
        _app(resource_server_audience="https://pmcp.example/{tenant}/mcp")
    assert all("{" not in path for path in seen), seen
    assert all(not path.startswith(WELL_KNOWN) for path in seen), seen


# Ruling 4: the served route is exactly the advertised URL's path.
@pytest.mark.parametrize(
    ("kwargs", "advertised"),
    [
        (
            {"resource_server_audience": "https://pmcp.example/mcp;version=1"},
            "https://pmcp.example" + WELL_KNOWN + "/mcp;version=1",
        ),
        (
            {"protected_resource_metadata_url": _PUB + WELL_KNOWN + ";v=1"},
            _PUB + WELL_KNOWN + ";v=1",
        ),
        (
            {"protected_resource_metadata_url": _PUB + "/a;x=1/b;y=2" + WELL_KNOWN},
            _PUB + "/a;x=1/b;y=2" + WELL_KNOWN,
        ),
    ],
)
def test_params_stay_in_the_served_path(
    kwargs: dict[str, str], advertised: str
) -> None:
    client = TestClient(_app(**kwargs))
    parsed = parse_www_authenticate(_challenge(client))
    assert parsed is not None and parsed.resource_metadata_url == advertised
    path = urlsplit(advertised).path
    assert client.get(path).status_code == 200
    # Without its ;params it is another path.
    assert client.get(path.rsplit(";", 1)[0]).status_code == 404


def test_downstream_candidates_keep_params() -> None:
    root = "https://mcp.example" + WELL_KNOWN
    assert protected_resource_metadata_urls("https://mcp.example/mcp;version=1") == [
        root + "/mcp;version=1",
        root,
    ]


# Ruling 5: dot segments.
_DOT_SEGMENTS = [
    "/./x",
    "/../x",
    "/a/..",
    "/a/.",
    "/%2e%2e/x",
    "/%2E/x",
    "/.%2e/x",
    "/..;v=1/x",
]


@pytest.mark.parametrize("segment", _DOT_SEGMENTS)
def test_metadata_urls_with_dot_segments(
    segment: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert has_dot_segment(segment)
    # explicit: refused
    url = _PUB + WELL_KNOWN + segment
    with pytest.raises(ValueError) as raised:
        _app(protected_resource_metadata_url=url)
    assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    _cli_refuses(monkeypatch, capsys, url, AuthMessage.METADATA_URL_NOT_SERVABLE)
    # derived: warned and skipped, no advertisement
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    client = TestClient(_app(resource_server_audience="https://pmcp.example" + segment))
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    assert "resource_metadata" not in _challenge(client)
    # downstream: the path-scoped candidate is dropped, root kept
    assert protected_resource_metadata_urls("https://mcp.example" + segment) == [
        "https://mcp.example" + WELL_KNOWN
    ]


@pytest.mark.parametrize("segment", ["/..x", "/x..", "/.well", "/a.b/c", "/%2ex"])
def test_dots_inside_a_segment_are_not_dot_segments(segment: str) -> None:
    assert not has_dot_segment(segment)
    root = "https://mcp.example" + WELL_KNOWN
    assert protected_resource_metadata_urls("https://mcp.example" + segment) == [
        root + segment,
        root,
    ]


# Ruling 8: literal, never decoded; a whole-path match.
@pytest.mark.parametrize("encoded", ["/a%20b", "/a%2Fb", "/%6Dcp", "/a%25b"])
def test_percent_in_the_metadata_path_is_refused(
    encoded: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url = _PUB + encoded + WELL_KNOWN
    with pytest.raises(ValueError) as raised:
        _app(protected_resource_metadata_url=url)
    assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    _cli_refuses(monkeypatch, capsys, url, AuthMessage.METADATA_URL_NOT_SERVABLE)
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    client = TestClient(
        _app(resource_server_audience="https://pmcp.example" + encoded + "/mcp")
    )
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    assert "resource_metadata" not in _challenge(client)
    # ...while a percent sign in the query is not part of the path.
    ok = _PUB + WELL_KNOWN + "?a=%20"
    assert resolve_protected_resource_metadata_url(
        ok, resource_server=True, audience=AUDIENCE
    ) == ProtectedResourceMetadataURL(ok)


def test_metadata_route_matches_the_whole_path() -> None:
    client = TestClient(_app())
    assert client.get(WELL_KNOWN + "/mcp").status_code == 200
    for suffix in ("%0A", "%0D%0A", "x", "%00", ";v=1"):
        assert client.get(WELL_KNOWN + "/mcp" + suffix).status_code == 404, suffix
    # A trailing slash is Starlette's own slash redirect, not a match.
    slash = client.get(WELL_KNOWN + "/mcp/", follow_redirects=False)
    assert slash.status_code == 307


def test_empty_explicit_metadata_url_is_refused_like_whitespace(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    messages = set()
    for value in ("", " ", "\t"):
        with pytest.raises(ValueError) as raised:
            _app(protected_resource_metadata_url=value)
        messages.add(str(raised.value))
        for argv, env in (
            ([*_CLI_RS, "--protected-resource-metadata-url", value], {}),
            (_CLI_RS, {"PMCP_PROTECTED_RESOURCE_METADATA_URL": value}),
        ):
            capsys.readouterr()
            with pytest.raises(SystemExit) as exited:
                _run_cli(monkeypatch, argv, env=env)
            assert exited.value.code == 1
            assert capsys.readouterr().err == f"error: {raised.value}\n"
    assert len(messages) == 1, messages


# Ruling 6: the issuer list is read only for the HTTP transport.
def test_issuer_env_is_not_parsed_under_stdio(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for bad in ("not json", "[1]", '"x"'):
        gs = _run_cli(
            monkeypatch,
            [],
            env={"PMCP_AUTHORIZATION_SERVER_ISSUERS": bad},
            transport="stdio",
        )
        assert gs.call_args.kwargs["authorization_server_issuers"] is None
        assert "PMCP_AUTHORIZATION_SERVER_ISSUERS" not in capsys.readouterr().err


# Ruling 7: outside resource-server mode no issuer is defaulted.
@pytest.mark.parametrize(
    "mode", [{"auth_mode": "none"}, {"auth_mode": "shared-secret", "auth_token": "t"}]
)
def test_no_authorization_servers_outside_resource_server_mode(
    mode: dict[str, str],
) -> None:
    client = TestClient(
        create_http_app(
            Server("x"),
            resource_server_issuer=ISSUER,
            resource_server_audience=AUDIENCE,
            protected_resource_metadata_url=_PUB + WELL_KNOWN,
            **mode,  # type: ignore[arg-type]
        )
    )
    body = client.get(WELL_KNOWN).json()
    assert "authorization_servers" not in body
    assert ISSUER not in json.dumps(body)


# Narrowed call (2): issuer syntax is checked only when metadata is published.
@pytest.mark.parametrize("issuer", ["issuer.example", "https://issuer.example/?a=1"])
def test_issuer_syntax_checked_only_with_published_metadata(
    issuer: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    # Resource-server mode whose derived URL is refused: starts as on main.
    client = TestClient(
        _app(
            resource_server_issuer=issuer,
            resource_server_audience="https://localhost/mcp",
        )
    )
    assert _challenge(client) == 'Bearer resource="https://localhost/mcp"'
    # The CLI agrees.
    capsys.readouterr()
    _run_cli(
        monkeypatch,
        [
            "--auth-mode",
            "resource-server",
            "--oauth-issuer",
            issuer,
            "--oauth-jwks-url",
            JWKS_URL,
            "--oauth-audience",
            "https://localhost/mcp",
        ],
    )
    assert "error:" not in capsys.readouterr().err
    # Outside it, an explicit issuer list without metadata is not read.
    create_http_app(Server("x"), authorization_server_issuers=[issuer])
    # Published metadata: refused.
    with pytest.raises(ValueError) as raised:
        _app(resource_server_issuer=issuer)
    assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUER_INVALID
    with pytest.raises(ValueError) as raised:
        create_http_app(
            Server("x"),
            protected_resource_metadata_url=_PUB + WELL_KNOWN,
            authorization_server_issuers=[issuer],
        )
    assert str(raised.value) == AuthMessage.AUTHORIZATION_SERVER_ISSUER_INVALID


# Round 2, ruling A: a URL audience with a control or whitespace character
# names no one URL. It is checked before `urlsplit`, which silently drops a
# tab, CR or LF anywhere and strips a leading C0 control or space, so the
# derived URL would not be derived from the audience tokens are checked
# against. Warned and skipped, never an opaque audience.
_CONTROL_URL_AUDIENCES = {
    "tab": "https://pmcp.example/mcp\t",
    "lf-in-host": "https://pmcp.exa\nmple/mcp",
    "cr-in-path": "https://pmcp.example/m\rcp",
    "leading-nul": "\x00https://pmcp.example/mcp",
    "leading-space": " https://pmcp.example/mcp",
    "del": "https://pmcp.example/mcp\x7f",
    "c1": "https://pmcp.example/\x85mcp",
}


@pytest.mark.parametrize(
    "audience",
    list(_CONTROL_URL_AUDIENCES.values()),
    ids=list(_CONTROL_URL_AUDIENCES),
)
def test_url_audience_with_control_characters_is_derived_rejected(
    audience: str, caplog: pytest.LogCaptureFixture
) -> None:
    assert derive_protected_resource_metadata_url(audience) is None
    assert resolve_protected_resource_metadata_url(
        None, resource_server=True, audience=audience
    ) == ProtectedResourceMetadataURL(None, derived_rejected=True)
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    client = TestClient(_app(resource_server_audience=audience))
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    assert not client.get("/health").json()["gateway_diagnostics"][
        "auth_metadata_present"
    ]
    if audience.isascii():
        # A non-ASCII audience in the pre-existing `resource="<audience>"`
        # challenge fallback is out of scope here (as on main).
        assert "resource_metadata" not in _challenge(client)


@pytest.mark.parametrize("audience", ["api://pmcp\n", "urn:pmcp\tx", "\x00pmcp"])
def test_opaque_audience_with_control_characters_still_needs_a_url(
    audience: str,
) -> None:
    with pytest.raises(ValueError) as raised:
        resolve_protected_resource_metadata_url(
            None, resource_server=True, audience=audience
        )
    assert str(raised.value) == AuthMessage.METADATA_URL_REQUIRED


# Ruling B: an empty segment ("//") makes the path another route to a client
# or proxy that collapses it (//mcp is /mcp), so the path names no one route.
@pytest.mark.parametrize(
    "path",
    [
        "//mcp",
        "//health",
        "//metrics",
        "//mcp/",
        "//x" + WELL_KNOWN,
        WELL_KNOWN + "//mcp",
        "/a//b" + WELL_KNOWN,
        WELL_KNOWN + "/mcp//",
    ],
)
def test_metadata_path_with_an_empty_segment_is_refused(
    path: str,
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    url = _PUB + path
    assert not metadata_url_servable(url)
    for auth_mode in ("resource-server", "none"):
        with pytest.raises(ValueError) as raised:
            _app(protected_resource_metadata_url=url, auth_mode=auth_mode)
        assert str(raised.value) == AuthMessage.METADATA_URL_NOT_SERVABLE
    _cli_refuses(monkeypatch, capsys, url, AuthMessage.METADATA_URL_NOT_SERVABLE)


@pytest.mark.parametrize("audience_path", ["//mcp", "/a//mcp", "/mcp//"])
def test_derived_metadata_path_with_an_empty_segment_is_skipped(
    audience_path: str, caplog: pytest.LogCaptureFixture
) -> None:
    audience = "https://pmcp.example" + audience_path
    assert resolve_protected_resource_metadata_url(
        None, resource_server=True, audience=audience
    ) == ProtectedResourceMetadataURL(None, derived_rejected=True)
    caplog.set_level(logging.WARNING, logger="pmcp.transport.http")
    client = TestClient(_app(resource_server_audience=audience))
    assert _http_warnings(caplog) == [DERIVED_REJECTED_WARNING]
    assert "resource_metadata" not in _challenge(client)


# Ruling C: a backslash or an encoded slash, backslash or semicolon can make
# a dot segment to a client or proxy that maps or decodes it.
_DISGUISED_DOT_SEGMENTS = [
    "/a/..\\b",
    "/a\\..\\b",
    "/a/%2e%2e%2fb",
    "/a/..%2Fb",
    "/a/..%5cb",
    "/a/..%5Cb",
    "/a/..%3bx/b",
    "/a/..%3Bx/b",
]


@pytest.mark.parametrize("segment", _DISGUISED_DOT_SEGMENTS)
def test_downstream_disguised_dot_segment_drops_the_path_candidate(
    segment: str,
) -> None:
    assert has_dot_segment(segment)
    assert protected_resource_metadata_urls("https://mcp.example" + segment) == [
        "https://mcp.example" + WELL_KNOWN
    ]


@pytest.mark.parametrize(
    "segment", ["/a%2fb", "/a\\b", "/a%5cb", "/a%3bv=1", "/..x%2fy"]
)
def test_encoded_separators_without_a_dot_segment_keep_the_path(segment: str) -> None:
    assert not has_dot_segment(segment)
    root = "https://mcp.example" + WELL_KNOWN
    assert protected_resource_metadata_urls("https://mcp.example" + segment) == [
        root + segment,
        root,
    ]


# Ruling D: the URL returned is the one validated -- as stored.
@pytest.mark.parametrize(
    "raw",
    [
        _PUB + WELL_KNOWN + "\n",
        _PUB + WELL_KNOWN + "\r\n",
        "  " + _PUB + WELL_KNOWN,
        "\t" + _PUB + WELL_KNOWN,
    ],
)
def test_resolved_explicit_url_is_the_sanitized_one(raw: str) -> None:
    for resource_server in (True, False):
        assert resolve_protected_resource_metadata_url(
            raw, resource_server=resource_server, audience=AUDIENCE
        ) == ProtectedResourceMetadataURL(_PUB + WELL_KNOWN)
