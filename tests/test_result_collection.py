"""Registered legacy task responses with a scripted peer. No host reader runs here."""

import asyncio
import json
from unittest.mock import AsyncMock

from mcp.types import CallToolRequestParams, PaginatedRequestParams
import pytest

from pmcp.server import GatewayServer
from tests.test_server import _make_ctx
from tests.test_task_units import SERVER, TOOL_ID, _manager

pytestmark = pytest.mark.timeout(60)

LOOKUP = {"server_name": SERVER, "task_id": "tern-1"}
DONE = {"taskId": "tern-1", "status": "completed"}
CONTEXT = {"tenant": "birds"}
PAGE = {
    "markdown": "# Birds\nA tern nests on sand.",
    "metadata": {"sourceURL": "https://example.test/tern"},
}
PEER = {
    "content": [{"type": "text", "text": json.dumps(PAGE, separators=(",", ":"))}],
    "structuredContent": PAGE,
    "isError": False,
}


async def _gateway(tmp_path, *, collection=True):
    controls = ["health", "catalog_search", "describe", "invoke"]
    if collection:
        controls += ["tasks_get", "tasks_result"]
    allowed = [f"gateway.{name}" for name in controls]
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"gateway_tools": {"allowlist": allowed}}))
    server = GatewayServer(
        project_root=tmp_path, policy_path=policy, cache_dir=tmp_path
    )
    manager = server._client_manager
    spec = _manager()  # Task-capable 2025-11-25 connection.
    manager._clients = spec._clients
    manager._servers = spec._servers
    manager._tools = spec._tools
    manager._tools[TOOL_ID].execution = {"taskSupport": "required"}
    send = AsyncMock()
    manager._send_request = send  # type: ignore[method-assign]
    server._create_server()
    ctx = _make_ctx()
    listing = server._server.get_request_handler("tools/list")
    advertised = await listing.handler(ctx, PaginatedRequestParams())
    assert {tool.name for tool in advertised.tools} == set(allowed)
    entry = server._server.get_request_handler("tools/call")

    async def call(name, **arguments):
        params = CallToolRequestParams(name=f"gateway.{name}", arguments=arguments)
        response = await entry.handler(ctx, params)
        (block,) = response.content
        assert block.type == "text"
        answer = json.loads(block.text)
        assert response.is_error is (answer.get("ok") is False)
        return answer

    return manager, send, call


async def test_four_controls_expose_required_execution_without_collection(tmp_path):
    _, send, call = await _gateway(tmp_path, collection=False)
    card = await call("describe", tool_id=TOOL_ID)
    assert card["execution"]["taskSupport"] == "required"
    send.assert_not_awaited()  # Stop here, before creation.


async def _create(send, call, status="completed"):
    send.return_value = {"task": {**DONE, "status": status, "pollInterval": 10}}
    created = await call(
        "invoke",
        tool_id=TOOL_ID,
        arguments={"url": "https://example.test/tern"},
        task={"requestor_context": CONTEXT},
    )
    assert created["ok"] is True and not created["errors"]
    assert created["tool_id"] == TOOL_ID and created["result"] is None
    assert created["truncated"] is False
    task = created["task"]
    assert (task["task_id"], task["status"]) == ("tern-1", status)
    assert task["poll_interval"] == 0.01
    assert "connection_id" not in task and "_connection_id" not in task
    return task


@pytest.mark.parametrize("initial", ["working", "completed"])
@pytest.mark.parametrize("peer_error", [False, True])
async def test_collection_envelope_and_request_budget(tmp_path, initial, peer_error):
    manager, send, call = await _gateway(tmp_path)
    connection = manager._clients[SERVER]
    task = await _create(send, call, initial)
    peer = {**PEER, "isError": peer_error}
    if initial == "working":
        await asyncio.sleep(task["poll_interval"])
        send.return_value = {"task": DONE}
        status = await call("tasks_get", **LOOKUP)
        assert status["ok"] is True and not status["errors"]
        assert status["task"]["task_id"] == task["task_id"]
        assert status["task"]["status"] == "completed"
        # A taskless peer result costs one more get inside collection.
        send.side_effect = [peer, {"task": DONE}]
        expected = ["tools/call", "tasks/get", "tasks/result", "tasks/get"]
    else:
        send.return_value = {"task": DONE, "result": peer}
        expected = ["tools/call", "tasks/result"]

    collected = await call("tasks_result", **LOOKUP)
    assert [req.args[1] for req in send.await_args_list] == expected
    for req in send.await_args_list:
        client, method, params = req.args
        assert client is connection
        assert params["task"]["requestorContext"] == CONTEXT
        if method == "tools/call":
            assert params["arguments"] == {"url": PAGE["metadata"]["sourceURL"]}
        else:
            assert params["taskId"] == task["task_id"]

    assert collected["ok"] is not peer_error
    assert bool(collected["errors"]) is peer_error
    assert collected["truncated"] is False
    assert collected["task"]["task_id"] == task["task_id"]
    assert collected["task"]["status"] == "completed"
    assert collected["result"] == peer
    assert collected["result"]["isError"] is peer_error


async def test_stale_record_blocks_collection_on_replacement(tmp_path):
    manager, send, call = await _gateway(tmp_path)
    await _create(send, call)
    manager._clients[SERVER] = _manager()._clients[SERVER]
    result = await call("tasks_result", **LOOKUP)
    assert result["ok"] is False and "reconnected" in result["errors"][0]
    assert result["task"] is None and result["result"] is None
    send.assert_awaited_once()


async def _collect_with_fallback(tmp_path, wire, fallback):
    _, send, call = await _gateway(tmp_path)
    await _create(send, call)
    send.side_effect = [wire, fallback]
    result = await call("tasks_result", **LOOKUP)
    assert [req.args[1] for req in send.await_args_list] == [
        "tools/call",
        "tasks/result",
        "tasks/get",
    ]
    return result


@pytest.mark.parametrize(
    "fallback",
    [
        pytest.param({}, id="missing"),
        pytest.param({**DONE, "taskId": "other"}, id="wrong-id"),
        pytest.param(TimeoutError("interrupted collection"), id="interrupted"),
        *[
            pytest.param({**DONE, "status": state}, id=state)
            for state in ("working", "input_required", "failed", "cancelled", "unknown")
        ],
    ],
)
async def test_fallback_cannot_reuse_completion_from_creation(tmp_path, fallback):
    result = await _collect_with_fallback(tmp_path, PEER, fallback)
    if not fallback or isinstance(fallback, TimeoutError):
        # The page arrived before the status lookup failed. Permit a future
        # lossless response, but never infer completion from creation.
        assert result["task"] is None
        if result["result"] is None:
            assert result["ok"] is False and result["errors"]
        else:
            assert result["result"] == PEER
    elif fallback["taskId"] != LOOKUP["task_id"]:
        assert result["task"] is None
    else:
        assert result["task"]["status"] == fallback["status"]


@pytest.mark.parametrize(
    ("original", "projection"),
    [
        pytest.param(None, None, id="null"),
        pytest.param("null", None, id="text-null"),
        pytest.param(0, 0, id="zero"),
        pytest.param("0", 0, id="text-zero"),
        pytest.param(json.dumps(json.dumps(PEER)), PEER, id="double-json"),
        pytest.param({"result": PEER, "content": []}, PEER, id="business-result"),
    ],
)
async def test_ambiguous_collection_values(tmp_path, original, projection):
    # A bare business reply can lose what is beside its own "result" key, unless
    # it is a failure (tests/test_failed_calls.py).
    wire = original if isinstance(original, dict) else {"result": original}
    collected = await _collect_with_fallback(tmp_path, wire, DONE)
    assert collected["ok"] is True and not collected["errors"]
    assert collected["task"]["task_id"] == "tern-1"
    assert collected["truncated"] is False
    # The legacy projection can coincide with a different original. Allow
    # lossless delivery too. Neither proves a page was successfully retrieved.
    value = collected["result"]
    assert (type(value), value) in [
        (type(original), original),
        (type(projection), projection),
    ]
