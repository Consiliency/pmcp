"""v14 REPAIR R3 (C5): resource-server sessions are bound to a verified principal.

Real SDK sessions over the real ``create_http_app``: a fake local RSA key and
JWKS (only ``AsyncJWKS.get_for_token`` is patched, never the validator), a
real low-level ``Server`` and the SDK's own ``StreamableHTTPSessionManager``.
Each test asserts what reaches the wire -- status, body, headers -- and the
shape the SDK receives in ``scope["user"]``, not only helper output.
"""

from __future__ import annotations

import ast
import asyncio
import contextlib
import io
import json
import logging
import time
import unicodedata
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.server.lowlevel import Server
from mcp.types import CallToolResult, ListToolsResult, TextContent
from starlette.testclient import TestClient

from pmcp.auth import (
    AuthMessage,
    ResourceServerAuthError,
    ResourceServerTokenClaims,
    validate_resource_server_token,
)

ISSUER = "https://issuer.example"
OTHER_ISSUER = "https://other-issuer.example"
AUDIENCE = "https://pmcp.example/mcp"
JWKS_URL = "https://issuer.example/.well-known/jwks.json"
LEGACY = "2025-06-18"
HEADERS = {
    "content-type": "application/json",
    "accept": "application/json, text/event-stream",
}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LEGACY,
        "capabilities": {},
        "clientInfo": {"name": "principal", "version": "1"},
    },
}
CALL = {
    "jsonrpc": "2.0",
    "id": 2,
    "method": "tools/call",
    "params": {"name": "whoami", "arguments": {}},
}
# Claim values an attacker controls: delimiters, quotes, JSON fragments, a
# literal backslash-n, control characters and non-ASCII. None of these may
# appear in any response, log record or error. (A lone surrogate cannot
# travel in a signed token; `encode_principal` is checked with one directly.)
MALICIOUS = 'zz-PRINCIPAL-SENTINEL-é中"],["x","y"]|\\n\x07\r\n'

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_JWK = jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key(), as_dict=True)
_JWK["kid"] = "principal-key"
JWKS = {"keys": [_JWK]}


def token(*, issuer: str = ISSUER, scope: str = "pmcp.read", **claims: Any) -> str:
    """A signed token; ``claims`` add or (with ``None`` via ``_drop``) remove."""
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": issuer,
        "aud": AUDIENCE,
        "exp": now + 300,
        "nbf": now - 10,
        "scope": scope,
        "jti": uuid.uuid4().hex,
    }
    payload.update(claims)
    payload = {k: v for k, v in payload.items() if v is not _DROP}
    return jwt.encode(
        payload, _KEY, algorithm="RS256", headers={"kid": "principal-key"}
    )


_DROP = object()


class Harness:
    """A real SDK session manager behind the real resource-server gate."""

    def __init__(self, **kwargs: Any) -> None:
        from pmcp.transport.http import create_http_app

        self.users: list[Any] = []

        async def call_tool(ctx: Any, params: Any) -> CallToolResult:
            request = ctx.request
            self.users.append(
                (
                    request.scope.get("user") if request is not None else None,
                    request.scope.get("auth") if request is not None else None,
                    request.scope.get("pmcp.auth") if request is not None else None,
                )
            )
            return CallToolResult(content=[TextContent(type="text", text="ok")])

        async def list_tools(ctx: Any, params: Any) -> ListToolsResult:
            return ListToolsResult(tools=[])

        config: dict[str, Any] = {
            "auth_mode": "resource-server",
            "resource_server_issuer": ISSUER,
            "resource_server_jwks_url": JWKS_URL,
            "resource_server_audience": AUDIENCE,
        }
        config.update(kwargs)
        self.app = create_http_app(
            Server("principal", on_call_tool=call_tool, on_list_tools=list_tools),
            **config,
        )

    @contextlib.contextmanager
    def client(self) -> Iterator[TestClient]:
        with (
            patch(
                "pmcp.transport.http.AsyncJWKS.get_for_token",
                new=AsyncMock(return_value=JWKS),
            ),
            TestClient(self.app, base_url="http://127.0.0.1") as client,
        ):
            yield client


def auth(bearer: str | None) -> dict[str, str]:
    return {**HEADERS, "authorization": f"Bearer {bearer}"} if bearer else HEADERS


def open_session(client: TestClient, bearer: str | None) -> str:
    opened = client.post("/mcp", json=INITIALIZE, headers=auth(bearer))
    assert opened.status_code == 200, opened.text
    session = opened.headers["mcp-session-id"]
    initialized = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=on_session(bearer, session),
    )
    assert initialized.status_code == 202, initialized.text
    return session


def on_session(bearer: str | None, session: str) -> dict[str, str]:
    return {**auth(bearer), "mcp-session-id": session, "mcp-protocol-version": LEGACY}


def wire(response: Any) -> tuple[int, str, list[tuple[str, str]]]:
    """Everything a caller observes, minus the per-response date."""
    return (
        response.status_code,
        response.text,
        sorted((k, v) for k, v in response.headers.items() if k != "date"),
    )


def call_ok(response: Any) -> bool:
    return response.status_code == 200 and '"text":"ok"' in response.text


# --- the named V3 tests --------------------------------------------------------


def test_cross_principal_session_equals_unknown(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A verified token of another principal sees the session exactly as an
    unknown one: same status, body and headers. The owner keeps it."""
    caplog.set_level(logging.DEBUG)
    harness = Harness()
    alice = token(sub="alice")
    with harness.client() as client:
        session = open_session(client, alice)
        for other in (
            token(sub="bob"),
            token(sub="alice "),  # significant whitespace is another principal
            token(sub="ALICE"),
            token(sub=MALICIOUS),
        ):
            cross = client.post("/mcp", json=CALL, headers=on_session(other, session))
            unknown = client.post(
                "/mcp", json=CALL, headers=on_session(other, uuid.uuid4().hex)
            )
            assert cross.status_code == 404, cross.text
            assert wire(cross) == wire(unknown)
        # The DELETE a foreign principal sends does not end the session either.
        deleted = client.delete("/mcp", headers=on_session(token(sub="bob"), session))
        assert deleted.status_code == 404
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(alice, session))
        )
    _assert_absent(MALICIOUS, caplog)


def test_rotation_same_principal_allowed() -> None:
    """A new token for the same issuer and principal (new jti, new expiry,
    other unrelated claims and scope order) keeps using the session."""
    harness = Harness()
    with harness.client() as client:
        session = open_session(client, token(sub="alice", scope="pmcp.read x"))
        rotated = token(sub="alice", scope="x pmcp.read", exp=int(time.time()) + 900)
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(rotated, session))
        )
        again = token(sub="alice", email="different@example.com")
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(again, session))
        )


def test_rotation_across_client_identity_allowed() -> None:
    """The session owner is issuer and principal only: the token's client
    (`azp`, `client_id`) is never the SDK client identity, so a new token for
    the same principal from another client keeps the session, and the same
    client for another principal does not get it."""
    harness = Harness()
    with harness.client() as client:
        session = open_session(
            client, token(sub="alice", azp="app-one", client_id="app-one")
        )
        for azp, client_id in (("app-two", "app-two"), ("app-one", "app-three")):
            moved = token(sub="alice", azp=azp, client_id=client_id)
            assert call_ok(
                client.post("/mcp", json=CALL, headers=on_session(moved, session))
            ), (azp, client_id)
        same_client = token(sub="bob", azp="app-one", client_id="app-one")
        cross = client.post("/mcp", json=CALL, headers=on_session(same_client, session))
        assert cross.status_code == 404
    assert {user.access_token.client_id for user, _, _ in harness.users} == {
        "pmcp-gateway"
    }


def test_scopes_rechecked_on_existing_session() -> None:
    """The session id never authorizes: every request's token is validated
    and its required scopes rechecked, on an open session too."""
    harness = Harness(required_scopes=["pmcp.read"])
    with harness.client() as client:
        session = open_session(client, token(sub="alice", scope="pmcp.read"))
        lost = client.post(
            "/mcp",
            json=CALL,
            headers=on_session(token(sub="alice", scope="other"), session),
        )
        assert lost.status_code == 403
        assert 'error="insufficient_scope"' in lost.headers["www-authenticate"]
        expired = token(
            sub="alice", exp=int(time.time()) - 60, nbf=int(time.time()) - 120
        )
        refused = client.post("/mcp", json=CALL, headers=on_session(expired, session))
        assert refused.status_code == 401
        missing = client.post(
            "/mcp",
            json=CALL,
            headers={
                **HEADERS,
                "mcp-session-id": session,
                "mcp-protocol-version": LEGACY,
            },
        )
        assert missing.status_code == 401
        # Scope restored: the same principal is served on the same session.
        assert call_ok(
            client.post(
                "/mcp", json=CALL, headers=on_session(token(sub="alice"), session)
            )
        )


@pytest.mark.parametrize(
    ("value", "member"),
    [
        (_DROP, "PRINCIPAL_CLAIM_MISSING"),
        (None, "PRINCIPAL_CLAIM_NOT_STRING"),
        (7, "PRINCIPAL_CLAIM_NOT_STRING"),
        (["alice"], "PRINCIPAL_CLAIM_NOT_STRING"),
        ({"id": "alice"}, "PRINCIPAL_CLAIM_NOT_STRING"),
        (True, "PRINCIPAL_CLAIM_NOT_STRING"),
        ("", "PRINCIPAL_CLAIM_BLANK"),
        (" \t\n　", "PRINCIPAL_CLAIM_BLANK"),
    ],
)
def test_two_subjectless_tokens_refused(
    value: Any, member: str, caplog: pytest.LogCaptureFixture
) -> None:
    """Two tokens without a usable subject never share an (absent) owner:
    each is refused with 401 `invalid_token` before any session exists, and
    neither can use a session another principal opened."""
    from pmcp.transport.principal import principal_from_claims

    caplog.set_level(logging.DEBUG)
    first = token(sub=value, email="one@example.com")
    second = token(sub=value, email="two@example.com")
    # pyjwt itself refuses a present non-string `sub` (InvalidSubjectError,
    # mapped to the fixed INVALID_TOKEN); an absent or blank one it accepts,
    # and the bridge refuses it with its own fixed message.
    with pytest.raises(ResourceServerAuthError) as raised:
        claims = validate_resource_server_token(
            first, issuer=ISSUER, audience=AUDIENCE, jwks=JWKS
        )
        principal_from_claims(claims, claim_name="sub")
    assert raised.value.error == "invalid_token"
    assert raised.value.description == (
        AuthMessage.INVALID_TOKEN
        if member == "PRINCIPAL_CLAIM_NOT_STRING"
        else getattr(AuthMessage, member)
    )
    # Any other selected claim reaches the bridge whatever its type.
    other = validate_resource_server_token(
        token(sub="alice", oid=value), issuer=ISSUER, audience=AUDIENCE, jwks=JWKS
    )
    with pytest.raises(ResourceServerAuthError) as raised:
        principal_from_claims(other, claim_name="oid")
    assert raised.value.error == "invalid_token"
    assert raised.value.description == getattr(AuthMessage, member)

    harness = Harness()
    with harness.client() as client:
        for bearer in (first, second):
            refused = client.post("/mcp", json=INITIALIZE, headers=auth(bearer))
            assert refused.status_code == 401
            assert refused.text == AuthMessage.UNAUTHORIZED
            assert 'error="invalid_token"' in refused.headers["www-authenticate"]
            assert "mcp-session-id" not in refused.headers
        session = open_session(client, token(sub="alice"))
        for bearer in (first, second):
            on_alice = client.post(
                "/mcp", json=CALL, headers=on_session(bearer, session)
            )
            assert on_alice.status_code == 401
    assert harness.users == []
    _assert_absent("one@example.com", caplog)


def test_selected_claim_replaces_sub() -> None:
    """`principal_claim="email"` replaces `sub` for every token: no fallback
    to `sub`, and `sub` no longer distinguishes principals."""
    harness = Harness(principal_claim="email")
    with harness.client() as client:
        refused = client.post("/mcp", json=INITIALIZE, headers=auth(token(sub="alice")))
        assert refused.status_code == 401
        session = open_session(client, token(sub=_DROP, email="a@example.com"))
        # Same email, different (or no) sub: the same principal.
        same = token(sub="someone-else", email="a@example.com")
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(same, session))
        )
        # Same sub, different email: another principal, seen as unknown.
        other = token(sub="someone-else", email="b@example.com")
        cross = client.post("/mcp", json=CALL, headers=on_session(other, session))
        unknown = client.post(
            "/mcp", json=CALL, headers=on_session(other, uuid.uuid4().hex)
        )
        assert wire(cross) == wire(unknown)
    user = harness.users[0][0]
    assert json.loads(user.access_token.subject) == [ISSUER, "email", "a@example.com"]


def test_principal_encoding_has_no_delimiter_or_cross_claim_collision() -> None:
    from pmcp.transport.principal import encode_principal, principal_from_claims

    triples = [
        (ISSUER, "sub", "a|b"),
        (ISSUER, "sub|a", "b"),
        (ISSUER + "|sub", "a", "b"),
        (ISSUER, "sub", 'a","b'),
        (ISSUER, 'sub","a', "b"),
        (ISSUER, "sub", "a,b"),
        (ISSUER, "sub,a", "b"),
        (ISSUER, "sub", "a\x00b"),
        (ISSUER, "sub\x00a", "b"),
        (ISSUER, "sub", "alice"),
        (ISSUER, "sub", " alice"),
        (ISSUER, "sub", "alice "),
        (ISSUER, "email", "alice"),
        (OTHER_ISSUER, "sub", "alice"),
        (ISSUER, "sub", unicodedata.normalize("NFC", "José")),
        (ISSUER, "sub", unicodedata.normalize("NFD", "José")),
        (ISSUER, "sub", "\ud800"),
        (ISSUER, "sub", "\\ud800"),
        (ISSUER, "sub", MALICIOUS),
    ]
    encoded = [encode_principal(*t) for t in triples]
    assert len(set(encoded)) == len(triples)
    for triple, text in zip(triples, encoded):
        assert json.loads(text) == list(triple)  # original characters kept
        assert text.isascii()
        assert encode_principal(*triple) == text  # deterministic

    # The same `sub` from two verified issuer fixtures: two principals, each
    # carrying the configured issuer it was validated against.
    users = []
    for issuer in (ISSUER, OTHER_ISSUER):
        claims = validate_resource_server_token(
            token(issuer=issuer, sub="alice"),
            issuer=issuer,
            audience=AUDIENCE,
            jwks=JWKS,
        )
        assert claims.issuer == issuer
        users.append(principal_from_claims(claims, claim_name="sub"))
    assert users[0].access_token.subject != users[1].access_token.subject
    assert [u.access_token.claims for u in users] == [
        {"iss": ISSUER},
        {"iss": OTHER_ISSUER},
    ]
    # Significant surrounding whitespace and Unicode are preserved, not folded.
    for value in ("  alice ", "é中", MALICIOUS):
        claims = validate_resource_server_token(
            token(sub=value), issuer=ISSUER, audience=AUDIENCE, jwks=JWKS
        )
        user = principal_from_claims(claims, claim_name="sub")
        assert json.loads(user.access_token.subject) == [ISSUER, "sub", value]


@pytest.mark.parametrize(
    "claims",
    [
        pytest.param(
            SimpleNamespace(
                issuer=ISSUER,
                subject="alice",
                audience=[AUDIENCE],
                scopes=["pmcp.read"],
                claims={"sub": "alice"},
            ),
            id="duck-typed",
        ),
        pytest.param({"issuer": ISSUER, "claims": {"sub": "alice"}}, id="mapping"),
        pytest.param(None, id="none"),
        *[
            pytest.param(
                ResourceServerTokenClaims(
                    issuer=issuer,
                    subject="alice",
                    audience=[AUDIENCE],
                    scopes=["pmcp.read"],
                    claims={"sub": "alice"},
                ),
                id=label,
            )
            for label, issuer in (
                ("list-issuer", [ISSUER]),
                ("bytes-issuer", ISSUER.encode()),
                ("empty-issuer", ""),
            )
        ],
    ],
)
def test_bridge_refuses_anything_but_verified_claims(claims: Any) -> None:
    """The bridge is the one door to a session owner: an object that only
    looks like verified claims, or claims without one string issuer, is an
    invalid token, never a user."""
    from pmcp.transport.principal import principal_from_claims

    with pytest.raises(ResourceServerAuthError) as raised:
        principal_from_claims(claims, claim_name="sub")
    assert raised.value.error == "invalid_token"
    assert raised.value.description == AuthMessage.INVALID_TOKEN


@pytest.mark.parametrize(
    "issuer",
    [[ISSUER], (ISSUER,), [ISSUER, OTHER_ISSUER], ISSUER.encode(), {ISSUER}],
)
def test_non_string_issuer_refused_at_startup(issuer: Any) -> None:
    """pyjwt accepts any member of a sequence as the issuer, so a non-string
    issuer refuses to create the app, with a fixed, value-free message."""
    from pmcp.transport.http import create_http_app

    with pytest.raises(ValueError) as raised:
        create_http_app(
            Server("principal"),
            auth_mode="resource-server",
            resource_server_issuer=issuer,
            resource_server_jwks_url=JWKS_URL,
            resource_server_audience=AUDIENCE,
        )
    assert str(raised.value) == AuthMessage.RESOURCE_SERVER_ISSUER_NOT_STRING
    assert "issuer.example" not in str(raised.value)


@pytest.mark.parametrize(
    ("name", "member"),
    [
        *[
            (n, "PRINCIPAL_CLAIM_RESERVED")
            for n in sorted(
                {
                    "iss",
                    "aud",
                    "azp",
                    "client_id",
                    "scope",
                    "scp",
                    "iat",
                    "nbf",
                    "exp",
                    "jti",
                    "typ",
                }
            )
        ],
        ("", "PRINCIPAL_CLAIM_INVALID"),
        ("   ", "PRINCIPAL_CLAIM_INVALID"),
        (" sub", "PRINCIPAL_CLAIM_INVALID"),
        ("sub\n", "PRINCIPAL_CLAIM_INVALID"),
        ("s\x00ub", "PRINCIPAL_CLAIM_INVALID"),
        ("s\x1bub", "PRINCIPAL_CLAIM_INVALID"),
        ("s​ub", "PRINCIPAL_CLAIM_INVALID"),
        (None, "PRINCIPAL_CLAIM_INVALID"),
        (7, "PRINCIPAL_CLAIM_INVALID"),
    ],
)
def test_claim_startup_validation_and_operator_sourcing(
    name: Any, member: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refused once, at startup, with a fixed message that never repeats
    the configured value -- by the library and by `pmcp` itself."""
    from pmcp.transport.http import create_http_app
    from pmcp.transport.principal import validate_principal_claim

    expected = getattr(AuthMessage, member)
    with pytest.raises(ValueError) as raised:
        validate_principal_claim(name)
    assert str(raised.value) == expected
    with pytest.raises(ValueError) as raised:
        create_http_app(
            Server("principal"),
            auth_mode="resource-server",
            resource_server_issuer=ISSUER,
            resource_server_jwks_url=JWKS_URL,
            resource_server_audience=AUDIENCE,
            principal_claim=name,
        )
    assert str(raised.value) == expected
    if isinstance(name, str) and "\x00" not in name:
        # The operator's environment, through the CLI: exit 1 before start.
        monkeypatch.setenv("PMCP_PRINCIPAL_CLAIM", name)
        code, err, gs = _run_cli(monkeypatch, [])
        assert code == 1
        assert err == f"error: {expected}\n"
        assert gs.call_count == 0


@pytest.mark.parametrize(
    "name",
    ["sub", "email", "oid", "https://example.com/claims/user_id", "user.id", "é"],
)
def test_claim_startup_accepts_top_level_names(name: str) -> None:
    from pmcp.transport.principal import validate_principal_claim

    assert validate_principal_claim(name) == name


def test_claim_operator_sourcing_precedence(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Explicit flag, then the operator's environment, then `sub`; the
    variable is trust-bearing and no project file can supply it."""
    from pmcp import env_store

    monkeypatch.delenv("PMCP_PRINCIPAL_CLAIM", raising=False)
    _, _, gs = _run_cli(monkeypatch, [])
    assert gs.call_args.kwargs["principal_claim"] == "sub"
    monkeypatch.setenv("PMCP_PRINCIPAL_CLAIM", "email")
    _, _, gs = _run_cli(monkeypatch, [])
    assert gs.call_args.kwargs["principal_claim"] == "email"
    _, _, gs = _run_cli(monkeypatch, ["--principal-claim", "oid"])
    assert gs.call_args.kwargs["principal_claim"] == "oid"
    # An explicit flag wins over a reserved name in the environment.
    monkeypatch.setenv("PMCP_PRINCIPAL_CLAIM", "iss")
    code, _, gs = _run_cli(monkeypatch, ["--principal-claim", "oid"])
    assert code == 0 and gs.call_args.kwargs["principal_claim"] == "oid"

    assert "PMCP_PRINCIPAL_CLAIM" in env_store.PATH_AND_TRUST_ENV_VARS
    assert env_store.is_pmcp_environment_name("pmcp_principal_claim")
    # A project store never reaches the environment or a credential lookup.
    monkeypatch.delenv("PMCP_PRINCIPAL_CLAIM", raising=False)
    monkeypatch.setattr(env_store, "_REPO_CREDENTIALS", {})
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env.pmcp").write_text("PMCP_PRINCIPAL_CLAIM=iss\n")
    env_store.load_store("project", path=project / ".env.pmcp")
    assert "PMCP_PRINCIPAL_CLAIM" not in __import__("os").environ
    assert env_store.credential_value("PMCP_PRINCIPAL_CLAIM", root=project) is None
    _, _, gs = _run_cli(monkeypatch, [])
    assert gs.call_args.kwargs["principal_claim"] == "sub"
    # The name is code in exactly two places: the CLI's environment read and
    # its classification. No config, manifest or server module can source it.
    src = Path(__import__("pmcp").__file__).parent
    readers = sorted(
        {
            path.relative_to(src).as_posix()
            for path in src.rglob("*.py")
            for node in ast.walk(ast.parse(path.read_text()))
            if isinstance(node, ast.Constant) and node.value == "PMCP_PRINCIPAL_CLAIM"
        }
    )
    assert readers == ["cli.py", "env_store.py"]


def test_no_bearer_in_sdk_user_or_downstream(caplog: pytest.LogCaptureFixture) -> None:
    """The SDK user carries a placeholder token, the gateway client id, the
    configured issuer and the encoded principal -- never the raw bearer or any
    other claim -- and no gateway module reads the inbound request or user."""
    from pmcp.transport.principal import encode_principal

    caplog.set_level(logging.DEBUG)
    harness = Harness(required_scopes=["pmcp.read"])
    bearer = token(
        sub=MALICIOUS,
        scope="pmcp.read extra",
        email="unrelated-claim-value@example.com",
        groups=["unrelated-group-value"],
        azp="unrelated-azp-value",
        client_id="unrelated-client-id-value",
    )
    with harness.client() as client:
        session = open_session(client, bearer)
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(bearer, session))
        )
    (user, credentials, diagnostics) = harness.users[0]
    access = user.access_token
    assert access.model_dump() == {
        "token": "pmcp-verified",
        "client_id": "pmcp-gateway",
        "scopes": ["extra", "pmcp.read"],
        "expires_at": None,
        "resource": None,
        "subject": encode_principal(ISSUER, "sub", MALICIOUS),
        "claims": {"iss": ISSUER},
    }
    assert user.username == "pmcp-gateway"
    assert list(credentials.scopes) == ["extra", "pmcp.read"]
    assert diagnostics == {
        "issuer": ISSUER,
        "principal_claim": "sub",
        "audience": AUDIENCE,
        "scopes": ["extra", "pmcp.read"],
    }
    bridged = repr(access.model_dump()) + repr(diagnostics)
    for secret in (bearer, bearer.split(".")[1], bearer.split(".")[2]):
        assert secret not in bridged
    assert "unrelated" not in bridged
    _assert_absent(MALICIOUS, caplog)
    _assert_absent(bearer.split(".")[2], caplog)

    # Downstream: only the transport and the bridge touch the inbound request
    # or the SDK user; nothing the gateway forwards can carry either.
    src = Path(__import__("pmcp").__file__).parent
    readers = []
    for path in src.rglob("*.py"):
        rel = path.relative_to(src).as_posix()
        if rel in ("transport/http.py", "transport/principal.py"):
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            name = getattr(node, "attr", None) or getattr(node, "id", None)
            if name in (
                "get_access_token",
                "auth_context_var",
                "AuthenticatedUser",
                "access_token",
            ) or (
                isinstance(node, ast.Attribute)
                and node.attr in ("request", "headers")
                and isinstance(node.value, ast.Name)
                and node.value.id == "ctx"
            ):
                readers.append(f"{rel}:{node.lineno}")
    assert readers == []


def test_shared_secret_and_none_preserved() -> None:
    """Shared-secret keeps one deployment identity (constant-time token check,
    no fabricated issuer or subject); `none` stays explicitly unbound."""
    secret = Harness(auth_mode="shared-secret", auth_token="configured-secret")
    with secret.client() as client:
        session = open_session(client, "configured-secret")
        assert call_ok(
            client.post(
                "/mcp", json=CALL, headers=on_session("configured-secret", session)
            )
        )
        wrong = client.post("/mcp", json=CALL, headers=on_session("other", session))
        assert wrong.status_code == 401
        # A JWT is just a wrong shared secret here: never decoded or bound.
        jwt_bearer = client.post(
            "/mcp", json=CALL, headers=on_session(token(sub="alice"), session)
        )
        assert jwt_bearer.status_code == 401
    unbound = Harness(auth_mode="none")
    with unbound.client() as client:
        session = open_session(client, None)
        assert call_ok(
            client.post("/mcp", json=CALL, headers=on_session(None, session))
        )
        # Unauthenticated mode ignores a bearer: still the same unbound session.
        assert call_ok(
            client.post(
                "/mcp", json=CALL, headers=on_session(token(sub="bob"), session)
            )
        )
    for harness in (secret, unbound):
        assert harness.users and all(
            user is None and creds is None and diag is None
            for user, creds, diag in harness.users
        )


# --- helpers --------------------------------------------------------------------


def _run_cli(monkeypatch: pytest.MonkeyPatch, extra: list[str]) -> tuple[int, str, Any]:
    from pmcp.cli import parse_args, run_server

    for name in (
        "PMCP_TRANSPORT",
        "PMCP_AUTH_MODE",
        "PMCP_OAUTH_JWKS_URL",
        "PMCP_REQUIRED_SCOPES",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(
        "sys.argv",
        [
            "pmcp",
            "--transport",
            "http",
            "--auth-mode",
            "resource-server",
            "--oauth-issuer",
            ISSUER,
            "--oauth-audience",
            AUDIENCE,
            "--oauth-jwks-url",
            JWKS_URL,
            *extra,
        ],
    )
    err = io.StringIO()
    args = parse_args()
    code = 0
    with (
        patch("pmcp.server.GatewayServer") as gs,
        contextlib.redirect_stderr(err),
    ):
        gs.return_value.run = AsyncMock()
        try:
            asyncio.run(run_server(args))
        except SystemExit as exc:
            code = int(exc.code or 0)
    return code, err.getvalue(), gs


def _assert_absent(value: str, caplog: pytest.LogCaptureFixture) -> None:
    """No 12-character window of ``value`` in any log record."""
    texts = [r.getMessage() + repr(r.args) + (r.exc_text or "") for r in caplog.records]
    windows = {value[i : i + 12] for i in range(max(1, len(value) - 11))}
    leaked = [t[:200] for t in texts if any(w in t for w in windows)]
    assert leaked == []
