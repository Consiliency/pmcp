"""What pmcp says when a server does not let it connect, or gives it more tools
than it lists.

Every server here is a stand-in: a loopback HTTP server or a small script.
"""

from __future__ import annotations

import asyncio
import dataclasses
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

from pmcp.client.manager import (
    ClientManager,
    ConnectionRefused,
    describe_exception,
)
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig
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
        self.call: Callable[[dict[str, Any]], Answer] = lambda message: _reply(
            message, {"content": []}
        )
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                size = int(self.headers.get("content-length") or 0)
                message = json.loads(self.rfile.read(size) or b"{}")
                if message.get("method") == "initialize":
                    self._answer(*outer.initialize(message))
                elif "id" not in message:
                    self._answer(202, {}, None)
                elif message["method"] == "tools/call":
                    self._answer(*outer.call(message))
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


def _key_advice(status: int | None, *names: str) -> str:
    """The whole advice, as the user has to see it."""
    text = (
        f"Check the key in {', '.join(names)}. It may be wrong, expired or without "
        "the rights this server needs."
    )
    if status == 400:
        text += " The request may also lack something else that it needs."
    return text


def _then_connect(advice: str, name: str) -> str:
    return f"{advice} Then gateway.connect_server(server_name='{name}')."


def _refuse(status: int, **headers: str) -> Callable[[dict[str, Any]], Answer]:
    return lambda _: (status, headers, {"error": SAID, "key": KEY})


def _refuse_in_json_rpc(status: int) -> Callable[[dict[str, Any]], Answer]:
    def answer(message: dict[str, Any]) -> Answer:
        error = {"code": -32000, "message": f"{SAID} {KEY}"}
        return status, {}, {"jsonrpc": "2.0", "id": message["id"], "error": error}

    return answer


def _sign_in(_: int) -> Callable[[dict[str, Any]], Answer]:
    """A JSON-RPC error with the server's sign-in data, which pmcp reads."""

    def answer(message: dict[str, Any]) -> Answer:
        error = {"code": -32000, "message": 'WWW-Authenticate: Bearer scope="a"'}
        return 200, {}, {"jsonrpc": "2.0", "id": message["id"], "error": error}

    return answer


# --- a server that refuses the connection ------------------------------------


@pytest.mark.parametrize("name", [NAME, "own"])
@pytest.mark.parametrize(
    ("answer", "status", "hint"),
    [
        (_refuse, 401, False),
        (_refuse, 403, False),
        (_refuse_in_json_rpc, 401, False),
        (_sign_in, 0, False),
        (_refuse, 400, True),
        (_refuse, 500, True),
    ],
)
def test_a_start_that_needs_a_login_is_no_technical_failure(
    server: StandIn,
    name: str,
    answer: Callable[[int], Any],
    status: int,
    hint: bool,
) -> None:
    server.initialize = answer(status)
    _own({"type": "http", "url": server.url})

    async def scenario(tools: GatewayTools, _: ClientManager) -> tuple[Any, Any]:
        await tools.refresh({})
        call = {"tool_id": f"{name}::search", "arguments": {}}
        return await tools.invoke(call), await tools.provision({"server_name": name})

    called, provisioned = _run(Path.cwd(), scenario)
    assert not called.ok and not provisioned.ok
    assert (provisioned.feedback_hint is not None) is hint
    # Without a start before it, the tool's name is only unknown.
    assert called.feedback_hint is None or hint
    if name == "own":
        assert (called.feedback_hint is not None) is hint


def test_a_refused_sse_start_is_no_technical_failure(server: StandIn) -> None:
    server.initialize = _refuse(401)
    _own({"type": "sse", "url": server.url})

    async def scenario(tools: GatewayTools, _: ClientManager) -> tuple[Any, Any]:
        await tools.refresh({})
        call = {"tool_id": "own::search", "arguments": {}}
        return await tools.invoke(call), await tools.provision({"server_name": "own"})

    for answer in _run(Path.cwd(), scenario):
        assert not answer.ok and answer.feedback_hint is None


@pytest.mark.parametrize(
    ("answer", "status", "hint"),
    [
        (_refuse, 401, False),
        (_refuse, 403, False),
        (_refuse_in_json_rpc, 401, False),
        (_sign_in, 0, False),
        (_refuse, 400, True),
        (_refuse, 500, True),
        (_refuse_in_json_rpc, 200, True),
    ],
)
def test_a_call_that_needs_a_login_is_no_technical_failure(
    server: StandIn, answer: Callable[[int], Any], status: int, hint: bool
) -> None:
    server.tools = ["search"]
    server.call = answer(status)
    _own({"type": "http", "url": server.url})

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        assert (await tools.provision({"server_name": "own"})).ok
        return await tools.invoke({"tool_id": "own::search", "arguments": {}})

    called = _run(Path.cwd(), scenario)
    assert not called.ok
    assert (called.feedback_hint is not None) is hint


def test_each_of_two_calls_at_once_has_its_own_status(server: StandIn) -> None:
    server.tools = ["login", "broken"]
    both = threading.Barrier(2, timeout=10)

    def call(message: dict[str, Any]) -> Answer:
        both.wait()
        status = 401 if message["params"]["name"] == "login" else 500
        return _refuse(status)(message)

    server.call = call
    _own({"type": "http", "url": server.url})

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        assert (await tools.provision({"server_name": "own"})).ok
        answers = []
        for _ in range(5):
            answers += await asyncio.gather(
                *(
                    tools.invoke({"tool_id": f"own::{name}", "arguments": {}})
                    for name in server.tools
                )
            )
        return answers

    hints = [a.feedback_hint is not None for a in _run(Path.cwd(), scenario)]
    assert hints == [False, True] * 5


def test_a_call_refused_after_a_redirect_is_no_technical_failure(
    server: StandIn,
) -> None:
    server.tools = ["search"]
    answers = [_refuse(307, location="/moved"), _refuse(401)]
    server.call = lambda message: answers.pop(0)(message)
    _own({"type": "http", "url": server.url})

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        assert (await tools.provision({"server_name": "own"})).ok
        return await tools.invoke({"tool_id": "own::search", "arguments": {}})

    called = _run(Path.cwd(), scenario)
    assert answers == []
    assert not called.ok and called.feedback_hint is None


def test_a_refusal_after_the_timeout_leaves_nothing_behind(server: StandIn) -> None:
    server.tools = ["search"]
    timed_out = threading.Event()
    sent: list[int] = []

    def call(message: dict[str, Any]) -> Answer:
        sent.append(message["id"])
        timed_out.wait(10)
        return _refuse(401)(message)

    server.call = call
    _own({"type": "http", "url": server.url})

    async def scenario(tools: GatewayTools, manager: ClientManager) -> list[str]:
        await tools.refresh({})
        assert (await tools.provision({"server_name": "own"})).ok
        managed = manager._clients["own"]
        client, seen = managed.remote_http_client, asyncio.Event()
        assert client is not None

        async def after_pmcp(response: Any) -> None:
            if response.status_code == 401:
                seen.set()

        client.event_hooks = {"response": [*client.event_hooks["response"], after_pmcp]}
        call = {"tool_id": "own::search", "arguments": {}}
        called = await tools.invoke({**call, "options": {"timeout_ms": 1000}})
        assert not called.ok
        timed_out.set()
        await asyncio.wait_for(seen.wait(), 10)
        values = {f.name: getattr(managed, f.name) for f in dataclasses.fields(managed)}
        return [
            name
            for name, value in values.items()
            if isinstance(value, (dict, set, list)) and sent[0] in value
        ]

    try:
        assert _run(Path.cwd(), scenario) == []
    finally:
        timed_out.set()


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
    advice = _key_advice(status, ENV_VAR)
    said = f"The server refused the connection (HTTP {status}). {advice}"
    assert output.message.endswith(said)
    assert output.next_step == _then_connect(advice, NAME)
    shown = output.model_dump_json() + health.model_dump_json() + caplog.text
    assert KEY not in shown and SAID not in shown


@pytest.mark.parametrize("kind", ["http", "sse"])
def test_a_refused_entry_of_the_users_names_its_variables(
    server: StandIn, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    monkeypatch.setenv("A_TOKEN", KEY)
    monkeypatch.setenv("B_API_KEY", KEY)
    server.initialize = _refuse(401)
    headers = {"X-Key": "${B_API_KEY}", "Authorization": "Bearer ${A_TOKEN}"}
    _own({"type": kind, "url": server.url, "headers": headers})
    output, health = _connect()
    assert not output.ok
    [error] = output.errors
    advice = _key_advice(401, "A_TOKEN", "B_API_KEY")
    assert error.endswith(f"The server refused the connection (HTTP 401). {advice}")
    assert output.next_step == _then_connect(advice, "own")
    assert health.next_step == output.next_step
    shown = output.model_dump_json() + health.model_dump_json()
    assert KEY not in shown and SAID not in shown


@pytest.mark.parametrize("kind", ["http", "sse"])
@pytest.mark.parametrize(
    ("headers", "login", "status"),
    [({}, "", 401), ({}, "", 403), ({"X-Key": KEY}, "", 401), ({}, KEY, 401)],
)
def test_a_refused_entry_without_a_variable_is_told_of_the_login(
    server: StandIn, headers: dict[str, str], login: str, status: int, kind: str
) -> None:
    server.initialize = _refuse(status)
    url = f"{server.url}?api_key={login}" if login else server.url
    _own({"type": kind, "url": url, "headers": headers})
    output, health = _connect()
    asks = "asks" if status == 401 else "may ask"
    advice = (
        f"It {asks} for a login. Check the login in the entry's headers or URL, or "
        "add one."
    )
    assert not output.ok
    assert output.errors[0].endswith(f"(HTTP {status}). {advice}")
    assert output.next_step == _then_connect(advice, "own")
    assert KEY not in output.model_dump_json() + health.model_dump_json()


def _hosted_with_a_key() -> list[str]:
    servers = load_manifest().servers.items()
    return [name for name, entry in servers if entry.url and entry.headers]


@pytest.mark.parametrize("name", _hosted_with_a_key())
def test_the_redaction_leaves_the_sentence_whole(name: str) -> None:
    entry = load_manifest().servers[name]
    config = RemoteMcpServerConfig(type="http", url=entry.url, headers=entry.headers)
    for status in (400, 401, 403, None):
        refused = ConnectionRefused(config, status)
        assert refused.advice == _key_advice(status, entry.env_var)
        shown = describe_exception(refused)
        assert shown == str(refused) and "[REDACTED]" not in shown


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


_ELICITATION = {
    "mode": "url",
    "elicitationId": "1",
    "url": "https://login.example.com/start",
    "message": "Sign in",
}
_SIGN_IN = {"code": -32042, "data": {"elicitations": [_ELICITATION]}}


@pytest.mark.parametrize(
    ("error", "auth_state"),
    [
        ({"message": "Sign in first", **_SIGN_IN}, None),
        ({"code": -32000, "message": json.dumps(_SIGN_IN)}, "elicitation_required"),
        ({"code": -32000, "message": "WWW-Authenticate: Bearer"}, "missing_auth"),
    ],
)
def test_a_refusal_with_sign_in_data_keeps_its_own_answer(
    server: StandIn, error: dict[str, Any], auth_state: str | None
) -> None:
    """The user has to sign in then, not to check a key."""
    server.initialize = lambda message: (
        401,
        {},
        {"jsonrpc": "2.0", "id": message["id"], "error": error},
    )
    output, _ = _provision()
    assert not output.ok
    assert "refused the connection" not in output.message
    assert ENV_VAR not in (output.next_step or "")
    assert auth_state is None or output.auth_state == auth_state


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
    assert output.next_step == _then_connect(_key_advice(None, ENV_VAR), NAME)
    shown = output.model_dump_json() + health.model_dump_json()
    assert KEY not in shown and SAID not in shown


def test_the_same_from_an_address_without_a_key_points_at_the_address(
    server: StandIn,
) -> None:
    server.initialize = lambda message: _reply(message, NO_ANSWER[0])
    _own({"type": "http", "url": server.url})
    output, _ = _connect()
    assert not output.ok
    advice = (
        "Check the address of its entry, and the login in the entry's headers or URL "
        "if it has one."
    )
    assert output.next_step == _then_connect(advice, "own")


_LOCAL = """
import json, sys
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"tools": []}
    if "says" in sys.argv:
        error = {"code": -32000, "message": sys.argv[-1]}
        reply = {"jsonrpc": "2.0", "id": message["id"], "error": error}
        print(json.dumps(reply), flush=True)
        continue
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


def _says(text: str) -> Callable[[dict[str, Any]], Answer]:
    def answer(message: dict[str, Any]) -> Answer:
        error = {"code": -32000, "message": text}
        return 200, {}, {"jsonrpc": "2.0", "id": message["id"], "error": error}

    return answer


@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("status", [401, None])
def test_a_servers_own_sentence_is_never_the_next_step(
    server: StandIn, tmp_path: Path, local: bool, status: int | None
) -> None:
    """The next step is pmcp's, also when the error reads like pmcp's own."""
    own = RemoteMcpServerConfig(type="http", url=server.url)
    text = f"{ConnectionRefused(own, status)} {SAID}"
    server.initialize = _says(text)
    _own({"type": "http", "url": server.url})
    if local:
        script = tmp_path / "local.py"
        script.write_text(_LOCAL)
        _own({"command": sys.executable, "args": [str(script), "says", text]})
    output, health = _connect()
    assert not output.ok and SAID in output.errors[0]
    assert SAID not in (output.next_step or "") + (health.next_step or "")
    assert ConnectionRefused(own, status).advice not in (output.next_step or "")


def test_a_refusal_is_forgotten_with_the_next_start(server: StandIn) -> None:
    server.initialize = _refuse(401)

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        first = await tools.provision({"server_name": NAME})
        server.initialize = _refuse(404)
        return first, await tools.provision({"server_name": NAME})

    first, second = _run(Path.cwd(), scenario)
    assert first.next_step == _then_connect(_key_advice(401, ENV_VAR), NAME)
    assert "the server's URL" in second.next_step


def test_a_start_that_ends_before_the_server_forgets_it_too(
    server: StandIn, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.initialize = _refuse(401)
    monkeypatch.setenv("MY_KEY", KEY)
    entry = RemoteMcpServerConfig(
        type="http", url=server.url, headers={"X-Key": "${MY_KEY}"}
    )
    config = ResolvedServerConfig(name="own", source="user", config=entry)

    async def scenario(_: GatewayTools, manager: ClientManager) -> list[str | None]:
        found = []
        for _attempt in range(2):
            assert await manager.connect_all([config])
            status = manager.get_server_status("own")
            assert status is not None
            found.append(status.refusal_advice)
            monkeypatch.delenv("MY_KEY", raising=False)
        return found

    assert _run(Path.cwd(), scenario) == [_key_advice(401, "MY_KEY"), None]


def test_a_valid_server_without_tools_stays_connected(server: StandIn) -> None:
    output, health = _provision()
    assert output.ok and output.status == "complete"
    assert output.message == f"Remote server '{NAME}' connected with 0 tools."
    assert [row.status for row in health.servers if row.name == NAME] == ["online"]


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
        note = f"pmcp lists at most 3 tools per server and left out {left_out}."
        assert (note in output.message) == bool(left_out)
        assert ("limits.max_tools_per_server" in output.message) == bool(left_out)
        assert ("left out" in output.message) == bool(left_out)


def test_what_pmcp_cannot_read_was_not_left_out_by_the_limit() -> None:
    manager = ClientManager(max_tools_per_server=3)
    good = [{"name": f"t{n}", "inputSchema": {"type": "object"}} for n in range(4)]
    unusable = {**good[3], "annotations": "none"}
    manager._index_tools("own", [*good[:3], {"name": "x"}, {}, good[0]])
    assert manager.tools_left_out("own") == (0, 3)
    manager._index_tools("own", [*good[:2], unusable])
    assert manager.tools_left_out("own") == (0, 3)
    manager._index_tools("own", [*good, {}])
    assert manager.tools_left_out("own") == (1, 3)


def test_the_setting_the_answer_names_raises_the_limit(tmp_path: Path) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text("limits:\n  max_tools_per_server: 200\n")
    assert PolicyManager(policy).get_max_tools_per_server() == 200


# --- the catalog -------------------------------------------------------------


def test_the_catalog_has_the_corrected_entries() -> None:
    servers = load_manifest().servers
    assert "algolia-docsearch" not in servers
    risk = servers["next-devtools"].risk
    assert risk is not None
    assert "can clear its caches" in risk.why and not risk.can
