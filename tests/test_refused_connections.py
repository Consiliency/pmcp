"""What pmcp says when a server does not let it connect, or gives it more tools
than it lists.

Every server here is a stand-in: a loopback HTTP server or a small script.
"""

from __future__ import annotations

import json
import logging
import os
import sys
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.client.manager import ClientManager, MissingProtocolVersion
from pmcp.client.probe import _failure_reason
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from tests.test_configured_hosted_names import _run

KEY = "sentinel-value-660"
SAID = "sentinel-answer-660"
#: A catalog server that needs a key and no approval.
NAME, ENV_VAR = "semgrep", "SEMGREP_MULTI_TENANT_TOKEN"

Answer = tuple[int, dict[str, str], Any]


def _reply(message: dict[str, Any], result: dict[str, Any]) -> Answer:
    return 200, {}, {"jsonrpc": "2.0", "id": message["id"], "result": result}


def _started(message: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "protocolVersion": message["params"]["protocolVersion"],
        "capabilities": {"tools": {}},
        "serverInfo": {"name": "stand-in", "version": "1"},
        **more,
    }


class StandIn:
    """A hosted server whose answer to ``initialize`` a test sets."""

    def __init__(self) -> None:
        self.initialize: Callable[[dict[str, Any]], Answer] = lambda message: _reply(
            message, _started(message)
        )
        self.tools: list[str] = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                size = int(self.headers.get("content-length") or 0)
                message = json.loads(self.rfile.read(size) or b"{}")
                if message.get("method") == "initialize":
                    self._answer(*outer.initialize(message))
                elif "id" not in message:
                    self._answer(202, {}, None)
                else:
                    tools = [
                        {"name": name, "inputSchema": {"type": "object"}}
                        for name in outer.tools
                    ]
                    self._answer(*_reply(message, {"tools": tools}))

            def do_GET(self) -> None:
                # What an SSE server is asked first.
                self._answer(*outer.initialize({"id": 0, "params": {}}))

            def do_DELETE(self) -> None:
                self._answer(405, {}, None)

            def _answer(self, status: int, headers: dict[str, str], body: Any) -> None:
                data = b"" if body is None else json.dumps(body).encode()
                self.send_response(status)
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_: Any) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/mcp"


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[StandIn]:
    """The catalog's ``NAME`` is this stand-in, and its key is there."""
    served = StandIn()
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    document["servers"][NAME]["url"] = served.url
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", shipped)
    monkeypatch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
    for name in ("PMCP_MANIFEST_PATH", "PMCP_CONFIG", "PMCP_POLICY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(ENV_VAR, KEY)
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    threading.Thread(target=served.http.serve_forever, daemon=True).start()
    yield served
    served.http.shutdown()
    served.http.server_close()


def _own(entry: dict[str, Any]) -> None:
    path = Path(os.environ["HOME"]) / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"own": entry}}))


def _connect(name: str = "own") -> tuple[Any, Any]:
    """The answer of ``gateway.connect_server`` and the row in the health."""

    async def scenario(tools: GatewayTools, _: ClientManager) -> tuple[Any, Any]:
        await tools.refresh({})
        answer = await tools.connect_server({"server_name": name})
        health = await tools.health()
        return answer, next(row for row in health.servers if row.name == name)

    return _run(Path.cwd(), scenario)


def _provision() -> tuple[Any, Any]:
    async def scenario(tools: GatewayTools, _: ClientManager) -> tuple[Any, Any]:
        answer = await tools.provision({"server_name": NAME})
        return answer, await tools.health()

    return _run(Path.cwd(), scenario)


def _refuse(status: int, **headers: str) -> Callable[[dict[str, Any]], Answer]:
    return lambda _: (status, headers, {"error": SAID, "key": KEY})


def _refuse_in_json_rpc(status: int) -> Callable[[dict[str, Any]], Answer]:
    def answer(message: dict[str, Any]) -> Answer:
        error = {"code": -32000, "message": f"{SAID} {KEY}"}
        return status, {}, {"jsonrpc": "2.0", "id": message["id"], "error": error}

    return answer


# --- a server that refuses the connection ------------------------------------


@pytest.mark.parametrize("status", [400, 401, 403])
@pytest.mark.parametrize("answer", [_refuse, _refuse_in_json_rpc])
def test_a_refused_provision_names_the_status_and_the_key(
    server: StandIn,
    caplog: pytest.LogCaptureFixture,
    answer: Callable[[int], Any],
    status: int,
) -> None:
    server.initialize = answer(status)
    with caplog.at_level(logging.DEBUG, logger="pmcp"):
        output, health = _provision()
    assert not output.ok and output.auth_state == "unknown"
    assert f"refused the connection (HTTP {status})" in output.message
    assert f"Check the key in {ENV_VAR}" in output.next_step
    assert f"gateway.connect_server(server_name='{NAME}')" in output.next_step
    assert "URL" not in output.next_step
    shown = output.model_dump_json() + health.model_dump_json() + caplog.text
    assert KEY not in shown and SAID not in shown


@pytest.mark.parametrize("kind", ["http", "sse"])
def test_a_refused_entry_of_the_users_names_its_variables(
    server: StandIn, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setenv("MY_KEY", KEY)
    server.initialize = _refuse(401)
    _own({"type": kind, "url": server.url, "headers": {"X-Key": "${MY_KEY}"}})
    output, health = _connect()
    assert not output.ok
    [error] = output.errors
    assert "refused the connection (HTTP 401)" in error
    assert output.next_step.startswith("Check the key in MY_KEY")
    assert health.next_step == output.next_step
    shown = output.model_dump_json() + health.model_dump_json()
    assert KEY not in shown and SAID not in shown


@pytest.mark.parametrize(
    ("headers", "status", "advice"),
    [
        ({}, 401, "It asks for a login, and its entry sends no key."),
        ({}, 403, "It may ask for a login, and its entry sends no key."),
        ({"X-Key": KEY}, 401, "It asks for a login: check the headers of its entry."),
    ],
)
def test_a_refused_entry_without_a_variable_is_told_of_the_login(
    server: StandIn, headers: dict[str, str], status: int, advice: str
) -> None:
    server.initialize = _refuse(status)
    _own({"type": "http", "url": server.url, "headers": headers})
    output, _ = _connect()
    assert not output.ok
    assert output.next_step.startswith(advice)
    assert KEY not in output.model_dump_json()


@pytest.mark.parametrize("status", [404, 500, None])
def test_another_error_still_points_at_the_address(
    server: StandIn, status: int | None
) -> None:
    if status is None:
        server.http.server_close()
    else:
        server.initialize = _refuse(status)
    output, _ = _provision()
    assert not output.ok
    assert "refused the connection (HTTP" not in output.message
    assert "the server's URL" in output.next_step


def test_a_refusal_with_sign_in_data_keeps_its_own_answer(server: StandIn) -> None:
    """The user has to open an address then, not to check a key."""

    def elicit(message: dict[str, Any]) -> Answer:
        data = {
            "elicitations": [
                {
                    "mode": "url",
                    "elicitationId": "1",
                    "url": "https://login.example.com/start",
                    "message": "Sign in",
                }
            ]
        }
        error = {"code": -32042, "message": "Sign in first", "data": data}
        return 401, {}, {"jsonrpc": "2.0", "id": message["id"], "error": error}

    server.initialize = elicit
    output, _ = _provision()
    assert not output.ok
    assert "refused the connection" not in output.message
    assert ENV_VAR not in (output.next_step or "")


# --- an answer to initialize that is none ------------------------------------

NO_ANSWER = [
    {"content": [{"type": "text", "text": f"{SAID} {KEY}"}], "isError": True},
    {"capabilities": {"tools": {}}, "serverInfo": {"name": "x", "version": "1"}},
    {"protocolVersion": 1, "capabilities": {}},
]


@pytest.mark.parametrize("result", NO_ANSWER)
def test_an_answer_without_a_protocol_version_is_a_failure(
    server: StandIn, result: dict[str, Any]
) -> None:
    server.initialize = lambda message: _reply(message, result)
    output, health = _provision()
    assert not output.ok and output.status != "complete"
    assert "has no protocolVersion" in output.message
    assert f"Check the key in {ENV_VAR}" in output.next_step
    shown = output.model_dump_json() + health.model_dump_json()
    assert KEY not in shown and SAID not in shown


def test_the_same_from_an_address_without_a_key_points_at_the_address(
    server: StandIn,
) -> None:
    server.initialize = lambda message: _reply(message, NO_ANSWER[0])
    _own({"type": "http", "url": server.url})
    output, _ = _connect()
    assert not output.ok
    assert output.next_step.startswith("Check that the address is that of an MCP")


_LOCAL = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"tools": []}
    if message["method"] == "initialize":
        result = {"capabilities": {"tools": {}}}
        if "valid" in sys.argv:
            result["protocolVersion"] = message["params"]["protocolVersion"]
    reply = {"jsonrpc": "2.0", "id": message["id"], "result": result}
    print(json.dumps(reply), flush=True)
"""


@pytest.mark.parametrize("valid", [True, False])
def test_a_local_server_is_held_to_it_too(
    server: StandIn, tmp_path: Path, valid: bool
) -> None:
    script = tmp_path / "local.py"
    script.write_text(_LOCAL)
    _own({"command": sys.executable, "args": [str(script), *["valid"] * valid]})
    output, _ = _connect()
    assert output.ok is valid
    assert valid or "has no protocolVersion" in output.errors[0]


def test_a_valid_server_without_tools_stays_connected(server: StandIn) -> None:
    output, health = _provision()
    assert output.ok and output.status == "complete"
    assert output.message == f"Remote server '{NAME}' connected with 0 tools."
    assert [row.status for row in health.servers if row.name == NAME] == ["online"]


def test_the_probe_calls_such_an_answer_malformed() -> None:
    assert _failure_reason(MissingProtocolVersion("none")) == "malformed"


# --- more tools than pmcp lists ----------------------------------------------


@pytest.mark.parametrize(("offered", "left_out"), [(3, 0), (2, 0), (8, 5)])
def test_the_answer_says_how_many_tools_the_limit_left_out(
    server: StandIn, offered: int, left_out: int
) -> None:
    server.tools = [f"tool_{number}" for number in range(offered)]

    async def scenario(tools: GatewayTools, manager: ClientManager) -> tuple[Any, Any]:
        manager._max_tools_per_server = 3
        provisioned = await tools.provision({"server_name": NAME})
        await tools.disconnect_server({"server_name": NAME})
        return provisioned, await tools.connect_server({"server_name": NAME})

    for output in _run(Path.cwd(), scenario):
        assert output.ok
        note = f"{left_out} more tools were left out: pmcp lists at most 3 per server"
        assert (note in output.message) == bool(left_out)
        assert ("limits.max_tools_per_server" in output.message) == bool(left_out)
        assert ("left out" in output.message) == bool(left_out)


def test_the_setting_the_answer_names_raises_the_limit(tmp_path: Path) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text("limits:\n  max_tools_per_server: 200\n")
    assert PolicyManager(policy).get_max_tools_per_server() == 200


# --- the catalog -------------------------------------------------------------


def test_next_devtools_says_that_it_can_clear_caches() -> None:
    risk = load_manifest().servers["next-devtools"].risk
    assert risk is not None
    assert "can clear its caches" in risk.why and not risk.can
