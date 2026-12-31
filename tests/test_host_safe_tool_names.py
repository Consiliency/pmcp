"""`PMCP_HOST_SAFE_TOOL_NAMES`: gateway tools without dots (Consiliency/pmcp#368).

Some hosts refuse a tool whose name has a dot. With the setting the gateway
lists `gateway_invoke` instead of `gateway.invoke`; without it nothing changes.
A call may use either spelling in both modes, and pmcp decides and records with
the dotted one only.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
import yaml
from mcp.types import (
    CallToolRequestParams,
    PaginatedRequestParams,
    ReadResourceRequestParams,
)
from starlette.testclient import TestClient

from pmcp import env_store
from pmcp.policy.policy import PolicyManager
from pmcp.resource_routing import GUIDANCE_RESOURCE_URI
from pmcp.scoped_advisor_audit import ScopedAdvisorAudit
from pmcp.server import GatewayServer
from pmcp.summary.generator import generate_capability_summary
from pmcp.tools.handlers import GATEWAY_TOOL_INPUT_MODELS, get_gateway_tool_definitions
from pmcp.transport.http import create_http_app
from pmcp.types import (
    AuthStateSemanticsInfo,
    CapabilityCard,
    CatalogSearchOutput,
    DescriptionsCache,
    GatewayAuditEvent,
    GatewayDiagnosticsInfo,
    GeneratedServerDescriptions,
    HealthOutput,
    InvokeOutput,
    ServerHealthInfo,
    ToolInfo,
    UrlElicitationInfo,
)
from tests.test_http_transport import _MCP_HEADERS, _META, _MODERN, _stdio_exchange
from tests.test_scoped_advisor_audit import _correlations, _make_ctx, _scoped_server

SETTING = "PMCP_HOST_SAFE_TOOL_NAMES"
HOST_SAFE = re.compile(r"[A-Za-z0-9_-]{1,64}")
DOTTED_NAME = re.compile(r"\bgateway\.[a-z_]+")
FIXTURE = Path(__file__).parent / "fixtures" / "gateway_tool_schemas.json"


@pytest.fixture(autouse=True)
def _unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(SETTING, raising=False)


def _server(policy: dict[str, Any] | None = None, tmp_path: Path | None = None) -> Any:
    policy_path = None
    if policy is not None:
        assert tmp_path is not None
        policy_path = tmp_path / "policy.yaml"
        policy_path.write_text(yaml.safe_dump(policy))
    server = GatewayServer(policy_path=policy_path)
    server._create_server()
    return server


def _handler(server: Any, method: str) -> Any:
    return server._server.get_request_handler(method).handler


async def _listed(server: Any) -> list[Any]:
    result = await _handler(server, "tools/list")(_make_ctx(), PaginatedRequestParams())
    return result.tools


async def _call(server: Any, name: str, arguments: dict[str, Any]) -> tuple[Any, str]:
    result = await _handler(server, "tools/call")(
        _make_ctx(), CallToolRequestParams(name=name, arguments=arguments)
    )
    return result, result.content[0].text


# --- what is advertised --------------------------------------------------------


@pytest.mark.asyncio
async def test_with_the_setting_every_advertised_name_is_host_safe(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SETTING, "1")
    tools = await _listed(_server())
    names = [tool.name for tool in tools]
    assert [name for name in names if not HOST_SAFE.fullmatch(name)] == []
    # One set: each tool once, none under both names.
    assert names == sorted(name.replace(".", "_") for name in GATEWAY_TOOL_INPUT_MODELS)
    # Descriptions and argument schemas name the tools the same way, and only
    # the names differ from the default listing.
    listing = json.dumps([tool.model_dump(by_alias=True) for tool in tools])
    assert DOTTED_NAME.findall(listing) == []
    default = json.dumps(
        [
            tool.model_dump(by_alias=True)
            for tool in sorted(get_gateway_tool_definitions(), key=lambda t: t.name)
        ]
    )
    assert listing == DOTTED_NAME.sub(lambda m: m[0].replace(".", "_"), default)


@pytest.mark.asyncio
@pytest.mark.parametrize("value", [None, "0"])
async def test_without_the_setting_the_listing_is_unchanged(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is not None:
        monkeypatch.setenv(SETTING, value)
    tools = await _listed(_server())
    # The registry's own definitions, untouched, in the order they always had.
    assert tools == sorted(get_gateway_tool_definitions(), key=lambda t: t.name)
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    assert {tool.name: tool.input_schema for tool in tools} == fixture


ALWAYS_LOADED = ("catalog_search", "describe", "invoke", "request_capability")


def _assert_marked(tools: list[dict[str, Any]], separator: str) -> None:
    """Only the four tools have a ``_meta``, exactly Claude Code's key."""
    assert len(tools) == len(GATEWAY_TOOL_INPUT_MODELS)
    assert {tool["name"]: tool["_meta"] for tool in tools if "_meta" in tool} == {
        f"gateway{separator}{name}": {"anthropic/alwaysLoad": True}
        for name in ALWAYS_LOADED
    }


def _list_frames(era: str) -> list[dict[str, Any]]:
    if era == "modern":
        return [
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/list",
                "params": {"_meta": _META},
            }
        ]
    return [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "c", "version": "1"},
            },
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
    ]


@pytest.mark.parametrize("era", ["handshake", "modern"])
@pytest.mark.parametrize(("value", "separator"), [("0", "."), ("1", "_")])
def test_the_always_load_mark_is_listed_over_http(
    monkeypatch: pytest.MonkeyPatch, era: str, value: str, separator: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    app = create_http_app(_server()._server)
    headers = dict(_MCP_HEADERS)
    if era == "modern":
        headers |= {"mcp-protocol-version": _MODERN, "mcp-method": "tools/list"}
    with TestClient(app, base_url="http://127.0.0.1") as client:
        for frame in _list_frames(era):
            response = client.post("/mcp", json=frame, headers=headers)
            assert response.status_code in (200, 202), response.text
            if session := response.headers.get("mcp-session-id"):
                headers["mcp-session-id"] = session
    text = response.text
    if text.startswith(("event:", "data:", "id:")):
        text = next(
            line[5:] for line in text.splitlines() if line.startswith("data: {")
        )
    _assert_marked(json.loads(text)["result"]["tools"], separator)


@pytest.mark.parametrize("era", ["handshake", "modern"])
def test_the_always_load_mark_is_listed_over_stdio(tmp_path: Path, era: str) -> None:
    out, _ = _stdio_exchange(tmp_path, _list_frames(era))
    replies = [json.loads(line) for line in out.splitlines()]
    (answer,) = [reply for reply in replies if reply.get("id") == 2]
    _assert_marked(answer["result"]["tools"], ".")


@pytest.mark.asyncio
async def test_the_setting_lists_only_what_policy_allows(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(SETTING, "1")
    server = _server({"gateway_tools": {"allowlist": ["gateway.invoke"]}}, tmp_path)
    assert [tool.name for tool in await _listed(server)] == ["gateway_invoke"]


# --- policy, schema gate and audit see the dotted name ---------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "1"])
@pytest.mark.parametrize("name", ["gateway.invoke", "gateway_invoke"])
async def test_a_denied_tool_is_denied_and_recorded_by_its_dotted_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str, name: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    server = _server({"gateway_tools": {"denylist": ["gateway.invoke"]}}, tmp_path)
    audit = ScopedAdvisorAudit(tmp_path / "audit.jsonl", policy_digest="0" * 64)
    server._scoped_advisor_audit = audit

    async def never(arguments: dict[str, Any]) -> Any:
        raise AssertionError("a denied call was dispatched")

    server._gateway_tools.invoke = never
    # Arguments the schema gate would refuse: policy is judged first.
    _, text = await _call(server, name, {"unknown": 1})
    advertised = "gateway_invoke" if value == "1" else "gateway.invoke"
    assert json.loads(text) == {
        "error": True,
        "message": f"Gateway tool blocked by policy: {advertised}",
    }
    record = json.loads(audit.path.read_text().splitlines()[-1])
    assert record["event"] == "audit.invocation"
    assert record["gateway_tool"] == "gateway.invoke"
    assert record["terminal_status"] == "denied"
    audit.complete()


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "1"])
async def test_both_spellings_leave_the_same_audit_records(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    server, audit_path = _scoped_server(tmp_path)

    async def invoke(arguments: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True}

    server._gateway_tools.invoke = invoke  # type: ignore[method-assign]
    accepted = {"tool_id": "firecrawl::search", **_correlations()}
    for name in ("gateway.invoke", "gateway_invoke"):
        for arguments in (accepted, {"tool_id": 7}, {"tool_id": "firecrawl::search"}):
            await _call(server, name, arguments)
    records = [json.loads(line) for line in audit_path.read_text().splitlines()][1:]
    for record in records:
        for volatile in ("sequence", "timestamp"):
            record.pop(volatile)
    assert len(records) == 6
    assert records[:3] == records[3:]
    assert {record["gateway_tool"] for record in records} == {"gateway.invoke"}
    assert records[0]["run_correlation_id"] == "run-103"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("value", "advertised"), [("0", "gateway.invoke"), ("1", "gateway_invoke")]
)
async def test_a_refused_argument_names_the_advertised_tool(
    monkeypatch: pytest.MonkeyPatch, value: str, advertised: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    server = _server()
    for name in ("gateway.invoke", "gateway_invoke"):
        result, text = await _call(server, name, {"tool_id": "a::b", "typo": 1})
        assert result.is_error is True
        assert f"has an argument that {advertised} does not accept" in text


@pytest.mark.parametrize(
    ("section", "allowed"),
    [
        ({"denylist": ["gateway_invoke"]}, False),
        ({"denylist": ["gateway_*"]}, False),
        ({"denylist": ["gateway_health"]}, True),
        # Not written as an advertised name: matched as it always was.
        ({"denylist": ["*_*"]}, True),
        # An allowlist is never widened by the other spelling.
        ({"allowlist": ["gateway_invoke"]}, False),
        ({"allowlist": ["gateway.invoke"]}, True),
    ],
)
def test_a_denial_in_the_advertised_spelling_does_not_fail_open(
    tmp_path: Path, section: dict[str, Any], allowed: bool
) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text(yaml.safe_dump({"gateway_tools": section}))
    assert PolicyManager(path).is_gateway_tool_allowed("gateway.invoke") is allowed


@pytest.mark.parametrize(
    ("entry", "dead"),
    [
        ("*_provision", True),
        ("[g]ateway_provision", True),
        ("gateway.provison", True),
        ("gateway.provision", False),
        ("gateway_provision", False),
        ("*provision", False),
    ],
)
def test_a_denial_that_matches_no_tool_is_named_at_load(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, entry: str, dead: bool
) -> None:
    path = tmp_path / "policy.yaml"
    path.write_text(yaml.safe_dump({"gateway_tools": {"denylist": [entry]}}))
    policy = PolicyManager(path)
    assert ("deny nothing" in caplog.text) is dead
    assert policy.is_gateway_tool_allowed("gateway.provision") is dead
    if dead:
        assert entry in caplog.text


def test_a_dead_denial_is_named_safely(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "policy.yaml"
    entries = ["x\n\x1b[31mFAKE $(id)", *(f"{'y' * 200}{n}" for n in range(9))]
    path.write_text(yaml.safe_dump({"gateway_tools": {"denylist": entries}}))
    PolicyManager(path)
    (message,) = [r.getMessage() for r in caplog.records if "deny nothing" in r.message]
    assert "\n" not in message and "\x1b" not in message
    assert "y" * 81 not in message
    assert "and 5 more" in message


# --- names that are not the gateway's --------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "1"])
@pytest.mark.parametrize(
    "name",
    ["gateway_x", "gateway_Invoke", "gateway-invoke", "srv::gateway_invoke", "invoke"],
)
async def test_only_a_registered_name_has_a_second_spelling(
    monkeypatch: pytest.MonkeyPatch, value: str, name: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    _, text = await _call(_server(), name, {})
    assert json.loads(text) == {"error": True, "message": f"Unknown tool: {name}"}


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["gateway_invoke", "gateway.invoke", "gateway_x"])
async def test_a_downstream_tool_that_looks_like_ours_is_left_alone(
    monkeypatch: pytest.MonkeyPatch, tool: str
) -> None:
    """Its id reaches the call as sent, and its reply comes back as it was."""
    monkeypatch.setenv(SETTING, "1")
    server = _server()
    said = {"next_step": "call gateway.invoke", "errors": ["see gateway.health"]}

    async def invoke(arguments: dict[str, Any]) -> InvokeOutput:
        return InvokeOutput(
            tool_id=arguments["tool_id"],
            ok=False,
            result=said,
            summary="gateway.invoke",
            truncated=False,
            raw_size_estimate=1,
            errors=[f"Tool srv::{tool} failed. Use gateway.describe."],
            next_step="gateway.auth_connect(server_name='srv')",
        )

    server._gateway_tools.invoke = invoke
    _, text = await _call(server, "gateway_invoke", {"tool_id": f"srv::{tool}"})
    output = json.loads(text)
    assert output["tool_id"] == f"srv::{tool}"
    assert output["result"] == said
    assert output["summary"] == "gateway.invoke"
    # Its id is safe inside pmcp's own sentence too.
    assert output["errors"] == [f"Tool srv::{tool} failed. Use gateway_describe."]
    assert output["next_step"] == "gateway_auth_connect(server_name='srv')"


# --- texts -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_catalog_cards_are_not_respelled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(SETTING, "1")
    server = _server()
    found = CatalogSearchOutput(
        results=[
            CapabilityCard(
                tool_id="nested::gateway.invoke",
                server="nested",
                tool_name="gateway.invoke",
                short_description="Another gateway's gateway.invoke",
                tags=["gateway.invoke"],
                availability="online",
                risk_hint="low",
            )
        ],
        total_available=1,
        truncated=False,
    )

    async def search(arguments: dict[str, Any]) -> CatalogSearchOutput:
        return found

    server._gateway_tools.catalog_search = search
    _, text = await _call(server, "gateway_catalog_search", {"query": "x"})
    assert json.loads(text) == found.model_dump()


@pytest.mark.asyncio
async def test_guidance_is_respelled_and_audit_events_are_not(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SETTING, "1")
    server = _server()
    shared = AuthStateSemanticsInfo(meaning="m", primary_next_action="gateway.refresh")

    async def health() -> HealthOutput:
        return HealthOutput(
            revision_id="r",
            servers=[
                ServerHealthInfo(
                    name="srv",
                    status="offline",
                    tool_count=0,
                    next_step="gateway.auth_connect(server_name='srv')",
                    url_elicitations=[
                        UrlElicitationInfo(
                            elicitation_id="e",
                            url="https://example.com/",
                            message="the server's words: gateway.invoke",
                            next_step="call gateway.auth_connect",
                        )
                    ],
                )
            ],
            last_refresh_ts=0.0,
            gateway_diagnostics=GatewayDiagnosticsInfo(
                auth_state_semantics={"missing_auth": shared}
            ),
            audit_events=[
                GatewayAuditEvent(
                    timestamp=0.0,
                    method="gateway.invoke",
                    action="invoke",
                    outcome="success",
                    latency_ms=1,
                )
            ],
        )

    server._gateway_tools.health = health
    output = json.loads((await _call(server, "gateway_health", {}))[1])
    row = output["servers"][0]
    assert row["next_step"] == "gateway_auth_connect(server_name='srv')"
    assert row["url_elicitations"][0]["next_step"] == "call gateway_auth_connect"
    assert row["url_elicitations"][0]["message"] == "the server's words: gateway.invoke"
    semantics = output["gateway_diagnostics"]["auth_state_semantics"]
    assert semantics["missing_auth"]["primary_next_action"] == "gateway_refresh"
    assert output["audit_events"][0]["method"] == "gateway.invoke"
    # Shared objects are not edited.
    assert shared.primary_next_action == "gateway.refresh"


def test_a_server_named_like_a_tool_keeps_its_name() -> None:
    from pmcp.tools.names import host_safe_text

    hint = "Call gateway.provision(server_name='gateway.health')"
    assert host_safe_text(hint) == (
        "Call gateway_provision(server_name='gateway.health')"
    )
    assert host_safe_text("Server 'gateway.health' is offline") == (
        "Server 'gateway.health' is offline"
    )


@pytest.mark.asyncio
async def test_an_error_quoting_a_downstream_is_respelled_with_the_sentence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The documented exception (README, "Tool Names Without Dots")."""
    from pmcp.errors import ErrorCode, make_error

    monkeypatch.setenv(SETTING, "1")
    server = _server()
    error = make_error(
        ErrorCode.E302_TOOL_EXECUTION_FAILED, message="no gateway.invoke"
    )

    async def invoke(arguments: dict[str, Any]) -> InvokeOutput:
        return InvokeOutput(
            tool_id="srv::t",
            ok=False,
            truncated=False,
            raw_size_estimate=0,
            errors=[error.model_dump_json()],
        )

    server._gateway_tools.invoke = invoke
    _, text = await _call(server, "gateway_invoke", {"tool_id": "srv::t"})
    assert json.loads(json.loads(text)["errors"][0])["message"] == "no gateway_invoke"


def test_respelling_a_definition_keeps_every_other_field() -> None:
    from mcp.types import Tool

    from pmcp.tools.handlers import get_gateway_tool_definitions
    from pmcp.tools.names import host_safe_tool

    full = Tool.model_validate(
        {
            "name": "gateway.invoke",
            "title": "Invoke",
            "description": "See gateway.describe.",
            "inputSchema": {"type": "object", "description": "gateway.describe"},
            "outputSchema": {"type": "object", "description": "gateway.describe"},
            "icons": [{"src": "https://example.com/i.png", "sizes": ["48x48"]}],
            "annotations": {"title": "T", "readOnlyHint": False},
            "execution": {"taskSupport": "optional"},
            "_meta": {"example.com/key": {"note": "gateway.describe", "n": None}},
        }
    )
    # A field the SDK adds later must be put in the example above.
    assert full.model_fields_set == set(Tool.model_fields)
    respelled = {"name", "description", "input_schema"}
    for tool in (full, *get_gateway_tool_definitions()):
        before = tool.model_dump_json()
        safe = host_safe_tool(tool)
        assert safe.name == tool.name.replace(".", "_")
        assert safe.model_fields_set == tool.model_fields_set
        for field in set(Tool.model_fields) - respelled:
            assert getattr(safe, field) == getattr(tool, field), field
        kept = {"exclude": respelled, "by_alias": True, "exclude_unset": True}
        assert safe.model_dump_json(**kept) == tool.model_dump_json(**kept)  # type: ignore[arg-type]
        assert tool.model_dump_json() == before
    assert host_safe_tool(full).description == "See gateway_describe."
    assert host_safe_tool(full).input_schema["description"] == "gateway_describe"


def _names_a_tool(node: ast.AST) -> bool:
    from pmcp.tools.names import host_safe_text

    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and host_safe_text(part.value) != part.value
        for part in ast.walk(node)
    )


#: Where the modules below, which build no output model field by keyword, keep
#: a text that names a gateway tool, and the output field it ends up in.
_TEXTS_BY_FIELD = {
    ("manager", "_CANCEL_NOT_CONFIRMED"): "message",
    ("manager", "return"): "message",
    # `gateway.health` shows it as the server's error; a call whose start it
    # ended gets it in `message` and `errors`.
    ("manager", "_INTERRUPTED"): "error",
    # So does the refusal of a server that was to be reconnected.
    ("manager", "status.last_error"): "error",
    # Sent to the downstream server, not to the caller, so it stays dotted.
    ("manager", "self._schedule_cancelled_notification"): None,
    ("auth", "follow_up"): "next_step",
    ("credential_state", "_NEXT_STEPS"): "next_step",
    ("credential_state", "return"): "next_step",
    ("errors", "ERROR_SUGGESTIONS"): "errors",
    ("provision_gate", "return"): "message",
    # A part of the refusal of a server that is off.
    ("provision_gate", "also"): "message",
}


def test_every_shared_text_that_names_a_tool_has_a_respelled_field() -> None:
    """A new text in these modules must be traced to its output field here."""
    from pmcp import auth, credential_state, errors, provision_gate
    from pmcp.client import manager
    from pmcp.tools.names import _GUIDANCE_FIELDS

    found: set[tuple[str, str]] = set()
    for module in (auth, credential_state, errors, provision_gate, manager):
        short = module.__name__.rpartition(".")[2]
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Return) and node.value is not None:
                sinks = ["return"]
            elif isinstance(node, ast.Assign):
                sinks = [ast.unparse(target) for target in node.targets]
            elif isinstance(node, (ast.AnnAssign, ast.AugAssign)) and node.value:
                sinks = [ast.unparse(node.target)]
            elif isinstance(node, ast.Call):
                sinks = [ast.unparse(node.func)]
            else:
                continue
            assert node is not None
            value = node if isinstance(node, ast.Call) else node.value
            if value is not None and _names_a_tool(value):
                found.update((short, sink) for sink in sinks)
    assert found == set(_TEXTS_BY_FIELD)
    assert set(_TEXTS_BY_FIELD.values()) - {None} <= _GUIDANCE_FIELDS


def test_every_output_field_given_a_tool_name_is_respelled() -> None:
    """A new field whose text names a gateway tool must join the guidance
    fields, or it would tell the caller to use a name that is not listed."""
    from pmcp.config import loader
    from pmcp.tools import handlers
    from pmcp.tools.names import _GUIDANCE_FIELDS

    given: set[str] = set()
    for module in (handlers, loader):
        tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.keyword) and node.arg is not None:
                if _names_a_tool(node.value):
                    given.add(node.arg)
    # `method` is the audit's; `name` and `description` are the tool registry's.
    assert given - {"method", "name", "description"} <= _GUIDANCE_FIELDS
    assert {"message", "next_step", "errors"} <= given


@pytest.mark.asyncio
async def test_a_real_answer_names_the_tools_as_advertised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for value, advertised, other in (
        ("0", "gateway.auth_connect", "gateway_auth_connect"),
        ("1", "gateway_auth_connect", "gateway.auth_connect"),
    ):
        monkeypatch.setenv(SETTING, value)
        _, text = await _call(_server(), "gateway_health", {})
        assert advertised in text
        assert other not in text


@pytest.mark.asyncio
async def test_health_respells_the_reason_a_start_was_interrupted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pmcp.client.manager import _StartInterrupted
    from pmcp.types import ServerStatus, ServerStatusEnum

    status = ServerStatus(
        name="srv",
        status=ServerStatusEnum.ERROR,
        tool_count=0,
        last_error=str(_StartInterrupted("srv")),
    )
    for value, advertised in (("0", "gateway.cancel"), ("1", "gateway_cancel")):
        monkeypatch.setenv(SETTING, value)
        server = _server()
        manager = server._client_manager
        monkeypatch.setattr(manager, "get_all_server_statuses", lambda: [status])
        _, text = await _call(server, "gateway_health", {})
        (row,) = json.loads(text)["servers"]
        assert f"cancelled by {advertised}, or" in row["error"]


def test_an_auth_challenge_keeps_the_servers_own_error() -> None:
    from pmcp.tools.names import respell_result
    from pmcp.types import AuthChallengeInfo

    challenge = AuthChallengeInfo(scheme="Bearer", error="gateway.invoke")
    dumped = challenge.model_dump()
    respell_result(challenge, dumped)
    assert dumped == challenge.model_dump()


@pytest.mark.asyncio
async def test_instructions_respell_only_pmcps_own_hints() -> None:
    from pmcp.tools.names import host_safe_text

    tool = ToolInfo(
        tool_id="nested::gateway.invoke",
        server_name="nested",
        tool_name="gateway.invoke",
        description="",
        short_description="",
        input_schema={},
        tags=[],
        risk_hint="low",
    )
    cache = DescriptionsCache(
        generated_at="t",
        gateway_version="1",
        servers={
            "nested": GeneratedServerDescriptions(
                package="p",
                version="1",
                generated_at="t",
                capability_summary="nested: offers gateway.invoke",
                tools=[],
            )
        },
    )
    for tools, cached in (([], None), ([tool], None), ([tool], cache)):
        default = await generate_capability_summary(tools, cached)
        safe = await generate_capability_summary(
            tools, cached, spell_gateway_tools=host_safe_text
        )
        own = [n for n in DOTTED_NAME.findall(default) if n != "gateway.invoke"]
        assert own and not [n for n in own if n in safe]
        assert "Use gateway_invoke directly" in safe
        assert ("nested: offers gateway.invoke" in safe) is (cached is not None)
    custom = await generate_capability_summary(
        [],
        custom_instructions="Call gateway.invoke.",
        spell_gateway_tools=host_safe_text,
    )
    assert "Call gateway.invoke." in custom


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "1"])
async def test_the_code_guide_names_the_advertised_tools(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    server = _server()
    server._guidance_config.layers.methodology_resource = True
    result = await _handler(server, "resources/read")(
        _make_ctx(), ReadResourceRequestParams(uri=GUIDANCE_RESOURCE_URI)
    )
    text = result.contents[0].text
    advertised = "gateway_invoke" if value == "1" else "gateway.invoke"
    assert f'mcp.call_tool("{advertised}", request)' in text
    names = set(DOTTED_NAME.findall(text)) & set(GATEWAY_TOOL_INPUT_MODELS)
    assert bool(names) is (value == "0")


@pytest.mark.asyncio
@pytest.mark.parametrize("scoped", [False, True])
@pytest.mark.parametrize("value", ["0", "1"])
async def test_the_setting_reaches_the_startup_instructions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str, scoped: bool
) -> None:
    monkeypatch.setenv(SETTING, value)
    manifest = MagicMock(servers={})
    manifest.get_category_summary.return_value = "none"
    monkeypatch.setattr("pmcp.server.load_manifest", lambda **_: manifest)
    monkeypatch.setattr("pmcp.server.load_configs", lambda *_, **__: [])
    monkeypatch.setattr("pmcp.server.load_enabled_auto_start", lambda *_, **__: set())
    monkeypatch.setattr("pmcp.server.load_disabled_auto_start", lambda *_, **__: set())
    monkeypatch.setattr("pmcp.server.load_descriptions_cache", lambda *_, **__: None)
    server = _scoped_server(tmp_path)[0] if scoped else GatewayServer()
    try:
        await server.initialize()
        assert server._server is not None
        instructions = server._server.instructions or ""
    finally:
        await server.shutdown()
    named = {name for name in GATEWAY_TOOL_INPUT_MODELS if name in instructions}
    safe = {
        name
        for name in GATEWAY_TOOL_INPUT_MODELS
        if name.replace(".", "_") in instructions
    }
    expected = {"gateway.catalog_search", "gateway.describe", "gateway.invoke"}
    assert expected <= (safe if value == "1" else named)
    assert (named if value == "1" else safe) == set()


# --- the setting -------------------------------------------------------------------


@pytest.mark.parametrize("value", ["true", "", " 1", "SECRET_SENTINEL"])
def test_an_invalid_value_stops_the_start_without_repeating_it(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(SETTING, value)
    with pytest.raises(ValueError) as caught:
        GatewayServer()
    assert str(caught.value) == f"{SETTING} must be 0 or 1"


def test_a_file_pmcp_loaded_cannot_choose_the_spelling(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(SETTING, "1")
    env_store.record_dotenv_keys({SETTING})
    assert GatewayServer()._host_safe_tool_names is False
    assert SETTING in env_store.PROVENANCE_GATED_ENV_VARS


def test_the_notice_names_only_a_place_that_works() -> None:
    """The user store is ignored for this variable, so it is not suggested."""
    said = env_store.describe_ignored_store_env_var
    assert "pmcp.env" not in said(SETTING, "a file")
    assert "export it in the shell that starts pmcp." in said(SETTING, "a file")
    assert "~/.config/pmcp/pmcp.env" in said("PMCP_LOG_LEVEL", "a file")


@pytest.mark.asyncio
async def test_the_spelling_is_fixed_when_the_gateway_starts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    server = _server()
    monkeypatch.setenv(SETTING, "1")
    assert "gateway.invoke" in {tool.name for tool in await _listed(server)}


# --- pmcp's own command line as a client -------------------------------------------


@pytest.mark.parametrize(
    ("listed", "expected"),
    [
        (["gateway.health"], "pmcp-gateway::gateway.health"),
        (["gateway_health"], "pmcp-gateway::gateway_health"),
        ([], "pmcp-gateway::gateway.health"),
    ],
)
def test_the_cli_calls_the_name_the_running_gateway_lists(
    listed: list[str], expected: str
) -> None:
    """`pmcp status`, `update` and `auth connect` look the tool up in the
    running gateway's own list."""
    from pmcp.cli import _gateway_tool_id

    class Manager:
        def get_tool(self, tool_id: str) -> object | None:
            known = {f"pmcp-gateway::{name}" for name in listed}
            return object() if tool_id in known else None

    assert _gateway_tool_id(Manager(), "gateway.health") == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("safe", [False, True])
async def test_every_cli_call_uses_the_listed_name(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], safe: bool
) -> None:
    from pmcp import cli
    from pmcp.client.manager import ClientManager

    def listed(name: str) -> str:
        return f"pmcp-gateway::{name.replace('.', '_') if safe else name}"

    known = {listed(name) for name in GATEWAY_TOOL_INPUT_MODELS}
    called: list[str] = []
    payload = {
        "ok": True,
        "servers": [{"name": "srv", "tool_count": 1}],
        "requests": [],
    }

    async def call_tool(self: Any, tool_id: str, *_: Any, **__: Any) -> dict[str, Any]:
        assert tool_id in known, f"Unknown tool: {tool_id}"
        called.append(tool_id)
        return {"content": [{"type": "text", "text": json.dumps(payload)}]}

    monkeypatch.setattr(ClientManager, "connect_all", AsyncMock(return_value=[]))
    monkeypatch.setattr(ClientManager, "disconnect_all", AsyncMock())
    monkeypatch.setattr(ClientManager, "call_tool", call_tool)
    monkeypatch.setattr(
        ClientManager,
        "get_tool",
        lambda self, tool_id: object() if tool_id in known else None,
    )

    args = SimpleNamespace(
        server=None, all=True, json=True, log_level="warn", pending=True
    )
    await cli.run_update(args)  # type: ignore[arg-type]
    assert called == [listed("gateway.health"), listed("gateway.update_server")]

    called.clear()
    snapshot = await cli._query_running_gateway_status(args, PolicyManager())  # type: ignore[arg-type]
    assert snapshot is not None
    assert called == [listed("gateway.health"), listed("gateway.list_pending")]

    called.clear()
    await cli._call_gateway_tool(ClientManager(), "gateway.provision", {})
    assert called == [listed("gateway.provision")]
