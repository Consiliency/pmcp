"""``--rate-limit`` and refused logins on ``/mcp``: they have a limit of their own."""

from __future__ import annotations

import json
import time
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from starlette.testclient import TestClient

from pmcp.transport import http as http_mod

BODY = json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"})
RIGHT = {"Authorization": "Bearer right"}
WRONG = {"Authorization": "Bearer wrong"}

_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_JWKS = {
    "keys": [
        {
            **jwt.algorithms.RSAAlgorithm.to_jwk(_KEY.public_key(), as_dict=True),
            "kid": "k",
        }
    ]
}


def _app(rate_limit_rpm: int, **kwargs: Any) -> Any:
    kwargs = kwargs or {"auth_token": "right"}
    with patch.object(http_mod, "StreamableHTTPSessionManager", autospec=True) as made:
        run = made.return_value.run.return_value
        run.__aenter__ = AsyncMock(return_value=None)
        run.__aexit__ = AsyncMock(return_value=False)
        return http_mod.create_http_app(
            MagicMock(), rate_limit_rpm=rate_limit_rpm, **kwargs
        )


def _resource_server_app(rate_limit_rpm: int) -> Any:
    return _app(
        rate_limit_rpm,
        auth_mode="resource-server",
        resource_server_issuer="https://issuer.example",
        resource_server_jwks_url="https://issuer.example/jwks.json",
        resource_server_audience="https://pmcp.example/mcp",
        required_scopes=["read"],
    )


def _signed(*, scope: str = "read", expires_in: int = 300) -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": "https://issuer.example",
            "sub": "alice",
            "aud": "https://pmcp.example/mcp",
            "scope": scope,
            "exp": now + expires_in,
            "nbf": now - 1000,
        },
        _KEY,
        algorithm="RS256",
        headers={"kid": "k"},
    )
    return {"Authorization": f"Bearer {token}"}


def _statuses(
    app: Any, headers: dict[str, str], times: int, address: str = "192.0.2.1"
) -> list[int]:
    client = TestClient(app, base_url="http://127.0.0.1", client=(address, 1))
    return [
        client.post("/mcp", headers=headers, content=BODY).status_code
        for _ in range(times)
    ]


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now = [1000.0]
    fake = MagicMock()
    fake.monotonic = lambda: now[0]
    monkeypatch.setattr(http_mod, "time", fake)
    return now


@pytest.mark.parametrize("headers", [WRONG, {}], ids=["wrong token", "no token"])
def test_refused_logins_are_limited(headers: dict[str, str]) -> None:
    app = _app(3)
    before = dict(http_mod._metrics)
    assert _statuses(app, headers, 5) == [401, 401, 401, 429, 429]
    assert http_mod._metrics["requests_401"] - before["requests_401"] == 3
    assert http_mod._metrics["requests_429"] - before["requests_429"] == 2


def test_a_valid_token_from_the_same_address_is_served() -> None:
    """Neither limit uses up the other one."""
    app = _app(3)
    assert _statuses(app, WRONG, 10)[-1] == 429
    assert _statuses(app, RIGHT, 4) == [202, 202, 202, 429]


def test_each_address_has_its_own_limit() -> None:
    app = _app(1)
    assert _statuses(app, WRONG, 2) == [401, 429]
    assert _statuses(app, WRONG, 2, "192.0.2.2") == [401, 429]


def test_the_limit_ends_after_a_minute(clock: list[float]) -> None:
    app = _app(1)
    assert _statuses(app, WRONG, 2) == [401, 429]
    clock[0] += 61
    assert _statuses(app, WRONG, 2) == [401, 429]


def test_without_a_rate_limit_nothing_is_counted() -> None:
    app = _app(0)
    assert set(_statuses(app, WRONG, 20)) == {401}
    assert http_mod._refused_store == {}


def test_health_is_not_limited() -> None:
    app = _app(1)
    _statuses(app, WRONG, 5)
    client = TestClient(app, base_url="http://127.0.0.1", client=("192.0.2.1", 1))
    assert {client.get("/health").status_code for _ in range(5)} == {200}


def test_the_memory_is_bounded(
    clock: list[float], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(http_mod, "_REFUSED_MAX_ENTRIES", 3)
    for number in range(10):
        assert not http_mod._refused_too_often(f"{number}" + "x" * 5000, False, 1)
    # The oldest go first, and a long address is kept in part.
    assert [key[0][0] for key in http_mod._refused_store] == ["7", "8", "9"]
    assert {len(key[0]) for key in http_mod._refused_store} == {64}
    clock[0] += 61
    assert not http_mod._refused_too_often("later", False, 1)
    assert list(http_mod._refused_store) == [("later", False)]


def test_with_oauth_wrong_tokens_do_not_stop_a_sign_in() -> None:
    """A client that has no token yet, or whose token ran out or lacks a scope,
    still gets the 401 or 403 that tells it what to do."""
    app = _resource_server_app(2)
    with patch.object(
        http_mod.AsyncJWKS, "get_for_token", new=AsyncMock(return_value=_JWKS)
    ):
        assert _statuses(app, WRONG, 4) == [401, 401, 429, 429]
        assert _statuses(app, _signed(), 1) == [202]
        assert _statuses(app, {}, 5) == [401] * 5
        assert _statuses(app, _signed(expires_in=-600), 1) == [401]
        assert _statuses(app, _signed(scope="other"), 1) == [403]
        # Those two are counted too, together.
        assert _statuses(app, _signed(scope="other"), 1) == [429]
        assert _statuses(app, _signed(expires_in=-600), 1) == [429]
        assert _statuses(app, _signed(), 1) == [202]
