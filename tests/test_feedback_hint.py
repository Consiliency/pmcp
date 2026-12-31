"""``feedback_hint`` offers to send a report to GitHub, and says that a technical
failure was detected. So only a technical failure carries it, not an answer that
refuses the call and says what the caller or the user has to do."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from pmcp.client.manager import ClientManager
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import InvokeOutput, ProvisionOutput
from tests.test_tools import MockClientManager, create_mock_tools

LOCAL = {"command": "/nonexistent/program", "args": []}
REMOTE = {
    "type": "http",
    "url": "https://mcp.example.invalid/mcp",
    "headers": {"Authorization": "Bearer ${HINT_TEST_TOKEN}"},
}


def _answers(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    servers: dict[str, Any],
    policy: str | None = None,
) -> tuple[InvokeOutput, ProvisionOutput]:
    """What a tool call to the server and `gateway.provision` answer."""
    for variable in ("HINT_TEST_TOKEN", "QDRANT_URL"):
        monkeypatch.delenv(variable, raising=False)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])
    config = tmp_path / "mcp.json"
    config.write_text(json.dumps({"mcpServers": servers}))
    policy_path = None
    if policy is not None:
        policy_path = tmp_path / "policy.yaml"
        policy_path.write_text(policy)

    async def run() -> tuple[InvokeOutput, ProvisionOutput]:
        manager = ClientManager(project_root=tmp_path)
        tools = GatewayTools(
            client_manager=manager,
            policy_manager=PolicyManager(policy_path),
            project_root=tmp_path,
            custom_config_path=config,
        )
        try:
            await tools.refresh({"reason": "setup"})
            return (
                await tools.invoke({"tool_id": f"{name}::search", "arguments": {}}),
                await tools.provision({"server_name": name}),
            )
        finally:
            await manager.disconnect_all()

    return asyncio.run(run())


@pytest.mark.parametrize(
    ("name", "servers", "policy", "state"),
    [
        pytest.param("slack", {}, None, "unknown", id="off"),
        pytest.param(
            "own",
            {"own": LOCAL},
            "servers:\n  denylist: [own]\n",
            "policy_denied",
            id="denied",
        ),
        pytest.param("qdrant", {}, None, "missing_auth", id="missing key"),
        pytest.param("own", {"own": REMOTE}, None, "missing_auth", id="missing header"),
        pytest.param("no-such-server", {}, None, "none", id="unknown"),
    ],
)
def test_a_refusal_carries_no_hint(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    servers: dict[str, Any],
    policy: str | None,
    state: str,
) -> None:
    called, provisioned = _answers(tmp_path, monkeypatch, name, servers, policy)
    assert not called.ok and not provisioned.ok
    assert provisioned.auth_state == state
    off = "server_not_allowed" if name == "slack" else None
    assert called.refusal_reason == provisioned.refusal_reason == off
    assert called.feedback_hint is None
    assert provisioned.feedback_hint is None


def test_a_server_that_does_not_start_carries_the_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    called, provisioned = _answers(tmp_path, monkeypatch, "own", {"own": LOCAL})
    assert not called.ok and not provisioned.ok
    for answer in (called, provisioned):
        assert (answer.feedback_hint or "").startswith("Technical failure detected")


class _Failing(MockClientManager):
    """Each of its tools raises ``error``."""

    def __init__(self, error: Exception) -> None:
        super().__init__(create_mock_tools())
        self._online_servers.add("github")
        self.error = error

    async def call_tool_with_task(self, *args: Any, **kwargs: Any) -> Any:
        raise self.error


CHALLENGE = 'WWW-Authenticate: Bearer error="insufficient_scope", scope="a b"'


@pytest.mark.parametrize(
    ("error", "tool", "arguments", "hint"),
    [
        pytest.param(
            TimeoutError(), "create_issue", {"title": "x"}, True, id="timeout"
        ),
        pytest.param(
            ConnectionError("gone"),
            "create_issue",
            {"title": "x"},
            True,
            id="connection",
        ),
        pytest.param(
            RuntimeError("broken"), "create_issue", {"title": "x"}, True, id="error"
        ),
        pytest.param(
            ConnectionError(CHALLENGE),
            "create_issue",
            {"title": "x"},
            False,
            id="sign-in 1",
        ),
        pytest.param(
            RuntimeError(CHALLENGE),
            "create_issue",
            {"title": "x"},
            False,
            id="sign-in 2",
        ),
        pytest.param(TimeoutError(), "create_issue", {}, False, id="missing argument"),
        pytest.param(TimeoutError(), "nope", {}, False, id="unknown tool"),
    ],
)
def test_a_call_to_a_running_server(
    error: Exception, tool: str, arguments: dict[str, Any], hint: bool
) -> None:
    tools = GatewayTools(
        client_manager=_Failing(error),  # type: ignore[arg-type]
        policy_manager=PolicyManager(),
    )
    answer = asyncio.run(
        tools.invoke({"tool_id": f"github::{tool}", "arguments": arguments})
    )
    assert not answer.ok
    assert (answer.feedback_hint is not None) is hint
