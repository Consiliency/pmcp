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
    AuthMessage,
    parse_www_authenticate,
    protected_resource_metadata_urls,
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
        create_http_app(Server("x"), authorization_server_issuers=[issuer])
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
    with patch("pmcp.server.GatewayServer") as gs:
        gs.return_value.run = AsyncMock()
        asyncio.run(run_server(args))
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
        assert err == (
            "error: PMCP_AUTHORIZATION_SERVER_ISSUERS must be a JSON array of "
            "issuer URL strings.\n"
        )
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
        # Literal paths: braces are not route parameters, and a
        # percent-encoded segment matches its decoded request path.
        (
            "https://pmcp.example/{tenant}/mcp",
            "https://pmcp.example" + WELL_KNOWN + "/{tenant}/mcp",
            WELL_KNOWN + "/{tenant}/mcp",
        ),
        (
            "https://pmcp.example/a%20b/mcp",
            "https://pmcp.example" + WELL_KNOWN + "/a%20b/mcp",
            WELL_KNOWN + "/a%20b/mcp",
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
        with TestClient(app) as client:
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
