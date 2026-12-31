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
            peer.verbs = []

            async def respond(request):
                peer.verbs.append(request.method)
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
                    if callable(result):
                        result = result(body)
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
    with pytest.raises(asyncio.CancelledError):
        await task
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
    if "id" not in request or "method" not in request:
        # Notifications and the probe's replies to our own requests.
        continue
    method = request["method"]
    if sys.argv[1] == "silent":
        time.sleep(60)
    if sys.argv[1] == "malformed":
        print('{"jsonrpc":"2.0","id":1,"result":42}', flush=True)
        continue
    if sys.argv[1] == "banner":
        print("probe-private-sentinel", flush=True)
    if sys.argv[1] == "null_notification":
        print(json.dumps({"jsonrpc": "2.0", "id": None, "method": "ping"}), flush=True)
    if sys.argv[1] in ("ping_flood", "ping_flood_exit"):
        for index in range(17):
            print(json.dumps({"jsonrpc": "2.0", "id": f"ping-{index}", "method": "ping"}), flush=True)
    if sys.argv[1] == "ping_flood_exit":
        sys.exit(0)
    if sys.argv[1] in ("ping", "unknown_request", "null_notification"):
        ping = sys.argv[1] != "unknown_request"
        print(json.dumps({"jsonrpc": "2.0", "id": "server", "method": "ping" if ping else "unsupported"}), flush=True)
        reply = json.loads(sys.stdin.readline())
        assert reply["id"] == "server"
        assert reply.get("result") == {} if ping else reply["error"]["code"] == -32601
    if sys.argv[1] == "null_error":
        print(json.dumps({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}}), flush=True)
        time.sleep(60)
    if method == "server/discover":
        result = {"supportedVersions": ["2026-07-28"], "capabilities": {},
                  "ttlMs": 0, "cacheScope": "private", "resultType": "complete"}
    else:
        result = {"protocolVersion": "2025-11-25", "capabilities": {},
                  "serverInfo": {"name": "peer", "version": "1"}}
    reply = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result})
    if sys.argv[1] == "unfinished":
        sys.stdout.buffer.write(b"!\n" * 128 + b"!")
        sys.stdout.buffer.flush()
        continue
    if sys.argv[1] == "padded":
        sys.stdout.buffer.write(reply.encode().ljust(255) + b"\n")
        sys.stdout.buffer.flush()
    else:
        if sys.argv[1] == "banners":
            sys.stdout.buffer.write(b"!\n" * 128)
            sys.stdout.buffer.flush()
        print(reply, flush=True)
"""


def _exception_group_type() -> type:
    """The builtin on 3.11+, the backport on 3.10 (as anyio provides it)."""
    import sys

    if sys.version_info >= (3, 11):
        import builtins

        return builtins.ExceptionGroup
    from exceptiongroup import ExceptionGroup

    return ExceptionGroup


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


@pytest.mark.parametrize(
    "mode,cap,reason",
    [
        ("padded", 256, "none"),
        ("padded", 255, "malformed"),
        ("banners", 256, "malformed"),
        ("unfinished", 256, "malformed"),
    ],
)
async def test_stdio_byte_budget(stdio, monkeypatch, mode, cap, reason):
    config, children, _ = stdio
    monkeypatch.setattr("pmcp.client.probe._MAX_PEER_BYTES", cap)
    report = await probe_server(config(mode))
    assert report.reason == reason
    assert report.modern_versions == ([MODERN] if reason == "none" else [])
    assert report.legacy_versions == ([LEGACY] if reason == "none" else [])
    assert len(children) == 2
    await eventually(lambda: all(child.returncode is not None for child in children))


@pytest.mark.parametrize("times_out", [False, True], ids=["normal", "timeout"])
async def test_stdio_reply_drain_timeout(stdio, monkeypatch, times_out):
    config, children, _ = stdio
    original = asyncio.StreamWriter.drain
    drains = {}

    async def drain(stream):
        await original(stream)
        drains[stream] = drains.get(stream, 0) + 1
        # The first drain sends our request. The second replies to the peer's ping.
        if times_out and drains[stream] == 2:
            raise TimeoutError()

    monkeypatch.setattr(asyncio.StreamWriter, "drain", drain)
    report = await probe_server(config("ping"))
    assert report.reason == ("timeout" if times_out else "none")
    assert report.modern_versions == ([] if times_out else [MODERN])
    assert report.legacy_versions == ([] if times_out else [LEGACY])
    assert len(children) == len(drains) == 2
    assert all(count >= 2 for count in drains.values())
    await eventually(lambda: all(child.returncode is not None for child in children))


async def test_stdio_cancellation_reaps_child(stdio):
    config, children, started = stdio
    task = asyncio.create_task(probe_server(config("silent"), timeout=30))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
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


@pytest.mark.parametrize("cap,reason", [(512, "none"), (511, "malformed")])
@pytest.mark.parametrize("media", ["application/json", "text/event-stream"])
async def test_http_stream_byte_budget(monkeypatch, media, cap, reason):
    factory = httpx2.AsyncClient
    closed = []

    class Body(httpx2.AsyncByteStream):
        def __init__(self, data):
            self.data = data

        async def __aiter__(self):
            for i in range(0, len(self.data), 16):
                yield self.data[i : i + 16]

        async def aclose(self):
            closed.append(self)

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        if request.method != "POST":
            return httpx2.Response(405)
        method = json.loads(request.content)["method"]
        if method == "notifications/initialized":
            return httpx2.Response(202)
        if request.url.path == "/mcp":
            # The SDK drains this byte before following the redirect. The final
            # response fits by itself even in the one-byte-over case.
            return httpx2.Response(307, headers={"Location": "/peer"}, content=b" ")
        peer = WirePeer(None if method == "server/discover" else LEGACY)
        data = peer.respond(request).content
        if media == "text/event-stream":
            data = b"event: message\ndata: " + data
            data = data.ljust(509) + b"\n\n"
        else:
            data = data.ljust(511)
        return httpx2.Response(200, headers={"Content-Type": media}, stream=Body(data))

    def make(**kwargs):
        return factory(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr("pmcp.client.probe.httpx2.AsyncClient", make)
    monkeypatch.setattr("pmcp.client.probe._MAX_PEER_BYTES", cap)
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(type="http", url="https://wire.invalid/mcp"),
    )
    report = await probe_server(config)
    assert report.reason == reason
    assert report.modern_versions == ([MODERN] if reason == "none" else [])
    assert report.legacy_versions == ([LEGACY] if reason == "none" else [])
    assert len(closed) == 2


@pytest.mark.parametrize(
    "encoding,reason",
    [("identity", "none"), ("gzip", "malformed"), ("identity, gzip", "malformed")],
)
@pytest.mark.parametrize("media", ["application/json", "text/event-stream"])
async def test_http_encoded_response_is_refused(monkeypatch, media, encoding, reason):
    # The byte budget counts raw wire bytes, so a compressed body must be refused
    # before anything decodes it: it could expand far past the budget.
    import gzip

    factory = httpx2.AsyncClient

    def respond(request):
        assert request.headers["accept-encoding"] == "identity"
        if request.method != "POST":
            return httpx2.Response(405)
        method = json.loads(request.content)["method"]
        if method == "notifications/initialized":
            return httpx2.Response(202)
        peer = WirePeer(None if method == "server/discover" else LEGACY)
        data = peer.respond(request).content
        if media == "text/event-stream":
            data = b"event: message\ndata: " + data + b"\n\n"
        if encoding != "identity":
            data = gzip.compress(data)
        return httpx2.Response(
            200,
            headers={"Content-Type": media, "Content-Encoding": encoding},
            content=data,
        )

    def make(**kwargs):
        return factory(transport=httpx2.MockTransport(respond), **kwargs)

    monkeypatch.setattr("pmcp.client.probe.httpx2.AsyncClient", make)
    config = ResolvedServerConfig(
        name="peer",
        source="custom",
        config=RemoteMcpServerConfig(type="http", url="https://wire.invalid/mcp"),
    )
    report = await probe_server(config)
    assert report.reason == reason
    assert report.modern_versions == ([MODERN] if reason == "none" else [])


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


@pytest.mark.parametrize(
    "mode",
    [
        "dual",
        "silent",
        "cancelled",
        "malformed",
        "endpoint",
        "ping",
        "ping_flood",
        "preamble",
    ],
)
async def test_sse_disposable_connections(monkeypatch, caplog, mode):
    import pmcp.client.probe as probe

    clients, streams, methods, replies, offers = [], [], [], [], []
    entered = asyncio.Event()
    factory = httpx2.AsyncClient

    if mode == "preamble":
        monkeypatch.setattr(probe, "_MAX_PEER_BYTES", 64)

    class Events(httpx2.AsyncByteStream):
        def __init__(self):
            self.queue = asyncio.Queue()
            self.closed = False
            self.result = None
            self.replies = []

        async def __aiter__(self):
            if mode == "preamble":
                for _ in range(32):
                    yield b":\n\n"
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
            if "method" not in body:
                assert body["result"] == {}
                replies.append(body)
                stream.replies.append(body)
                if mode == "ping":
                    assert body["id"] == "ping-0"
                    await stream.queue.put(stream.result)
                return httpx2.Response(202)
            methods.append(body["method"])
            if body["method"] == "initialize":
                offers.append(body["params"]["protocolVersion"])
                if mode == "endpoint":
                    await stream.queue.put(
                        f"event: endpoint\ndata: https://other.invalid/{SECRET}/unsupported-protocol-version\n\n".encode()
                    )
                    return httpx2.Response(202)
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
                stream.result = f"event: message\ndata: {data}\n\n".encode()
                if mode in ("ping", "ping_flood"):
                    for index in range(1 if mode == "ping" else 17):
                        ping = json.dumps(
                            {"jsonrpc": "2.0", "id": f"ping-{index}", "method": "ping"}
                        )
                        await stream.queue.put(
                            f"event: message\ndata: {ping}\n\n".encode()
                        )
                if mode != "ping":
                    await stream.queue.put(stream.result)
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
    if mode == "cancelled":
        with pytest.raises(asyncio.CancelledError):
            await task
        assert all(c.is_closed for c in clients)
        assert all(s.closed for s in streams)
        assert len(clients) == 1
        return
    report = await task
    assert report.transport == "sse"
    if mode == "endpoint":
        assert offers == [LEGACY]
    assert (
        report.reason
        == {
            "dual": "none",
            "silent": "timeout",
            "malformed": "malformed",
            "endpoint": "malformed",
            "ping": "none",
            "ping_flood": "malformed",
            "preamble": "malformed",
        }[mode]
    )
    assert report.modern_versions == (
        [MODERN] if mode in ("dual", "endpoint", "ping") else []
    )
    assert report.legacy_versions == ([LEGACY] if mode in ("dual", "ping") else [])
    if mode == "ping":
        assert len(replies) == 2
    if mode == "ping_flood":
        assert methods == ["server/discover", "initialize"]
        assert all(0 < len(s.replies) <= 16 for s in streams)
    assert all(c.is_closed for c in clients)
    assert all(s.closed for s in streams)
    assert len(clients) == (1 if mode == "silent" else 2)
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
        with pytest.raises(asyncio.CancelledError):
            await probing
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


@pytest.mark.parametrize(
    "result",
    [
        {"protocolVersion": LEGACY},
        {
            "protocolVersion": LEGACY,
            "capabilities": {},
            "serverInfo": "invalid protocol version",
        },
        {
            "protocolVersion": LEGACY,
            "capabilities": {},
            "server_info": {"name": "peer", "version": "1"},
        },
    ],
)
async def test_malformed_initialize_never_retries(remote, result):
    def initialize(body):
        if body["params"]["protocolVersion"] == LEGACY:
            return result
        return {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "serverInfo": {"name": "peer", "version": "1"},
        }

    config, _, peers = remote(initialize=initialize)
    report = await probe_server(config)
    assert report.reason == "malformed"
    assert report.legacy_versions == []
    assert peers[1].methods == ["initialize"]


@pytest.mark.parametrize(
    "extra",
    [
        {"supported_versions": [MODERN]},
        {"requestState": {}},
        {"inputRequests": []},
        {"requestState": {}, "resultType": "complete"},
        {"inputRequests": [], "resultType": "complete"},
        {"resultType": "input_required"},
        {"resultType": "task"},
    ],
)
async def test_discovery_requires_complete_wire_result(remote, extra):
    result = {
        "supportedVersions": [MODERN],
        "capabilities": {},
        "ttlMs": 0,
        "cacheScope": "private",
    }
    if "supported_versions" in extra:
        del result["supportedVersions"]
    result.update(extra)
    config, _, _ = remote(discovery=result)
    report = await probe_server(config)
    assert report.modern_status == "unknown"
    assert report.modern_versions == []
    assert report.reason in ("malformed", "unsupported")


@pytest.mark.parametrize("module", ["httpx2", "httpcore2"])
@pytest.mark.parametrize(
    "kind", ["ConnectTimeout", "ReadTimeout", "WriteTimeout", "PoolTimeout"]
)
async def test_transport_timeouts(remote, module, kind):
    import importlib

    config, clients, _ = remote(
        failure=getattr(importlib.import_module(module), kind)(SECRET)
    )
    assert (await probe_server(config)).reason == "timeout"
    assert all(c.is_closed for c in clients)


async def test_probe_terminates_legacy_http_session(remote):
    config, _, peers = remote()
    assert (await probe_server(config)).reason == "none"
    assert peers[1].verbs.count("DELETE") == 1
    assert peers[0].verbs.count("DELETE") == 0


@pytest.mark.parametrize(
    "mode", ["banner", "ping", "unknown_request", "null_error", "null_notification"]
)
async def test_stdio_protocol_interleaving(stdio, mode):
    config, children, _ = stdio
    report = await probe_server(config(mode), timeout=2)
    assert report.reason == ("malformed" if mode == "null_error" else "none")
    assert report.modern_versions == ([] if mode == "null_error" else [MODERN])
    assert report.legacy_versions == ([] if mode == "null_error" else [LEGACY])
    assert len(children) == 2


async def test_stdio_releases_ownership(stdio, monkeypatch):
    import pmcp.client.probe as probe

    real_release = probe.release
    released = []

    def release(process):
        released.append(process)
        real_release(process)

    monkeypatch.setattr(probe, "release", release)
    config, children, _ = stdio
    assert (await probe_server(config("dual"))).reason == "none"
    assert released == children and len(released) == 2


async def test_sse_receives_remaining_budget(remote, monkeypatch):
    import pmcp.client.probe as probe
    from contextlib import asynccontextmanager

    received = []

    @asynccontextmanager
    async def sse(*args, **kwargs):
        received.append(kwargs)
        raise ConnectionError("offline")
        yield

    monkeypatch.setattr(probe, "sse_client", sse)
    config, _, _ = remote()
    config.config.type = "sse"
    await probe_server(config, timeout=8)
    assert len(received) == 2
    assert 0 < received[1]["timeout"] < received[0]["timeout"] <= 8
    assert all(k["sse_read_timeout"] == k["timeout"] for k in received)


async def test_validation_error_is_fixed_and_has_no_context(remote):
    import pmcp.client.probe as probe

    config, _, _ = remote(
        initialize={"protocolVersion": LEGACY, "capabilities": {}, "serverInfo": SECRET}
    )
    async with probe._connection(config) as connection:
        with pytest.raises(ValueError) as caught:
            await connection.observe(False)
    assert str(caught.value) == "malformed probe result"
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize(
    "specific,reason",
    [
        (httpx2.ReadTimeout(SECRET), "timeout"),
        (ValueError(SECRET), "malformed"),
    ],
)
async def test_exception_group_classifies_all_leaves(
    remote, monkeypatch, specific, reason, reverse
):
    import pmcp.client.probe as probe

    ExceptionGroup = _exception_group_type()

    leaves = [ConnectionError(SECRET), specific]

    async def attempt(*args, **kwargs):
        raise ExceptionGroup("group", list(reversed(leaves)) if reverse else leaves)

    monkeypatch.setattr(probe, "_attempt", attempt)
    config, _, _ = remote()
    assert (await probe_server(config)).reason == reason


async def test_global_scrubber_covers_probe_transport_logs(remote, caplog):
    config, _, _ = remote()
    caplog.set_level(logging.DEBUG)
    assert (await probe_server(config)).reason == "none"
    records = [
        r for r in caplog.records if r.name.startswith(("mcp.", "httpx2", "httpcore2"))
    ]
    assert records
    assert SECRET not in "".join(r.getMessage() for r in records)


async def test_probe_passes_bound_root_and_filters_child_env(
    stdio, monkeypatch, tmp_path
):
    import pmcp.client.probe as probe
    from pmcp import env_store

    root = tmp_path / "served"
    root.mkdir()
    unrelated = tmp_path / "elsewhere"
    unrelated.mkdir()
    monkeypatch.chdir(unrelated)
    monkeypatch.setenv("PROBE_OTHER_SECRET", SECRET)
    monkeypatch.setattr(
        env_store, "pmcp_introduced_keys", lambda: frozenset({"PROBE_OTHER_SECRET"})
    )
    seen = []
    original = probe.sanitized_subprocess_env

    def env(own_env, project, **more):
        result = original(own_env, project, **more)
        seen.append((project, result))
        return result

    monkeypatch.setattr(probe, "sanitized_subprocess_env", env)
    config, _, _ = stdio
    resolved = config("dual")
    resolved.config.env = {"PROBE_OWN_SECRET": "own"}
    assert (await probe_server(resolved, project_root=root)).reason == "none"
    assert len(seen) == 2
    for project, child_env in seen:
        assert project == root
        assert "PROBE_OTHER_SECRET" not in child_env
        assert child_env["PROBE_OWN_SECRET"] == "own"


async def test_deadline_does_not_leave_task_cancelling(remote):
    config, _, _ = remote(block="server/discover")

    async def run():
        assert (await probe_server(config, timeout=0.05)).reason == "timeout"
        task = asyncio.current_task()
        if hasattr(task, "cancelling"):
            assert task.cancelling() == 0
        await asyncio.sleep(0)

    await asyncio.create_task(run())


@pytest.mark.parametrize("code", [-32600, -32700, -32601, -32602, -32022])
def test_probe_rpc_error_keeps_no_peer_values(code):
    from pmcp.client.probe import _probe_error

    error = _probe_error(
        {
            "code": code,
            "message": SECRET,
            "data": {"supported": [SECRET, "2024-11-05"], "private": SECRET},
        }
    )
    assert error.code == code
    assert SECRET not in str(error) + repr(error.data)
    assert error.__context__ is None


def test_group_reason_precedence_is_order_independent():
    ExceptionGroup = _exception_group_type()
    from pmcp.client.probe import _failure_reason
    from pmcp.client.result_guard import UnsupportedProtocolVersion
    from itertools import permutations

    failures = [
        ConnectionError(),
        UnsupportedProtocolVersion(),
        ValueError(),
        httpx2.ReadTimeout(SECRET),
    ]
    for count, reason in ((2, "unsupported"), (3, "malformed"), (4, "timeout")):
        for leaves in permutations(failures[:count]):
            assert (
                _failure_reason(
                    ExceptionGroup("group", [ExceptionGroup("nested", list(leaves))])
                )
                == reason
            )


def test_deep_exception_group_retains_timeout_classification():
    ExceptionGroup = _exception_group_type()
    from pmcp.client.probe import _failure_reason

    error = httpx2.ReadTimeout(SECRET)
    for _ in range(20):
        error = ExceptionGroup("nested", [ConnectionError(), error])
    assert _failure_reason(error) == "timeout"


@pytest.mark.parametrize("marker", ["requestState", "inputRequests"])
async def test_incomplete_initialize_never_enters_prose_fallback(remote, marker):
    config, _, peers = remote(
        initialize={
            "protocolVersion": LEGACY,
            "capabilities": {},
            "serverInfo": {"name": "peer", "version": "1"},
            "resultType": "complete",
            marker: [],
        }
    )
    report = await probe_server(config)
    assert report.reason == "unsupported"
    assert report.legacy_versions == []
    assert peers[1].methods == ["initialize"]


async def test_stdio_ping_flood_bounds_replies(stdio, monkeypatch):
    import pmcp.client.probe as probe

    config, children, _ = stdio
    spawn = probe.spawn_owned
    writes = []

    class RecordingInput:
        def __init__(self, stream):
            self.stream = stream
            self.frames = []
            writes.append(self.frames)

        def write(self, data):
            self.frames.append(json.loads(data))
            return self.stream.write(data)

        async def drain(self):
            await self.stream.drain()

        def __getattr__(self, name):
            return getattr(self.stream, name)

    async def record(start):
        child = await spawn(start)
        child.stdin = RecordingInput(child.stdin)
        return child

    monkeypatch.setattr(probe, "spawn_owned", record)
    report = await probe_server(config("ping_flood"))
    assert report.reason == "malformed"
    assert report.modern_versions == report.legacy_versions == []
    assert len(writes) == 2
    for frames in writes:
        replies = [f for f in frames if "method" not in f]
        assert len(replies) == 16
        assert [f["id"] for f in replies] == [f"ping-{i}" for i in range(16)]
    await eventually(lambda: all(child.returncode is not None for child in children))


async def test_stdio_ping_flood_is_malformed_when_the_peer_stops_reading(
    stdio, monkeypatch
):
    """#540: a flood stays malformed however teardown races the reply writes.

    The peer writes 17 requests and exits without reading a reply. Every reply
    write is held until the peer has exited, so each one meets a broken pipe;
    the requests it already wrote still prove the bound was exceeded.
    """
    import pmcp.client.probe as probe

    config, children, _ = stdio
    spawn = probe.spawn_owned
    writes = []

    class PeerGoneInput:
        def __init__(self, child, stream):
            self.child = child
            self.stream = stream
            self.frames = []
            self.pending = b""
            writes.append(self.frames)

        def write(self, data):
            frame = json.loads(data)
            if "method" in frame:
                return self.stream.write(data)
            self.frames.append(frame)
            self.pending += data

        async def drain(self):
            if self.pending:
                await self.child.wait()
                data, self.pending = self.pending, b""
                self.stream.write(data)
            await self.stream.drain()

        def __getattr__(self, name):
            return getattr(self.stream, name)

    async def record(start):
        child = await spawn(start)
        child.stdin = PeerGoneInput(child, child.stdin)
        return child

    monkeypatch.setattr(probe, "spawn_owned", record)
    report = await probe_server(config("ping_flood_exit"))
    assert report.reason == "malformed"
    assert report.modern_versions == report.legacy_versions == []
    assert len(writes) == 2
    for frames in writes:
        # The first reply meets the closed pipe; none is attempted after it.
        assert [f["id"] for f in frames] == ["ping-0"]
    await eventually(lambda: all(child.returncode is not None for child in children))


@pytest.mark.parametrize(
    "error,expected,reason",
    [
        (RuntimeError, ConnectionError, "unavailable"),
        (ValueError, ValueError, "malformed"),
        (httpx2.ReadTimeout, TimeoutError, "timeout"),
    ],
)
async def test_stream_exception_is_fixed_and_has_no_context(
    remote, error, expected, reason
):
    import pmcp.client.probe as probe

    class ReadStream:
        async def receive(self):
            return error(f"{SECRET} unsupported-protocol-version")

    class WriteStream:
        async def send(self, message):
            pass

    config, _, _ = remote()
    managed = probe.ManagedClient(
        config=config, is_remote=True, write_stream=WriteStream()
    )
    connection = probe._Connection(managed, ReadStream())
    with pytest.raises(expected) as caught:
        await connection.observe(False)
    assert connection.request_id == 1
    assert str(caught.value) == f"{reason} probe stream"
    assert caught.value.__context__ is None
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__
    assert probe._failure_reason(caught.value) == reason
