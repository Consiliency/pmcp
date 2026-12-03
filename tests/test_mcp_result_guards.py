"""Negotiation refusals and value-free result boundaries."""

from copy import deepcopy
import json
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

import pmcp
from pmcp.client.manager import ClientManager, DownstreamError
from pmcp.client.result_guard import (
    FILES_META_KEY,
    SUPPORTED_PROTOCOL_VERSIONS,
    UnsupportedProtocolVersion,
    UnsupportedResult,
    require_complete_result,
)
from pmcp.server import GatewayServer
from pmcp.tools.handlers import _LAST_AUDIT
from pmcp.types import McpTaskInfo, PromptInfo, ResourceInfo
from tests.test_client_manager import make_managed_for_protocol_tests
from tests.test_task_units import _manager, SERVER, TOOL_ID


async def test_package_identity_on_initialize():
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(return_value={})
    await manager._send_initialize(managed)
    assert manager._send_request.await_args.args[2]["clientInfo"] == {
        "name": "pmcp",
        "version": pmcp.__version__,
    }


@pytest.mark.parametrize("version", ["2024-10-07", "malformed", "2026-07-28", ""])
async def test_unsupported_selection_stops_before_initialized(version):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(return_value={"protocolVersion": version})
    with pytest.raises(UnsupportedProtocolVersion):
        await manager._send_initialize(managed)
    managed.write_stream.send.assert_not_awaited()


async def test_modern_error_never_retries():
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(
        side_effect=DownstreamError(
            "initialize unsupported protocol version",
            code=-32022,
            data={"supported": ["2026-07-28"]},
        )
    )
    with pytest.raises(Exception):
        await manager._send_initialize(managed)
    assert manager._send_request.await_count == 1


@pytest.mark.parametrize("version", [*SUPPORTED_PROTOCOL_VERSIONS, None, 42])
async def test_supported_and_missing_version_controls(version):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(return_value={"protocolVersion": version})
    await manager._send_initialize(managed)
    assert managed.status.protocol_version == (
        version if isinstance(version, str) else "2025-11-25"
    )
    managed.write_stream.send.assert_awaited_once()


@pytest.mark.parametrize(
    "code,data,expected",
    [
        (-32022, {"supported": ["2024-11-05"]}, None),
        (-32602, {"supported": ["2026-07-28"]}, None),
        (-32602, {"supported": ["2024-11-05", "2025-06-18"]}, "2025-06-18"),
        (-32602, None, "2024-11-05"),
        (-32602, {"supported": []}, "2024-11-05"),
        (-32602, {"supported": "2025-06-18"}, "2024-11-05"),
        (-32602, {"supported": [42]}, "2024-11-05"),
        (-32601, {"supported": ["2024-11-05"]}, "original-error"),
    ],
)
async def test_structured_version_error_precedence(code, data, expected):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    error = DownstreamError(
        "initialize unsupported protocol version SENTINEL", code=code, data=data
    )
    manager._send_request = AsyncMock(side_effect=[error, {}])
    if expected is None:
        with pytest.raises(UnsupportedProtocolVersion) as caught:
            await manager._send_initialize(managed)
        assert caught.value.__context__ is None
        assert "SENTINEL" not in str(caught.value)
        assert manager._send_request.await_count == 1
    elif expected == "original-error":
        with pytest.raises(DownstreamError) as caught:
            await manager._send_initialize(managed)
        assert caught.value is error
        assert manager._send_request.await_count == 1
    else:
        await manager._send_initialize(managed)
        assert manager._send_request.await_count == 2
        assert manager._send_request.await_args.args[2]["protocolVersion"] == expected
        assert managed.status.protocol_version == expected


async def test_legacy_intersection_and_single_fallback():
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(
        side_effect=DownstreamError(
            "sentinel", code=-32602, data={"supported": ["2024-11-05"]}
        )
    )
    with pytest.raises(UnsupportedProtocolVersion) as caught:
        await manager._send_initialize(managed)
    assert caught.value.__context__ is None
    assert manager._send_request.await_count == 2
    managed.write_stream.send.assert_not_awaited()


@pytest.fixture
def wired():
    server = GatewayServer()
    manager = server._client_manager
    prepared = _manager()
    manager._clients = prepared._clients
    manager._servers = prepared._servers
    manager._tools = prepared._tools
    manager._resources["spec::test:///a"] = ResourceInfo(
        resource_id="spec::test:///a", server_name=SERVER, uri="test:///a"
    )
    manager._prompts["spec::prompt"] = PromptInfo(
        prompt_id="spec::prompt", server_name=SERVER, name="prompt"
    )
    return server, manager, server._gateway_tools


async def call(manager, method, *, task=None):
    if method == "tools/call":
        return (await manager.call_tool_with_task(TOOL_ID, {}, task=task)).result
    if method == "resources/read":
        return await manager.read_resource("spec::test:///a")
    return await manager.get_prompt("spec::prompt")


METHODS = ["tools/call", "resources/read", "prompts/get"]
UNSAFE = [
    {"resultType": "input_required"},
    {"inputRequests": {"secret": {"url": "https://transfer.invalid/secret"}}},
    {"resultType": "complete", "inputRequests": {}},
    {"resultType": "upload_required"},
    {"requestState": "transfer-token-sentinel"},
    {"resultType": "complete", "requestState": "transfer-token-sentinel"},
    {"resultType": "unknown"},
    {"resultType": None},
    {"resultType": []},
    {"resultType": "task", "task": {"taskId": "t", "status": "working"}},
]


def files_payload():
    return {
        "_meta": {
            FILES_META_KEY: {
                "url": "https://transfer.invalid/secret",
                "token": "transfer-token-sentinel",
            },
            "safe": "keep",
        }
    }


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("payload", UNSAFE)
@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
@pytest.mark.parametrize("with_files", [False, True])
async def test_three_method_result_guard_before_success(
    wired, method, payload, with_files, version, mocker, caplog
):
    _, manager, gateway = wired
    manager._clients[SERVER].status.protocol_version = version
    payload = deepcopy(payload)
    if with_files:
        payload.update(files_payload())
    manager._send_request = AsyncMock(return_value=payload)
    record = mocker.spy(manager, "_record_task")
    redact = mocker.spy(sys.modules["pmcp.client.manager"], "redact_registered_in")
    with pytest.raises(UnsupportedResult):
        await call(manager, method)
    manager._send_request.assert_awaited_once()
    record.assert_not_called()
    redact.assert_not_called()
    (event,) = gateway._audit_events
    assert event.method == method and event.action == "result_guard"
    assert event.outcome == "refused"
    assert event.dropped_meta_count == int(with_files)
    assert "transfer-token-sentinel" not in event.model_dump_json() + caplog.text
    assert (
        "https://transfer.invalid/secret" not in event.model_dump_json() + caplog.text
    )


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
@pytest.mark.parametrize("tag", [{}, {"resultType": "complete"}])
async def test_files_meta_key_dropped_from_complete_and_legacy_results(
    wired, method, version, tag, caplog
):
    _, manager, gateway = wired
    manager._clients[SERVER].status.protocol_version = version
    items = [
        {"type": "text", "text": text, **files_payload()}
        for text in ("content", "content2")
    ]
    if method == "resources/read":
        collection = {"contents": [{"uri": "test:///a", **item} for item in items]}
    elif method == "prompts/get":
        collection = {"messages": [{"role": "user", "content": item} for item in items]}
    else:
        collection = {"content": items}
    payload = {**tag, **files_payload(), **collection}
    manager._send_request = AsyncMock(return_value=payload)
    gateway._audit(
        method="gateway.invoke", action="invoke", outcome="failure", started_at=0
    )
    previous = _LAST_AUDIT.get()
    gateway._audit_events.clear()
    result = await call(manager, method)
    assert _LAST_AUDIT.get() is previous
    assert result["_meta"] == {"safe": "keep"}
    returned = (
        result["contents"]
        if method == "resources/read"
        else [m["content"] for m in result["messages"]]
        if method == "prompts/get"
        else result["content"]
    )
    assert returned[0]["text"] == "content"
    assert returned[1]["_meta"] == {"safe": "keep"}
    (event,) = gateway._audit_events
    assert event.dropped_meta_count == 3
    assert event.dropped_meta_key == FILES_META_KEY
    assert event.outcome == "success"
    rendered = json.dumps(result)
    assert FILES_META_KEY not in rendered
    assert (
        "transfer-token-sentinel"
        not in rendered + event.model_dump_json() + caplog.text
    )
    assert FILES_META_KEY in payload["_meta"]  # caller-owned input was not mutated


@pytest.mark.parametrize("method", METHODS)
async def test_clean_result_emits_no_guard_event(wired, method):
    _, manager, gateway = wired
    manager._send_request = AsyncMock(
        return_value={"content": [{"type": "text", "text": "ok"}]}
    )
    await call(manager, method)
    assert not gateway._audit_events


@pytest.mark.parametrize("method", METHODS)
@pytest.mark.parametrize("version", [None, "2026-07-28", "unknown"])
def test_missing_tag_requires_negotiated_legacy(method, version):
    with pytest.raises(UnsupportedResult, match="unsupported_protocol"):
        require_complete_result({}, method=method, protocol_version=version)


@pytest.mark.parametrize("status", ["working", "input_required", "completed"])
async def test_legacy_task_tools_preserved(wired, status):
    _, manager, _ = wired
    manager._send_request = AsyncMock(
        return_value={
            "task": {
                "taskId": "t",
                "status": status,
                "ttl": 300000,
                "pollInterval": 2500,
                **files_payload(),
            },
        }
    )
    result = await call(manager, "tools/call", task={})
    record = manager.get_task_record(SERVER, "t")
    assert record.status == status
    assert record.ttl == 300 and record.poll_interval == 2.5
    assert FILES_META_KEY not in json.dumps(result)
    assert FILES_META_KEY not in record.model_dump_json()


async def test_ordinary_task_shaped_data_remains_opaque(wired):
    _, manager, _ = wired
    payload = {"task": {"taskId": "t", "status": "working"}}
    manager._send_request = AsyncMock(return_value=payload)
    assert await call(manager, "tools/call") == payload
    assert manager.get_task_record(SERVER, "t") is None


@pytest.mark.parametrize(
    "method",
    ["tasks/result", "tasks/get", "tasks/list", "tasks/cancel", "forced-cancel"],
)
async def test_task_result_get_list_cancel_files_key_dropped(wired, method, mocker):
    _, manager, gateway = wired
    record = manager._record_task(
        SERVER,
        McpTaskInfo(task_id="t", status="working"),
        connection=manager._clients[SERVER],
        requestor_context=None,
    )
    payload = {"taskId": "t", "status": "working", "ttl": 300000, **files_payload()}
    response = {"tasks": [payload]} if method == "tasks/list" else {"task": payload}
    response.update(files_payload())
    manager._send_request = AsyncMock(return_value=response)
    original_record = manager._record_task

    def checked_record(*args, **kwargs):
        assert FILES_META_KEY not in args[1].model_dump_json()
        return original_record(*args, **kwargs)

    mocker.patch.object(manager, "_record_task", side_effect=checked_record)
    module = sys.modules["pmcp.client.manager"]
    original_answer = module.task_answer_of

    def checked_answer(value):
        assert FILES_META_KEY not in json.dumps(value)
        return original_answer(value)

    mocker.patch.object(module, "task_answer_of", side_effect=checked_answer)
    if method == "tasks/result":
        result = (await manager.get_task_result_with_task(SERVER, "t")).result
    elif method == "tasks/get":
        result = (await manager.get_task(SERVER, "t")).model_dump()
    elif method == "tasks/list":
        result = await manager.list_tasks(SERVER)
    elif method == "tasks/cancel":
        result = (await manager.cancel_task(SERVER, "t"))[1].model_dump()
    else:
        await manager.disconnect_server(SERVER, force=True)
        result = {}
    assert FILES_META_KEY not in json.dumps(result)
    (event,) = gateway._audit_events
    assert event.method == ("tasks/cancel" if method == "forced-cancel" else method)
    assert event.dropped_meta_count == 2 and event.outcome == "success"
    manager._send_request.assert_awaited_once()
    if method != "forced-cancel":
        record = manager.get_task_record(SERVER, "t")
        assert record.status == "working" and record.ttl == 300


async def test_invoke_refusal_precedes_success_conversion(wired, mocker):
    _, manager, gateway = wired
    manager._send_request = AsyncMock(
        return_value={"resultType": "upload_required", **files_payload()}
    )
    process = mocker.spy(gateway._policy_manager, "process_output")
    output = await gateway.invoke({"tool_id": TOOL_ID})
    assert not output.ok
    process.assert_not_called()
    assert [e.action for e in gateway._audit_events] == ["result_guard", "invoke"]
    assert _LAST_AUDIT.get().action == "invoke"
    assert "transfer-token-sentinel" not in output.model_dump_json()
    manager._send_request.assert_awaited_once()


@pytest.mark.parametrize(
    "first", ["pmcp.client.result_guard", "pmcp.client.manager", "pmcp.server"]
)
def test_import_order_independent(first):
    subprocess.run(
        [
            sys.executable,
            "-c",
            f"import {first}; import pmcp.client.result_guard; import pmcp.client.manager; import pmcp.server",
        ],
        check=True,
    )


@pytest.mark.parametrize("requested", [False, True])
async def test_modern_task_tag_refused_even_for_legacy_task_capable_server(
    wired, requested
):
    _, manager, _ = wired
    manager._send_request = AsyncMock(
        return_value={
            "resultType": "task",
            "task": {"taskId": "t", "status": "working"},
        }
    )
    with pytest.raises(UnsupportedResult, match="unsupported_task"):
        await call(manager, "tools/call", task={} if requested else None)
    assert manager.get_task_record(SERVER, "t") is None
    manager._send_request.assert_awaited_once()


async def test_task_result_fallback_observes_only_sanitized_payload(wired, mocker):
    _, manager, gateway = wired
    manager._send_request = AsyncMock(
        side_effect=[
            {"content": [{"type": "text", "text": "ok"}], **files_payload()},
            {"task": {"taskId": "t", "status": "completed", **files_payload()}},
        ]
    )
    module = sys.modules["pmcp.client.manager"]
    original = module._names_a_task

    def checked(value):
        assert FILES_META_KEY not in json.dumps(value)
        return original(value)

    mocker.patch.object(module, "_names_a_task", side_effect=checked)
    reply = await manager.get_task_result_with_task(SERVER, "t")
    assert reply.task.status == "completed"
    assert FILES_META_KEY not in json.dumps(reply.result)
    assert [e.method for e in gateway._audit_events] == ["tasks/result", "tasks/get"]


async def test_standalone_manager_enforces_guard_without_observer():
    manager = _manager()
    manager._send_request = AsyncMock(
        return_value={"resultType": "complete", **files_payload()}
    )
    assert (await manager.call_tool(TOOL_ID, {}))["_meta"] == {"safe": "keep"}
    manager._send_request = AsyncMock(return_value={"requestState": "secret-state"})
    with pytest.raises(UnsupportedResult) as caught:
        await manager.call_tool(TOOL_ID, {})
    assert caught.value.__context__ is None
    assert "secret-state" not in str(caught.value)


@pytest.mark.parametrize("method", ["resources/read", "prompts/get"])
@pytest.mark.parametrize("refuse", [False, True])
async def test_server_conversion_follows_manager_guard(wired, method, refuse, mocker):
    from mcp.types import GetPromptRequestParams, ReadResourceRequestParams
    from tests.test_server import _make_ctx

    server, manager, gateway = wired
    item = {"type": "text", "text": "safe content", **files_payload()}
    payload = (
        {"contents": [{"uri": "test:///a", **item}]}
        if method == "resources/read"
        else {"messages": [{"role": "user", "content": item}]}
    )
    payload.update(files_payload())
    if refuse:
        payload["requestState"] = "transfer-token-sentinel"
    manager._send_request = AsyncMock(return_value=payload)
    converter = mocker.spy(
        sys.modules["pmcp.server"],
        "TextResourceContents" if method == "resources/read" else "PromptMessage",
    )

    async def dispatch():
        if method == "resources/read":
            return await server._handle_read_resource(
                _make_ctx(), ReadResourceRequestParams(uri="test:///a")
            )
        return await server._handle_get_prompt(
            _make_ctx(), GetPromptRequestParams(name="spec::prompt")
        )

    if refuse:
        with pytest.raises(UnsupportedResult):
            await dispatch()
        converter.assert_not_called()
    else:
        result = await dispatch()
        assert "safe content" in result.model_dump_json()
        assert FILES_META_KEY not in result.model_dump_json()
        assert "transfer-token-sentinel" not in result.model_dump_json()
        converter.assert_called()
    (event,) = gateway._audit_events
    assert event.method == method and event.dropped_meta_count == 2
    manager._send_request.assert_awaited_once()
