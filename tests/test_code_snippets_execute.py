"""Shipped L2 code snippets run against the gateway's real response shapes.

`tests/test_code_snippets_valid.py` pins that every snippet parses. Parsing
is not enough: snippets used to iterate the `gateway.invoke` envelope as if it
were the downstream rows, read a `risk_hint` that `gateway.describe` does not
return, and poll `provision_status` by `server_name`/`state` instead of
`job_id`/`status`. Here every snippet is executed with a fake `mcp` whose
responses are built from the gateway's own output models (so a renamed or
removed field fails this test), and whose `gateway.invoke` returns a
downstream MCP `tools/call` result inside the real envelope.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, call

import pytest

from pmcp.config.guidance import GuidanceConfig
from pmcp.templates.code_snippets_loader import CodeSnippetsLoader
from pmcp.types import (
    CapabilityCard,
    CatalogSearchOutput,
    InvokeOutput,
    ProvisionJobStatus,
    ProvisionOutput,
    SchemaCard,
)

_LOADER = CodeSnippetsLoader()
_TOOL_IDS = sorted(k for k in _LOADER._snippets if not k.startswith("_"))
_DEFAULT = GuidanceConfig().max_snippet_lines

# One verified row carrying every key a local filter reads.
_ROW = {
    "id": 1,
    "status": "active",
    "state": "open",
    "labels": ["bug"],
    "created": "2026-10-01",
}


def _downstream_text(tool_id: str) -> str:
    if tool_id == "filesystem::list_files":
        return "main.py\nREADME.md\n"
    return json.dumps([_ROW])


def _fake_mcp(variant: str = "plain") -> SimpleNamespace:
    def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        if name == "gateway.invoke":
            result = {
                "content": [
                    {"type": "text", "text": _downstream_text(arguments["tool_id"])}
                ],
                "isError": False,
            }
            out: Any = InvokeOutput(
                tool_id=arguments["tool_id"],
                ok=True,
                result=result,
                truncated=False,
                raw_size_estimate=len(json.dumps(result)),
            )
        elif name == "gateway.catalog_search":
            card = CapabilityCard(
                tool_id="s::t",
                server="s",
                tool_name="t",
                short_description="d",
                tags=[],
                availability="online",
                risk_hint="low",
            )
            out = CatalogSearchOutput(
                results=[card], total_available=1, truncated=False
            )
        elif name == "gateway.describe":
            risky = variant == "risky"
            out = SchemaCard(
                server="s",
                tool_name="t",
                description="d",
                args=[],
                annotations=None,
                safety_notes=["High-risk tool"] if risky else None,
            )
        elif name == "gateway.provision":
            # The handler pairs a job_id only with status="started"; an
            # already-running, remote or refused server returns no job_id.
            if variant == "no_job":
                out = ProvisionOutput(
                    ok=True,
                    server=arguments["server_name"],
                    message="already running",
                    status="already_running",
                )
            else:
                out = ProvisionOutput(
                    ok=True,
                    server=arguments["server_name"],
                    message="started",
                    job_id="job-1",
                    status="started",
                )
        elif name == "gateway.provision_status":
            out = ProvisionJobStatus(
                job_id=arguments["job_id"],
                server="github",
                status="complete",
                progress=100,
                message="done",
            )
        else:  # pragma: no cover - a snippet calling an unknown gateway tool
            raise AssertionError(f"snippet calls unknown gateway tool {name!r}")
        return out.model_dump(mode="json")

    return SimpleNamespace(call_tool=call_tool)


# Names snippets use without defining them: the reader supplies these.
_FREE_NAMES: dict[str, Any] = {
    "args": {"input": "sample"},
    "file_data": {"a.txt": "x", "b.txt": "y"},
    "urls": ["https://example.com", "https://example.org"],
    "page_urls": ["https://example.net", "https://example.org"],
    "cutoff_date": "2026-01-01",
}

# Multiple inputs above make accidental batch dispatch observable.
_INVOKE_ARGUMENTS = {
    "playwright::browser_navigate": {"url": "https://example.com"},
    "playwright::browser_take_screenshot": {"filename": "shot_0.png"},
    "playwright::browser_click": {"selector": ".button"},
    "filesystem::list_files": {"path": "./"},
    "filesystem::read_file": {"path": "file.txt"},
    "filesystem::write_file": {"path": "a.txt", "content": "x"},
    "github::listIssues": {"repo": "owner/repo"},
    "github::createIssue": {"title": "Bug", "body": "Description"},
    "postgres::query": {"sql": "SELECT * FROM users"},
    "sqlite::query": {"query": "SELECT * FROM items"},
    "puppeteer::navigate": {"url": "https://example.net"},
    "puppeteer::screenshot": {"filename": "page_0.png"},
    "gateway::invoke": {"input": "sample"},
    "context7::query-docs": {"libraryId": "/facebook/react", "query": "hooks"},
}


def _run(tool_id: str, dispatch: Mock) -> dict[str, Any]:
    snippet = _LOADER.get_snippet_for_tool(tool_id, max_lines=_DEFAULT)
    assert snippet is not None
    host = {"mcp": SimpleNamespace(call_tool=dispatch), **_FREE_NAMES}
    exec(snippet, host)
    return host


@pytest.mark.parametrize("tool_id", sorted(_INVOKE_ARGUMENTS))
@pytest.mark.parametrize(
    "changes",
    [
        {},
        {"ok": False, "result": None, "errors": ["private diagnostic"]},
        {"result": {"isError": True, "content": [{"type": "text", "text": "private"}]}},
        {"truncated": True, "summary": "private preview"},
        {"task": {"task_id": "t", "status": "completed"}, "result": None},
        {"task": {"task_id": "t"}},  # conflicts with a synchronous result
        {"result": "opaque"},
        {"result": {"content": []}},  # no explicit peer outcome
    ],
    ids=["plain", "gateway", "peer", "cut", "task", "conflict", "opaque", "unknown"],
)
def test_invoke_examples_stop_after_one_request(
    tool_id: str, changes: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    target = "server::tool" if tool_id == "gateway::invoke" else tool_id
    request = {"tool_id": target, "arguments": _INVOKE_ARGUMENTS[tool_id]}
    reply = _fake_mcp().call_tool("gateway.invoke", request) | changes
    for budget in range(1, _DEFAULT + 1):
        snippet = _LOADER.get_snippet_for_tool(tool_id, max_lines=budget)
        if snippet is None:
            assert budget < _DEFAULT
            continue
        dispatch = Mock(side_effect=[reply])
        host = {"mcp": SimpleNamespace(call_tool=dispatch), **_FREE_NAMES}
        exec(snippet, host)
        if dispatch.called or budget == _DEFAULT:
            dispatch.assert_called_once_with("gateway.invoke", request)
            assert host["out"] is reply
            assert "Stop" in snippet.split("mcp.call_tool")[0]
        assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize("tool_id", sorted(_INVOKE_ARGUMENTS))
def test_lost_invoke_reply_propagates_without_retry(
    tool_id: str, capsys: pytest.CaptureFixture[str]
) -> None:
    dispatch = Mock(side_effect=[TimeoutError("private diagnostic")])
    with pytest.raises(TimeoutError, match="private diagnostic"):
        _run(tool_id, dispatch)
    dispatch.assert_called_once()
    assert capsys.readouterr() == ("", "")


@pytest.mark.parametrize(
    ("tool_id", "name", "items", "expected"),
    [
        ("filesystem::list_files", "py_files", ["main.py", "README.md"], ["main.py"]),
        ("github::listIssues", "open_bugs", [_ROW, dict(_ROW, state="closed")], [_ROW]),
        ("postgres::query", "active", [_ROW, dict(_ROW, status="inactive")], [_ROW]),
        ("sqlite::query", "recent", [_ROW, dict(_ROW, created="2025-01-01")], [_ROW]),
    ],
)
def test_local_filters_accept_separately_verified_inputs(
    tool_id: str, name: str, items: list[Any], expected: list[Any]
) -> None:
    host = _run(tool_id, Mock(wraps=_fake_mcp().call_tool))
    assert host[name](items) == expected


@pytest.mark.parametrize("variant", ["plain", "risky", "no_job"])
@pytest.mark.parametrize("tool_id", _TOOL_IDS)
def test_every_snippet_runs_against_the_real_response_shapes(
    tool_id: str, variant: str
) -> None:
    """`risky`: describe returns safety notes and no annotations; `no_job`:
    provision returns no job_id (already running, remote or refused)."""
    snippet = _LOADER.get_snippet_for_tool(tool_id, max_lines=_DEFAULT)
    assert snippet is not None
    exec(compile(snippet, tool_id, "exec"), {"mcp": _fake_mcp(variant), **_FREE_NAMES})


def test_the_describe_snippet_warns_on_safety_notes(
    capsys: pytest.CaptureFixture[str],
) -> None:
    snippet = _LOADER.get_snippet_for_tool("gateway::describe", max_lines=_DEFAULT)
    assert snippet is not None
    exec(snippet, {"mcp": _fake_mcp("risky"), **_FREE_NAMES})
    out = capsys.readouterr().out
    assert "Warning" in out
    assert "High-risk tool" not in out


def test_truncated_catalog_is_not_filtered_as_complete() -> None:
    reply = _fake_mcp().call_tool("gateway.catalog_search", {"query": "browser"})
    dispatch = Mock(side_effect=[reply | {"truncated": True}])
    host = _run("gateway::catalog_search", dispatch)
    dispatch.assert_called_once_with("gateway.catalog_search", {"query": "browser"})
    assert "online_tools" not in host


@pytest.mark.parametrize("variant", ["plain", "no_job"])
def test_the_provision_snippet_reports_the_outcome(
    variant: str, capsys: pytest.CaptureFixture[str]
) -> None:
    """Report the observed status, including when there was no job (#358)."""
    dispatch = Mock(wraps=_fake_mcp(variant).call_tool)
    _run("gateway::provision_status", dispatch)
    expected = [call("gateway.provision", {"server_name": "github"})]
    if variant == "plain":
        expected.append(call("gateway.provision_status", {"job_id": "job-1"}))
    assert dispatch.call_args_list == expected
    out = capsys.readouterr().out
    assert ("complete" in out) if variant == "plain" else ("already_running" in out)


def test_the_provision_snippet_reports_a_refusal(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Keep the refusal reason (#358) without echoing the full diagnostic."""
    refusal = ProvisionOutput(
        ok=False,
        server="figma",
        message="Server 'figma' requires authentication. Set one of: FIGMA_API_KEY",
        status="failed",
    ).model_dump(mode="json")
    dispatch = Mock(side_effect=[refusal])
    _run("gateway::provision_status", dispatch)
    dispatch.assert_called_once_with("gateway.provision", {"server_name": "github"})
    out = capsys.readouterr().out
    assert "failed" in out and "requires authentication" in out
    assert "FIGMA_API_KEY" not in out


@pytest.mark.parametrize("status", ["pending", "installing", "failed", "timeout"])
def test_provision_checks_once_even_if_still_pending(
    status: str, capsys: pytest.CaptureFixture[str]
) -> None:
    provision = _fake_mcp().call_tool("gateway.provision", {"server_name": "github"})
    progress = ProvisionJobStatus(
        job_id="job-1",
        server="github",
        status=status,
        progress=25,
        message="private progress",
        error="private diagnostic" if status == "failed" else None,
    ).model_dump(mode="json")
    dispatch = Mock(side_effect=[provision, progress])
    _run("gateway::provision_status", dispatch)
    assert dispatch.call_args_list == [
        call("gateway.provision", {"server_name": "github"}),
        call("gateway.provision_status", {"job_id": "job-1"}),
    ]
    assert capsys.readouterr().out.strip() == status


@pytest.mark.parametrize("tool_id", ["gateway::provision", "gateway::provision_status"])
@pytest.mark.parametrize(
    "changes",
    [{"ok": False}, {"server": "other"}, {"job_id": None}, {"status": "failed"}],
)
def test_uncertain_provision_does_not_dispatch_again(
    tool_id: str, changes: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    provision = _fake_mcp().call_tool("gateway.provision", {"server_name": "github"})
    reply = provision | changes | {"message": "private diagnostic"}
    dispatch = Mock(side_effect=[reply])
    _run(tool_id, dispatch)
    dispatch.assert_called_once_with("gateway.provision", {"server_name": "github"})
    assert "private" not in capsys.readouterr().out
