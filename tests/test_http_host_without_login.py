"""Which requests an HTTP gateway without a login serves on ``/mcp``.

Only those addressed to this computer (a loopback ``Host``), or to a host the
operator listed with ``--allowed-origin``. A gateway with a login keeps the
rules it had: the token decides, and ``Host`` is checked only when an origin is
listed.
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
import time
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
import uvicorn
from mcp.server import Server
from starlette.testclient import TestClient

from pmcp.auth import AuthMessage, render_auth_message, sanitize_auth_diagnostic
from pmcp.server import GatewayServer
from pmcp.transport.http import create_http_app

INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "host-test", "version": "1"},
    },
}
ACCEPT = {"accept": "application/json, text/event-stream"}
REFUSAL = render_auth_message(AuthMessage.HOST_NEEDS_LOGIN)
LISTED = ["https://pmcp.example.com"]


def _statuses(hosts: list[str], **app_options: Any) -> dict[str, int]:
    """The status of one ``initialize`` per ``Host`` value."""
    headers = dict(app_options.pop("headers", {}))
    with TestClient(
        create_http_app(Server("host"), **app_options), base_url="http://127.0.0.1"
    ) as client:
        return {
            host: client.post(
                "/mcp", json=INITIALIZE, headers={**ACCEPT, **headers, "host": host}
            ).status_code
            for host in hosts
        }


async def _raw(
    app: Any, headers: list[tuple[bytes, bytes]], http_version: str = "1.1"
) -> tuple[int, str]:
    """POST ``/mcp`` with exactly these header fields, below any HTTP client."""
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"{}", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    await app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": http_version,
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": headers,
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 3344),
        },
        receive,
        send,
    )
    body = b"".join(m.get("body", b"") for m in sent)
    return sent[0]["status"], body.decode()


# === without a login: this computer only ===


def test_every_way_to_address_this_computer_is_served() -> None:
    hosts = [
        "localhost",
        "localhost:3344",
        "127.0.0.1:3344",
        "127.8.9.10:80",
        "[::1]",
        "[::1]:3344",
        "LocalHost:3344",
        "localhost.:3344",
        "pmcp.localhost:8080",
    ]
    assert _statuses(hosts) == dict.fromkeys(hosts, 200)


def test_any_other_address_is_refused() -> None:
    hosts = [
        "pmcp.example.com",
        "pmcp.example.com:3344",
        "192.168.1.5:3344",
        "0.0.0.0:3344",
        "172.17.0.2:3344",
        "host.docker.internal:3344",
        "[fd00::5]:3344",
        "localhost.example.com",
        "127.0.0.1.example.com",
        "localhost:3344@pmcp.example.com",
        "localhost, pmcp.example.com",
        "localhost..",
        "",
    ]
    assert _statuses(hosts) == dict.fromkeys(hosts, 403)


@pytest.mark.parametrize("scheme", ["http", "https"])
def test_an_origin_that_equals_the_host_does_not_replace_the_check(scheme: str) -> None:
    """Behind a proxy with a public name the two match, whatever the scheme."""
    with TestClient(
        create_http_app(Server("host")), base_url="http://127.0.0.1"
    ) as client:
        answer = client.post(
            "/mcp",
            json=INITIALIZE,
            headers={
                **ACCEPT,
                "host": "pmcp.example.com",
                "origin": f"{scheme}://pmcp.example.com",
            },
        )
    assert (answer.status_code, answer.text) == (403, REFUSAL)


def test_the_refusal_says_in_one_sentence_what_to_do() -> None:
    assert "PMCP_AUTH_TOKEN" in REFUSAL
    assert "--allowed-origin http://host" in REFUSAL
    assert REFUSAL.count(". ") == 0 and REFUSAL.endswith(".")
    # What the operator reads is what is written here.
    assert sanitize_auth_diagnostic(REFUSAL) == REFUSAL


async def test_a_request_must_name_exactly_one_host() -> None:
    app = create_http_app(Server("host"))
    assert await _raw(app, []) == (403, REFUSAL)
    twice = [(b"host", b"localhost:3344"), (b"host", b"pmcp.example.com")]
    assert await _raw(app, twice) == (403, REFUSAL)
    assert await _raw(app, twice[::-1]) == (403, REFUSAL)


async def test_http2_is_judged_by_the_host_the_server_passes_on() -> None:
    """ASGI servers pass ``:authority`` on as ``host``; alone it names nothing."""
    app = create_http_app(Server("host"))
    for headers in (
        [(b"host", b"pmcp.example.com")],
        [(b":authority", b"localhost:3344")],
        [(b":authority", b"localhost:3344"), (b"host", b"pmcp.example.com")],
    ):
        assert await _raw(app, headers, "2") == (403, REFUSAL), headers


def test_auth_mode_none_counts_as_no_login_even_with_a_token() -> None:
    hosts = ["localhost", "pmcp.example.com"]
    assert _statuses(hosts, auth_mode="none", auth_token="unused") == {
        "localhost": 200,
        "pmcp.example.com": 403,
    }


# === without a login: --allowed-origin is the list ===


def test_a_host_listed_with_a_trailing_dot_is_the_same_host() -> None:
    hosts = ["pmcp.example.com", "pmcp.example.com."]
    listed = ["https://pmcp.example.com."]
    assert _statuses(hosts, allowed_origins=listed) == dict.fromkeys(hosts, 200)


def test_a_listed_origin_also_lists_its_host() -> None:
    served = ["pmcp.example.com", "PMCP.Example.com:8443", "pmcp.example.com."]
    served += ["localhost:3344"]
    refused = ["other.example.com", "sub.pmcp.example.com", "192.168.1.5"]
    assert _statuses(served + refused, allowed_origins=LISTED) == {
        **dict.fromkeys(served, 200),
        **dict.fromkeys(refused, 403),
    }


def test_a_lan_address_and_an_ipv6_address_can_be_listed() -> None:
    hosts = ["192.168.1.5:3344", "[fd00::5]:3344", "pmcp:3344"]
    origins = [f"http://{host}" for host in hosts]
    assert _statuses(hosts, allowed_origins=origins) == dict.fromkeys(hosts, 200)


def test_an_entry_that_is_not_an_origin_is_reported(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="pmcp.transport.http"):
        assert _statuses(
            ["pmcp.example.com"], allowed_origins=["pmcp.example.com"]
        ) == {"pmcp.example.com": 403}
    text = caplog.text
    assert "is not of the form http://HOST" in text
    assert "pmcp.example.com" not in text


def test_the_first_refusal_is_logged_once_without_the_host(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="pmcp.transport.http"):
        _statuses(["one.example.com", "two.example.com"])
    lines = [r.getMessage() for r in caplog.records if "Refused" in r.getMessage()]
    assert len(lines) == 1
    assert "PMCP_AUTH_TOKEN" in lines[0] and "--allowed-origin" in lines[0]
    assert "example.com" not in lines[0]


# === with a login: as before ===


def test_with_a_login_the_token_decides_for_every_host() -> None:
    hosts = ["localhost", "pmcp.example.com", "192.168.1.5:3344"]
    token = {"authorization": "Bearer sesame"}
    assert _statuses(hosts, auth_token="sesame") == dict.fromkeys(hosts, 401)
    assert _statuses(hosts, auth_token="sesame", headers=token) == dict.fromkeys(
        hosts, 200
    )


async def test_with_a_login_and_a_listed_origin_the_host_check_is_unchanged() -> None:
    hosts = ["localhost", "pmcp.example.com", "other.example.com"]
    options = {"auth_token": "sesame", "allowed_origins": LISTED}
    assert _statuses(hosts, headers={"authorization": "Bearer sesame"}, **options) == {
        "localhost": 200,
        "pmcp.example.com": 200,
        "other.example.com": 403,
    }
    app = create_http_app(Server("host"), **options)  # type: ignore[arg-type]
    assert await _raw(app, []) == (401, "Unauthorized")
    assert await _raw(app, [(b"host", b"other.example.com")]) == (403, "Forbidden")


# === the paths that never need a login ===


def test_probes_reach_health_and_metrics_at_any_address() -> None:
    seen: list[bool] = []

    def names(*args: Any, include_names: bool, **kwargs: Any) -> Any:
        seen.append(include_names)
        return args[0]

    with patch("pmcp.transport.http.apply_health_capability", names):
        client = TestClient(
            create_http_app(Server("host"), allowed_origins=LISTED),
            base_url="http://127.0.0.1",
        )
        for host in ("localhost", "pmcp.example.com", "10.0.0.7:3344"):
            assert client.get("/health", headers={"host": host}).status_code == 200
            assert client.get("/metrics", headers={"host": host}).status_code == 200
    # The credential variable names go only where /mcp would answer.
    assert seen == [True, True, False]


def test_authorization_metadata_is_public_at_any_address() -> None:
    client = TestClient(
        create_http_app(
            Server("host"),
            protected_resource_metadata_url=(
                "https://pmcp.example.com/.well-known/oauth-protected-resource"
            ),
        ),
        base_url="http://127.0.0.1",
    )
    path = "/.well-known/oauth-protected-resource"
    assert client.get(path, headers={"host": "other.example.com"}).status_code == 200


# === the start ===


async def _start(host: str, **options: Any) -> None:
    server = GatewayServer(host=host, **options)
    server._server = MagicMock()

    async def nothing(*args: Any, **kwargs: Any) -> None:
        return None

    with (
        patch("pmcp.server.acquire_singleton_lock", return_value=True),
        patch("pmcp.server.release_singleton_lock"),
        patch.object(GatewayServer, "initialize", nothing),
        patch.object(GatewayServer, "shutdown", nothing),
        patch("uvicorn.Server.serve", nothing),
    ):
        await server._run_http()


@pytest.mark.parametrize(
    ("host", "options", "warnings"),
    [
        ("0.0.0.0", {}, 1),
        ("::", {}, 1),
        ("192.168.1.5", {}, 1),
        ("0.0.0.0", {"auth_mode": "none", "auth_token": "unused"}, 1),
        ("0.0.0.0", {"allowed_origins": LISTED}, 1),
        ("0.0.0.0", {"auth_token": "sesame"}, 0),
        ("127.0.0.1", {}, 0),
        ("::1", {}, 0),
        ("localhost", {}, 0),
    ],
)
async def test_a_wider_bind_without_a_login_warns_once_at_the_start(
    host: str,
    options: dict[str, Any],
    warnings: int,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING, logger="pmcp.server"):
        await _start(host, **options)
    lines = [r.getMessage() for r in caplog.records if "no login" in r.getMessage()]
    assert len(lines) == warnings
    assert all("PMCP_AUTH_TOKEN" in line for line in lines)


# === a real socket ===


async def test_over_a_socket_this_computer_is_served_and_the_rest_refused() -> None:
    """What a container's port mapping, WSL and a LAN client meet, on the wire."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            create_http_app(Server("host")),
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        await asyncio.sleep(0.02)
    assert server.started

    async def ask(host_lines: str) -> str:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.write(
            f"POST /mcp HTTP/1.1\r\n{host_lines}Content-Length: 2\r\n"
            "Content-Type: application/json\r\nConnection: close\r\n\r\n{}".encode()
        )
        await writer.drain()
        answer = await asyncio.wait_for(reader.read(), 10)
        writer.close()
        return answer.decode()

    try:
        # Served: it reaches the MCP layer, which wants an Accept header.
        assert " 406 " in (await ask(f"Host: localhost:{port}\r\n")).splitlines()[0]
        refused = await ask(f"Host: 192.168.1.5:{port}\r\n")
        assert " 403 " in refused.splitlines()[0] and refused.endswith(REFUSAL)
        for host_lines in ("", "Host: localhost\r\nHost: pmcp.example.com\r\n"):
            assert " 400 " in (await ask(host_lines)).splitlines()[0]
    finally:
        server.should_exit = True
        await asyncio.to_thread(thread.join, 10)
