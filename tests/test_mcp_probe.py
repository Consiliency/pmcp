"""Disposable probes must report wire observations, never inferred support."""

import asyncio
from dataclasses import asdict
import json
import logging
import sys

from tests._timing import eventually

import httpx2
import pytest

from pmcp.client.probe import probe_server
from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig
from tests.fixtures.mcp_wire.peer import MODERN, WirePeer

LEGACY = "2025-11-25"
SECRET = "probe-private-sentinel"


@pytest.fixture
def remote(monkeypatch):
    clients = []
    peers = []
    factory = httpx2.AsyncClient
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="streamable-http",
            url=f"https://wire.invalid/{SECRET}",
            headers={"Authorization": f"Bearer {SECRET}"},
        ),
    )

    def install(
        modern=True,
        legacy=LEGACY,
        discovery=None,
        initialize=None,
        block=None,
        entered=None,
        failure=None,
        rpc_error=None,
    ):
        def make_client(**kwargs):
            peer = WirePeer(legacy)
            peers.append(peer)

            async def respond(request):
                if request.method == "POST":
                    body = json.loads(request.content)
                    method = body["method"]
                    if method == block:
                        peer.methods.append(method)
                        if entered is not None:
                            entered.set()
                        await asyncio.Event().wait()
                    if failure is not None:
                        raise failure
                    if rpc_error is not None and method == "server/discover":
                        return httpx2.Response(
                            200,
                            json={
                                "jsonrpc": "2.0",
                                "id": body["id"],
                                "error": {
                                    "code": rpc_error,
                                    "message": SECRET,
                                    "data": {"supported": [MODERN]},
                                },
                            },
                        )
                    if method == "server/discover" and not modern:
                        peer.methods.append(method)
                        return httpx2.Response(
                            200,
                            json={
                                "jsonrpc": "2.0",
                                "id": body["id"],
                                "error": {"code": -32601, "message": SECRET},
                            },
                        )
                    result = discovery if method == "server/discover" else initialize
                    if result is not None and method in (
                        "server/discover",
                        "initialize",
                    ):
                        peer.methods.append(method)
                        return httpx2.Response(
                            200,
                            json={
                                "jsonrpc": "2.0",
                                "id": body["id"],
                                "result": result,
                            },
                        )
                if request.method == "POST" and method == "server/discover":
                    modern_peer = WirePeer(None)
                    response = modern_peer.respond(request)
                    peer.methods.extend(modern_peer.methods)
                    return response
                return peer.respond(request)

            client = factory(transport=httpx2.MockTransport(respond), **kwargs)
            clients.append(client)
            return client

        monkeypatch.setattr("pmcp.client.probe.httpx2.AsyncClient", make_client)
        return config, clients, peers

    return install


@pytest.mark.parametrize(
    "modern,legacy,reason",
    [
        (True, LEGACY, "none"),
        (True, None, "unsupported"),
        (False, LEGACY, "unsupported"),
        (False, None, "unsupported"),
    ],
)
async def test_independent_era_observations(
    remote, modern, legacy, reason, caplog, capfd
):
    config, clients, peers = remote(modern=modern, legacy=legacy)
    caplog.set_level(logging.DEBUG)
    report = await probe_server(config, timeout=3)
    assert asdict(report) == {
        "server": "peer",
        "transport": "streamable-http",
        "modern_versions": [MODERN] if modern else [],
        "legacy_versions": [legacy] if legacy else [],
        "modern_status": "observed" if modern else "unknown",
        "legacy_status": "observed" if legacy else "unknown",
        "reason": reason,
    }
    assert len(clients) == 2 and all(c.is_closed for c in clients)
    assert peers[0].methods == ["server/discover"]
    assert peers[1].methods == (
        ["initialize", "notifications/initialized"] if legacy else ["initialize"]
    )
    assert SECRET not in repr(report) + caplog.text + str(capfd.readouterr())


@pytest.mark.parametrize(
    "result,reason",
    [
        ({}, "malformed"),
        (
            {
                "protocolVersion": SECRET,
                "capabilities": {},
                "serverInfo": {"name": "peer", "version": "1"},
            },
            "unsupported",
        ),
        ({"protocolVersion": 1}, "malformed"),
        (
            {
                "protocolVersion": LEGACY,
                "capabilities": SECRET,
                "serverInfo": {"name": "peer", "version": "1"},
            },
            "malformed",
        ),
    ],
)
async def test_legacy_selection_must_be_observed(remote, result, reason):
    config, clients, peers = remote(initialize=result)
    report = await probe_server(config)
    assert report.modern_versions == [MODERN]
    assert report.legacy_versions == []
    assert report.legacy_status == "unknown"
    assert report.reason == reason
    assert peers[1].methods == ["initialize"]
    assert all(c.is_closed for c in clients)


async def test_first_failure_wins_and_success_survives(remote):
    config, _, _ = remote(discovery={"supportedVersions": SECRET}, legacy=None)
    report = await probe_server(config)
    assert report.reason == "malformed"
    assert report.modern_versions == report.legacy_versions == []


async def test_credentials_unavailable_prevents_transport(remote):
    config, clients, _ = remote()
    config.credential_unavailable = SECRET
    report = await probe_server(config)
    assert report.reason == "credential_unavailable"
    assert not clients


@pytest.mark.parametrize("block", ["server/discover", "initialize"])
async def test_timeout_closes_http_and_preserves_prior_success(remote, block):
    config, clients, peers = remote(block=block)
    report = await probe_server(config, timeout=1)
    assert report.reason == "timeout"
    assert report.modern_versions == ([MODERN] if block == "initialize" else [])
    assert report.legacy_versions == []
    assert len(clients) == (2 if block == "initialize" else 1)
    assert all(c.is_closed for c in clients)
    assert sum(p.methods.count(block) for p in peers) == 1


@pytest.mark.parametrize("block", ["server/discover", "initialize"])
async def test_cancellation_disposes_before_report(remote, block):
    entered = asyncio.Event()
    config, clients, _ = remote(block=block, entered=entered)
    task = asyncio.create_task(probe_server(config, timeout=30))
    await entered.wait()
    task.cancel()
    report = await task
    assert report.reason == "cancelled"
    assert report.modern_versions == ([MODERN] if block == "initialize" else [])
    assert all(c.is_closed for c in clients)


async def test_first_refusal_precedes_later_timeout(remote):
    config, clients, _ = remote(modern=False, block="initialize")
    report = await probe_server(config, timeout=1)
    assert report.reason == "unsupported"
    assert all(c.is_closed for c in clients)


async def test_unavailable_never_echoes_peer_exception(remote, caplog):
    caplog.set_level(logging.DEBUG)
    config, clients, _ = remote(failure=httpx2.ConnectError(SECRET))
    report = await probe_server(config)
    assert report.reason == "unavailable"
    assert SECRET not in caplog.text + repr(report)
    assert len(clients) == 2 and all(c.is_closed for c in clients)


async def test_budget_is_shared_and_zero_budget_never_connects(remote, monkeypatch):
    import pmcp.client.probe as probe

    original = probe.anyio.fail_after
    budgets = []

    def record(delay):
        budgets.append(delay)
        return original(delay)

    monkeypatch.setattr(probe.anyio, "fail_after", record)
    config, clients, _ = remote()
    assert (await probe_server(config, timeout=0)).reason == "timeout"
    assert not clients
    report = await probe_server(config)
    assert report.reason == "none"
    assert len(budgets) == 2 and 0 < budgets[1] < budgets[0] <= 3


async def test_live_manager_read_still_works_after_probe(remote, caplog):
    from pmcp.client.manager import ClientManager
    from tests.fixtures.mcp_wire.peer import RESOURCE_URI

    config, clients, peers = remote()
    manager = ClientManager()
    original = config.model_dump()
    try:
        assert await manager.connect_server(config, retry=False) == []
        live = manager._clients[config.name]
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        report = await probe_server(config)
        assert report.reason == "none"
        assert config.model_dump() == original
        assert manager._clients[config.name] is live
        assert not clients[0].is_closed
        assert all(c.is_closed for c in clients[1:])
        assert "resources/read" not in peers[1].methods + peers[2].methods
        result = await manager.read_resource(f"peer::{RESOURCE_URI}")
        assert result["contents"][0]["text"] == "fresh read"
        assert peers[0].methods.count("resources/read") == 1
        assert any(
            "Sending client message" in record.getMessage() for record in caplog.records
        )
    finally:
        await manager.disconnect_all()


STDIO_PEER = r"""
import json, sys, time
print("probe-private-sentinel", file=sys.stderr, flush=True)
for line in sys.stdin:
    request = json.loads(line)
    method = request["method"]
    if "id" not in request:
        continue
    if sys.argv[1] == "silent":
        time.sleep(60)
    if sys.argv[1] == "malformed":
        print("probe-private-sentinel", flush=True)
        continue
    if method == "server/discover":
        result = {"supportedVersions": ["2026-07-28"], "capabilities": {},
                  "ttlMs": 0, "cacheScope": "private", "resultType": "complete"}
    else:
        result = {"protocolVersion": "2025-11-25", "capabilities": {},
                  "serverInfo": {"name": "peer", "version": "1"}}
    print(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}), flush=True)
"""


@pytest.fixture
def stdio(monkeypatch):
    from pmcp.types import LocalMcpServerConfig
    import pmcp.client.probe as probe

    children = []
    started = asyncio.Event()
    real_spawn = probe.spawn_owned

    async def spawn(start):
        child = await real_spawn(start)
        children.append(child)
        started.set()
        return child

    monkeypatch.setattr(probe, "spawn_owned", spawn)

    def config(mode):
        return ResolvedServerConfig(
            name="peer",
            source="custom",
            config=LocalMcpServerConfig(
                command=sys.executable,
                args=["-u", "-c", STDIO_PEER, mode],
            ),
        )

    return config, children, started


@pytest.mark.parametrize(
    "mode,reason", [("dual", "none"), ("silent", "timeout"), ("malformed", "malformed")]
)
async def test_stdio_owned_children_reaped(stdio, mode, reason, caplog, capfd):
    config, children, _ = stdio
    caplog.set_level(logging.DEBUG)
    report = await probe_server(config(mode), timeout=1 if mode == "silent" else 3)
    assert report.reason == reason
    assert report.transport == "stdio"
    assert report.modern_versions == ([MODERN] if mode == "dual" else [])
    assert report.legacy_versions == ([LEGACY] if mode == "dual" else [])
    assert len(children) == (1 if mode == "silent" else 2)
    await eventually(lambda: all(child.returncode is not None for child in children))
    assert SECRET not in repr(report) + caplog.text + str(capfd.readouterr())


async def test_stdio_cancellation_reaps_child(stdio):
    config, children, started = stdio
    task = asyncio.create_task(probe_server(config("silent"), timeout=30))
    await started.wait()
    task.cancel()
    report = await task
    assert report.reason == "cancelled"
    await eventually(lambda: all(child.returncode is not None for child in children))
    assert len(children) == 1


@pytest.mark.parametrize(
    "versions,reason,observed",
    [
        ([MODERN, SECRET, MODERN], "none", [MODERN]),
        ([SECRET], "unsupported", []),
        ([LEGACY], "unsupported", []),
        ([], "unsupported", []),
        ([1], "malformed", []),
    ],
)
async def test_discovery_reports_only_observed_protocol_revisions(
    remote, versions, reason, observed
):
    config, _, _ = remote(
        discovery={
            "supportedVersions": versions,
            "capabilities": {},
            "ttlMs": 0,
            "cacheScope": "private",
            "resultType": "complete",
        }
    )
    report = await probe_server(config)
    assert report.modern_versions == observed
    assert report.legacy_versions == [LEGACY]
    assert report.reason == reason
    assert SECRET not in repr(report)


async def test_r6_structured_legacy_fallback_is_reused(monkeypatch):
    import pmcp.client.probe as probe

    factory = httpx2.AsyncClient
    offers = []
    clients = []

    def respond(request):
        if request.method != "POST":
            return httpx2.Response(405)
        body = json.loads(request.content)
        if body["method"] == "initialize":
            version = body["params"]["protocolVersion"]
            offers.append(version)
            if len(offers) == 1:
                return httpx2.Response(
                    200,
                    json={
                        "jsonrpc": "2.0",
                        "id": body["id"],
                        "error": {
                            "code": -32602,
                            "message": SECRET,
                            "data": {"supported": ["2024-11-05"]},
                        },
                    },
                )
        return WirePeer(
            None if body["method"] == "server/discover" else "2024-11-05"
        ).respond(request)

    def make(**kwargs):
        client = factory(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(probe.httpx2, "AsyncClient", make)
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="http",
            url="https://wire.invalid/mcp",
        ),
    )
    report = await probe_server(config)
    assert report.reason == "none"
    assert report.legacy_versions == ["2024-11-05"]
    assert offers == [LEGACY, "2024-11-05"]
    assert len(clients) == 2 and all(c.is_closed for c in clients)


@pytest.mark.parametrize("mode", ["dual", "silent", "cancelled", "malformed"])
async def test_sse_disposable_connections(monkeypatch, caplog, mode):
    import pmcp.client.probe as probe

    clients, streams, methods = [], [], []
    entered = asyncio.Event()
    factory = httpx2.AsyncClient

    class Events(httpx2.AsyncByteStream):
        def __init__(self):
            self.queue = asyncio.Queue()
            self.closed = False

        async def __aiter__(self):
            yield b"event: endpoint\ndata: /messages\n\n"
            while True:
                yield await self.queue.get()

        async def aclose(self):
            self.closed = True

    def make(**kwargs):
        stream = Events()
        streams.append(stream)

        async def respond(request):
            if request.method == "GET":
                return httpx2.Response(
                    200, headers={"Content-Type": "text/event-stream"}, stream=stream
                )
            body = json.loads(request.content)
            methods.append(body["method"])
            if "id" in body:
                entered.set()
                if mode in ("silent", "cancelled"):
                    return httpx2.Response(202)
                if mode == "malformed":
                    data = SECRET
                else:
                    result = (
                        {
                            "supportedVersions": [MODERN],
                            "capabilities": {},
                            "ttlMs": 0,
                            "cacheScope": "private",
                        }
                        if body["method"] == "server/discover"
                        else {
                            "protocolVersion": LEGACY,
                            "capabilities": {},
                            "serverInfo": {"name": "peer", "version": "1"},
                        }
                    )
                    data = json.dumps(
                        {"jsonrpc": "2.0", "id": body["id"], "result": result}
                    )
                await stream.queue.put(f"event: message\ndata: {data}\n\n".encode())
            return httpx2.Response(202)

        client = factory(transport=httpx2.MockTransport(respond), **kwargs)
        clients.append(client)
        return client

    monkeypatch.setattr(probe.httpx2, "AsyncClient", make)
    caplog.set_level(logging.DEBUG)
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(
            type="sse",
            url=f"https://wire.invalid/{SECRET}",
            headers={"Authorization": SECRET},
        ),
    )
    task = asyncio.create_task(
        probe_server(config, timeout=1 if mode == "silent" else 3)
    )
    if mode == "cancelled":
        await entered.wait()
        task.cancel()
    report = await task
    assert report.transport == "sse"
    assert (
        report.reason
        == {
            "dual": "none",
            "silent": "timeout",
            "cancelled": "cancelled",
            "malformed": "malformed",
        }[mode]
    )
    assert report.modern_versions == ([MODERN] if mode == "dual" else [])
    assert report.legacy_versions == ([LEGACY] if mode == "dual" else [])
    assert all(c.is_closed for c in clients)
    assert all(s.closed for s in streams)
    assert len(clients) == (2 if mode in ("dual", "malformed") else 1)
    assert SECRET not in caplog.text + repr(report)


async def test_live_call_during_probe_keeps_connection_and_logging(remote, caplog):
    from pmcp.client.manager import ClientManager
    from tests.fixtures.mcp_wire.peer import RESOURCE_URI

    entered = asyncio.Event()
    config, clients, peers = remote(block="server/discover", entered=entered)
    manager = ClientManager()
    probing = None
    try:
        assert await manager.connect_server(config, retry=False) == []
        live = manager._clients["peer"]
        probing = asyncio.create_task(probe_server(config, timeout=30))
        await entered.wait()
        caplog.clear()
        caplog.set_level(logging.DEBUG)
        assert (await manager.read_resource(f"peer::{RESOURCE_URI}"))["contents"][0][
            "text"
        ] == "fresh read"
        assert any("Sending client message" in r.getMessage() for r in caplog.records)
        probing.cancel()
        assert (await probing).reason == "cancelled"
        assert manager._clients["peer"] is live
        assert not clients[0].is_closed and clients[1].is_closed
        assert peers[0].methods.count("resources/read") == 1
        assert peers[1].methods == ["server/discover"]
        assert (await manager.read_resource(f"peer::{RESOURCE_URI}"))["contents"][0][
            "text"
        ] == "fresh read"
    finally:
        if probing is not None and not probing.done():
            probing.cancel()
            await probing
        await manager.disconnect_all()


@pytest.mark.parametrize(
    "code,reason",
    [
        (-32601, "unsupported"),
        (-32022, "unsupported"),
        (-32603, "unavailable"),
        (-32001, "timeout"),
        (-32600, "malformed"),
        (-32700, "malformed"),
    ],
)
async def test_rpc_error_is_not_an_observed_version(remote, code, reason):
    config, clients, _ = remote(rpc_error=code)
    report = await probe_server(config)
    assert report.reason == reason
    assert report.modern_versions == []
    assert report.legacy_versions == [LEGACY]
    assert len(clients) == 2 and all(c.is_closed for c in clients)


@pytest.mark.parametrize("timeout", [-1, float("inf"), float("nan")])
async def test_invalid_budget_never_connects(remote, timeout):
    config, clients, _ = remote()
    with pytest.raises(ValueError, match="finite and nonnegative"):
        await probe_server(config, timeout=timeout)
    assert not clients
