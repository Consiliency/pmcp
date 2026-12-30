"""Compare a direct manager call with gateway.invoke over SDK memory streams."""

from __future__ import annotations

import json

import pytest

from pmcp.config.loader import load_configs
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig
from tests.test_mcp_modern_adapter import Gateway, REVISION, upstream
from tests.test_mcp_skills_upstream import duplex
from tests.test_mcp_sse_limits import SETTING as SSE_LIMIT
from tests.test_mcp_sse_limits import _Downstream, _Httpx2Shim

_ENDPOINT = "https://peer.invalid/mcp"
_URL = "https://example.test/tern"
_CANARY = "SYNTHETIC_DUNE_45"


class _ModernPeer(_Downstream):
    """Use the same in-process SSE transport with modern discovery and listing."""

    def control_reply(self, payload):
        if payload["method"] == "server/discover":
            result = {"supportedVersions": [REVISION], "capabilities": {"tools": {}}}
        else:
            assert payload["method"] == "tools/list"
            result = super().control_reply(payload)["result"]
        return {
            "jsonrpc": "2.0",
            "id": payload["id"],
            "result": {"resultType": "complete", **result},
        }


def _page(modern, case, size):
    page = {
        "markdown": "# Birds\nA tern nests on sand.\n",
        "metadata": {"sourceURL": _URL},
    }
    text = {"type": "text", "text": json.dumps(page)}
    credit = {
        "type": "text",
        "text": "Credit: Coastal Survey, p. 4.",
        "annotations": {"audience": ["user"]},
    }
    reply = {"resultType": "complete"} if modern else {}
    reply.update(
        content=[] if case == "structured-only" else [text, credit],
        structuredContent=page.copy(),
        isError=case in ("failed", "cut-failure"),
    )
    if case == "text-only":
        del reply["structuredContent"]
    if case.startswith("mixed"):
        reply["structuredContent"]["results"] = [
            {
                "snippet": '<Card href="https://example.test/watch?v=abc">Tern</Card>',
                "cfg": json.dumps({"password": _CANARY}, separators=(",", ":")),
            }
        ]
    if size is not None:
        # Pad the markdown in both renditions, counting escapes and the route tag.
        room = size - len(json.dumps(reply, indent=2).encode())
        per_copy, extra = divmod(room, 2)
        page["markdown"] += "x" * per_copy
        reply["structuredContent"]["markdown"] = page["markdown"]
        text["text"] = json.dumps(page) + " " * extra
        assert len(json.dumps(reply, indent=2).encode()) == size
    return reply


async def _round_trip(gw, peer, modern, original, redact):
    peer.tools["read"] = lambda rid, params: {
        "jsonrpc": "2.0",
        "id": rid,
        "result": original,
    }
    if modern:
        gw.opt_in(_ENDPOINT)
        configs = load_configs(
            gw.project, user_config_paths=[], custom_config_path=gw.operator
        )
        assert await gw.tools.seed_modern_config(configs) == []
    else:
        config = ResolvedServerConfig(
            name="peer",
            source="custom",
            config=RemoteMcpServerConfig(type="http", url=_ENDPOINT),
        )
        assert await gw.manager.connect_server(config, retry=False) == []

    args = {
        "tool_id": "peer::read",
        "arguments": {"url": _URL},
        "options": {"redact_secrets": redact, "max_output_chars": 10_000},
    }
    direct = await gw.manager.call_tool(args["tool_id"], args["arguments"])
    assert peer.calls.count("tools/call:read") == 1
    assert json.dumps(direct) == json.dumps(original)

    params = {"name": "gateway.invoke", "arguments": args}
    if modern:
        (frame,) = await upstream(gw, [("tools/call", params)])
    else:
        async with duplex(gw.server) as request:
            frame = await request("tools/call", params, 2)
    assert peer.calls.count("tools/call:read") == 2  # one per path
    assert "error" not in frame
    assert frame["result"].get("isError", False) is original["isError"]
    (block,) = frame["result"]["content"]
    assert block["type"] == "text"
    return direct, json.loads(block["text"])


@pytest.mark.parametrize("modern", [False, True], ids=["legacy", "modern"])
@pytest.mark.parametrize(
    "case, size",
    [
        ("ordered", 20_365),
        ("text-only", None),
        ("structured-only", None),
        ("failed", None),
        ("mixed-control", 20_365),
        ("mixed", 20_365),
        ("cut", 48_070),
        ("cut-failure", 48_070),
    ],
)
async def test_result_delivery(tmp_path, monkeypatch, mocker, modern, case, size):
    monkeypatch.delenv(SSE_LIMIT, raising=False)
    gw = Gateway(tmp_path, monkeypatch)
    peer = _ModernPeer() if modern else _Downstream()
    shim = _Httpx2Shim(peer)
    monkeypatch.setattr("pmcp.client.manager.httpx2", shim)
    monkeypatch.setattr("pmcp.client.modern_adapter.httpx2", shim)
    process = mocker.spy(gw.server._policy_manager, "process_output")
    audit = mocker.spy(gw.server, "_record_scoped_invocation")
    original = _page(modern, case, size)
    redact = case != "mixed-control"
    try:
        direct, out = await _round_trip(gw, peer, modern, original, redact)
    finally:
        await gw.manager.disconnect_all()

    # Pin where the representation first changes, independently of SDK delivery.
    process.assert_called_once_with(direct, redact=redact, max_bytes=40_000)
    approved = process.spy_return
    raw = json.dumps(direct, indent=2).encode()
    assert approved["raw_size"] == len(raw)
    assert approved["truncated"] is (len(raw) > 40_000)
    result = approved["result"]
    if case == "mixed":
        # Policy can return text today. Allow a lossless structured repair.
        delivered = json.dumps(result)
        assert "A tern nests on sand." in delivered
        assert _CANARY.encode() in raw
        assert _CANARY not in delivered
        assert _CANARY not in json.dumps(out)
    elif case.startswith("cut"):
        assert direct["isError"] is (case == "cut-failure")
        payload = result if isinstance(result, str) else json.dumps(result, indent=2)
        assert len(payload.encode()) <= 40_000
        if isinstance(result, dict) and "isError" in result:
            assert result["isError"] is direct["isError"]
    else:
        assert result["isError"] is (case == "failed")
        assert json.dumps(result) == json.dumps(direct)

    audit.assert_called_once()
    # The gateway delivered the reply; a tool error in it is still a failure.
    failed = original["isError"]
    status = "failure" if failed else "success"
    assert audit.call_args.kwargs["terminal_status"] == status
    assert audit.call_args.kwargs["result"] == out
    assert out["ok"] is not failed and bool(out["errors"]) is failed
    assert out["task"] is None
    assert out["tool_id"] == "peer::read"
    assert out["raw_size_estimate"] == approved["raw_size"]
    assert out["truncated"] is approved["truncated"]
    assert json.dumps(out["result"]) == json.dumps(result)
