"""Required-key-only downstream checking and offline gateway schema derivation."""

from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import jsonschema
from mcp.types import CallToolRequestParams
from pydantic import BaseModel
import pytest

from pmcp.client.manager import ClientManager, TaskReply
from pmcp.policy.policy import PolicyManager
from pmcp.server import GatewayServer
from pmcp.tools.handlers import GatewayTools, get_gateway_tool_definitions
from pmcp.tools.schema import gate_error_for, input_schema_for, validate_at_gate
from pmcp.types import InvokeInput, ToolInfo


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    attempts: list[str] = []

    def refuse(*args: Any, **kwargs: Any) -> Any:
        attempts.append("network attempted")
        pytest.fail("Schema handling must not attempt network access")

    for entry in (
        "socket.getaddrinfo",
        "socket.create_connection",
        "socket.socket.connect",
        "socket.socket.connect_ex",
        "urllib.request.urlopen",
        "urllib.request.OpenerDirector.open",
        "http.client.HTTPConnection.request",
        "httpx.Client.send",
        "httpx.AsyncClient.send",
        "httpx2.Client.send",
        "httpx2.AsyncClient.send",
        "aiohttp.ClientSession._request",
    ):
        monkeypatch.setattr(entry, refuse)
    return attempts


@pytest.fixture
def downstream(tmp_path: Path) -> tuple[GatewayTools, MagicMock, ToolInfo]:
    tool = ToolInfo(
        tool_id="sample::count",
        server_name="sample",
        tool_name="count",
        description="Count items",
        short_description="Count items",
        tags=[],
        risk_hint="low",
        input_schema={
            "type": "object",
            "properties": {"count": {"type": "integer", "minimum": 1}},
            "required": ["count"],
        },
        output_schema={"type": "integer"},
    )
    client = MagicMock(spec=ClientManager)
    client.get_tool.return_value = tool
    client.call_tool_with_task = AsyncMock(return_value=TaskReply("accepted", None))
    gateway = GatewayTools(client, PolicyManager(), project_root=tmp_path)
    return gateway, client, tool


def test_invoke_description_matches_required_key_check() -> None:
    tool = next(t for t in get_gateway_tool_definitions() if t.name == "gateway.invoke")
    assert tool.description == (
        "Invoke a downstream tool. PMCP checks required argument keys; "
        "it does not fully validate downstream argument or output schemas. "
        "Output is truncated when too large. ok is false when the call or "
        "the tool itself failed; a tool's own error is then in result."
    )


@pytest.mark.asyncio
async def test_missing_required_key_refused_before_call(downstream, no_network) -> None:
    gateway, client, tool = downstream
    result = await gateway.invoke({"tool_id": tool.tool_id, "arguments": {}})
    assert not result.ok
    error = json.loads(result.errors[0])
    assert error["code"] == "E304"
    assert "count" in error["message"]
    client.call_tool_with_task.assert_not_awaited()
    assert no_network == []


@pytest.mark.asyncio
async def test_downstream_type_mismatch_still_forwarded(downstream, no_network) -> None:
    gateway, client, tool = downstream
    arguments = {"count": "not an integer"}
    result = await gateway.invoke({"tool_id": tool.tool_id, "arguments": arguments})
    assert result.ok
    assert result.result == "accepted"  # Output schema is not enforced either.
    client.call_tool_with_task.assert_awaited_once()
    assert client.call_tool_with_task.call_args.args[:2] == (tool.tool_id, arguments)
    assert no_network == []


@pytest.mark.parametrize(
    "ref",
    [
        "https://schemas.example.invalid/count.json",
        "http://schemas.example.invalid/count.json#/$defs/Count",
        "//schemas.example.invalid/count.json",
        "file:///schema/count.json",
        "count.json#/$defs/Count",
    ],
)
@pytest.mark.asyncio
async def test_network_ref_never_fetches(ref, downstream, no_network) -> None:
    class ExternalRef(BaseModel):
        count: int

        @classmethod
        def model_json_schema(cls, **kwargs: Any) -> dict[str, Any]:
            schema = super().model_json_schema(**kwargs)
            schema["properties"]["count"] = {"$ref": ref}
            return schema

    with pytest.raises(ValueError, match=r"unsupported \$ref in gateway tool schema"):
        input_schema_for(ExternalRef)

    class Count(BaseModel):
        value: int

    class LocalRef(BaseModel):
        count: Count

    # A real pydantic local reference still inlines into a usable schema.
    assert "$ref" in LocalRef.model_json_schema()["properties"]["count"]
    local = input_schema_for(LocalRef)
    assert local["properties"]["count"] == {
        "type": "object",
        "properties": {"value": {"type": "integer"}},
        "required": ["value"],
    }
    validate_at_gate({"count": {"value": 1}}, local)

    gateway, client, tool = downstream
    tool.input_schema["properties"]["count"] = {"$ref": ref}
    tool.output_schema = {"$ref": ref}
    cached_schema = deepcopy(tool.input_schema)
    card = await gateway.describe({"tool_id": tool.tool_id})
    assert card.args[0].name == "count"
    assert card.args[0].required
    assert card.output_schema == {"$ref": ref}
    client.call_tool_with_task.assert_not_awaited()
    missing = await gateway.invoke({"tool_id": tool.tool_id, "arguments": {}})
    assert not missing.ok
    assert json.loads(missing.errors[0])["code"] == "E304"
    client.call_tool_with_task.assert_not_awaited()
    supplied = await gateway.invoke(
        {"tool_id": tool.tool_id, "arguments": {"count": "opaque"}}
    )
    assert supplied.ok
    client.call_tool_with_task.assert_awaited_once()
    assert client.call_tool_with_task.call_args.args[:2] == (
        tool.tool_id,
        {"count": "opaque"},
    )
    assert tool.input_schema == cached_schema
    assert no_network == []


@pytest.mark.parametrize(
    "invalid",
    [
        {"tool_id": ""},
        {"tool_id": "sample::count", "arguments": []},
        {"tool_id": "sample::count", "options": {"timeout_ms": "30000"}},
    ],
)
@pytest.mark.asyncio
async def test_gateway_argument_schema_gate_preserved(
    invalid, downstream, no_network, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = input_schema_for(InvokeInput)
    assert gate_error_for(invalid, schema) is not None
    with pytest.raises(jsonschema.ValidationError):
        validate_at_gate(invalid, schema)
    valid = {"tool_id": "sample::count", "arguments": {"count": "opaque"}}
    assert gate_error_for(valid, schema) is None
    validate_at_gate(valid, schema)

    gateway, client, _ = downstream
    server = GatewayServer()
    monkeypatch.setattr(server, "_gateway_tools", gateway)
    result = await server._handle_call_tool(
        None,  # type: ignore[arg-type]
        CallToolRequestParams(name="gateway.invoke", arguments=invalid),
    )
    assert result.is_error
    assert result.content[0].text.startswith("Input validation error:")
    client.call_tool_with_task.assert_not_awaited()
    assert no_network == []


@pytest.mark.parametrize(
    "fragment",
    [
        {"$dynamicRef": "https://schemas.example.invalid/count.json#meta"},
        {"$recursiveRef": "#"},
        {"$id": "https://schemas.example.invalid/base/root.json", "type": "integer"},
        {"$ref": 123},
        {"$ref": "#/$defs/Missing"},
    ],
)
def test_resource_keywords_refused_locally(fragment, no_network) -> None:
    class Odd(BaseModel):
        count: int

        @classmethod
        def model_json_schema(cls, **kwargs: Any) -> dict[str, Any]:
            schema = super().model_json_schema(**kwargs)
            schema["properties"]["count"] = dict(fragment)
            return schema

    with pytest.raises(ValueError, match="in gateway tool schema"):
        input_schema_for(Odd)
    assert no_network == []


@pytest.mark.parametrize(
    "schema",
    [
        {"$ref": "https://schemas.example.invalid/x.json"},
        {
            "$id": "https://schemas.example.invalid/base/root.json",
            "properties": {"count": {"$dynamicRef": "rel.json#meta"}},
        },
    ],
)
def test_gate_validator_never_retrieves(schema, no_network) -> None:
    # Even a schema that bypassed derivation cannot make the gate fetch.
    with pytest.raises(Exception, match="Unresolvable"):
        gate_error_for({"count": 1}, schema)
    assert no_network == []
