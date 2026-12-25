"""aiohttp requests that succeed, against a server in this process.

``scripts/wheel_security_checks.py`` runs this file against the built wheel,
in ``min-version-smoke`` at the declared aiohttp floor, which is a security
boundary (Consiliency/pmcp#442). The
malformed-response grid in ``tests/test_parse_error_echo.py`` accepts any
exception, so it cannot tell that a request path needs a newer aiohttp.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from tests import test_parse_error_echo as echo


def _json_response(body: object) -> bytes:
    payload = json.dumps(body).encode()
    return (
        b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        b"Connection: close\r\n"
        + f"Content-Length: {len(payload)}\r\n\r\n".encode()
        + payload
    )


def test_the_jwks_fetch_returns_the_served_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = {"keys": [{"kty": "oct", "kid": "floor", "k": "AA"}]}
    with echo._serve_once_per_connection(_json_response(keys)) as port:
        echo._redirect_every_client(monkeypatch, port)
        monkeypatch.setattr(echo, "_GRID_URL", [f"http://127.0.0.1:{port}/jwks"])
        assert asyncio.run(echo._drive_jwks(port)) == keys


def test_a_version_lookup_returns_the_served_version(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pmcp.manifest import version_checker

    monkeypatch.setattr(version_checker, "_version_cache", {})
    body = {"info": {"version": "1.2.3"}}
    with echo._serve_once_per_connection(_json_response(body)) as port:
        echo._redirect_every_client(monkeypatch, port)
        monkeypatch.setattr(echo, "_GRID_URL", [f"http://127.0.0.1:{port}/pypi"])
        found = asyncio.run(echo._drive_version("get_pypi_version", port))
    assert found == "1.2.3"
