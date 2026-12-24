"""Every gateway tool result is strict JSON (Consiliency/pmcp#335).

Python's parser reads ``NaN``, ``Infinity`` and ``1e400`` off a downstream's
wire and its encoder writes them back as bare words, which JSON does not have.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from pmcp.scoped_advisor_audit import _digest
from pmcp.server import GatewayServer, _with_json_numbers
from pmcp.tools.handlers import get_gateway_tool_definitions
from tests.conftest import MockClientManager, create_tool_info
from tests.test_scoped_advisor_audit import (
    _call,
    _call_records,
    _correlations,
    _declared_baseline,
    _scoped_server,
)

_TOOL_ID = "firecrawl::web_search"
_NON_FINITE = [
    ("NaN", "NaN"),
    ("Infinity", "Infinity"),
    ("-Infinity", "-Infinity"),
    ("1e400", "Infinity"),
    ("-1e400", "-Infinity"),
]


def _strict(text: str) -> Any:
    """Parse as a strict client does: a bare ``NaN`` is a syntax error."""

    def refuse(token: str) -> Any:
        raise AssertionError(f"not JSON: a bare {token}")

    return json.loads(text, parse_constant=refuse)


def _server_answering(tmp_path: Path, result: Any) -> tuple[GatewayServer, Path]:
    """A gateway with one downstream tool, whose result is ``result``."""
    server, audit_path = _scoped_server(tmp_path)
    manager = MockClientManager([create_tool_info("firecrawl", "web_search")])
    manager.set_server_online("firecrawl")
    manager.set_call_tool_response(result)
    server._client_manager = manager  # type: ignore[assignment]
    server._gateway_tools._client_manager = manager  # type: ignore[assignment]
    return server, audit_path


async def _invoke(server: GatewayServer, **more: Any) -> str:
    result = await _call(
        server,
        "gateway.invoke",
        {"tool_id": _TOOL_ID, "arguments": {}, **_correlations(), **more},
    )
    # The message around the text is strict JSON too.
    _strict(json.dumps(result.model_dump(by_alias=True)))
    return result.content[0].text


@pytest.mark.asyncio
@pytest.mark.parametrize(("token", "spelled"), _NON_FINITE)
async def test_a_non_finite_number_in_an_invoke_result_is_spelled_as_a_string(
    tmp_path: Path, token: str, spelled: str
) -> None:
    """In structured content the number becomes its name; in a text block,
    which is an opaque string, the downstream's own text is left alone."""
    frame = (
        '{"content": [{"type": "text", "text": "{\\"score\\": %s}"}],'
        ' "structuredContent": {"score": %s, "rows": [1.5, %s, {"deep": %s}]}}'
    ) % ((token,) * 4)
    server, audit_path = _server_answering(tmp_path, json.loads(frame))
    payload = _strict(await _invoke(server))
    await server.shutdown()

    assert payload["ok"] is True
    assert payload["result"] == {
        "content": [{"type": "text", "text": '{"score": %s}' % token}],
        "structuredContent": {
            "score": spelled,
            "rows": [1.5, spelled, {"deep": spelled}],
        },
    }
    # The audit's digest is of the result the caller got.
    (record,) = _call_records(audit_path)
    assert record["terminal_status"] == "success"
    assert record["redacted_result_digest"] == _digest(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "tool", get_gateway_tool_definitions(), ids=lambda tool: tool.name
)
async def test_every_gateway_tool_answers_strict_json(
    tmp_path: Path, tool: Any
) -> None:
    """Task payloads, schemas and capabilities relay downstream values too;
    all of them leave through the one encoder."""
    server, _ = _scoped_server(tmp_path)
    server._policy_manager.is_gateway_tool_allowed = (  # type: ignore[method-assign]
        lambda name: True
    )

    async def handler(*args: Any) -> dict[str, Any]:
        return {"ok": True, "relayed": {"maximum": float("inf")}}

    method = tool.name.partition(".")[2]
    setattr(server._gateway_tools, method, handler)
    result = await _call(server, tool.name, _declared_baseline(tool))
    await server.shutdown()
    assert _strict(result.content[0].text) == {
        "ok": True,
        "relayed": {"maximum": "Infinity"},
    }


@pytest.mark.asyncio
async def test_a_valid_result_is_relayed_byte_for_byte(tmp_path: Path) -> None:
    """Including one that already uses the spellings as strings."""
    valid = {
        "numbers": [0, -0.0, 1.5, 1e308, 5e-324, 10**30, True, None],
        "strings": ["NaN", "Infinity", "-Infinity", "caf\u00e9 \u2028"],
        "empty": [{}, [], ""],
    }
    server, _ = _scoped_server(tmp_path)

    async def handler(arguments: dict[str, Any]) -> dict[str, Any]:
        return valid

    server._gateway_tools.invoke = handler  # type: ignore[method-assign]
    text = await _invoke(server)
    await server.shutdown()
    assert text == json.dumps(valid, indent=2)


def test_only_a_result_json_cannot_write_is_copied() -> None:
    deep: Any = 1.5
    for _ in range(400):
        deep = [deep]
    for valid in ({"a": [1.5, {"b": "NaN"}]}, deep, "NaN", 1.5, None):
        assert _with_json_numbers(valid) is valid
    unwritable = {"when": object()}
    assert _with_json_numbers(unwritable) is unwritable

    original = {"a": [float("nan"), 1], float("inf"): (float("-inf"),)}
    assert _with_json_numbers(original) == {
        "a": ["NaN", 1],
        "Infinity": ["-Infinity"],
    }
    assert isinstance(original["a"][0], float), "the handler's result was modified"


@pytest.mark.asyncio
async def test_a_longer_spelling_still_honors_the_output_limit(tmp_path: Path) -> None:
    """`"NaN"` is two characters longer than `NaN`. A result that fitted only
    before the change is withheld like any other overflow, not relayed over
    the limit (Consiliency/pmcp#356)."""
    downstream = {"structuredContent": {"rows": [float("nan")] * 50}}
    # The option counts in fours: the smallest limit the raw result fits.
    limit = -(-len(json.dumps(downstream, indent=2)) // 4)
    server, _ = _server_answering(tmp_path, downstream)
    cut = _strict(await _invoke(server, options={"max_output_chars": limit}))
    whole = _strict(await _invoke(server, options={"max_output_chars": limit * 2}))
    await server.shutdown()
    assert (cut["result"], cut["truncated"]) == ("", True)
    assert whole["truncated"] is False
    assert whole["result"]["structuredContent"]["rows"] == ["NaN"] * 50
