"""M3 doctor controls use synthetic loopback peers, never the external pilot."""

from __future__ import annotations

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace
import json
import logging
from importlib.metadata import version

import pytest
import httpx2

from pmcp.client import probe
from tests._timing import eventually
from tests.test_cli_doctor_probe import invoke
from tests.test_mcp_modern_adapter import (
    FILES,
    META_CAPS,
    META_INFO,
    META_VERSION,
    REVISION,
    SENTINEL,
    Gateway,
    Peer,
    http,
    rpc,
    sse_head,
)


async def doctor(gateway, monkeypatch, capsys, *options):
    await invoke(
        monkeypatch,
        "--project",
        gateway.project,
        "--config",
        gateway.operator,
        "doctor",
        "--log-level",
        "debug",
        "--probe",
        "peer",
        *options,
    )
    captured = capsys.readouterr()
    assert SENTINEL not in captured.out + captured.err
    return json.loads(captured.out)


def discovery(seen, **extra):
    return http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "supportedVersions": [REVISION],
                "capabilities": {},
                **extra,
            },
        ),
    )


@pytest.mark.parametrize(
    "case",
    [
        "pinned_direct_control",
        "gateway_control",
        "coexist_http_stdio",
        "legacy_20251125",
        "legacy_20250618",
        "legacy_20250326",
        "legacy_20241105",
        "provenance",
        "modern_stdio_refused",
        "probe_redaction",
        "probe_installed_identity",
        "probe_redirect",
        "probe_cookie",
        "probe_session_delete",
        "probe_fresh_call",
        "denial",
    ],
)
async def test_peer_controls(case, tmp_path, monkeypatch, capsys, caplog):
    if case in {"pinned_direct_control", "gateway_control"}:
        await direct_gateway_control(case, tmp_path, monkeypatch, capsys)
        return
    if case.startswith("legacy_") or case in {"coexist_http_stdio", "provenance"}:
        await legacy_control(case, tmp_path, monkeypatch, capsys)
        return
    if case == "modern_stdio_refused":
        await modern_stdio_refused(tmp_path, monkeypatch, capsys)
        return
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer, Peer() as target:
        gateway.opt_in(peer.url)
        try:
            if case == "probe_redaction":
                peer.override["server/discover"] = lambda seen: discovery(
                    seen,
                    _meta={FILES: {"uri": target.url, "token": SENTINEL}},
                    serverInfo={"name": SENTINEL, "version": SENTINEL},
                )
            elif case == "probe_redirect":
                peer.override["server/discover"] = lambda seen: http(
                    307, b"", extra=(("Location", target.url),)
                )
            elif case in {"probe_cookie", "probe_session_delete"}:

                def session(seen):
                    body = rpc(
                        seen.body,
                        {
                            "resultType": "complete",
                            "supportedVersions": [REVISION],
                            "capabilities": {},
                        },
                    )
                    return http(
                        200,
                        body,
                        extra=(
                            ("Set-Cookie", f"session={SENTINEL}; Path=/"),
                            ("Mcp-Session-Id", SENTINEL),
                        ),
                    )

                peer.override["server/discover"] = session
            elif case == "probe_fresh_call":
                peer.override["server/discover"] = lambda seen: http(200, b"{")
            if case == "denial":
                policy = tmp_path / "denied.json"
                policy.write_text(json.dumps({"servers": {"denylist": ["peer"]}}))
                report = await doctor(gateway, monkeypatch, capsys, "--policy", policy)
                assert report["reason"] == "unavailable"
                assert report["transport"] == "unknown"
                assert peer.requests == []
            else:
                report = await doctor(gateway, monkeypatch, capsys)
                expected = {
                    "probe_redirect": "unsupported",
                    "probe_fresh_call": "malformed",
                }.get(case, "none")
                assert report["reason"] == expected
                assert report["modern_versions"] == (
                    [REVISION] if expected == "none" else []
                )
                assert report["legacy_versions"] == []
                assert len(peer.requests) == 1
                assert peer.requests[0].body["method"] == "server/discover"
                if case == "probe_installed_identity":
                    seen = peer.requests[0]
                    meta = seen.body["params"]["_meta"]
                    assert meta[META_INFO] == {
                        "name": "pmcp",
                        "version": version("pmcp"),
                    }
                    assert meta[META_VERSION] == REVISION
                    assert meta[META_CAPS] == {}
                    assert seen.header("mcp-method") == ["server/discover"]
                    assert seen.header("mcp-protocol-version") == [REVISION]
            assert target.requests == []
            assert SENTINEL not in caplog.text + repr(report)

            # A new doctor call is independent; then a real manager refresh
            # and ordinary gateway call still succeed without replaying A.
            peer.override.clear()
            second = await doctor(gateway, monkeypatch, capsys)
            assert second["reason"] == "none"
            assert second["modern_versions"] == [REVISION]
            assert (await gateway.refresh()).ok
            assert (await gateway.invoke()).ok
            assert len(peer.calls("tools/call")) == 1
            assert not peer.calls("initialize")
            assert all(seen.method == "POST" for seen in peer.requests)
            assert all(not seen.header("cookie") for seen in peer.requests)
            assert all(not seen.header("mcp-session-id") for seen in peer.requests)
            assert peer.connections == len(peer.requests)
            assert SENTINEL not in caplog.text
        finally:
            await gateway.manager.disconnect_all()


@pytest.mark.parametrize("mode", ["missing", "inbound", "bound", "zero"])
async def test_modern_probe_credentials(mode, tmp_path, monkeypatch, capsys, caplog):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        reference = "PMCP_AUTH_TOKEN" if mode == "inbound" else "M3_PEER_TOKEN"
        monkeypatch.delenv(reference, raising=False)
        gateway.opt_in(peer.url, credential_ref=reference)
        # Arbitrary configured headers are not adapter credentials.
        data = json.loads(gateway.operator.read_text())
        data["mcpServers"]["peer"]["headers"] = {"X-Arbitrary": "not-forwarded"}
        gateway.operator.write_text(json.dumps(data))
        if mode != "missing":
            monkeypatch.setenv(reference, SENTINEL)
        options = ("--timeout", "0") if mode == "zero" else ()
        report = await doctor(gateway, monkeypatch, capsys, *options)
        if mode == "bound":
            assert report["reason"] == "none"
            assert len(peer.requests) == 1
            assert peer.requests[0].header("authorization") == [f"Bearer {SENTINEL}"]
            assert not peer.requests[0].header("x-arbitrary")
        else:
            assert report["reason"] == (
                "timeout" if mode == "zero" else "credential_unavailable"
            )
            assert peer.requests == []
        assert SENTINEL not in caplog.text + repr(report)


@pytest.mark.parametrize("stage", ["held_close", "mid_stream"])
@pytest.mark.parametrize("ending", ["cancel", "timeout"])
async def test_modern_probe_cleanup(stage, ending, tmp_path, monkeypatch, capsys):
    gateway = Gateway(tmp_path, monkeypatch)
    close_entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
    started = asyncio.Event()
    aborted = []
    real_close = httpx2.AsyncHTTPTransport.aclose

    async def held_close(self):
        close_entered.set()
        try:
            await release.wait()
            await real_close(self)
            finished.set()
        except asyncio.CancelledError:
            aborted.append(True)
            raise

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "aclose", held_close)
    monkeypatch.setattr(
        probe, "DEFAULT_LIMITS", replace(probe.DEFAULT_LIMITS, inflight=1)
    )
    async with Peer() as peer:
        gateway.opt_in(peer.url)

        async def stream(seen):
            yield sse_head()
            started.set()
            await release.wait()

        if stage == "mid_stream":
            peer.override["server/discover"] = lambda seen: stream(seen)
        options = ("--timeout", "0.2") if ending == "timeout" else ()
        caller = asyncio.create_task(doctor(gateway, monkeypatch, capsys, *options))
        try:
            await asyncio.wait_for(
                (started if stage == "mid_stream" else close_entered).wait(), 5
            )
            owners = set(probe._modern_probes)
            assert len(owners) == 1 and caller not in owners
            if ending == "cancel":
                caller.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(caller, 5)
            else:
                assert (await asyncio.wait_for(caller, 5))["reason"] == "timeout"
            await asyncio.wait_for(close_entered.wait(), 5)
            assert probe._modern_probes == owners
            assert not aborted and not finished.is_set()
            before = len(peer.requests)
            assert (await doctor(gateway, monkeypatch, capsys))[
                "reason"
            ] == "unavailable"
            assert len(peer.requests) == before
            release.set()
            await asyncio.wait_for(finished.wait(), 5)
            await eventually(lambda: not probe._modern_probes)
            assert not aborted
            peer.override.clear()
            assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        finally:
            release.set()
            if not caller.done():
                caller.cancel()
            await asyncio.gather(caller, return_exceptions=True)
            await eventually(lambda: not probe._modern_probes)


async def test_doctor_probe_debug_effective(tmp_path, monkeypatch, capsys):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        enabled = []

        def observe(seen):
            enabled.append(logging.getLogger().isEnabledFor(logging.DEBUG))
            return discovery(seen)

        peer.override["server/discover"] = observe
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        assert enabled == [True]


@pytest.mark.parametrize("present", [False, True])
async def test_modern_probe_ignores_legacy_headers(
    present, tmp_path, monkeypatch, capsys
):
    from pmcp import cli

    gateway = Gateway(tmp_path, monkeypatch)
    monkeypatch.delenv("M3_LEGACY_VAR", raising=False)

    def forbidden(*args, **kwargs):
        raise AssertionError("modern probe resolved unused legacy headers")

    monkeypatch.setattr(cli, "_status_header_resolution", forbidden)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        data = json.loads(gateway.operator.read_text())
        data["mcpServers"]["peer"]["headers"] = {"X-Legacy": "${M3_LEGACY_VAR}"}
        gateway.operator.write_text(json.dumps(data))
        if present:
            (gateway.project / ".env").write_text("M3_LEGACY_VAR=checkout-value\n")
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        assert len(peer.requests) == 1
        assert not peer.requests[0].header("x-legacy")


@pytest.mark.parametrize("entry", ["doctor", "manager"])
@pytest.mark.parametrize(
    "value", ["op://vault/item/field", "OP://vault/item/field", " op://bad", "op://"]
)
async def test_modern_reference_credential_refused(
    entry, value, tmp_path, monkeypatch, capsys
):
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url, credential_ref="M3_PEER_TOKEN")
        monkeypatch.setenv("M3_PEER_TOKEN", value)
        try:
            if entry == "doctor":
                assert (await doctor(gateway, monkeypatch, capsys))[
                    "reason"
                ] == "credential_unavailable"
            else:
                assert not (await gateway.refresh()).ok
            assert peer.requests == []
            monkeypatch.setenv("M3_PEER_TOKEN", "literal-credential")
            if entry == "doctor":
                assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
            else:
                assert (await gateway.refresh()).ok
                assert (await gateway.invoke()).ok
            assert peer.requests
            assert all(
                s.header("authorization") == ["Bearer literal-credential"]
                for s in peer.requests
            )
        finally:
            await gateway.manager.disconnect_all()


@pytest.mark.parametrize("gate", ["project", "refused"])
async def test_modern_probe_rechecks_operator_source(gate, tmp_path, monkeypatch):
    from pmcp.cli_commands.doctor import probe_eligible_target
    from pmcp.config.loader import load_configs

    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        config = next(
            c
            for c in load_configs(
                project_root=gateway.project, custom_config_path=gateway.operator
            )
            if c.name == "peer"
        )
        invalid = config.model_copy(
            update={"source": "project"}
            if gate == "project"
            else {"modern_refusal": "bad_revision"}
        )
        report = await probe_eligible_target(
            invalid, timeout=3, project_root=gateway.project
        )
        assert report.reason == "unavailable"
        assert peer.requests == []
        assert (
            await probe_eligible_target(config, timeout=3, project_root=gateway.project)
        ).reason == "none"


async def modern_stdio_refused(tmp_path, monkeypatch, capsys):
    from pmcp import cli
    from pmcp.config.loader import load_configs

    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        data = json.loads(gateway.operator.read_text())
        entry = data["mcpServers"]["peer"]
        entry.pop("url")
        entry.update(type="local", command="fixture-no-spawn")
        gateway.operator.write_text(json.dumps(data))
        config = next(
            c
            for c in load_configs(
                project_root=gateway.project, custom_config_path=gateway.operator
            )
            if c.name == "peer"
        )
        assert config.modern_refusal is not None
        assert config.modern_definition is None

        def forbidden(*args, **kwargs):
            raise AssertionError("refused modern entry entered legacy resolution/probe")

        with monkeypatch.context() as gate:
            gate.setattr(cli, "_status_header_resolution", forbidden)
            gate.setattr(probe, "probe_server", forbidden)
            gate.setattr(asyncio, "create_subprocess_exec", forbidden)
            report = await doctor(gateway, monkeypatch, capsys)
        assert report["reason"] == "unavailable"
        assert peer.requests == []
        gateway.opt_in(peer.url)
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
        assert (await gateway.refresh()).ok
        assert (await gateway.invoke()).ok
        await gateway.manager.disconnect_all()


async def direct_gateway_control(case, tmp_path, monkeypatch, capsys):
    """Fixture stand-in only; this is not qualification of the pinned package."""
    gateway = Gateway(tmp_path, monkeypatch)
    async with Peer() as peer:
        gateway.opt_in(peer.url)
        meta = {
            META_VERSION: REVISION,
            META_INFO: {"name": "pmcp", "version": version("pmcp")},
            META_CAPS: {},
        }

        async def direct(method, params):
            headers = {
                "MCP-Protocol-Version": REVISION,
                "Mcp-Method": method,
                "Accept": "application/json, text/event-stream",
            }
            if "name" in params:
                headers["Mcp-Name"] = params["name"]
            async with httpx2.AsyncClient(follow_redirects=False) as client:
                response = await client.post(
                    peer.url,
                    headers=headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 17,
                        "method": method,
                        "params": {**params, "_meta": meta},
                    },
                )
            assert response.status_code == 200
            return response.json()["result"]

        # A direct endpoint-only/invalid discovery must not authorize dispatch.
        peer.override["server/discover"] = lambda seen: http(200, b"{")
        assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "malformed"
        assert not (await gateway.refresh()).ok
        assert not peer.calls("tools/call")
        peer.override.clear()
        try:
            discovered = await direct("server/discover", {})
            assert discovered["supportedVersions"] == [REVISION]
            listed = await direct("tools/list", {})
            assert listed["tools"][0]["name"] == "echo"
            result = await direct(
                "tools/call",
                {"name": "echo", "arguments": {"text": "read-only-control"}},
            )
            assert result["resultType"] == "complete"
            direct_seen = peer.calls("tools/call")[-1]
            assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
            assert (await gateway.refresh()).ok
            out = await gateway.invoke(text="read-only-control")
            assert out.ok
            assert len(peer.calls("tools/call")) == 2
            via_gateway = peer.calls("tools/call")[-1]
            for key in ("name", "arguments"):
                assert (
                    via_gateway.body["params"][key] == direct_seen.body["params"][key]
                )
            assert {
                k: v
                for k, v in via_gateway.body["params"]["_meta"].items()
                if k != "progressToken"
            } == meta
            assert type(via_gateway.body["params"]["_meta"]["progressToken"]) is int
            assert via_gateway.header("mcp-name") == ["echo"]
            assert via_gateway.header("mcp-method") == ["tools/call"]
            assert via_gateway.header("mcp-protocol-version") == [REVISION]
            assert not peer.calls("initialize")
            assert out.result == result
            assert out.result["resultType"] == "complete"
        finally:
            await gateway.manager.disconnect_all()


async def legacy_control(case, tmp_path, monkeypatch, capsys):
    from pmcp.types import (
        LocalMcpServerConfig,
        RemoteMcpServerConfig,
        ResolvedServerConfig,
    )
    from tests.fixtures.mcp_wire.stdio import StdioPeer

    revision = {
        "legacy_20251125": "2025-11-25",
        "legacy_20250618": "2025-06-18",
        "legacy_20250326": "2025-03-26",
        "legacy_20241105": "2024-11-05",
    }.get(case, "2025-11-25")
    gateway = Gateway(tmp_path, monkeypatch)
    legacy = StdioPeer(revision)
    legacy.install(monkeypatch)
    config = ResolvedServerConfig(
        name="legacy",
        source="custom",
        config=LocalMcpServerConfig(command="fixture-no-spawn"),
    )
    async with Peer() as peer, AsyncExitStack() as stack:
        legacy_http = (
            await stack.enter_async_context(LegacyHttpPeer())
            if case == "coexist_http_stdio"
            else None
        )
        gateway.opt_in(peer.url)
        try:
            assert (await gateway.refresh()).ok
            assert await gateway.manager.connect_server(config, retry=False) == []
            if legacy_http is not None:
                http_config = ResolvedServerConfig(
                    name="legacy_http",
                    source="custom",
                    config=RemoteMcpServerConfig(
                        type="streamable-http", url=legacy_http.url
                    ),
                )
                assert (
                    await gateway.manager.connect_server(http_config, retry=False) == []
                )
                assert (
                    gateway.manager._clients["legacy_http"].status.protocol_version
                    == "2025-11-25"
                )
                assert len(legacy_http.calls("initialize")) == 1
                assert len(legacy_http.calls("notifications/initialized")) == 1
                assert (
                    gateway.manager.get_tool("legacy_http::echo").server_name
                    == "legacy_http"
                )
            managed = gateway.manager._clients["legacy"]
            assert managed.status.protocol_version == revision
            assert [f["method"] for f in legacy.frames] == [
                "initialize",
                "notifications/initialized",
                "tools/list",
                "resources/list",
                "prompts/list",
            ]
            before = gateway.manager.get_tool("legacy::echo").model_dump()
            assert before["server_name"] == "legacy" and before["tool_name"] == "echo"
            assert before["risk_hint_source"] == "server"
            assert before["risk_hint_trusted"] is False
            public_before = (
                await gateway.tools.catalog_search({"filters": {"server": "legacy"}})
            ).results
            assert len(public_before) == 1
            card = public_before[0]
            assert (card.tool_id, card.server, card.tool_name) == (
                "legacy::echo",
                "legacy",
                "echo",
            )
            assert card.risk_hint_source == card.risk_hint_basis == "server"
            assert card.risk_hint_trusted is False
            assert (await doctor(gateway, monkeypatch, capsys))["reason"] == "none"
            outputs = await asyncio.gather(
                gateway.invoke(text="modern-control"),
                gateway.invoke_raw(
                    {"tool_id": "legacy::echo", "arguments": {"text": "control"}}
                ),
                *(
                    [
                        gateway.invoke_raw(
                            {
                                "tool_id": "legacy_http::echo",
                                "arguments": {"text": "http-control"},
                            }
                        )
                    ]
                    if case == "coexist_http_stdio"
                    else []
                ),
            )
            assert all(o.ok for o in outputs), outputs
            assert "legacy:control" in str(outputs[1].result)
            assert "legacy:control" not in str(outputs[0].result)
            if legacy_http is not None:
                assert outputs[2].result == {
                    "content": [{"type": "text", "text": "legacy-http:http-control"}]
                }
                assert "legacy-http:" not in str(outputs[:2])
                assert len(legacy_http.calls("tools/call")) == 1
                assert (
                    legacy_http.calls("tools/call")[0].body["params"]["name"] == "echo"
                )
                assert not legacy_http.calls("server/discover")
                assert not peer.calls("notifications/initialized")
            assert gateway.manager.get_tool("legacy::echo").model_dump() == before
            public_after = (
                await gateway.tools.catalog_search({"filters": {"server": "legacy"}})
            ).results
            assert public_after == public_before
            assert gateway.manager._clients["legacy"] is managed
            assert len([f for f in legacy.frames if f["method"] == "tools/call"]) == 1
            assert len(peer.calls("tools/call")) == 1
            assert not peer.calls("initialize")
            assert all(f["method"] != "server/discover" for f in legacy.frames)
            # The same bare tool name belongs to two different catalog owners.
            assert gateway.manager.get_tool("peer::echo").server_name == "peer"
            assert not (
                await gateway.invoke_raw({"tool_id": "missing::echo", "arguments": {}})
            ).ok
            assert len(peer.calls("tools/call")) == 1
            assert len([f for f in legacy.frames if f["method"] == "tools/call"]) == 1
            if legacy_http is not None:
                assert len(legacy_http.calls("tools/call")) == 1
                assert all(not seen.header("mcp-session-id") for seen in peer.requests)
        finally:
            await gateway.manager.disconnect_all()
            legacy.close()
        assert legacy.returncode == 0


class LegacyHttpPeer(Peer):
    """Loopback legacy HTTP framing and session control, with no SDK shortcuts."""

    def _default(self, seen):
        if seen.method != "POST":
            return http(405, b"")
        method = seen.body["method"]
        if method == "initialize":
            return http(
                200,
                rpc(
                    seen.body,
                    {
                        "protocolVersion": "2025-11-25",
                        "serverInfo": {"name": "fixture-legacy-http", "version": "1"},
                        "capabilities": {"tools": {}},
                    },
                ),
                extra=(("Mcp-Session-Id", "legacy-http-session"),),
            )
        if seen.header("mcp-session-id") != ["legacy-http-session"]:
            return http(400, b"")
        if method == "notifications/initialized":
            return http(202, b"")
        if method == "tools/list":
            result = {"tools": self.tools}
        elif method in ("resources/list", "prompts/list"):
            result = {method.split("/")[0]: []}
        elif method == "tools/call":
            result = {
                "content": [
                    {
                        "type": "text",
                        "text": "legacy-http:"
                        + seen.body["params"]["arguments"]["text"],
                    }
                ]
            }
        else:
            return http(400, b"")
        return http(200, rpc(seen.body, result))
