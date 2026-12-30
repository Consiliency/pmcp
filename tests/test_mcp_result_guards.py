"""Negotiation refusals and value-free result boundaries."""

from copy import deepcopy
import json
import subprocess
import sys
from unittest.mock import AsyncMock

import pytest

import pmcp
from pmcp.client.manager import ClientManager, DownstreamError, MissingProtocolVersion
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
    manager._send_request = AsyncMock(return_value={"protocolVersion": "2025-11-25"})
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
    with pytest.raises(UnsupportedProtocolVersion):
        await manager._send_initialize(managed)
    assert manager._send_request.await_count == 1


@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
async def test_a_supported_version_is_recorded(version):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(return_value={"protocolVersion": version})
    await manager._send_initialize(managed)
    assert managed.status.protocol_version == version
    managed.write_stream.send.assert_awaited_once()


@pytest.mark.parametrize(
    "result", [{}, {"protocolVersion": None}, {"protocolVersion": 42}]
)
async def test_a_missing_version_stops_before_initialized(result):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(return_value=result)
    with pytest.raises(MissingProtocolVersion):
        await manager._send_initialize(managed)
    managed.write_stream.send.assert_not_awaited()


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
    manager._send_request = AsyncMock(
        side_effect=[error, {"protocolVersion": expected}]
    )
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
    ({"resultType": "input_required"}, "interaction_required"),
    (
        {"inputRequests": {"secret": {"url": "https://transfer.invalid/secret"}}},
        "interaction_required",
    ),
    ({"resultType": "complete", "inputRequests": {}}, "interaction_required"),
    ({"resultType": "upload_required"}, "interaction_required"),
    ({"requestState": "transfer-token-sentinel"}, "interaction_required"),
    (
        {"resultType": "complete", "requestState": "transfer-token-sentinel"},
        "interaction_required",
    ),
    ({"resultType": "unknown"}, "unknown_result_type"),
    ({"resultType": None}, "unknown_result_type"),
    ({"resultType": []}, "unknown_result_type"),
    (
        {"resultType": "task", "task": {"taskId": "t", "status": "working"}},
        "unsupported_task",
    ),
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
@pytest.mark.parametrize("payload,reason", UNSAFE)
@pytest.mark.parametrize("version", SUPPORTED_PROTOCOL_VERSIONS)
@pytest.mark.parametrize("with_files", [False, True])
async def test_three_method_result_guard_before_success(
    wired, method, payload, reason, with_files, version, mocker, caplog
):
    _, manager, gateway = wired
    manager._clients[SERVER].status.protocol_version = version
    payload = deepcopy(payload)
    if with_files:
        payload.update(files_payload())
    manager._send_request = AsyncMock(return_value=payload)
    record = mocker.spy(manager, "_record_task")
    redact = mocker.spy(sys.modules["pmcp.client.manager"], "redact_registered_in")
    with pytest.raises(UnsupportedResult) as caught:
        await call(manager, method)
    assert caught.value.reason == reason
    manager._send_request.assert_awaited_once()
    record.assert_not_called()
    redact.assert_not_called()
    (event,) = gateway._audit_events
    assert event.method == method and event.action == "result_guard"
    assert event.server_name == SERVER
    assert event.outcome == "refused"
    assert event.result_guard_reason == reason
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
    # Legacy task endpoints sanitize metadata without classifying interaction
    # markers, including forced teardown through the same cancel boundary.
    response["requestState"] = "legacy-state"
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


_IMPORT_ORDER_CHECK = """
import sys

import {first}

# The routing module is below the client package: importing it first must not
# pull the client package in (a partially initialized manager otherwise).
if {first!r} == "pmcp.resource_routing":
    loaded = sorted(name for name in sys.modules if name.startswith("pmcp.client"))
    assert not loaded, loaded

import pmcp.resource_routing as routing
import pmcp.client.result_guard as guard
import pmcp.client.manager as manager
import pmcp.server as server
import pmcp.tools.handlers as handlers

# One sanitizer, defined in the result guard and used from there directly.
assert guard.sanitize_files_metadata.__module__ == "pmcp.client.result_guard"
assert manager.sanitize_files_metadata is guard.sanitize_files_metadata
assert handlers.sanitize_files_metadata is guard.sanitize_files_metadata
assert routing.FILES_META_KEY is guard.FILES_META_KEY is manager.FILES_META_KEY
assert not hasattr(routing, "drop_files_meta")
assert not hasattr(routing, "sanitize_files_metadata")
for module in (guard, routing):
    for value in vars(module).values():
        assert value is not manager and value is not server, module.__name__
assert all(value is not routing for value in vars(guard).values())
clean, dropped = manager.sanitize_files_metadata(
    {{"_meta": {{guard.FILES_META_KEY: {{"token": "t"}}, "safe": "keep"}}}}
)
assert (clean, dropped) == ({{"_meta": {{"safe": "keep"}}}}, 1)
"""


@pytest.mark.parametrize(
    "first",
    [
        "pmcp.resource_routing",
        "pmcp.client.result_guard",
        "pmcp.client.manager",
        "pmcp.server",
    ],
)
def test_import_order_independent(first):
    """Each module imports first in a fresh interpreter, with the Files
    sanitizer wired to the one implementation whatever the order."""
    done = subprocess.run(
        [sys.executable, "-c", _IMPORT_ORDER_CHECK.format(first=first)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_result_guard_source_imports_neither_manager_nor_routing():
    """Statically: the result guard imports neither the manager nor the
    routing module, and the routing module imports nothing from the client
    package, so no import order can find one of them half initialized."""
    import ast
    from pathlib import Path

    import pmcp.client.result_guard as guard
    import pmcp.resource_routing as routing

    def imported_modules(module) -> set[str]:
        names: set[str] = set()
        for node in ast.walk(ast.parse(Path(module.__file__).read_text())):
            if isinstance(node, ast.Import):
                names.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                assert node.level == 0, "relative import"
                names.add(node.module or "")
                names.update(f"{node.module}.{alias.name}" for alias in node.names)
        return names

    guard_imports = imported_modules(guard)
    assert not {
        name
        for name in guard_imports
        if name.startswith(("pmcp.client.manager", "pmcp.resource_routing"))
    }
    assert "pmcp.resource_routing" not in guard_imports
    assert not {
        name for name in imported_modules(routing) if name.startswith("pmcp.client")
    }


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
        *(
            (sys.modules["pmcp.server"], "TextResourceContents")
            if method == "resources/read"
            else (sys.modules["pmcp.prompt_content"], "PromptMessage")
        ),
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


@pytest.mark.parametrize("operation", ["connect", "restart", "update"])
async def test_protocol_refusal_preserves_gateway_lifecycle_contract(
    wired, operation, mocker
):
    from pmcp.types import LocalMcpServerConfig, RefreshOutput, ServerStatusEnum

    _, manager, gateway = wired
    managed = manager._clients[SERVER]
    config = managed.config.model_copy(
        update={"config": LocalMcpServerConfig(command="uvx", args=["example-mcp"])}
    )
    managed.status.status = ServerStatusEnum.OFFLINE
    mocker.patch.object(
        gateway, "_resolve_lifecycle_config", return_value=(config, None)
    )
    mocker.patch.object(
        gateway, "_resolve_lifecycle_target", return_value=(config, None, "config")
    )
    manager._connect_server = AsyncMock(side_effect=UnsupportedProtocolVersion())
    manager.disconnect_server = AsyncMock(return_value=(True, 2, None))
    gateway._run_update_probe_command = AsyncMock(return_value=(True, "ok"))
    gateway.refresh = AsyncMock(
        return_value=RefreshOutput(
            ok=True,
            servers_seen=1,
            servers_online=0,
            tools_indexed=0,
            revision_id="test",
        )
    )
    mocker.patch(
        "pmcp.tools.handlers.get_package_version", AsyncMock(return_value=(None, None))
    )
    arguments = {"server_name": SERVER}
    if operation != "connect":
        arguments["force"] = True
    output = await getattr(gateway, f"{operation}_server")(arguments)
    assert not output.ok
    expected = f"Failed to connect to {SERVER}: UnsupportedProtocolVersion: downstream protocol is unsupported"
    if operation == "update":
        assert expected in output.message
    else:
        assert output.errors == [expected]
        assert output.cancelled_request_count == (0 if operation == "connect" else 2)
    assert managed.status.status == ServerStatusEnum.ERROR
    assert managed.status.last_error == str(UnsupportedProtocolVersion())
    manager._connect_server.assert_awaited_once()


async def test_connect_all_retries_transient_downstream_error(mocker):
    manager = ClientManager()
    config, _ = make_managed_for_protocol_tests()
    manager._connect_server = AsyncMock(
        side_effect=DownstreamError("upstream unavailable", code=-32603)
    )
    sleep = mocker.patch("pmcp.client.manager.asyncio.sleep", new_callable=AsyncMock)
    errors = await manager.connect_all([config])
    assert len(errors) == 1
    assert manager._connect_server.await_count == 3
    assert [call.args[0] for call in sleep.await_args_list] == [1.0, 2.0]


@pytest.mark.parametrize("encodings", [1, 2])
async def test_tasks_result_decoded_files_metadata_removed(wired, encodings, caplog):
    _, manager, gateway = wired
    payload = {"safe": "keep", **files_payload()}
    encoded = payload
    for _ in range(encodings):
        encoded = json.dumps(encoded)
    manager._send_request = AsyncMock(
        return_value={"result": encoded, "task": {"taskId": "t", "status": "completed"}}
    )
    output = await gateway.tasks_result({"server_name": SERVER, "task_id": "t"})
    assert output.ok
    assert output.result == {"safe": "keep", "_meta": {"safe": "keep"}}
    events = list(gateway._audit_events)
    assert [event.action for event in events] == ["result_guard", "tasks_result"]
    assert events[0].dropped_meta_count == 1
    assert events[0].server_name == SERVER
    assert events[0].dropped_meta_key == FILES_META_KEY
    assert _LAST_AUDIT.get().action == "tasks_result"
    rendered = (
        output.model_dump_json()
        + "".join(event.model_dump_json() for event in events)
        + caplog.text
    )
    assert "transfer-token-sentinel" not in rendered
    assert "https://transfer.invalid/secret" not in rendered


def test_non_guard_audit_omits_drop_count(wired):
    from pmcp.types import GatewayAuditEvent

    _, _, gateway = wired
    event = GatewayAuditEvent(
        timestamp=0, method="test", action="test", outcome="success", latency_ms=0
    )
    assert "dropped_meta_count" not in event.model_dump(exclude_none=True)
    gateway._audit(method="test", action="test", outcome="success", started_at=0)
    assert "dropped_meta_count" not in gateway._audit_events[-1].model_dump(
        exclude_none=True
    )


@pytest.mark.parametrize("data", [None, {"supported": []}, {"supported": "bad"}])
async def test_invalid_initialize_params_without_version_message_do_not_fallback(data):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    error = DownstreamError("invalid clientInfo", code=-32602, data=data)
    manager._send_request = AsyncMock(side_effect=[error, {}])
    with pytest.raises(DownstreamError) as caught:
        await manager._send_initialize(managed)
    assert caught.value is error
    manager._send_request.assert_awaited_once()


@pytest.mark.parametrize("alternatives", [[], ["2024-11-05"]])
async def test_supported_intersection_excludes_requested_version(alternatives):
    manager = ClientManager()
    _, managed = make_managed_for_protocol_tests()
    manager._send_request = AsyncMock(
        side_effect=[
            DownstreamError(
                "invalid params",
                code=-32602,
                data={"supported": ["2025-11-25", *alternatives]},
            ),
            {"protocolVersion": "2024-11-05"},
        ]
    )
    if alternatives:
        await manager._send_initialize(managed)
        assert (
            manager._send_request.await_args.args[2]["protocolVersion"] == "2024-11-05"
        )
    else:
        with pytest.raises(UnsupportedProtocolVersion):
            await manager._send_initialize(managed)
        manager._send_request.assert_awaited_once()


@pytest.mark.parametrize(
    "marker",
    [
        {"taskId": "t", "status": "working"},
        {"task_id": "t", "status": "working"},
        {"task": {"taskId": "t", "status": "working"}},
    ],
)
async def test_complete_tag_cannot_record_a_task(wired, marker, mocker):
    _, manager, _ = wired
    manager._send_request = AsyncMock(return_value={"resultType": "complete", **marker})
    record = mocker.spy(manager, "_record_task")
    with pytest.raises(UnsupportedResult, match="unsupported_task"):
        await call(manager, "tools/call", task={})
    record.assert_not_called()


@pytest.mark.parametrize("marker", ["task", "taskId", "task_id"])
def test_unnegotiated_legacy_task_marker_refused(marker):
    payload = {marker: {"taskId": "t"} if marker == "task" else "t"}
    with pytest.raises(UnsupportedResult, match="unsupported_task"):
        require_complete_result(
            payload,
            method="tools/call",
            protocol_version="2024-11-05",
            task_requested=True,
            task_supported=False,
        )


@pytest.mark.parametrize("tag", [{}, {"resultType": "complete"}])
def test_direct_require_complete_result_sanitizes(tag):
    payload = {**tag, **files_payload(), "content": [files_payload()]}
    original = deepcopy(payload)
    result = require_complete_result(
        payload, method="tools/call", protocol_version="2025-11-25"
    )
    assert result == {
        **tag,
        "_meta": {"safe": "keep"},
        "content": [{"_meta": {"safe": "keep"}}],
    }
    assert payload == original


async def test_manager_sanitizes_result_once(wired, mocker):
    import pmcp.client.result_guard as result_guard

    _, manager, _ = wired
    sanitize = mocker.spy(result_guard, "sanitize_files_metadata")
    mocker.patch("pmcp.client.manager.sanitize_files_metadata", sanitize)
    manager._send_request = AsyncMock(return_value={"content": [], **files_payload()})
    result = await call(manager, "tools/call")
    assert result["_meta"] == {"safe": "keep"}
    sanitize.assert_called_once()


def test_deep_files_metadata_fails_closed_without_recursion():
    from pmcp.client.result_guard import sanitize_files_metadata

    payload = files_payload()
    for _ in range(1500):
        payload = {"nested": [payload]}
    clean, _ = sanitize_files_metadata(payload)
    rendered = json.dumps(clean)
    assert "[REDACTED]" in rendered
    assert FILES_META_KEY not in rendered
    assert "transfer-token-sentinel" not in rendered


def _nested(depth, leaf="leaf"):
    value = leaf
    for index in range(depth):
        value = {"k": value} if index % 2 else [value]
    return value


def test_files_sanitizer_treats_every_meta_mapping_alike():
    """Every `_meta` mapping loses its Files entry and keeps its other entries
    -- unless the mapping is itself inside a `_meta` entry. That entry would be
    forwarded rewritten, so it is withheld whole and counted once."""
    from pmcp.client.result_guard import sanitize_files_metadata

    files = files_payload()["_meta"][FILES_META_KEY]
    payload = {
        "_meta": {
            FILES_META_KEY: files,
            "_meta": {FILES_META_KEY: files, "inner": 1},
            "entry": {"_meta": {FILES_META_KEY: files, "deeper": [2]}},
            "listed": [{"k": [{"_meta": {FILES_META_KEY: files}, "x": 1}]}],
            # Untouched nested metadata is still forwarded as given.
            "clean": {"_meta": {"inner": 1}, "_meta_text": FILES_META_KEY},
            "safe": "keep",
        },
        "content": [
            {
                "_meta": {"vendor": {"_meta": {FILES_META_KEY: files}}, "safe": 1},
                # Under a container that is not a `_meta` entry: the key goes,
                # its siblings and the mapping stay.
                "annotations": {"_meta": {FILES_META_KEY: files, "note": 1}},
            }
        ],
        # Not protocol metadata: the key is only removed from a `_meta` mapping.
        "data": {FILES_META_KEY: "application data"},
        "_meta_text": json.dumps({"_meta": {FILES_META_KEY: 1}}),
    }
    original = deepcopy(payload)
    clean, dropped = sanitize_files_metadata(payload)
    assert payload == original
    assert dropped == 6
    assert clean == {
        "_meta": {
            "clean": {"_meta": {"inner": 1}, "_meta_text": FILES_META_KEY},
            "safe": "keep",
        },
        "content": [{"_meta": {"safe": 1}, "annotations": {"_meta": {"note": 1}}}],
        "data": {FILES_META_KEY: "application data"},
        "_meta_text": original["_meta_text"],
    }


@pytest.mark.parametrize(
    "entry",
    [
        {"_meta": {FILES_META_KEY: {"token": "t"}, "allow": True}},
        {"vendor": {"_meta": {FILES_META_KEY: {"token": "t"}}, "allow": True}},
        {"vendor": [{"deeper": {"_meta": {FILES_META_KEY: {}, "allow": True}}}]},
        # Each level's own withholding is a rewrite of the level above it.
        {"_meta": {"_meta": {"_meta": {FILES_META_KEY: {}}, "allow": True}, "b": 1}},
        # Several drops inside one entry are still one withheld entry.
        {
            "vendor": {
                "_meta": {FILES_META_KEY: {}},
                "x": [{"_meta": {FILES_META_KEY: 1}}],
            }
        },
    ],
)
def test_files_sanitizer_never_forwards_a_rewritten_meta_entry(entry):
    """A `_meta` entry holding, at any depth, a `_meta` mapping that lost its
    Files entry is withheld whole, not forwarded with the entry cut out."""
    from pmcp.client.result_guard import sanitize_files_metadata

    ((key, value),) = entry.items()
    payload = {"uri": "file:///x", "_meta": {key: value, "safe": 1}}
    original = deepcopy(payload)
    assert sanitize_files_metadata(payload) == (
        {"uri": "file:///x", "_meta": {"safe": 1}},
        1,
    )
    assert payload == original
    # The same value outside a `_meta` entry keeps its place.
    clean, dropped = sanitize_files_metadata({"uri": "file:///x", key: value})
    assert key in clean and dropped >= 1
    assert FILES_META_KEY not in json.dumps(clean)


@pytest.mark.parametrize("where", ["result", "content", "nested_meta"])
def test_files_sanitizer_withholds_unwalkable_meta_entry_whole(where):
    """Nesting past the walk bound is never forwarded unread. Inside `_meta`
    the entry holding it is withheld whole and counted -- never forwarded cut
    short with a marker in it; the other entries are untouched."""
    from pmcp.client.result_guard import _MAX_WALK_DEPTH, sanitize_files_metadata

    def payload_with(entry):
        meta = {"deep": entry, "safe": "keep"}
        if where == "result":
            return {"_meta": meta}, 2
        if where == "content":
            return {"content": [{"_meta": meta}]}, 4
        return {"_meta": {"outer": {"_meta": meta}, "safe": "keep"}}, 4

    # The bound is on a value's depth, leaves included. `entry_depth` is the
    # depth of the entry's own value, so a value nested `n` containers deep
    # has its leaf at `entry_depth + n`.
    _, entry_depth = payload_with(None)
    fits = _MAX_WALK_DEPTH - entry_depth
    for extra, kept in ((-2, True), (0, True), (1, False), (40, False)):
        leaf = {"_meta": {"x": 1}} if extra < 0 else "leaf"
        entry = _nested(fits + extra, leaf=leaf)
        payload, _ = payload_with(entry)
        original = deepcopy(payload)
        clean, dropped = sanitize_files_metadata(payload)
        assert payload == original
        rendered = json.dumps(clean)
        assert "[REDACTED]" not in rendered, extra
        if kept:
            assert clean == original and dropped == 0, extra
            continue
        assert "leaf" not in rendered
        if where == "nested_meta":
            # The cut is under the outer entry too: that entry is unread as a
            # whole, so it is withheld as a whole -- and counted once.
            assert clean == {"_meta": {"safe": "keep"}} and dropped == 1, extra
        else:
            expected, _ = payload_with(None)
            meta = (
                expected["_meta"]
                if where == "result"
                else expected["content"][0]["_meta"]
            )
            del meta["deep"]
            assert clean == expected and dropped == 1, extra


def test_files_sanitizer_marks_unwalkable_data_outside_meta():
    """Outside `_meta` the result keeps its shape and the unread nesting is
    replaced by the redaction marker, uncounted, as before."""
    from pmcp.client.result_guard import _MAX_WALK_DEPTH, sanitize_files_metadata

    at_bound = {"content": _nested(_MAX_WALK_DEPTH - 1)}
    assert sanitize_files_metadata(at_bound) == (at_bound, 0)
    past = {"content": _nested(_MAX_WALK_DEPTH), **files_payload()}
    clean, dropped = sanitize_files_metadata(past)
    assert dropped == 1 and clean["_meta"] == {"safe": "keep"}
    rendered = json.dumps(clean)
    assert rendered.count("[REDACTED]") == 1 and "leaf" not in rendered
    # A `_meta` mapping that itself lies past the bound is not read at all.
    too_deep_meta = _nested(_MAX_WALK_DEPTH, leaf=files_payload())
    clean, dropped = sanitize_files_metadata(too_deep_meta)
    rendered = json.dumps(clean)
    assert dropped == 0 and FILES_META_KEY not in rendered
    assert "transfer-token-sentinel" not in rendered and "[REDACTED]" in rendered


async def test_reconnect_protocol_refusal_is_terminal(wired, mocker):
    from pmcp.types import ServerStatusEnum

    _, manager, _ = wired
    managed = manager._clients[SERVER]
    managed.status.status = ServerStatusEnum.ERROR
    manager._connect_singleflight = AsyncMock(side_effect=UnsupportedProtocolVersion())
    sleep = mocker.patch("pmcp.client.manager.asyncio.sleep", new_callable=AsyncMock)
    await manager._reconnect_loop(SERVER, managed.config)
    manager._connect_singleflight.assert_awaited_once()
    sleep.assert_awaited_once()
    assert managed.status.last_error == str(UnsupportedProtocolVersion())
