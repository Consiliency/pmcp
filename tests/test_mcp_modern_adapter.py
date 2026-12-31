"""v14 MODERN M1 (SL-1): the modern downstream adapter at its production route.

Families of ``plans/phase-plan-v14-MODERN.md``. Executed coverage and deferred
gates are recorded in ``plans/modern-sl1-inventory.md``.
Every case drives the production entry: an operator config file, the
authorized ``gateway.refresh`` (``GatewayTools.refresh``, which delivers the
effective definition to the real ``ClientManager.on_modern_config_changed``),
then ``gateway.invoke`` / ``read_resource`` / ``get_prompt`` into a recording
loopback peer. Each refusal is paired with a successful sibling in the same
case and asserts the dispatch count, the fixed reason and that no peer
sentinel reaches any exposed surface.

Synthetic identities and loopback peers only.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import logging
import os
import socket
import time
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from importlib.metadata import version as dist_version
from pathlib import Path
from typing import Any

import pytest

from pmcp.client.modern_adapter import (
    ADAPTER_MESSAGE,
    AdapterLimits,
    AdapterRefused,
    ModernPeerError,
    admit_tool_schema,
    parse_bounded_json,
)
from pmcp.config.loader import load_configs
from pmcp.config.modern import MODERN_BASE_REVISION
from pmcp.identity import filter_self_references
from pmcp.server import GatewayServer
from pmcp.tools.handlers import MODERN_CHANGE_NOT_APPLIED

REVISION = MODERN_BASE_REVISION
SENTINEL = "peer-sentinel-7f3a"
META_VERSION = "io.modelcontextprotocol/protocolVersion"
META_INFO = "io.modelcontextprotocol/clientInfo"
META_CAPS = "io.modelcontextprotocol/clientCapabilities"
FILES = "io.modelcontextprotocol/files"

ECHO = {
    "name": "echo",
    "description": "Echo",
    "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
}

# --- The recording loopback peer ------------------------------------------


@dataclass
class Seen:
    method: str
    path: str
    headers: list[tuple[str, str]]
    body: Any

    def header(self, name: str) -> list[str]:
        return [value for key, value in self.headers if key == name.lower()]


def http(
    status: int,
    body: bytes,
    ctype: str = "application/json",
    extra: tuple[tuple[str, str], ...] = (),
) -> bytes:
    reason = {200: "OK", 302: "Found", 307: "Temporary Redirect", 500: "Error"}
    lines = [f"HTTP/1.1 {status} {reason.get(status, 'X')}"]
    lines += [f"Content-Type: {ctype}", f"Content-Length: {len(body)}"]
    lines += [f"{key}: {value}" for key, value in extra]
    lines += ["Connection: close", "", ""]
    return "\r\n".join(lines).encode() + body


def rpc(message: Any, result: Any) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": message["id"], "result": result}
    ).encode()


def sse_head(extra: tuple[tuple[str, str], ...] = ()) -> bytes:
    lines = ["HTTP/1.1 200 OK", "Content-Type: text/event-stream"]
    lines += [f"{key}: {value}" for key, value in extra]
    lines += ["Connection: close", "", ""]
    return "\r\n".join(lines).encode()


Responder = Callable[[Seen], Awaitable[bytes | AsyncIterator[bytes]] | bytes]


class Peer:
    """A loopback HTTP/1.1 peer that records every request and answers from
    a per-method script (default: a compliant 2026-07-28 peer)."""

    def __init__(self) -> None:
        self.requests: list[Seen] = []
        self.connections = 0
        self.override: dict[str, Responder] = {}
        self.tools: list[dict[str, Any]] = [ECHO]
        self.list_pages: dict[str, list[tuple[list[Any], str | None]]] = {}
        self.port = 0

    async def __aenter__(self) -> Peer:
        self.server = await asyncio.start_server(self._serve, "127.0.0.1", 0)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_: Any) -> None:
        self.server.close()
        await self.server.wait_closed()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def calls(self, method: str) -> list[Seen]:
        return [
            seen
            for seen in self.requests
            if seen.body and seen.body.get("method") == method
        ]

    async def _serve(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        self.connections += 1
        try:
            head = await reader.readuntil(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            verb, path, _ = lines[0].split(" ", 2)
            headers = []
            for line in lines[1:]:
                if line:
                    key, _, value = line.partition(":")
                    headers.append((key.strip().lower(), value.strip()))
            length = int(dict(headers).get("content-length", "0"))
            raw = await reader.readexactly(length)
            seen = Seen(verb, path, headers, json.loads(raw) if raw else None)
            self.requests.append(seen)
            method = seen.body.get("method") if isinstance(seen.body, dict) else ""
            responder = self.override.get(method, self._default)
            answer = responder(seen)
            if asyncio.iscoroutine(answer):
                answer = await answer
            if isinstance(answer, bytes):
                writer.write(answer)
                await writer.drain()
            else:
                async for chunk in answer:  # type: ignore[union-attr]
                    writer.write(chunk)
                    await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    def _default(self, seen: Seen) -> bytes:
        message = seen.body
        method = message["method"]
        if method == "server/discover":
            result: dict[str, Any] = {
                "resultType": "complete",
                "supportedVersions": [REVISION],
                "capabilities": {"tools": {}, "resources": {}, "prompts": {}},
            }
        elif method in ("tools/list", "resources/list", "prompts/list"):
            key = method.split("/")[0]
            pages = self.list_pages.get(method)
            if pages:
                cursor = message["params"].get("cursor")
                index = 0 if cursor is None else int(cursor.rsplit("-", 1)[1])
                items, next_cursor = pages[min(index, len(pages) - 1)]
                result = {"resultType": "complete", key: items}
                if next_cursor is not None:
                    result["nextCursor"] = next_cursor
            else:
                default = {
                    "tools": self.tools,
                    "resources": [{"uri": "mem://doc", "name": "doc"}],
                    "prompts": [{"name": "greet", "description": "Greet"}],
                }
                result = {"resultType": "complete", key: default[key]}
        elif method == "tools/call":
            result = {
                "resultType": "complete",
                "content": [{"type": "text", "text": "ok"}],
            }
        elif method == "resources/read":
            result = {
                "resultType": "complete",
                "contents": [{"uri": "mem://doc", "text": "doc-body"}],
            }
        elif method == "prompts/get":
            result = {
                "resultType": "complete",
                "messages": [
                    {"role": "user", "content": {"type": "text", "text": "hi"}}
                ],
            }
        else:
            return http(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": message.get("id"),
                        "error": {"code": -32601, "message": SENTINEL},
                    }
                ).encode(),
            )
        return http(200, rpc(message, result))


# --- The gateway under test -----------------------------------------------


class Gateway:
    """One operator config, one project and a real GatewayServer's tools."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.project = tmp_path / "project"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.operator = tmp_path / "operator.json"
        self.operator.write_text(json.dumps({"mcpServers": {}}))
        monkeypatch.setenv("PMCP_CONFIG", str(self.operator))
        self.server = GatewayServer(
            project_root=self.project, custom_config_path=self.operator
        )
        self.manager = self.server._client_manager
        self.tools = self.server._gateway_tools
        self.manager.set_modern_upstream_binding("local_stdio")

    def opt_in(
        self,
        url: str,
        routes: tuple[str, ...] = ("tools/call",),
        name: str = "peer",
        **modern: Any,
    ) -> None:
        origin = url.rsplit("/", 1)[0]
        block: dict[str, Any] = {
            "origin": origin,
            "revision": REVISION,
            "route_allowlist": list(routes),
        }
        block.update(modern)
        entry = {"type": "http", "url": url, "modern": block}
        self.operator.write_text(json.dumps({"mcpServers": {name: entry}}))

    def opt_out(self) -> None:
        self.operator.write_text(json.dumps({"mcpServers": {}}))

    async def refresh(self, **arguments: Any) -> Any:
        return await self.tools.refresh(arguments)

    async def invoke(self, tool: str = "echo", **arguments: Any) -> Any:
        """``gateway.invoke``. A modern refusal or peer error is raised to the
        upstream handler (M1b: it answers -31004 / the peer's code, pinned by
        ``test_refusal_order``); here it is read back as a failed output."""
        try:
            return await self.tools.invoke(
                {"tool_id": f"peer::{tool}", "arguments": arguments or {"text": "hi"}}
            )
        except (AdapterRefused, ModernPeerError) as refused:
            return Failed(errors=[str(refused)])

    async def invoke_raw(self, payload: dict[str, Any]) -> Any:
        try:
            return await self.tools.invoke(payload)
        except (AdapterRefused, ModernPeerError) as refused:
            return Failed(errors=[str(refused)])


@dataclass
class Failed:
    """A modern refusal as ``gateway.invoke`` callers see it in-process."""

    errors: list[str]
    ok: bool = False
    result: Any = None

    def model_dump(self, mode: str = "json") -> dict[str, Any]:
        return {"ok": self.ok, "errors": self.errors, "result": self.result}


def refusal(output: Any) -> str | None:
    """The adapter reason of a failed invoke, from its fixed message."""
    if output.ok:
        return None
    text = " ".join(output.errors)
    assert ADAPTER_MESSAGE in text, text
    return text.split(f"{ADAPTER_MESSAGE} (", 1)[1].split(")", 1)[0]


async def refused(awaitable: Awaitable[Any]) -> str:
    with pytest.raises(AdapterRefused) as caught:
        await awaitable
    assert str(caught.value) == f"{ADAPTER_MESSAGE} ({caught.value.reason})"
    return caught.value.reason


def no_sentinel(*surfaces: Any) -> None:
    for surface in surfaces:
        assert SENTINEL not in json.dumps(surface, default=str)


async def enabled(
    gw: Gateway, peer: Peer, routes: tuple[str, ...] = ("tools/call",)
) -> None:
    gw.opt_in(peer.url, routes)
    output = await gw.refresh()
    assert output.ok, output.errors


async def not_applied(gw: Gateway, **arguments: Any) -> None:
    """An accepted refresh whose definition change was refused or failed:
    the fixed error, and no modern peer installed."""
    output = await gw.refresh(**arguments)
    assert not output.ok and output.errors == [MODERN_CHANGE_NOT_APPLIED]
    assert gw.manager.modern_server_name() is None
    no_sentinel(output.model_dump(mode="json"))


def answer_with(result: dict[str, Any]) -> Responder:
    return lambda seen: http(200, rpc(seen.body, result))


# --- test_discovery -------------------------------------------------------


async def _discover(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    assert [s.body["method"] for s in peer.requests] == [
        "server/discover",
        "tools/list",
    ]
    out = await gw.invoke()
    assert out.ok and len(peer.calls("tools/call")) == 1


async def _discovery_refused(gw: Gateway, peer: Peer, responder: Responder) -> None:
    peer.override["server/discover"] = responder
    gw.opt_in(peer.url)
    await not_applied(gw)
    # Nothing published, no ordinary dispatch, no initialize, no retry.
    assert gw.manager.get_tool("peer::echo") is None
    assert len(peer.calls("server/discover")) == 1
    assert peer.calls("tools/list") == [] and peer.calls("initialize") == []
    out = await gw.invoke()
    assert not out.ok and peer.calls("tools/call") == []
    no_sentinel(out.model_dump(mode="json"))
    # The paired sibling: the same definition, discovered validly on the next
    # accepted refresh (a failed delivery is retried), publishes.
    del peer.override["server/discover"]
    assert (await gw.refresh()).ok
    assert (await gw.invoke()).ok


async def _wrong_id(gw: Gateway, peer: Peer, **_: Any) -> None:
    await _discovery_refused(
        gw,
        peer,
        lambda seen: http(
            200,
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 999,
                    "result": {
                        "resultType": "complete",
                        "supportedVersions": [REVISION],
                        "capabilities": {},
                    },
                }
            ).encode(),
        ),
    )


async def _wrong_version(gw: Gateway, peer: Peer, **_: Any) -> None:
    await _discovery_refused(
        gw,
        peer,
        answer_with(
            {
                "resultType": "complete",
                "supportedVersions": ["2025-11-25"],
                "capabilities": {},
                "instructions": SENTINEL,
            }
        ),
    )


async def _malformed(gw: Gateway, peer: Peer, **_: Any) -> None:
    await _discovery_refused(
        gw,
        peer,
        lambda seen: http(200, b'{"jsonrpc": "2.0", "id": ' + SENTINEL.encode()),
    )


async def _endpoint_only(gw: Gateway, peer: Peer, **_: Any) -> None:
    # A version string on the endpoint/headers is not discovery.
    await _discovery_refused(
        gw,
        peer,
        lambda seen: http(404, b"", extra=(("MCP-Protocol-Version", REVISION),)),
    )


async def _metadata(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    await gw.invoke()
    for seen in peer.requests:
        meta = seen.body["params"]["_meta"]
        assert meta[META_VERSION] == REVISION
        assert seen.header("mcp-protocol-version") == [REVISION]
        assert seen.header("mcp-method") == [seen.body["method"]]
    call = peer.calls("tools/call")[0]
    assert call.header("mcp-name") == ["echo"]


async def _installed_identity(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    info = peer.requests[0].body["params"]["_meta"][META_INFO]
    assert info == {"name": "pmcp", "version": dist_version("pmcp")}


async def _empty_ledger(gw: Gateway, peer: Peer, **_: Any) -> None:
    # Nothing consumed downstream, nothing new declared upstream.
    gw.server._create_server()
    low = gw.server._server
    before = low.get_capabilities(protocol_version=REVISION).model_dump()
    await enabled(gw, peer)
    for seen in peer.requests:
        assert seen.body["params"]["_meta"][META_CAPS] == {}
    after = low.get_capabilities(protocol_version=REVISION).model_dump()
    assert before == after
    assert not (after.get("extensions") or {})


async def _per_request(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    await gw.invoke()
    await gw.invoke()
    calls = peer.calls("tools/call")
    assert len(calls) == 2
    assert all(META_VERSION in s.body["params"]["_meta"] for s in calls)
    # One discovery serves both calls; no per-call era probe.
    assert len(peer.calls("server/discover")) == 1


async def _no_fallback(gw: Gateway, peer: Peer, **_: Any) -> None:
    peer.override["server/discover"] = lambda seen: http(
        200,
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": seen.body["id"],
                "error": {"code": -32601, "message": SENTINEL},
            }
        ).encode(),
    )
    gw.opt_in(peer.url)
    await not_applied(gw)
    assert [s.body["method"] for s in peer.requests] == ["server/discover"]
    del peer.override["server/discover"]
    assert (await gw.refresh()).ok and (await gw.invoke()).ok


async def _no_mutating_probe(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    assert peer.calls("tools/call") == []
    assert {s.body["method"] for s in peer.requests} <= {
        "server/discover",
        "tools/list",
    }
    assert all(s.method == "POST" for s in peer.requests)


async def _localhost_loopback(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # A ``localhost`` origin connects to a loopback address: allowed.
    url = f"http://localhost:{peer.port}/mcp"
    gw.opt_in(url)
    assert (await gw.refresh()).ok
    assert (await gw.invoke()).ok
    seen = len(peer.requests)
    # The connected address is not loopback: refused before a byte is sent.
    from httpcore2._backends import anyio as backend

    real = backend.AnyIOStream.get_extra_info

    def spoofed(self: Any, info: str) -> Any:
        value = real(self, info)
        if info == "server_addr" and value is not None:
            return ("192.0.2.7", value[1])
        return value

    monkeypatch.setattr(backend.AnyIOStream, "get_extra_info", spoofed)
    assert refusal(await gw.invoke()) == "unavailable"
    assert len(peer.requests) == seen


async def _inbound_credential_ref(gw: Gateway, peer: Peer, **_: Any) -> None:
    gw.opt_in(peer.url, credential_ref="PMCP_AUTH_TOKEN")
    out = await gw.refresh()
    assert not out.ok and out.errors == [MODERN_CHANGE_NOT_APPLIED]
    assert gw.tools._modern_config is None and peer.requests == []
    # The sibling with an operator credential of its own is enabled, and
    # sends that credential, never an inbound one.
    os.environ["MODERN_PEER_TOKEN"] = "operator-token"
    try:
        gw.opt_in(peer.url, credential_ref="MODERN_PEER_TOKEN")
        assert (await gw.refresh()).ok
        assert (await gw.invoke()).ok
    finally:
        del os.environ["MODERN_PEER_TOKEN"]
    assert peer.calls("tools/call")[0].header("authorization") == [
        "Bearer operator-token"
    ]


async def _startup_seed(gw: Gateway, peer: Peer, **_: Any) -> None:
    gw.opt_in(peer.url)
    # The startup config read GatewayServer.initialize seeds from (the full
    # initialize also starts the manifest refresher, which spawns servers).
    configs = filter_self_references(
        load_configs(project_root=gw.project, custom_config_path=gw.operator)
    )
    assert await gw.tools.seed_modern_config(configs) == []
    assert gw.tools._modern_config is not None
    assert (await gw.invoke()).ok
    # Removing the opt-in before the first refresh disables the peer.
    gw.opt_out()
    assert (await gw.refresh()).ok
    assert gw.manager.modern_server_name() is None
    out = await gw.invoke()
    assert not out.ok and len(peer.calls("tools/call")) == 1


async def _missing_consumer(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    monkeypatch.delattr(type(gw.manager), "on_modern_config_changed")
    gw.opt_in(peer.url)
    out = await gw.refresh()
    assert not out.ok and out.errors == [MODERN_CHANGE_NOT_APPLIED]
    assert gw.tools._modern_config is None and peer.requests == []


async def _http_binding(gw: Gateway, peer: Peer, **_: Any) -> None:
    # Under an unqualified upstream binding the peer is never contacted, and
    # the opted-in entry is reachable by no route: no catalog, so invoke
    # finds no tool, and it never takes the legacy route either.
    gw.manager.set_modern_upstream_binding(None)
    await enabled(gw, peer)
    assert peer.requests == [] and gw.manager.get_tool("peer::echo") is None
    out = await gw.invoke()
    assert refusal(out) == "unqualified_route"
    connect = await gw.tools.connect_server({"server_name": "peer"})
    assert not connect.ok or not peer.requests
    assert peer.requests == []
    gw.manager.set_modern_upstream_binding("local_stdio")
    gw.opt_in(peer.url + "?v=2")
    assert (await gw.refresh()).ok and (await gw.invoke()).ok


async def _credential_unset(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # A named credential that resolves to nothing: never unauthenticated
    # requests. A project .env cannot supply it either.
    monkeypatch.delenv("MODERN_PEER_TOKEN", raising=False)
    (gw.project / ".env").write_text("MODERN_PEER_TOKEN=project-value\n")
    gw.opt_in(peer.url, credential_ref="MODERN_PEER_TOKEN")
    await not_applied(gw)
    assert peer.requests == []
    monkeypatch.setenv("MODERN_PEER_TOKEN", "operator-token")
    assert (await gw.refresh()).ok and (await gw.invoke()).ok
    assert {tuple(s.header("authorization")) for s in peer.requests} == {
        ("Bearer operator-token",)
    }


async def _credential_redacted(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # The resolved credential is registered before first use: a peer that
    # echoes it gets it redacted from what the caller sees.
    monkeypatch.setenv("MODERN_PEER_TOKEN", "operator-token-4c1d")
    peer.override["prompts/get"] = lambda seen: http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "messages": [
                    {
                        "role": "user",
                        "content": {"type": "text", "text": "operator-token-4c1d"},
                    }
                ],
            },
        ),
    )
    gw.opt_in(peer.url, ("prompts/get",), credential_ref="MODERN_PEER_TOKEN")
    assert (await gw.refresh()).ok
    result = await gw.manager.get_prompt("peer::greet")
    assert "operator-token-4c1d" not in json.dumps(result)


async def _inbound_credential_case(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # The inbound-credential check is exact: a differently cased variable is
    # a different variable.
    monkeypatch.setenv("pmcp_auth_token", "operator-token")
    gw.opt_in(peer.url, credential_ref="pmcp_auth_token")
    assert (await gw.refresh()).ok and (await gw.invoke()).ok
    gw.opt_in(peer.url, credential_ref="PMCP_AUTH_TOKEN")
    await not_applied(gw)


async def _refused_change_disables(gw: Gateway, peer: Peer, **_: Any) -> None:
    # A refused change does not leave the previous peer live.
    await enabled(gw, peer)
    assert (await gw.invoke()).ok
    gw.opt_in(peer.url + "?v=2", credential_ref="PMCP_AUTH_TOKEN")
    await not_applied(gw)
    out = await gw.invoke()
    assert not out.ok and len(peer.calls("tools/call")) == 1


async def _restore_after_failure(gw: Gateway, peer: Peer, **_: Any) -> None:
    # A failed change, then the previous definition restored: the restored
    # definition is delivered again (not skipped as unchanged) and works.
    await enabled(gw, peer)
    peer.override["server/discover"] = answer_with({"resultType": "mystery"})
    gw.opt_in(peer.url + "?v=2")
    await not_applied(gw)
    del peer.override["server/discover"]
    gw.opt_in(peer.url)
    assert (await gw.refresh()).ok
    assert (await gw.invoke()).ok


async def _build_crash(
    gw: Gateway,
    peer: Peer,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    **_: Any,
) -> None:
    # An unexpected exception while the replacement is built: a fixed
    # refusal, nothing installed, no exception text anywhere, and a later
    # opt-out leaves no peer behind.
    import pmcp.client.modern_adapter as module

    def crash(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(SENTINEL)

    monkeypatch.setattr(module, "admit_tool_schema", crash)
    gw.opt_in(peer.url)
    await not_applied(gw)
    no_sentinel(caplog.text)
    gw.opt_out()
    assert (await gw.refresh()).ok
    assert gw.manager.modern_server_name() is None and gw.tools._modern_config is None
    monkeypatch.undo()


async def _forced_removal_during_build(gw: Gateway, peer: Peer, **_: Any) -> None:
    # A forced removal while the definition is still being built cancels the
    # build; the removed definition is not left enabled.
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(seen: Seen) -> bytes:
        entered.set()
        await release.wait()
        return peer._default(seen)

    peer.override["tools/list"] = slow
    gw.opt_in(peer.url)
    first = asyncio.create_task(gw.refresh())
    await entered.wait()
    building = gw.manager._modern_building
    assert building is not None
    gw.opt_out()
    removal = await asyncio.wait_for(gw.refresh(force=True), 10)
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert removal.ok, removal.errors
    assert gw.manager.modern_server_name() is None
    assert gw.tools._modern_config is None
    assert building.disabled
    assert (
        await refused(building.call("tools/call", {"name": "echo"}, timeout_s=2))
        == "unqualified_route"
    )
    assert peer.calls("tools/call") == []


async def _startup_failure(gw: Gateway, peer: Peer, **_: Any) -> None:
    # Startup discovery is bounded by one aggregate deadline; on expiry the
    # seed reports the fixed error, the gateway goes on, and the opted-in
    # entry does not fall back to the legacy route.
    hold = asyncio.Event()

    async def black_hole(seen: Seen) -> bytes:
        await hold.wait()
        return b""

    peer.override["server/discover"] = black_hole
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, build_seconds=0.5
    )
    gw.opt_in(peer.url)
    configs = filter_self_references(
        load_configs(project_root=gw.project, custom_config_path=gw.operator)
    )
    errors = await asyncio.wait_for(gw.tools.seed_modern_config(configs), 10)
    assert errors == [MODERN_CHANGE_NOT_APPLIED]
    assert gw.manager.modern_server_name() is None
    # What initialize does next: the entry is not registered for legacy.
    gw.manager.register_lazy_configs(configs)
    assert not gw.manager.is_lazy_server("peer")
    hold.set()
    # The next accepted refresh retries the same definition.
    del peer.override["server/discover"]
    assert (await gw.refresh()).ok and (await gw.invoke()).ok


async def _legacy_filter(gw: Gateway, peer: Peer, **_: Any) -> None:
    # While opted in, the entry never takes the legacy initialize route,
    # even when asked to connect it directly.
    await enabled(gw, peer)
    await asyncio.wait_for(gw.tools.connect_server({"server_name": "peer"}), 20)
    assert peer.calls("initialize") == []
    assert {s.body["method"] for s in peer.requests} == {
        "server/discover",
        "tools/list",
    }


def _server_wiring(gw: Gateway, peer: Peer, **_: Any) -> None:
    # initialize() cannot run in a test (its refresher spawns servers), so
    # its two modern lines are checked in the source: the stdio run binds
    # local_stdio before initialize, and initialize seeds the startup
    # definition before any legacy registration or connect.
    import ast
    import inspect

    import pmcp.server as module

    tree = ast.parse(inspect.getsource(module.GatewayServer))
    functions = {
        node.name: node
        for node in ast.walk(tree)
        if isinstance(node, ast.AsyncFunctionDef)
    }

    def calls(name: str) -> list[str]:
        found = [
            (node.lineno, node.col_offset, ast.unparse(node.func))
            for node in ast.walk(functions[name])
            if isinstance(node, ast.Call)
        ]
        return [text for _line, _col, text in sorted(found)]

    stdio = calls("_run_stdio")
    bind = "self._client_manager.set_modern_upstream_binding"
    assert bind in stdio and stdio.index(bind) < stdio.index("self.initialize")
    binding = [
        node
        for node in ast.walk(functions["_run_stdio"])
        if isinstance(node, ast.Call) and ast.unparse(node.func) == bind
    ]
    assert [ast.unparse(b.args[0]) for b in binding] == ["'local_stdio'"]
    init = calls("initialize")
    seed = "self._gateway_tools.seed_modern_config"
    assert seed in init
    for later in (
        "self._client_manager.register_lazy_configs",
        "self._client_manager.connect_all",
    ):
        assert init.index(seed) < init.index(later)
    # The HTTP run path binds the http route (M1c-2a), with its loopback
    # flag, before initialize.
    http = calls("_run_http")
    assert bind in http and http.index(bind) < http.index("self.initialize")
    http_binding = [
        node
        for node in ast.walk(functions["_run_http"])
        if isinstance(node, ast.Call) and ast.unparse(node.func) == bind
    ]
    assert [ast.unparse(b.args[0]) for b in http_binding] == ["'http'"]
    # ... and its loopback flag is the literal-address classification of
    # the bind host (behaviour pinned by test_http_guards[loopback_bind_literal]).
    assert [[ast.unparse(k) for k in b.keywords] for b in http_binding] == [
        ["loopback=_literal_loopback_bind(self._host)"]
    ]


async def _callback_disables(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # A call still pending when the delivery runs (it started after the
    # forced refresh cancelled the others) is cancelled and drained by the
    # callback itself, and its late answer never reaches the caller.
    await enabled(gw, peer)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow(seen: Seen) -> bytes:
        entered.set()
        await release.wait()
        return _text_result(seen, "late")

    peer.override["tools/call"] = slow
    pending = asyncio.create_task(gw.invoke())
    await entered.wait()
    adapter = gw.manager._modern
    assert adapter is not None
    monkeypatch.setattr(gw.manager, "cancel_all_pending_requests", lambda: 0)
    gw.opt_out()
    assert (await gw.refresh(force=True)).ok
    # Done when the refresh returns: the callback drained it.
    assert pending.done()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert adapter.disabled and adapter.pending_count() == 0
    # The retired adapter refuses before any dispatch.
    calls = len(peer.calls("tools/call"))
    assert (
        await refused(adapter.call("tools/call", {"name": "echo"}, timeout_s=2))
        == "unqualified_route"
    )
    assert len(peer.calls("tools/call")) == calls


async def _legacy_opt_in(gw: Gateway, peer: Peer, **_: Any) -> None:
    # The entry is connected on the legacy route with a tool of its own; the
    # opt-in displaces it before the modern catalog is published, so the
    # displacement cannot withdraw that catalog.
    from pmcp.client.manager import ManagedClient
    from pmcp.types import (
        RemoteMcpServerConfig,
        ResolvedServerConfig,
        ServerStatus,
        ServerStatusEnum,
    )

    legacy = ManagedClient(
        config=ResolvedServerConfig(
            name="peer",
            source="custom",
            config=RemoteMcpServerConfig(type="http", url=peer.url),
        )
    )
    legacy.status = ServerStatus(
        name="peer", status=ServerStatusEnum.ONLINE, tool_count=1
    )
    gw.manager._clients["peer"] = legacy
    gw.manager._index_tools(
        "peer", [{"name": "legacy_tool", "inputSchema": {"type": "object"}}]
    )
    assert gw.manager.get_tool("peer::legacy_tool") is not None
    await enabled(gw, peer)
    assert "peer" not in gw.manager._clients
    assert gw.manager.get_tool("peer::legacy_tool") is None
    assert gw.manager.get_tool("peer::echo") is not None
    status = gw.manager.get_server_status("peer")
    assert status is None or status.status != ServerStatusEnum.LAZY
    assert (await gw.invoke()).ok


async def _legacy_opt_in_build_fails(gw: Gateway, peer: Peer, **_: Any) -> None:
    # The entry is connected on the legacy route and its opt-in cannot be
    # built (discovery fails): the refresh reports "not applied" and the
    # entry leaves the legacy route anyway -- it never stays callable there.
    from pmcp.client.manager import ManagedClient
    from pmcp.types import (
        RemoteMcpServerConfig,
        ResolvedServerConfig,
        ServerStatus,
        ServerStatusEnum,
    )

    legacy = ManagedClient(
        config=ResolvedServerConfig(
            name="peer",
            source="custom",
            config=RemoteMcpServerConfig(type="http", url=peer.url),
        )
    )
    legacy.status = ServerStatus(
        name="peer", status=ServerStatusEnum.ONLINE, tool_count=1
    )
    gw.manager._clients["peer"] = legacy
    gw.manager._servers["peer"] = legacy.status  # ONLINE: a live keep candidate
    gw.manager._index_tools(
        "peer", [{"name": "legacy_tool", "inputSchema": {"type": "object"}}]
    )
    peer.override["server/discover"] = lambda s: http(500, b"down")
    gw.opt_in(peer.url)
    first = await gw.refresh()
    assert not first.ok
    assert gw.manager._modern is None
    assert "peer" not in gw.manager._clients
    assert gw.manager.get_tool("peer::legacy_tool") is None
    del peer.override["server/discover"]
    second = await gw.refresh()
    assert second.ok and gw.manager.get_tool("peer::echo") is not None
    assert (await gw.invoke()).ok


async def _legacy_disconnect_failure(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # The legacy route does not let go (its transport close fails once): the
    # opt-in is not applied and nothing modern is installed, so a later
    # legacy teardown cannot withdraw a published catalog. The next refresh
    # retries and succeeds.
    from pmcp.client.manager import ManagedClient
    from pmcp.types import (
        RemoteMcpServerConfig,
        ResolvedServerConfig,
        ServerStatus,
        ServerStatusEnum,
    )

    legacy = ManagedClient(
        config=ResolvedServerConfig(
            name="peer",
            source="custom",
            config=RemoteMcpServerConfig(type="http", url=peer.url),
        )
    )
    legacy.status = ServerStatus(
        name="peer", status=ServerStatusEnum.ONLINE, tool_count=1
    )
    legacy.is_remote = True
    gw.manager._clients["peer"] = legacy
    gw.manager._index_tools(
        "peer", [{"name": "legacy_tool", "inputSchema": {"type": "object"}}]
    )
    closes = 0

    async def close(*_args: Any, **_kwargs: Any) -> None:
        nonlocal closes
        closes += 1
        if closes == 1:
            raise RuntimeError("close failed")

    monkeypatch.setattr(gw.manager, "_close_remote_transport", close)
    gw.opt_in(peer.url)
    first = await gw.refresh()
    assert not first.ok
    assert gw.manager._modern is None
    assert gw.manager.get_tool("peer::echo") is None
    assert gw.tools._modern_dirty
    second = await gw.refresh()
    assert second.ok
    assert "peer" not in gw.manager._clients
    assert gw.manager.get_tool("peer::echo") is not None
    assert (await gw.invoke()).ok
    third = await gw.refresh()
    assert third.ok and gw.manager.get_tool("peer::echo") is not None


async def _cancel_after_swap(
    gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch, **_: Any
) -> None:
    # A refresh cancelled while it drains the previous peer's calls, after
    # the replacement was installed: the replacement is retired too, never
    # left live under a definition the gateway did not record, and a later
    # opt-out leaves no peer.
    await enabled(gw, peer)
    old = gw.manager._modern
    assert old is not None
    entered, draining, release = asyncio.Event(), asyncio.Event(), asyncio.Event()
    original = old._exchange

    async def slow(method: str, *a: Any, **k: Any) -> Any:
        if method == "tools/call":
            entered.set()
            try:
                await release.wait()
            finally:
                draining.set()
                await release.wait()
        return await original(method, *a, **k)

    monkeypatch.setattr(old, "_exchange", slow)
    pending = asyncio.create_task(gw.invoke())
    await entered.wait()
    monkeypatch.setattr(gw.manager, "cancel_all_pending_requests", lambda: 0)
    gw.opt_in(peer.url + "?replacement=1")
    refresh = asyncio.create_task(gw.refresh(force=True))
    await asyncio.wait_for(draining.wait(), 5)
    replacement = gw.manager._modern
    assert replacement is not None and replacement is not old
    refresh.cancel()
    with pytest.raises(asyncio.CancelledError):
        await refresh
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert gw.manager._modern is None and replacement.disabled
    assert gw.tools._modern_dirty
    assert not (await gw.invoke()).ok
    gw.opt_out()
    assert (await gw.refresh()).ok
    assert gw.manager._modern is None and gw.tools._modern_config is None


async def _aggregate_deadline(gw: Gateway, peer: Peer, **_: Any) -> None:
    # One deadline over the whole build: each request is under its own
    # ceiling, together they are over the aggregate.
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, build_seconds=0.15, control_seconds=2
    )

    async def delayed(seen: Seen) -> bytes:
        await asyncio.sleep(0.1)
        return peer._default(seen)

    peer.override["server/discover"] = delayed
    peer.override["tools/list"] = delayed
    gw.opt_in(peer.url)
    await asyncio.wait_for(not_applied(gw), 5)
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, build_seconds=5
    )
    assert (await gw.refresh()).ok and (await gw.invoke()).ok


async def _concurrent_removals(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    entered, release = asyncio.Event(), asyncio.Event()

    async def delayed(seen: Seen) -> bytes:
        entered.set()
        await release.wait()
        return peer._default(seen)

    peer.override["tools/list"] = delayed
    gw.opt_in(peer.url + "?replacement=1")
    first = asyncio.create_task(gw.refresh())
    await entered.wait()
    candidate = gw.manager._modern_building
    assert candidate is not None
    gw.opt_out()
    results = await asyncio.gather(gw.refresh(force=True), gw.refresh(force=True))
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert all(r.ok for r in results)
    assert gw.manager._modern is None and gw.tools._modern_config is None
    assert candidate.disabled


async def _consent_intersection(gw: Gateway, peer: Peer, **_: Any) -> None:
    peer.override["server/discover"] = answer_with(
        {
            "resultType": "complete",
            "supportedVersions": [REVISION],
            "capabilities": {
                "tools": {},
                "prompts": {},
                "extensions": {
                    FILES: {"version": "unrecognised"},
                    "io.modelcontextprotocol/tasks": {},
                },
            },
        }
    )
    await enabled(gw, peer, ("tools/call",))
    assert (await gw.invoke()).ok
    assert peer.calls("prompts/list") == []
    assert all(s.body["params"]["_meta"][META_CAPS] == {} for s in peer.requests)
    assert (
        await refused(
            gw.manager._modern.call("prompts/get", {"name": "greet"}, timeout_s=1)
        )
        == "unqualified_route"
    )
    assert peer.calls("prompts/get") == []


async def _discovery_origin(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    assert (await gw.invoke()).ok
    async with Peer() as other:
        other.tools = [{"name": "other", "inputSchema": {"type": "object"}}]
        gw.opt_in(other.url)
        assert (await gw.refresh()).ok
        assert gw.manager.get_tool("peer::echo") is None
        assert (await gw.invoke("other")).ok
        assert len(other.calls("server/discover")) == 1
        assert len(peer.calls("tools/call")) == 1


async def _discovery_principal(gw: Gateway, peer: Peer, **_: Any) -> None:
    await enabled(gw, peer)
    a, b = [_principal(_Ctx(_user(value=n))) for n in ("caller-a", "caller-b")]
    peer.tools = [{"name": "a", "inputSchema": {"type": "object"}}]
    assert await _listed(gw, a) == ["peer::a"]
    peer.tools = [{"name": "b", "inputSchema": {"type": "object"}}]
    assert await _listed(gw, b) == ["peer::b"]
    assert await _listed(gw, a) == ["peer::a"]
    assert len(peer.calls("server/discover")) == 3


DISCOVERY = {
    "consent_intersection": _consent_intersection,
    "per_origin": _discovery_origin,
    "per_principal": _discovery_principal,
    "discover": _discover,
    "wrong_id": _wrong_id,
    "wrong_version": _wrong_version,
    "malformed": _malformed,
    "endpoint_only": _endpoint_only,
    "metadata": _metadata,
    "installed_identity": _installed_identity,
    "empty_ledger": _empty_ledger,
    "per_request": _per_request,
    "no_fallback": _no_fallback,
    "no_mutating_probe": _no_mutating_probe,
    "localhost_loopback": _localhost_loopback,
    "inbound_credential_ref": _inbound_credential_ref,
    "startup_seed": _startup_seed,
    "missing_consumer": _missing_consumer,
    "http_binding": _http_binding,
    "credential_unset": _credential_unset,
    "credential_redacted": _credential_redacted,
    "inbound_credential_case": _inbound_credential_case,
    "refused_change_disables": _refused_change_disables,
    "restore_after_failure": _restore_after_failure,
    "build_crash": _build_crash,
    "forced_removal_during_build": _forced_removal_during_build,
    "startup_failure": _startup_failure,
    "legacy_filter": _legacy_filter,
    "server_wiring": _server_wiring,
    "callback_disables": _callback_disables,
    "legacy_opt_in": _legacy_opt_in,
    "legacy_disconnect_failure": _legacy_disconnect_failure,
    "legacy_opt_in_build_fails": _legacy_opt_in_build_fails,
    "cancel_after_swap": _cancel_after_swap,
    "aggregate_deadline": _aggregate_deadline,
    "concurrent_removals": _concurrent_removals,
}


@pytest.mark.parametrize("case", list(DISCOVERY), ids=list(DISCOVERY))
async def test_discovery(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        outcome = DISCOVERY[case](gw, peer, monkeypatch=monkeypatch, caplog=caplog)
        if asyncio.iscoroutine(outcome):
            await outcome


# --- test_schema ----------------------------------------------------------

_OBJ = {"type": "object", "properties": {"a": {"type": "string"}}}
SCHEMAS: dict[str, tuple[dict[str, Any], str | None]] = {
    "default_dialect": (_OBJ, None),
    "draft2020": (
        {**_OBJ, "$schema": "https://json-schema.org/draft/2020-12/schema"},
        None,
    ),
    "draft07": ({**_OBJ, "$schema": "http://json-schema.org/draft-07/schema#"}, None),
    "unsupported_dialect": (
        {**_OBJ, "$schema": "https://json-schema.org/draft/2019-09/schema"},
        "schema_unsupported",
    ),
    "invalid_meta": ({"type": 7}, "schema_unsupported"),
    "local_pointer": (
        {
            "type": "object",
            "$defs": {"s": {"type": "string"}},
            "properties": {"a": {"$ref": "#/$defs/s"}},
        },
        None,
    ),
    "unresolved": (
        {"type": "object", "properties": {"a": {"$ref": "#/$defs/none"}}},
        "schema_unsupported",
    ),
    "cycle": (
        {
            "$defs": {"a": {"$ref": "#/$defs/b"}, "b": {"$ref": "#/$defs/a"}},
            "type": "object",
        },
        "schema_unsupported",
    ),
    "remote": (
        {
            "type": "object",
            "properties": {"a": {"$ref": "https://schemas.invalid/s.json"}},
        },
        "schema_unsupported",
    ),
    "file": (
        {"type": "object", "properties": {"a": {"$ref": "file:///etc/s.json"}}},
        "schema_unsupported",
    ),
    "relative": (
        {"type": "object", "properties": {"a": {"$ref": "other.json#/s"}}},
        "schema_unsupported",
    ),
    "dynamic": (
        {"type": "object", "properties": {"a": {"$dynamicRef": "#node"}}},
        "schema_unsupported",
    ),
    "recursive": (
        {
            "$schema": "http://json-schema.org/draft-07/schema#",
            "type": "object",
            "properties": {"a": {"$recursiveRef": "#"}},
        },
        "schema_unsupported",
    ),
    "rebasing": (
        {"type": "object", "$id": "https://schemas.invalid/root", "properties": {}},
        "schema_unsupported",
    ),
    "ref_annotation": (
        {
            "type": "object",
            "$defs": {"leaf": {"type": "string", "x-mcp-header": "A"}},
            "properties": {"a": {"$ref": "#/$defs/leaf"}},
        },
        "schema_unsupported",
    ),
    "inert_annotation": (
        {"type": "object", "x-unknown": {"enable": "files"}, "properties": {}},
        None,
    ),
    # RFC 6901 array indices: ASCII decimal, no leading zero; anything else
    # (a superscript digit included) is an unresolvable pointer.
    "array_index": (
        {
            "type": "object",
            "allOf": [{"type": "object"}],
            "properties": {"a": {"$ref": "#/allOf/0"}},
        },
        None,
    ),
    "superscript_index": (
        {
            "type": "object",
            "allOf": [{"type": "object"}, {}, {}],
            "properties": {"a": {"$ref": "#/allOf/\u00b2"}},
        },
        "schema_unsupported",
    ),
    "leading_zero_index": (
        {
            "type": "object",
            "allOf": [{"type": "object"}],
            "properties": {"a": {"$ref": "#/allOf/00"}},
        },
        "schema_unsupported",
    ),
    # Names and data are not keywords.
    "data_not_keywords": (
        {
            "type": "object",
            "properties": {
                "$id": {"type": "string"},
                "$ref": {"type": "string"},
                "x-mcp-header": {"type": "string"},
                "e": {"enum": [{"$ref": "x"}], "default": {"$id": "y"}},
                "c": {"const": {"$dynamicRef": "#z"}},
            },
        },
        None,
    ),
}


_ANNOTATED_LEAF = {"type": "string", "x-mcp-header": "Value"}
_ANNOTATED_SCHEMA = {"type": "object", "properties": {"value": _ANNOTATED_LEAF}}
SCHEMAS.update(
    {
        "ref_data_annotation": (
            {
                "type": "object",
                "default": {"type": "string", "x-mcp-header": "Hidden"},
                "properties": {"a": {"$ref": "#/default"}},
            },
            "schema_unsupported",
        ),
        "ref_property_annotation": (
            {
                "type": "object",
                "properties": {"a": _ANNOTATED_LEAF, "b": {"$ref": "#/properties/a"}},
            },
            "schema_unsupported",
        ),
        "properties": (
            {
                "type": "object",
                "properties": {
                    "a": {"type": "object", "properties": {"b": _ANNOTATED_LEAF}}
                },
            },
            None,
        ),
        "array": (
            {
                "type": "object",
                "properties": {"a": {"type": "array", "items": _ANNOTATED_LEAF}},
            },
            "schema_unsupported",
        ),
        "composition": (
            {"type": "object", "allOf": [_ANNOTATED_SCHEMA]},
            "schema_unsupported",
        ),
        "conditional": (
            {"type": "object", "if": {"required": ["a"]}, "then": _ANNOTATED_SCHEMA},
            "schema_unsupported",
        ),
        "unvisited": (
            {"type": "object", "$defs": {"unused": _ANNOTATED_LEAF}},
            "schema_unsupported",
        ),
        "invalid_leaf": (
            {
                "type": "object",
                "properties": {"a": {"type": "number", "x-mcp-header": "A"}},
            },
            "schema_unsupported",
        ),
        "empty_suffix": (
            {
                "type": "object",
                "properties": {"a": {"type": "string", "x-mcp-header": ""}},
            },
            "schema_unsupported",
        ),
        "invalid_token": (
            {
                "type": "object",
                "properties": {"a": {"type": "string", "x-mcp-header": "a:b"}},
            },
            "schema_unsupported",
        ),
        "control_suffix": (
            {
                "type": "object",
                "properties": {"a": {"type": "string", "x-mcp-header": "a\r"}},
            },
            "schema_unsupported",
        ),
        "folded_collision": (
            {
                "type": "object",
                "properties": {
                    "a": _ANNOTATED_LEAF,
                    "b": {"type": "string", "x-mcp-header": "vAlUe"},
                },
            },
            "schema_unsupported",
        ),
    }
)


# Re-prove every subschema position from the bundled 2020-12 vocabularies.
_REVIEW_ONE = (
    "items",
    "contains",
    "additionalProperties",
    "propertyNames",
    "if",
    "then",
    "else",
    "not",
    "unevaluatedItems",
    "unevaluatedProperties",
    "contentSchema",
)
_REVIEW_LIST = ("prefixItems", "allOf", "anyOf", "oneOf")
_REVIEW_MAP = ("properties", "patternProperties", "dependentSchemas", "$defs")
for _keyword in _REVIEW_ONE + _REVIEW_LIST + _REVIEW_MAP:
    _leaf = {"$id": "https://example.invalid/schema"}
    _value = (
        [_leaf]
        if _keyword in _REVIEW_LIST
        else {"a": _leaf}
        if _keyword in _REVIEW_MAP
        else _leaf
    )
    SCHEMAS[f"review_keyword_{_keyword}"] = ({_keyword: _value}, "schema_unsupported")
for _keyword in ("x-mcp-header", "$id", "$ref"):
    _value = "value" if _keyword == "x-mcp-header" else "https://example.invalid/schema"
    SCHEMAS[f"review_content_{_keyword}"] = (
        {"contentSchema": {"type": "string", _keyword: _value}},
        "schema_unsupported",
    )
for _data in ("default", "examples", "unknown"):
    for _forbidden in (
        "$id",
        "$anchor",
        "$dynamicRef",
        "$dynamicAnchor",
        "$recursiveRef",
        "$recursiveAnchor",
        "$ref",
    ):
        SCHEMAS[f"review_ref_data_{_data}_{_forbidden}"] = (
            {
                "$ref": f"#/{_data}/0" if _data == "examples" else f"#/{_data}",
                _data: [{_forbidden: "https://example.invalid/schema"}]
                if _data == "examples"
                else {_forbidden: "https://example.invalid/schema"},
            },
            "schema_unsupported",
        )
SCHEMAS.update(
    {
        "review_percent_decoy": (
            {
                "$ref": "#/%64efault/leaf",
                "%64efault": {"leaf": {}},
                "default": {"leaf": {"type": "string", "x-mcp-header": "value"}},
            },
            "schema_unsupported",
        ),
        "review_percent_cycle": (
            {
                "$ref": "#/%70roperties/a",
                "%70roperties": {"a": {}},
                "properties": {"a": {"$ref": "#/%70roperties/a"}},
            },
            "schema_unsupported",
        ),
        "review_ref_beside": (
            {
                "properties": {
                    "a": {
                        "$ref": "#/$defs/leaf",
                        "type": "string",
                        "x-mcp-header": "value",
                    }
                },
                "$defs": {"leaf": {"type": "string"}},
            },
            "schema_unsupported",
        ),
        "review_ref_under": (
            {
                "$ref": "#/$defs/o",
                "$defs": {"o": {}},
                "properties": {"a": {"type": "string", "x-mcp-header": "value"}},
            },
            "schema_unsupported",
        ),
    }
)
for _keyword in ("anyOf", "allOf", "not"):
    SCHEMAS[f"review_leaf_{_keyword}"] = (
        {
            "properties": {
                "a": {
                    "type": "string",
                    "x-mcp-header": "value",
                    _keyword: {} if _keyword == "not" else [{}],
                }
            }
        },
        "schema_unsupported",
    )


for _dialect in (
    "http://json-schema.org/draft-04/schema#",
    "http://json-schema.org/draft-03/schema#",
    "https://json-schema.org/draft/2020-12/schema",
):
    for _position in ("properties", "reference"):
        _node = {"$schema": _dialect, "type": "string"}
        SCHEMAS[f"r2_dialect_{_position}_{_dialect}"] = (
            {"properties": {"a": _node}}
            if _position == "properties"
            else {"$ref": "#/default", "default": _node},
            "schema_unsupported",
        )
for _keyword in ("id", "extends"):
    for _position in ("root", "reference"):
        _node = {
            _keyword: "https://example.invalid/schema"
            if _keyword == "id"
            else {"$ref": "https://example.invalid/schema"}
        }
        SCHEMAS[f"r2_legacy_{_keyword}_{_position}"] = (
            _node if _position == "root" else {"$ref": "#/default", "default": _node},
            "schema_unsupported",
        )
for _keyword in (
    "allOf",
    "anyOf",
    "oneOf",
    "prefixItems",
    "properties",
    "patternProperties",
    "dependentSchemas",
    "$defs",
    "definitions",
    "dependencies",
):
    SCHEMAS[f"r2_invalid_container_{_keyword}"] = (
        {
            "$ref": "#/x",
            "x": {
                _keyword: []
                if _keyword
                in (
                    "properties",
                    "patternProperties",
                    "dependentSchemas",
                    "$defs",
                    "definitions",
                    "dependencies",
                )
                else "bad"
            },
        },
        "schema_unsupported",
    )
SCHEMAS["r2_dialect_rebase"] = (
    {
        "default": {"ok": {"type": "string"}},
        "properties": {
            "a": {
                "$schema": "http://json-schema.org/draft-04/schema#",
                "properties": {
                    "b": {
                        "id": "https://example.invalid/sub",
                        "allOf": [{"$ref": "#/default/ok"}],
                        "default": {"ok": {"$ref": "https://example.invalid/remote"}},
                    }
                },
            }
        },
    },
    "schema_unsupported",
)
SCHEMAS["r2_reference_items_schema"] = (
    {"$ref": "#/x", "x": {"items": {"type": "string"}}},
    None,
)


@pytest.mark.parametrize(
    "case",
    list(SCHEMAS)
    + [
        "offline_dns",
        "offline_http",
        "offline_file",
        "excluded_direct",
        "valid_sibling",
        "output_schema_bounds",
    ],
    ids=list(SCHEMAS)
    + [
        "offline_dns",
        "offline_http",
        "offline_file",
        "excluded_direct",
        "valid_sibling",
        "output_schema_bounds",
    ],
)
async def test_schema(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case in SCHEMAS:
        schema, reason = SCHEMAS[case]
        async with Peer() as peer:
            peer.tools = [
                {"name": "probe", "inputSchema": schema},
                ECHO,  # the valid sibling, always admitted
                {"name": "annotated", "inputSchema": _ANNOTATED_SCHEMA},
            ]
            gw = Gateway(tmp_path, monkeypatch)
            await enabled(gw, peer)
            assert gw.manager.get_tool("peer::echo") is not None
            if reason is None:
                assert gw.manager.get_tool("peer::probe") is not None
                assert (
                    await gw.invoke(
                        "probe", a={"b": "x"} if case == "properties" else "x"
                    )
                ).ok
                if case == "properties":
                    assert peer.calls("tools/call")[-1].header("mcp-param-value") == [
                        "x"
                    ]
            else:
                assert gw.manager.get_tool("peer::probe") is None
                assert refusal(await gw.invoke("probe", a="x")) == reason
                wire_refused(
                    (await upstream(gw, [invoke_call("probe", a="x")]))[0], reason
                )
                assert peer.calls("tools/call") == []
            assert (await gw.invoke("echo")).ok
            assert (await gw.invoke("annotated", value="valid")).ok
            assert peer.calls("tools/call")[-1].header("mcp-param-value") == ["valid"]
        return
    if case.startswith("offline_"):
        # Admission resolves nothing: DNS, HTTP and file access are trapped.
        trapped: list[str] = []

        def trap(*args: Any, **kwargs: Any) -> Any:
            trapped.append(case)
            raise AssertionError("network or file access during admission")

        if case == "offline_dns":
            monkeypatch.setattr(socket, "getaddrinfo", trap)
        elif case == "offline_http":
            import urllib.request

            monkeypatch.setattr(urllib.request, "urlopen", trap)
            monkeypatch.setattr(socket, "create_connection", trap)
        else:
            import builtins

            real_open = builtins.open

            def guarded(file: Any, *a: Any, **k: Any) -> Any:
                if "s.json" in str(file):
                    trap()
                return real_open(file, *a, **k)

            monkeypatch.setattr(builtins, "open", guarded)
        for key in ("remote", "file", "relative", "local_pointer"):
            admit_tool_schema(SCHEMAS[key][0])
        assert trapped == []
        assert admit_tool_schema(SCHEMAS["remote"][0]) == "schema_unsupported"
        assert admit_tool_schema(SCHEMAS["local_pointer"][0]) is None
        return
    async with Peer() as peer:
        bad: dict[str, Any] = {"name": "bad", "inputSchema": SCHEMAS["remote"][0]}
        if case == "output_schema_bounds":
            # The output schema goes through the same admission.
            bad = {
                "name": "bad",
                "inputSchema": {"type": "object"},
                "outputSchema": SCHEMAS["remote"][0],
            }
        peer.tools = [bad, ECHO]
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        if case in ("excluded_direct", "output_schema_bounds"):
            out = await gw.invoke("bad", a="x")
            assert refusal(out) == "schema_unsupported"
            reply = await refused(
                gw.manager.call_tool_with_task("peer::bad", {"a": "x"})
            )
            assert reply == "schema_unsupported"
            assert peer.calls("tools/call") == []
        assert (await gw.invoke("echo")).ok
        assert len(peer.calls("tools/call")) == 1


# --- test_limits (injected small limits) ----------------------------------

SMALL = AdapterLimits(
    json_bytes=2048,
    event_bytes=2048,
    response_bytes=4096,
    json_depth=8,
    json_nodes=64,
    inflight=2,
    schema_bytes=512,
    schema_depth=8,
    schema_nodes=48,
    ref_edges=2,
    catalog_entries=3,
    catalog_pages=2,
    catalog_bytes=1024,
    header_value_bytes=64,
)


def _text_result(seen: Seen, text: str) -> bytes:
    return http(
        200,
        rpc(
            seen.body,
            {"resultType": "complete", "content": [{"type": "text", "text": text}]},
        ),
    )


def _sized(seen: Seen, size: int) -> bytes:
    """A complete tools/call response of exactly ``size`` body bytes."""
    empty = rpc(
        seen.body, {"resultType": "complete", "content": [{"type": "text", "text": ""}]}
    )
    pad = size - len(empty)
    assert pad >= 0
    return http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "content": [{"type": "text", "text": "x" * pad}],
            },
        ),
    )


def _sse_event(seen: Seen, size: int) -> bytes:
    empty = rpc(
        seen.body, {"resultType": "complete", "content": [{"type": "text", "text": ""}]}
    )
    pad = size - len(empty) - len(b"data: ") - 1
    body = rpc(
        seen.body,
        {"resultType": "complete", "content": [{"type": "text", "text": "x" * pad}]},
    )
    return sse_head() + b"data: " + body + b"\n\n"


def _sse_total(seen: Seen, size: int) -> bytes:
    """Notifications then the response, ``size`` stream bytes in all."""
    note = (
        b"data: "
        + json.dumps(
            {
                "jsonrpc": "2.0",
                "method": "notifications/message",
                "params": {"data": "n" * 900},
            }
        ).encode()
        + b"\n\n"
    )
    final = rpc(
        seen.body, {"resultType": "complete", "content": [{"type": "text", "text": ""}]}
    )
    tail_fixed = len(b"data: ") + len(final) + 2
    notes = b""
    while len(notes) + len(note) + tail_fixed <= size:
        notes += note
    pad = size - len(notes) - tail_fixed
    final = rpc(
        seen.body,
        {"resultType": "complete", "content": [{"type": "text", "text": "x" * pad}]},
    )
    stream = notes + b"data: " + final + b"\n\n"
    assert len(stream) == size
    return sse_head() + stream


def _nested(seen: Seen, depth: int) -> bytes:
    # resultType/content/item/text structure adds 3 levels (result, content list, item).
    value: Any = "x"
    for _ in range(depth - 4):
        value = [value]
    return http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "content": [{"type": "text", "text": "t", "extra": value}],
            },
        ),
    )


def _nodes(seen: Seen, count: int) -> bytes:
    # envelope(1) jsonrpc id result(3) result: resultType content(2) list(1) item(1) type text extra(3)
    # envelope, jsonrpc, id, result, resultType, content, item, type, text, extra
    fixed = 10
    return http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "content": [
                    {"type": "text", "text": "t", "extra": [0] * (count - fixed)}
                ],
            },
        ),
    )


async def _bound_pair(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    at: Responder,
    over: Responder,
) -> None:
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = SMALL
        await enabled(gw, peer)
        peer.override["tools/call"] = at
        assert (await gw.invoke()).ok
        peer.override["tools/call"] = over
        out = await gw.invoke()
        assert refusal(out) == "budget_exceeded"
        assert out.result is None
        assert len(peer.calls("tools/call")) == 2


def _catalog_case(kind: str) -> tuple[Callable[[Peer], None], Callable[[Peer], None]]:
    def tool(index: int, size: int = 0) -> dict[str, Any]:
        return {
            "name": f"t{index}",
            "description": "d" * size,
            "inputSchema": {"type": "object"},
        }

    if kind == "catalog_entries":
        return (
            lambda p: setattr(p, "tools", [tool(i) for i in range(3)]),
            lambda p: setattr(p, "tools", [tool(i) for i in range(4)]),
        )
    if kind == "catalog_pages":
        return (
            lambda p: p.list_pages.__setitem__(
                "tools/list", [([tool(0)], "c-1"), ([tool(1)], None)]
            ),
            lambda p: p.list_pages.__setitem__(
                "tools/list",
                [([tool(0)], "c-1"), ([tool(1)], "c-2"), ([tool(2)], None)],
            ),
        )
    one = len(json.dumps([tool(0)], separators=(",", ":")))
    # The bound is one partition's total: the discovery descriptor's bytes
    # count too (M1c-1b).
    descriptor = len(
        json.dumps({"tools": {}, "resources": {}, "prompts": {}}, separators=(",", ":"))
    )
    # And the partition's own key (#547 r2): the owner's repr (13 bytes) and
    # its generation -- a 71-byte definition id, the 10-byte revision and the
    # 64-byte policy digest, joined by two separators -- 162 bytes in all.
    key = len(repr("local-owner")) + 71 + 10 + 64 + 2
    return (
        lambda p: setattr(p, "tools", [tool(0, 1024 - one - descriptor - key)]),
        lambda p: setattr(p, "tools", [tool(0, 1025 - one - descriptor - key)]),
    )


def _schema_case(kind: str) -> tuple[dict[str, Any], dict[str, Any]]:
    if kind == "schema_bytes":
        base = {"type": "object", "description": ""}
        fixed = len(json.dumps(base, separators=(",", ":")))
        return (
            {"type": "object", "description": "d" * (512 - fixed)},
            {"type": "object", "description": "d" * (513 - fixed)},
        )
    if kind == "schema_depth":

        def deep(levels: int) -> dict[str, Any]:
            node: dict[str, Any] = {"type": "string"}
            for _ in range(levels - 1):
                node = {"type": "object", "properties": {"a": node}}
            return node

        # Exactly the limit (8) and one over: four nested schemas give
        # depth 7; a one-element list as the innermost default adds one.
        at = deep(4)
        node = at
        for _ in range(3):
            node = node["properties"]["a"]
        node["default"] = ["x"]
        return at, {
            "type": "object",
            "properties": {
                "a": {
                    "type": "object",
                    "properties": {
                        "a": {
                            "type": "object",
                            "properties": {"a": {"type": "string", "default": [["x"]]}},
                        }
                    },
                }
            },
        }
    if kind == "schema_nodes":

        def wide(extra: dict[str, Any]) -> dict[str, Any]:
            # root(1) + type(1) + properties(1) + 22 * (schema(1) + type(1))
            # = 47, plus one node per extra member.
            props = {f"p{i}": {"type": "string"} for i in range(22)}
            return {"type": "object", "properties": props, **extra}

        # Exactly the limit (48) and one over.
        return wide({"title": "t"}), wide({"title": "t", "description": "d"})
    # ref_edges
    defs = {"$defs": {"s": {"type": "string"}}}
    two = {
        "type": "object",
        **defs,
        "properties": {"a": {"$ref": "#/$defs/s"}, "b": {"$ref": "#/$defs/s"}},
    }
    three = {
        "type": "object",
        **defs,
        "properties": {
            "a": {"$ref": "#/$defs/s"},
            "b": {"$ref": "#/$defs/s"},
            "c": {"$ref": "#/$defs/s"},
        },
    }
    return two, three


LIMITS = [
    "descriptor_count",
    "descriptor_bytes",
    "incoming_fields",
    "incoming_name_bytes",
    "incoming_value_bytes",
    "incoming_total",
    "sse_split_crlf",
    "sse_long_line",
    "json_scan_linear",
    "nodes_before_parse",
    "json_bytes",
    "event_bytes",
    "response_bytes",
    "json_depth",
    "json_nodes",
    "inflight",
    "schema_bytes",
    "schema_depth",
    "schema_nodes",
    "ref_edges",
    "catalog_entries",
    "catalog_pages",
    "catalog_bytes",
    "outgoing_value_bytes",
    "outgoing_fields",
    "outgoing_name_bytes",
    "outgoing_total",
]


@pytest.mark.parametrize("case", LIMITS, ids=LIMITS)
async def test_limits(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case.startswith("descriptor_"):
        await _descriptor_limits(case, tmp_path, monkeypatch, production=False)
        return
    if case.startswith("incoming_"):
        await _incoming_limits(case, tmp_path, monkeypatch, production=False)
        return
    if case.startswith("outgoing_"):
        mirror_path = tmp_path / "mirrors"
        mirror_path.mkdir()
        await _outgoing_mirror_limits(case, mirror_path, monkeypatch, production=False)
        if case != "outgoing_value_bytes":
            return
    if case == "sse_split_crlf":
        # CRLF framing one byte per chunk: every CR arrives alone at the end
        # of the buffer and must be looked at again with the next byte, or
        # the blank line is never seen and the stream ends inside an event.
        from pmcp.client.modern_adapter import decode_sse

        first = b'{"jsonrpc":"2.0","method":"notifications/message"}'
        second = b'{"jsonrpc":"2.0","id":1,"result":{}}'
        body = b"event: message\r\ndata: " + first + b"\r\n\r\n"
        body += b"data: " + second + b"\r\n\r\n"

        async def one_byte() -> AsyncIterator[bytes]:
            for index in range(len(body)):
                yield body[index : index + 1]

        events = [
            event
            async for event in decode_sse(
                one_byte(), event_bytes=1 << 16, response_bytes=1 << 16
            )
        ]
        assert events == [first, second]
        return
    if case == "sse_long_line":
        # One long line delivered in tiny chunks is scanned once: 4x the
        # bytes must cost well under 16x the time, for 1- and 64-byte chunks.
        import time

        from pmcp.client.modern_adapter import decode_sse

        async def cost(size: int, step: int) -> float:
            body = b"data: " + b"x" * size + b"\n\n"
            best = float("inf")
            for _ in range(3):

                async def chunks() -> AsyncIterator[bytes]:
                    for index in range(0, len(body), step):
                        yield body[index : index + step]

                start = time.perf_counter()
                events = [
                    event
                    async for event in decode_sse(
                        chunks(), event_bytes=1 << 22, response_bytes=1 << 22
                    )
                ]
                best = min(best, time.perf_counter() - start)
                assert len(events) == 1 and len(events[0]) == size
            return best

        for step, small in ((1, 1 << 14), (64, 1 << 17)):
            a, b = await cost(small, step), await cost(small * 4, step)
            assert b / max(a, 1e-6) < 8, (step, a, b)
        return
    if case == "json_scan_linear":
        # The pre-scan is linear: a body of escaped quotes (quadratic for a
        # backtracking string regex) scales with its size. A ratio, not a
        # wall clock: 4x the bytes must cost well under 16x the time.
        import time

        def cost(size: int) -> float:
            body = b'"' + b'\\"' * (size // 2) + b'"'
            best = float("inf")
            for _ in range(3):
                start = time.perf_counter()
                with pytest.raises(AdapterRefused):
                    parse_bounded_json(
                        b"[" + body + b",1e999]",
                        max_bytes=1 << 22,
                        max_depth=64,
                        max_nodes=65_536,
                    )
                best = min(best, time.perf_counter() - start)
            return best

        small, large = cost(1 << 16), cost(1 << 18)
        assert large / max(small, 1e-6) < 8, (small, large)
        # The production-size body completes too (no wall-clock oracle).
        cost(1 << 20)
        return
    if case == "nodes_before_parse":
        # Depth and node bounds hold before the parser allocates anything.
        import pmcp.client.modern_adapter as module

        calls: list[int] = []
        real = module.json.loads

        def spy(*a: Any, **k: Any) -> Any:
            calls.append(1)
            return real(*a, **k)

        monkeypatch.setattr(module.json, "loads", spy)
        over_nodes = b"[" + b",".join([b"0"] * 64) + b"]"
        at_nodes = b"[" + b",".join([b"0"] * 63) + b"]"
        with pytest.raises(AdapterRefused) as caught:
            parse_bounded_json(over_nodes, max_bytes=4096, max_depth=8, max_nodes=64)
        assert caught.value.reason == "budget_exceeded" and calls == []
        with pytest.raises(AdapterRefused) as caught:
            parse_bounded_json(
                b"[" * 9 + b"]" * 9, max_bytes=4096, max_depth=8, max_nodes=64
            )
        assert caught.value.reason == "budget_exceeded" and calls == []
        assert (
            len(parse_bounded_json(at_nodes, max_bytes=4096, max_depth=8, max_nodes=64))
            == 63
        )
        assert calls == [1]
        return
    if case == "json_bytes":
        await _bound_pair(
            tmp_path, monkeypatch, lambda s: _sized(s, 2048), lambda s: _sized(s, 2049)
        )
    elif case == "event_bytes":
        await _bound_pair(
            tmp_path,
            monkeypatch,
            lambda s: _sse_event(s, 2048),
            lambda s: _sse_event(s, 2049),
        )
    elif case == "response_bytes":
        await _bound_pair(
            tmp_path,
            monkeypatch,
            lambda s: _sse_total(s, 4096),
            lambda s: _sse_total(s, 4097),
        )
    elif case == "json_depth":
        await _bound_pair(
            tmp_path, monkeypatch, lambda s: _nested(s, 8), lambda s: _nested(s, 9)
        )
    elif case == "json_nodes":
        await _bound_pair(
            tmp_path, monkeypatch, lambda s: _nodes(s, 64), lambda s: _nodes(s, 65)
        )
    elif case == "inflight":
        release = asyncio.Event()

        async def held(seen: Seen) -> bytes:
            await release.wait()
            return _text_result(seen, "held")

        async with Peer() as peer:
            gw = Gateway(tmp_path, monkeypatch)
            gw.manager._modern_limits = SMALL
            await enabled(gw, peer)
            peer.override["tools/call"] = held
            first = [asyncio.create_task(gw.invoke()) for _ in range(2)]
            while len(peer.calls("tools/call")) < 2:
                await asyncio.sleep(0.01)
            over = await gw.invoke()
            assert refusal(over) == "budget_exceeded"
            assert len(peer.calls("tools/call")) == 2
            release.set()
            assert all(out.ok for out in await asyncio.gather(*first))
            assert gw.manager.get_pending_requests() == []
    elif case.startswith("schema_") or case == "ref_edges":
        at, over_schema = _schema_case(case)
        # Only the schema bound under test is small: the listing carrying the
        # schemas fits its own bounds.
        limits = dataclasses.replace(
            SMALL,
            json_bytes=1 << 20,
            json_depth=64,
            json_nodes=65_536,
            catalog_bytes=1 << 20,
            schema_bytes=SMALL.schema_bytes if case == "schema_bytes" else 1 << 16,
        )
        assert admit_tool_schema(at, limits) is None
        assert admit_tool_schema(over_schema, limits) == "budget_exceeded"
        async with Peer() as peer:
            peer.tools = [
                {"name": "at", "inputSchema": at},
                {"name": "over", "inputSchema": over_schema},
            ]
            gw = Gateway(tmp_path, monkeypatch)
            gw.manager._modern_limits = limits
            await enabled(gw, peer)
            assert gw.manager.get_tool("peer::at") is not None
            assert gw.manager.get_tool("peer::over") is None
            assert refusal(await gw.invoke("over")) == "schema_unsupported"
            assert peer.calls("tools/call") == []
    elif case.startswith("catalog_"):
        at_setup, over_setup = _catalog_case(case)
        async with Peer() as peer:
            gw = Gateway(tmp_path, monkeypatch)
            gw.manager._modern_limits = SMALL
            at_setup(peer)
            await enabled(gw, peer)
            assert gw.manager.get_tool("peer::t0") is not None
            over_setup(peer)
            gw.opt_in(peer.url + "?v=2")
            await not_applied(gw)
            # Nothing of the over-limit catalog is published, not even the
            # entries that fit; no partial catalog, no stale one.
            assert [
                t for t in gw.manager.get_all_tools() if t.server_name == "peer"
            ] == []
    elif case == "outgoing_value_bytes":
        async with Peer() as peer:
            peer.tools = [
                {"name": "a" * 64, "inputSchema": {"type": "object"}},
                {"name": "b" * 65, "inputSchema": {"type": "object"}},
            ]
            gw = Gateway(tmp_path, monkeypatch)
            gw.manager._modern_limits = SMALL
            await enabled(gw, peer)
            assert (await gw.invoke("a" * 64)).ok
            assert refusal(await gw.invoke("b" * 65)) == "budget_exceeded"
            assert len(peer.calls("tools/call")) == 1


# --- test_results ---------------------------------------------------------


def _complete(**extra: Any) -> dict[str, Any]:
    return {
        "resultType": "complete",
        "content": [{"type": "text", "text": "ok"}],
        **extra,
    }


RESULTS: dict[str, tuple[Responder, str | None]] = {
    "explicit_complete": (answer_with(_complete()), None),
    "output_schema_mismatch": (
        answer_with(_complete(structuredContent={"accepted": "yes"})),
        None,
    ),
    "malformed_complete": (
        answer_with({"resultType": "complete", "content": SENTINEL}),
        "malformed_peer",
    ),
    "wrong_id": (
        lambda s: http(
            200,
            json.dumps(
                {"jsonrpc": "2.0", "id": s.body["id"] + 7, "result": _complete()}
            ).encode(),
        ),
        "malformed_peer",
    ),
    "contradictory": (answer_with(_complete(requestState=SENTINEL)), "malformed_peer"),
    "missing_modern": (
        answer_with({"content": [{"type": "text", "text": SENTINEL}]}),
        "unsupported_result",
    ),
    "unknown": (
        answer_with({"resultType": "mystery", "content": []}),
        "unsupported_result",
    ),
    "input_required": (
        answer_with({"resultType": "input_required", "inputRequests": {"q": SENTINEL}}),
        "unsupported_result",
    ),
    "upload": (answer_with({"resultType": "upload_required"}), "unsupported_result"),
    "state_only": (
        answer_with({"resultType": "input_required", "requestState": SENTINEL}),
        "unsupported_result",
    ),
    "duplicate_member": (
        lambda s: http(
            200,
            b'{"jsonrpc":"2.0","id":%d,"result":{"resultType":"complete","content":[],"content":[]}}'
            % s.body["id"],
        ),
        "malformed_peer",
    ),
    "nonfinite": (
        lambda s: http(
            200,
            b'{"jsonrpc":"2.0","id":%d,"result":{"resultType":"complete","content":[],"n":NaN}}'
            % s.body["id"],
        ),
        "malformed_peer",
    ),
}


@pytest.mark.parametrize(
    "case",
    list(RESULTS)
    + [
        "tools_call",
        "resources_read",
        "prompts_get",
        "task_id_1024",
        "task_id_1025",
        "missing_legacy",
        "disabled",
        "disabled_declaration",
        "direct_extension",
        "unknown_revision",
        "exact_blob",
        "whole_blob_refusal",
        "redact",
        "truncate",
        "no_transfer",
        "unsanitizable",
        "secret_discovery",
        "secret_listing",
        "secret_error",
        "secret_progress",
        "files_error",
        "files_progress",
        "files_complete",
        "files_listing",
        "files_discovery",
        "unrelated_meta",
        "drop_count",
        "opaque_text",
        "peer_error",
        "resources_read_upstream",
        "drop_audit_candidate",
        "overflow_float",
        "invalid_utf8",
        "gzip",
        "non_200_result",
        "non_200_error",
        "sse_truncated",
    ],
)
async def test_results(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        observations: list[Any] = []
        gw.manager._result_guard_sink = observations.append
        if case in {
            "missing_legacy",
            "disabled",
            "disabled_declaration",
            "direct_extension",
            "unknown_revision",
            "exact_blob",
            "whole_blob_refusal",
            "redact",
            "truncate",
            "no_transfer",
            "unsanitizable",
            "secret_discovery",
            "secret_listing",
            "secret_error",
            "secret_progress",
        }:
            await _m1d_results(case, gw, peer, monkeypatch, caplog)
            return
        if case in ("files_error", "files_progress"):
            await enabled(gw, peer)
            payload = {"jsonrpc": "2.0", "_meta": {FILES: {"uri": SENTINEL}}}
            if case == "files_error":

                def reply(seen: Seen) -> bytes:
                    return http(
                        200,
                        json.dumps(
                            {
                                **payload,
                                "id": seen.body["id"],
                                "error": {"code": -32001, "message": SENTINEL},
                            }
                        ).encode(),
                    )
            else:

                def reply(seen: Seen) -> bytes:
                    note = {
                        **payload,
                        "method": "notifications/progress",
                        "params": {"progressToken": seen.body["id"], "progress": 1},
                    }
                    return (
                        sse_head()
                        + b"data: "
                        + json.dumps(note).encode()
                        + b"\n\n"
                        + b"data: "
                        + rpc(seen.body, _complete())
                        + b"\n\n"
                    )

            peer.override["tools/call"] = reply
            out = await gw.invoke()
            assert out.ok == (case == "files_progress")
            assert [(o.method, o.dropped_meta_count) for o in observations] == [
                ("tools/call", 1)
            ]
            no_sentinel(out.model_dump(mode="json"), caplog.text)
            del peer.override["tools/call"]
            assert (await gw.invoke()).ok
            return
        if case in RESULTS:
            responder, reason = RESULTS[case]
            if case == "output_schema_mismatch":
                # A real mismatch: the declared output is an integer, the
                # complete result carries a string. Compatibility: it passes.
                peer.tools = [
                    {
                        **ECHO,
                        "outputSchema": {
                            "type": "object",
                            "properties": {"accepted": {"type": "integer"}},
                        },
                    }
                ]
            await enabled(gw, peer)
            peer.override["tools/call"] = responder
            out = await gw.invoke()
            if reason is None:
                assert out.ok
            else:
                assert refusal(out) == reason and out.result is None
                del peer.override["tools/call"]
                assert (await gw.invoke()).ok
            assert len(peer.calls("tools/call")) == (1 if reason is None else 2)
            no_sentinel(out.model_dump(mode="json"), caplog.text)
            return
        if case == "tools_call":
            await enabled(gw, peer)
            out = await gw.invoke()
            assert out.ok and "ok" in json.dumps(out.result)
        elif case == "resources_read":
            await enabled(gw, peer, ("resources/read",))
            result = await gw.manager.read_resource("peer::mem://doc")
            assert result["contents"][0]["text"] == "doc-body"
            assert peer.calls("resources/read")[0].header("mcp-name") == ["mem://doc"]
        elif case == "prompts_get":
            await enabled(gw, peer, ("prompts/get",))
            result = await gw.manager.get_prompt("peer::greet")
            assert result["messages"][0]["content"]["text"] == "hi"
            assert peer.calls("tools/list") == []
        elif case in ("task_id_1024", "task_id_1025"):
            await enabled(gw, peer)
            task_id = "t" * (1024 if case.endswith("1024") else 1025)
            reason = await refused(
                gw.manager.call_tool_with_task(
                    "peer::echo", {"text": "x"}, task={"ttl": 1000, "taskId": task_id}
                )
            )
            assert reason == "unqualified_route" and peer.calls("tools/call") == []
            assert (await gw.invoke()).ok
        elif case in ("files_complete", "drop_count", "unrelated_meta", "opaque_text"):
            await enabled(gw, peer)
            meta = {FILES: {"uri": SENTINEL}, "example.org/keep": {"v": 1}}
            text = json.dumps({"_meta": {FILES: {"uri": "inside-text"}}})
            peer.override["tools/call"] = answer_with(
                {
                    "resultType": "complete",
                    "_meta": meta,
                    "content": [
                        {
                            "type": "text",
                            "text": text,
                            "_meta": {FILES: {"x": SENTINEL}},
                        }
                    ],
                }
            )
            out = await gw.invoke()
            assert out.ok
            dumped = json.dumps(out.result)
            no_sentinel(out.model_dump(mode="json"), caplog.text)
            assert FILES in dumped  # only inside the opaque text, unparsed
            assert "inside-text" in dumped and "example.org/keep" in dumped
            assert [o.dropped_meta_count for o in observations] == [2]
        elif case == "files_listing":
            peer.tools = [{**ECHO, "_meta": {FILES: {"uri": SENTINEL}}}]
            await enabled(gw, peer)
            tool = gw.manager.get_tool("peer::echo")
            assert tool is not None
            no_sentinel(tool.model_dump(mode="json"), caplog.text)
            assert [(o.method, o.dropped_meta_count) for o in observations] == [
                ("tools/list", 1)
            ]
            assert (await gw.invoke()).ok
        elif case == "files_discovery":
            peer.override["server/discover"] = answer_with(
                {
                    "resultType": "complete",
                    "supportedVersions": [REVISION],
                    # Inside what the descriptor keeps.
                    "capabilities": {"tools": {"_meta": {FILES: {"uri": SENTINEL}}}},
                    "_meta": {FILES: {"uri": SENTINEL}},
                }
            )
            await enabled(gw, peer)
            assert [(o.method, o.dropped_meta_count) for o in observations] == [
                ("server/discover", 2)
            ]
            assert (
                gw.manager._modern is not None
                and gw.manager._modern_partitions["local-owner"].descriptor is not None
            )
            no_sentinel(
                gw.manager._modern_partitions["local-owner"].descriptor.capabilities,
                caplog.text,
            )
            assert (await gw.invoke()).ok
        elif case == "drop_audit_candidate":
            # Drops during a build are the candidate's, even while another
            # entry's adapter is still installed.
            await enabled(gw, peer)
            peer.override["server/discover"] = answer_with(
                {
                    "resultType": "complete",
                    "supportedVersions": [REVISION],
                    "capabilities": {},
                    "_meta": {FILES: {"uri": SENTINEL}},
                }
            )
            gw.opt_in(peer.url, name="other")
            assert (await gw.refresh()).ok
            assert [(o.method, o.server_name) for o in observations] == [
                ("server/discover", "other")
            ]
        elif case == "resources_read_upstream":
            # Through the upstream resources/read handler, both spellings:
            # the listed URI and its server-qualified form. The modern origin
            # is known and online while its adapter is installed.
            from mcp.types import ReadResourceRequestParams

            from pmcp.resource_routing import qualify_resource_uri

            await enabled(gw, peer, ("resources/read",))
            for uri in ("mem://doc", qualify_resource_uri("peer", "mem://doc")):
                result = await gw.server._handle_read_resource(
                    None,  # type: ignore[arg-type]
                    ReadResourceRequestParams(uri=uri),
                )
                assert [c.text for c in result.contents] == ["doc-body"]
            assert len(peer.calls("resources/read")) == 2
            # Once the peer is removed the origin is neither known nor online.
            gw.opt_out()
            assert (await gw.refresh()).ok
            with pytest.raises(Exception) as caught:
                await gw.server._handle_read_resource(
                    None,  # type: ignore[arg-type]
                    ReadResourceRequestParams(
                        uri=qualify_resource_uri("peer", "mem://doc")
                    ),
                )
            assert "Unknown resource" in str(caught.value)
            assert len(peer.calls("resources/read")) == 2
        elif case in (
            "overflow_float",
            "invalid_utf8",
            "gzip",
            "non_200_result",
            "sse_truncated",
        ):
            import gzip as gzip_module

            body = {
                "overflow_float": lambda s: http(
                    200,
                    b'{"jsonrpc":"2.0","id":%d,"result":{"resultType":"complete",'
                    b'"content":[],"n":1e999}}' % s.body["id"],
                ),
                "invalid_utf8": lambda s: http(
                    200,
                    b'{"jsonrpc":"2.0","id":%d,"result":{"resultType":"complete",'
                    b'"content":[{"type":"text","text":"\xff\xfe"}]}}' % s.body["id"],
                ),
                "gzip": lambda s: http(
                    200,
                    gzip_module.compress(rpc(s.body, _complete())),
                    extra=(("Content-Encoding", "gzip"),),
                ),
                "non_200_result": lambda s: http(500, rpc(s.body, _complete())),
                "sse_truncated": lambda s: sse_head()
                + b"data: "
                + rpc(s.body, _complete())
                + b'\ndata: {"unfinished":',
            }[case]
            await enabled(gw, peer)
            peer.override["tools/call"] = body
            out = await gw.invoke()
            assert refusal(out) == "malformed_peer" and out.result is None
            # Fixed message only: no decoder or parser text.
            assert "Decode" not in json.dumps(out.errors)
            assert all(
                s.header("accept-encoding") == ["identity"] for s in peer.requests
            )
            del peer.override["tools/call"]
            assert (await gw.invoke()).ok
        elif case == "non_200_error":
            await enabled(gw, peer)

            def status_400(code: int) -> Responder:
                return lambda s: http(
                    400,
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": s.body["id"],
                            "error": {"code": code, "message": SENTINEL},
                        }
                    ).encode(),
                )

            # A relayable code keeps its code; a reserved one (-32020, the
            # header-mismatch code) is refused rather than relayed (M1b r1).
            peer.override["tools/call"] = status_400(-32050)
            out = await gw.invoke()
            assert not out.ok and "-32050" in " ".join(out.errors)
            no_sentinel(out.model_dump(mode="json"), caplog.text)
            peer.override["tools/call"] = status_400(-32020)
            assert refusal(await gw.invoke()) == "malformed_peer"
            del peer.override["tools/call"]
            assert (await gw.invoke()).ok
        elif case == "peer_error":
            await enabled(gw, peer)
            peer.override["tools/call"] = lambda s: http(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": s.body["id"],
                        "error": {"code": -32050, "message": SENTINEL},
                    }
                ).encode(),
            )
            out = await gw.invoke()
            assert not out.ok and "-32050" in " ".join(out.errors)
            no_sentinel(out.model_dump(mode="json"), caplog.text)
            del peer.override["tools/call"]
            assert (await gw.invoke()).ok


# --- test_request_lifecycle -----------------------------------------------


async def _two_concurrent(gw: Gateway, peer: Peer) -> tuple[asyncio.Event, list[int]]:
    release = asyncio.Event()
    ids: list[int] = []

    async def responder(seen: Seen) -> bytes:
        ids.append(seen.body["id"])
        if seen.body["params"]["arguments"].get("text") == "A":
            await release.wait()
        return _text_result(seen, seen.body["params"]["arguments"]["text"])

    peer.override["tools/call"] = responder
    return release, ids


LIFECYCLE = [
    "body_deadline",
    "control_deadline",
    "inactivity",
    "absolute",
    "unrelated_progress",
    "retained_cleanup",
    "cancel_no_writer",
    "cancel_with_writer",
    "cancel_retained_cleanup",
    "bounded_cleanup",
    "cancel_completed_child",
    "distinct_ids",
    "owner_context",
    "timeout_a",
    "disconnect_a",
    "b_survives",
    "late_response",
    "release_success",
    "release_refusal",
    "release_write",
    "release_timeout",
    "release_cancel",
    "no_legacy_cancel",
    "no_session_create",
    "no_session_delete",
    "no_resume",
    "overflow_fresh_call",
    "disable_withdraws",
    "disable_cancels_drains",
    "disable_clears_cache",
    "disable_refuses_new",
    "disable_keeps_custody",
    "redirects_discover",
    "redirects_listing",
    "redirects_call",
    "cookie_isolation",
    "session_id_isolation",
    "pool_isolation",
    "proxy_env",
    "shutdown_drains",
]


def _redirect_to(target: Peer) -> Responder:
    return lambda seen: http(307, b"", extra=(("Location", target.url),))


@pytest.mark.parametrize("case", LIFECYCLE, ids=LIFECYCLE)
async def test_request_lifecycle(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer, Peer() as target:
        gw = Gateway(tmp_path, monkeypatch)
        if case == "body_deadline":
            await _m1d_body_deadline(gw, peer)
            return
        if case in {
            "owner_context",
            "disconnect_a",
            "no_resume",
            "control_deadline",
            "inactivity",
            "absolute",
            "unrelated_progress",
            "retained_cleanup",
            "cancel_no_writer",
            "cancel_with_writer",
            "cancel_retained_cleanup",
            "bounded_cleanup",
            "cancel_completed_child",
        }:
            await _m1d_lifecycle(case, gw, peer, monkeypatch)
            return
        if case.startswith("redirects_"):
            method = {
                "discover": "server/discover",
                "listing": "tools/list",
                "call": "tools/call",
            }[case.split("_")[1]]
            if method != "tools/call":
                peer.override[method] = _redirect_to(target)
                gw.opt_in(peer.url)
                await not_applied(gw)
                assert gw.manager.get_tool("peer::echo") is None
                assert len(peer.calls(method)) == 1
                del peer.override[method]
                assert (await gw.refresh()).ok
            else:
                await enabled(gw, peer)
                peer.override[method] = _redirect_to(target)
                assert refusal(await gw.invoke()) == "redirect_refused"
                del peer.override[method]
            # The redirect target (a recording peer that would answer) was
            # never contacted.
            assert target.connections == 0 and target.requests == []
            assert (await gw.invoke()).ok
            return
        if case == "proxy_env":
            # No environment proxy and no .netrc: with every proxy variable
            # pointing at a recording proxy and a .netrc for the origin, the
            # peer is reached directly and carries no Basic credential.
            home = tmp_path / "home"
            home.mkdir()
            netrc = home / ".netrc"
            netrc.write_text("machine 127.0.0.1 login netrc-user password netrc-pass\n")
            netrc.chmod(0o600)
            monkeypatch.setenv("HOME", str(home))
            monkeypatch.setenv("NETRC", str(netrc))
            proxy = target.url.rsplit("/", 1)[0]
            for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
                monkeypatch.setenv(name, proxy)
                monkeypatch.setenv(name.lower(), proxy)
            monkeypatch.delenv("NO_PROXY", raising=False)
            monkeypatch.delenv("no_proxy", raising=False)
            await enabled(gw, peer)
            assert (await gw.invoke()).ok
            assert target.connections == 0
            assert all(s.header("authorization") == [] for s in peer.requests)
            return
        if case == "shutdown_drains":
            # Shutdown retires the peer first: a pending call ends refused or
            # cancelled, never with a success, and nothing new dispatches.
            await enabled(gw, peer)
            entered = asyncio.Event()
            release = asyncio.Event()

            async def slow(seen: Seen) -> bytes:
                entered.set()
                await release.wait()
                return _text_result(seen, "late")

            peer.override["tools/call"] = slow
            pending = asyncio.create_task(gw.invoke())
            await entered.wait()
            await asyncio.wait_for(gw.manager.disconnect_all(), 10)
            assert pending.done()
            release.set()
            with pytest.raises(asyncio.CancelledError):
                await pending
            assert gw.manager.get_tool("peer::echo") is None
            assert gw.manager.modern_server_name() is None
            assert gw.manager.get_pending_requests() == []
            calls = len(peer.calls("tools/call"))
            assert not (await gw.invoke()).ok
            assert len(peer.calls("tools/call")) == calls
            return
        await enabled(gw, peer)
        if case in (
            "distinct_ids",
            "b_survives",
            "owner_context",
            "timeout_a",
            "disconnect_a",
            "late_response",
            "release_timeout",
            "release_cancel",
        ):
            release, ids = await _two_concurrent(gw, peer)
            if case in ("timeout_a", "release_timeout", "late_response"):
                a = asyncio.create_task(
                    gw.invoke_raw(
                        {
                            "tool_id": "peer::echo",
                            "arguments": {"text": "A"},
                            "options": {"timeout_ms": 1000},
                        }
                    )
                )
            else:
                a = asyncio.create_task(gw.invoke(text="A"))
            while not ids:
                await asyncio.sleep(0.01)
            b = await gw.invoke(text="B")
            assert b.ok and "B" in json.dumps(b.result)
            assert len(set(ids)) == 2
            if case in ("disconnect_a", "release_cancel"):
                a.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await a
            elif case in ("timeout_a", "release_timeout", "late_response"):
                out = await a
                assert refusal(out) == "request_timeout"
            else:
                release.set()
                assert (await a).ok
            release.set()
            await asyncio.sleep(0.05)
            assert gw.manager.get_pending_requests() == []
            # No legacy cancel, no replay of A.
            assert peer.calls("notifications/cancelled") == []
            assert len(peer.calls("tools/call")) == 2
            return
        if case == "release_success":
            assert (await gw.invoke()).ok
        elif case == "release_refusal":
            peer.override["tools/call"] = answer_with({"resultType": "mystery"})
            assert refusal(await gw.invoke()) == "unsupported_result"
        elif case == "release_write":
            # The peer goes away: a pre-dispatch failure, typed unavailable.
            port = peer.port
            peer.server.close()
            await peer.server.wait_closed()
            assert refusal(await gw.invoke()) == "unavailable"
            assert port == peer.port
            assert gw.manager.get_pending_requests() == []
            return
        elif case in (
            "no_legacy_cancel",
            "no_session_create",
            "no_session_delete",
            "no_resume",
        ):
            assert (await gw.invoke()).ok
            methods = {s.body["method"] for s in peer.requests}
            assert methods == {"server/discover", "tools/list", "tools/call"}
            assert {s.method for s in peer.requests} == {"POST"}
            for seen in peer.requests:
                assert seen.header("mcp-session-id") == []
                assert seen.header("last-event-id") == []
        elif case == "overflow_fresh_call":
            gw.manager._modern_limits = SMALL
            gw.opt_in(peer.url + "?v=2")
            assert (await gw.refresh()).ok
            peer.override["tools/call"] = lambda s: _sse_event(s, 4000)
            assert refusal(await gw.invoke()) == "budget_exceeded"
            del peer.override["tools/call"]
            assert (await gw.invoke()).ok
            ids = [s.body["id"] for s in peer.calls("tools/call")]
            assert len(ids) == 2 and ids[0] != ids[1]
        elif case.startswith("disable_"):
            held = asyncio.Event()
            entered = asyncio.Event()

            async def slow(seen: Seen) -> bytes:
                entered.set()
                await held.wait()
                return _text_result(seen, "late")

            peer.override["tools/call"] = slow
            pending = asyncio.create_task(gw.invoke())
            await entered.wait()
            custody = gw.manager._tasks
            deletions: list[Any] = []
            monkeypatch.setattr(
                custody, "drop_server", lambda *a, **k: deletions.append(a)
            )
            gw.opt_out()
            unforced = await gw.refresh()
            assert not unforced.ok and unforced.pending_requests_refused == 1
            forced = await gw.refresh(force=True)
            assert forced.ok and forced.pending_requests_cancelled == 1
            with pytest.raises(asyncio.CancelledError):
                await pending
            held.set()
            assert gw.manager.modern_server_name() is None
            assert gw.manager.get_tool("peer::echo") is None
            assert gw.manager.get_pending_requests() == []
            assert deletions == []
            calls = len(peer.calls("tools/call"))
            out = await gw.invoke()
            assert not out.ok and len(peer.calls("tools/call")) == calls == 1
            # Re-enabling discovers afresh: nothing cached survived.
            discovers = len(peer.calls("server/discover"))
            del peer.override["tools/call"]
            await enabled(gw, peer)
            assert len(peer.calls("server/discover")) == discovers + 1
            assert (await gw.invoke()).ok
        elif case in ("cookie_isolation", "session_id_isolation", "pool_isolation"):
            peer.override["tools/call"] = lambda s: http(
                200,
                rpc(s.body, _complete()),
                extra=(("Set-Cookie", f"sid={SENTINEL}"), ("Mcp-Session-Id", SENTINEL)),
            )
            before = peer.connections
            assert (await gw.invoke()).ok
            assert (await gw.invoke()).ok
            calls = peer.calls("tools/call")
            assert calls[1].header("cookie") == []
            assert calls[1].header("mcp-session-id") == []
            # A fresh client and connection per request.
            assert peer.connections - before == 2


@pytest.mark.parametrize(
    "tail", [b"\r\r", b"\n\r", b"\r\n\r"], ids=["cr_cr", "lf_cr", "crlf_cr"]
)
async def test_decode_sse_lone_cr_blank_line_at_eof(tail: bytes) -> None:
    """An event terminated by a lone-CR blank line as the last byte of the
    stream is dispatched, not refused as truncated."""
    from pmcp.client.modern_adapter import decode_sse

    async def chunks() -> AsyncIterator[bytes]:
        yield b"data: a" + tail

    got = [
        item
        async for item in decode_sse(chunks(), event_bytes=1024, response_bytes=4096)
    ]
    assert got == [b"a"]


# --- test_refusal_order (M1b: the upstream wire) --------------------------
#
# Each case enters through the gateway's own low-level server, as a modern
# stdio client does (2026-07-28 envelope, no initialize), calls
# gateway.invoke on the opted-in peer's tool, and reads the JSON-RPC answer:
# -31004, the fixed message and only data.reason for an adapter refusal. The
# paired successful sibling runs on the same stream right after.

ENVELOPE = {
    META_VERSION: REVISION,
    META_INFO: {"name": "modern-test", "version": "1"},
    META_CAPS: {},
}


async def upstream(
    gw: Gateway,
    calls: list[tuple[str, dict[str, Any]]],
    envelope: dict[str, Any] | None = None,
) -> list[Any]:
    import anyio
    from mcp.shared.memory import create_client_server_memory_streams
    from mcp.shared.message import SessionMessage
    from mcp_types.jsonrpc import jsonrpc_message_adapter

    if gw.server._server is None:
        gw.server._create_server()
    low = gw.server._server
    replies: list[Any] = []
    async with create_client_server_memory_streams() as (client, served):
        read, write = client
        async with anyio.create_task_group() as group:
            group.start_soon(
                low.run, served[0], served[1], low.create_initialization_options()
            )
            for rid, (method, params) in enumerate(calls, start=1):
                message = jsonrpc_message_adapter.validate_python(
                    {
                        "jsonrpc": "2.0",
                        "id": rid,
                        "method": method,
                        "params": {**params, "_meta": dict(envelope or ENVELOPE)},
                    }
                )
                await write.send(SessionMessage(message))
                with anyio.fail_after(20):
                    while True:
                        received = await read.receive()
                        payload = received.message.model_dump(
                            by_alias=True, exclude_none=True
                        )
                        if payload.get("id") == rid:
                            replies.append(payload)
                            break
            group.cancel_scope.cancel()
    return replies


def invoke_call(
    tool: str = "echo", timeout_ms: int | None = None, **arguments: Any
) -> tuple[str, dict[str, Any]]:
    invoke: dict[str, Any] = {
        "tool_id": f"peer::{tool}",
        "arguments": arguments or {"text": "hi"},
    }
    if timeout_ms is not None:
        invoke["options"] = {"timeout_ms": timeout_ms}
    return ("tools/call", {"name": "gateway.invoke", "arguments": invoke})


def wire_refused(reply: dict[str, Any], reason: str) -> None:
    assert "result" not in reply, reply
    error = reply["error"]
    assert (error["code"], error["message"], error.get("data")) == (
        -31004,
        ADAPTER_MESSAGE,
        {"reason": reason},
    ), reply
    no_sentinel(reply)


def wire_ok(reply: dict[str, Any]) -> None:
    assert "result" in reply, reply
    output = json.loads(reply["result"]["content"][0]["text"])
    assert output["ok"] is True, output


def _peer_closes(seen: Seen) -> bytes:
    # The request was read; the connection closes with no answer.
    return b""


async def _order_stage5(
    gw: Gateway, peer: Peer, responder: Responder, reason: str, **call: Any
) -> None:
    await enabled(gw, peer)
    peer.override["tools/call"] = responder

    bad, good_call = invoke_call(**call), invoke_call()
    first = await upstream(gw, [bad])
    wire_refused(first[0], reason)
    del peer.override["tools/call"]
    second = await upstream(gw, [good_call])
    wire_ok(second[0])
    # Dispatched once each, never replayed.
    assert len(peer.calls("tools/call")) == 2


async def _maybe(responder: Responder, seen: Seen) -> Any:
    answer = responder(seen)
    if asyncio.iscoroutine(answer):
        answer = await answer
    return answer


async def _held(seen: Seen) -> bytes:
    await asyncio.sleep(5)
    return _text_result(seen, "late")


INCOMING_ORDER = [
    "raw_mirrors",
    "mirror_validation",
    "hidden_bad_mirror",
    "excluded_bad_mirror",
    "raw_before_decode",
    "audit_bad_mirror",
]

REFUSAL_ORDER = INCOMING_ORDER + [
    "raw_ingress",
    "auth",
    "ineligible_transport",
    "policy",
    "excluded",
    "admission_budget",
    "redirect",
    "malformed",
    "variant",
    "deadline",
    "uncertain",
    "unavailable",
    "peer_error",
    "cancel",
    # M1b part 2 (stdio-reachable rows)
    "method",
    "wire_version",
    "internal",
    "audit",
    "classified",
    "new_schema",
    "subscriptions",
    "resource_policy",
    "prompt_policy",
    # adjacent-stage collisions among those rows
    "audit_policy",
    "audit_route",
    "resource_route_policy",
    "prompt_policy_unavailable",
    # #544 r1
    "exclusion_tools_only",
    "exclusion_no_cross_route_oracle",
    "route_allowlist_resource_policy",
    "route_allowlist_prompt_policy",
    "route_allowlist_invoke_policy",
    "audit_resource",
    "audit_prompt",
    "internal_after_dispatch",
    "audit_malformed_args",
    # #544 r2
    "audit_coercible_args",
    "audit_uncorrelated",
    "internal_connection_error",
    "internal_timeout_error",
    # #545 (M1c-1)
    "bare_uri_no_oracle",
    "prompts_list_server_policy",
    "audit_integral_float",
    # #545 (M1c-2a)
    "reserved_uri_before_fetch",
    "catalog_search_server_filter",
    "all_hidden_ambiguous",
    "legacy_prompt_server_policy",
    "inflight_per_caller",
    "inflight_request_local",
    "initialize_instructions_shared",
]


@pytest.mark.parametrize("case", REFUSAL_ORDER, ids=REFUSAL_ORDER)
async def test_refusal_order(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    if case in INCOMING_ORDER:
        await _incoming_case(case, tmp_path, monkeypatch, caplog)
        return
    if case in ("raw_ingress", "auth"):
        # Stage 0/1 on the HTTP transport: the exact modern marker selects a
        # value-free 413 before authentication; without it authentication
        # comes first (tests/test_transport_http.py pins every variant).
        import pmcp.transport.http as http_mod
        from tests.test_transport_http import _make_app

        monkeypatch.setattr(http_mod, "_MAX_BODY_BYTES", 10)
        client = _make_app(auth_token="secret-token-7d2e")
        marker = [("MCP-Protocol-Version", REVISION)]
        if case == "raw_ingress":
            over = client.post("/mcp", content=b"x" * 11, headers=marker)
            assert (over.status_code, over.text) == (413, "Payload Too Large")
            at = client.post("/mcp", content=b"x" * 10, headers=marker)
            assert at.status_code == 401
        else:
            missing = client.post("/mcp", content=b"x" * 11)
            assert missing.status_code == 401
            wrong = client.post(
                "/mcp",
                content=b"x" * 11,
                headers=[("Authorization", "Bearer wrong"), *marker],
            )
            assert wrong.status_code == 413
            plain = client.post(
                "/mcp", content=b"x" * 11, headers=[("Authorization", "Bearer wrong")]
            )
            assert plain.status_code == 401 and "adapter" not in plain.text.lower()
        return
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        if case in PART2:
            await PART2[case](gw, peer, monkeypatch)
            no_sentinel(caplog.text)
            return
        if case == "ineligible_transport":
            # An HTTP-serving gateway: the opted-in entry is an unqualified
            # route, refused before any lookup and never contacted.
            gw.manager.set_modern_upstream_binding(None)
            await enabled(gw, peer)
            (reply,) = await upstream(gw, [invoke_call()])
            wire_refused(reply, "unqualified_route")
            assert peer.requests == []
            gw.manager.set_modern_upstream_binding("local_stdio")
            gw.opt_in(peer.url + "?v=2")
            assert (await gw.refresh()).ok
            wire_ok((await upstream(gw, [invoke_call()]))[0])
        elif case == "policy":
            await enabled(gw, peer)
            real = gw.server._policy_manager.is_tool_allowed
            monkeypatch.setattr(
                gw.server._policy_manager,
                "is_tool_allowed",
                lambda tool_id: tool_id != "peer::echo" and real(tool_id),
            )
            peer.tools.append({"name": "other", "inputSchema": {"type": "object"}})
            gw.opt_in(peer.url + "?v=2")
            assert (await gw.refresh()).ok
            denied, allowed = await upstream(
                gw, [invoke_call(), invoke_call("other", a="x")]
            )
            wire_refused(denied, "access_denied")
            wire_ok(allowed)
            assert [s.body["params"]["name"] for s in peer.calls("tools/call")] == [
                "other"
            ]
        elif case == "excluded":
            peer.tools = [
                {"name": "bad", "inputSchema": SCHEMAS["remote"][0]},
                ECHO,
            ]
            await enabled(gw, peer)
            bad, good = await upstream(gw, [invoke_call("bad", a="x"), invoke_call()])
            wire_refused(bad, "schema_unsupported")
            wire_ok(good)
            assert len(peer.calls("tools/call")) == 1
        elif case == "admission_budget":
            gw.manager._modern_limits = dataclasses.replace(SMALL, inflight=1)
            await enabled(gw, peer)
            entered, release = asyncio.Event(), asyncio.Event()

            async def held(seen: Seen) -> bytes:
                entered.set()
                await release.wait()
                return _text_result(seen, "held")

            peer.override["tools/call"] = held
            first = asyncio.create_task(gw.invoke())
            await entered.wait()
            (over,) = await upstream(gw, [invoke_call()])
            wire_refused(over, "budget_exceeded")
            assert len(peer.calls("tools/call")) == 1
            release.set()
            assert (await first).ok
        elif case == "redirect":
            await _order_stage5(
                gw,
                peer,
                lambda s: http(307, b"", extra=(("Location", "http://127.0.0.1:9/x"),)),
                "redirect_refused",
            )
        elif case == "malformed":
            await _order_stage5(
                gw,
                peer,
                answer_with({"resultType": "complete", "content": SENTINEL}),
                "malformed_peer",
            )
        elif case == "variant":
            await _order_stage5(
                gw,
                peer,
                answer_with({"resultType": "input_required", "inputRequests": {}}),
                "unsupported_result",
            )
        elif case == "deadline":
            await _order_stage5(gw, peer, _held, "request_timeout", timeout_ms=1000)
        elif case == "uncertain":
            await _order_stage5(gw, peer, _peer_closes, "outcome_uncertain")
        elif case == "unavailable":
            await enabled(gw, peer)
            gone = Peer()
            async with gone:
                dead_url = gone.url
            # The definition now points at a closed port: nothing dispatched.
            gw.manager._modern.config = dataclasses.replace(
                gw.manager._modern.config, endpoint=dead_url
            )
            (reply,) = await upstream(gw, [invoke_call()])
            wire_refused(reply, "unavailable")
            assert peer.calls("tools/call") == []
        elif case == "peer_error":
            # A valid downstream JSON-RPC error keeps its code under a fixed
            # message; no peer text survives.
            await enabled(gw, peer)
            peer.override["tools/call"] = lambda s: http(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": s.body["id"],
                        "error": {"code": -32050, "message": SENTINEL},
                    }
                ).encode(),
            )
            (reply,) = await upstream(gw, [invoke_call()])
            assert (reply["error"]["code"], reply["error"]["message"]) == (
                -32050,
                "Downstream request failed",
            )
            no_sentinel(reply, caplog.text)
            del peer.override["tools/call"]
            wire_ok((await upstream(gw, [invoke_call()]))[0])
        elif case == "cancel":
            # Caller cancellation with no usable writer: cleanup only. The
            # pending request is released, no legacy cancel is sent downstream,
            # nothing is replayed, and a fresh call succeeds.
            await enabled(gw, peer)
            entered, release = asyncio.Event(), asyncio.Event()

            async def held(seen: Seen) -> bytes:
                entered.set()
                await release.wait()
                return _text_result(seen, "late")

            peer.override["tools/call"] = held
            pending = asyncio.create_task(upstream(gw, [invoke_call()]))
            await entered.wait()
            pending.cancel()
            with pytest.raises(asyncio.CancelledError):
                await pending
            release.set()
            assert gw.manager.get_pending_requests() == []
            del peer.override["tools/call"]
            wire_ok((await upstream(gw, [invoke_call()]))[0])
            assert peer.calls("notifications/cancelled") == []
            assert len(peer.calls("tools/call")) == 2
        no_sentinel(caplog.text)


# --- #543 r1: server policy, stage-2 order, audit, peer codes, other routes


def deny_server(
    gw: Gateway, *, deny: tuple[str, ...] = (), allow: tuple[str, ...] = ()
) -> None:
    policy = gw.server._policy_manager._policy
    policy.servers.denylist[:] = list(deny)
    policy.servers.allowlist[:] = list(allow)


def deny_tool(gw: Gateway, tool_id: str) -> None:
    gw.server._policy_manager._policy.tools.denylist.append(tool_id)


async def _read_wire(gw: Gateway, uri: str) -> Any:
    """resources/read through the upstream handler: the result, or the
    MCPError's (code, message, data)."""
    from mcp.shared.exceptions import MCPError
    from mcp.types import ReadResourceRequestParams

    try:
        return await gw.server._handle_read_resource(
            None,  # type: ignore[arg-type]
            ReadResourceRequestParams(uri=uri),
        )
    except MCPError as error:
        return (error.error.code, error.error.message, error.error.data)


async def _prompt_wire(gw: Gateway, name: str) -> Any:
    from mcp.shared.exceptions import MCPError
    from mcp.types import GetPromptRequestParams

    try:
        return await gw.server._handle_get_prompt(
            None,  # type: ignore[arg-type]
            GetPromptRequestParams(name=name),
        )
    except MCPError as error:
        return (error.error.code, error.error.message, error.error.data)


R1 = [
    "server_deny_install",
    "server_allowlist_install",
    "server_deny_dispatch",
    "route_policy",
    "policy_excluded",
    "route_excluded",
    "hidden_excluded_vs_nonexistent",
    "audit_withheld",
    "audit_denied_status",
    "peer_reserved_code",
    "peer_error_data",
    "resources_wire",
    "prompts_wire",
    "peer_down_at_apply",
]


@pytest.mark.parametrize("case", R1, ids=R1)
async def test_refusal_order_r1(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        if case in ("server_deny_install", "server_allowlist_install"):
            # A server the policy denies is never installed: not applied,
            # never contacted, and its calls answer access_denied.
            if case == "server_deny_install":
                deny_server(gw, deny=("peer",))
            else:
                deny_server(gw, allow=("other",))
            gw.opt_in(peer.url)
            await not_applied(gw)
            assert peer.requests == []
            (reply,) = await upstream(gw, [invoke_call()])
            wire_refused(reply, "access_denied")
            # The sibling: allowed by name, installed and served.
            deny_server(
                gw, allow=("peer",) if case.endswith("allowlist_install") else ()
            )
            assert (await gw.refresh()).ok
            wire_ok((await upstream(gw, [invoke_call()]))[0])
        elif case == "server_deny_dispatch":
            # Policy changed after install: every route refuses before
            # dispatch.
            peer.tools = [ECHO]
            await enabled(gw, peer, ("tools/call", "resources/read", "prompts/get"))
            deny_server(gw, deny=("peer",))
            (reply,) = await upstream(gw, [invoke_call()])
            wire_refused(reply, "access_denied")
            assert await _prompt_wire(gw, "peer::greet") == (
                -31004,
                ADAPTER_MESSAGE,
                {"reason": "access_denied"},
            )
            # The modern origin's resource read answers the adapter refusal
            # too (M1b part 2; it was "Resource blocked by policy"), in its
            # qualified form; a bare URI answers like a nonexistent one.
            from pmcp.resource_routing import qualify_resource_uri

            with pytest.raises(ValueError, match="Unknown resource"):
                await _read_wire(gw, "mem://doc")
            assert await _read_wire(gw, qualify_resource_uri("peer", "mem://doc")) == (
                -31004,
                ADAPTER_MESSAGE,
                {"reason": "access_denied"},
            )
            assert peer.calls("tools/call") == []
            assert (
                peer.calls("prompts/get") == [] and peer.calls("resources/read") == []
            )
            deny_server(gw)
            wire_ok((await upstream(gw, [invoke_call()]))[0])
        elif case == "route_policy":
            # Route before policy: an unqualified route never reveals policy.
            gw.manager.set_modern_upstream_binding(None)
            await enabled(gw, peer)
            deny_tool(gw, "peer::echo")
            denied, allowed = await upstream(
                gw, [invoke_call(), invoke_call("other", a="x")]
            )
            wire_refused(denied, "unqualified_route")
            wire_refused(allowed, "unqualified_route")
            assert peer.requests == []
        elif case in ("policy_excluded", "route_excluded"):
            peer.tools = [{"name": "bad", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
            await enabled(gw, peer)
            if case == "policy_excluded":
                deny_tool(gw, "peer::bad")
                expected = "access_denied"
            else:
                gw.manager.set_modern_upstream_binding(None)
                expected = "unqualified_route"
            (reply,) = await upstream(gw, [invoke_call("bad", a="x")])
            wire_refused(reply, expected)
            assert peer.calls("tools/call") == []
        elif case == "hidden_excluded_vs_nonexistent":
            # A hidden excluded tool and a hidden name that does not exist
            # answer the same: no existence oracle.
            peer.tools = [{"name": "bad", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
            await enabled(gw, peer)
            deny_tool(gw, "peer::bad")
            deny_tool(gw, "peer::nothing")
            excluded, missing = await upstream(
                gw, [invoke_call("bad", a="x"), invoke_call("nothing", a="x")]
            )
            assert excluded["error"] == missing["error"]
            wire_refused(excluded, "access_denied")
        elif case in ("audit_withheld", "audit_denied_status"):
            from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError

            recorded: list[str] = []

            def record(**fields: Any) -> None:
                recorded.append(fields["terminal_status"])
                if case == "audit_withheld":
                    raise ScopedAdvisorAuditError("audit sink failed")

            monkeypatch.setattr(gw.server, "_record_scoped_invocation", record)
            peer.tools = [{"name": "bad", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
            await enabled(gw, peer)
            deny_tool(gw, "peer::echo")
            excluded, denied = await upstream(
                gw, [invoke_call("bad", a="x"), invoke_call()]
            )
            if case == "audit_withheld":
                # The record could not be written: the real reason is withheld.
                wire_refused(excluded, "unavailable")
                wire_refused(denied, "unavailable")
            else:
                wire_refused(excluded, "schema_unsupported")
                wire_refused(denied, "access_denied")
                assert recorded == ["failure", "denied"]
        elif case in ("peer_reserved_code", "peer_error_data"):
            await enabled(gw, peer)

            def error_with(code: int) -> Responder:
                return lambda s: http(
                    200,
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": s.body["id"],
                            "error": {
                                "code": code,
                                "message": SENTINEL,
                                "data": SENTINEL,
                            },
                        }
                    ).encode(),
                )

            if case == "peer_reserved_code":
                for code in (
                    -32603,
                    -32600,
                    -32700,
                    -31004,
                    -31001,
                    -32020,
                    -32022,
                    2**31,
                    -(2**31) - 1,
                ):
                    peer.override["tools/call"] = error_with(code)
                    (reply,) = await upstream(gw, [invoke_call()])
                    wire_refused(reply, "malformed_peer")
                peer.override["tools/call"] = error_with(-(2**31))
                (reply,) = await upstream(gw, [invoke_call()])
                assert reply["error"]["code"] == -(2**31)
            else:
                peer.override["tools/call"] = error_with(-32050)
                (reply,) = await upstream(gw, [invoke_call()])
                assert reply["error"] == {
                    "code": -32050,
                    "message": "Downstream request failed",
                }
                no_sentinel(reply, caplog.text)
        elif case == "resources_wire":
            await enabled(gw, peer, ("resources/read",))
            peer.override["resources/read"] = answer_with(
                {"resultType": "complete", "contents": SENTINEL}
            )
            assert await _read_wire(gw, "mem://doc") == (
                -31004,
                ADAPTER_MESSAGE,
                {"reason": "malformed_peer"},
            )
            peer.override["resources/read"] = lambda s: http(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": s.body["id"],
                        "error": {"code": -32050, "message": SENTINEL},
                    }
                ).encode(),
            )
            assert await _read_wire(gw, "mem://doc") == (
                -32050,
                "Downstream request failed",
                None,
            )
            del peer.override["resources/read"]
            result = await _read_wire(gw, "mem://doc")
            assert [c.text for c in result.contents] == ["doc-body"]
        elif case == "prompts_wire":
            await enabled(gw, peer, ("prompts/get",))
            peer.override["prompts/get"] = answer_with({"resultType": "input_required"})
            assert await _prompt_wire(gw, "peer::greet") == (
                -31004,
                ADAPTER_MESSAGE,
                {"reason": "unsupported_result"},
            )
            del peer.override["prompts/get"]
            result = await _prompt_wire(gw, "peer::greet")
            assert result.messages[0].content.text == "hi"
        elif case == "peer_down_at_apply":
            # The peer was down when the definition was applied: its calls
            # answer unavailable, not "Tool not found".
            peer.override["server/discover"] = _peer_closes
            gw.opt_in(peer.url)
            await not_applied(gw)
            (reply,) = await upstream(gw, [invoke_call()])
            wire_refused(reply, "unavailable")
            del peer.override["server/discover"]
            assert (await gw.refresh()).ok
            wire_ok((await upstream(gw, [invoke_call()]))[0])
        no_sentinel(caplog.text)


# --- test_refusal_order, M1b part 2 ---------------------------------------


def _wire_error(reply: dict[str, Any]) -> tuple[int, str, Any]:
    assert "result" not in reply, reply
    error = reply["error"]
    return error["code"], error["message"], error.get("data")


async def _p2_method(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # An unknown method is the base -32601, never an adapter reason, and
    # nothing reaches the peer.
    await enabled(gw, peer)
    before = len(peer.requests)
    unknown, good = await upstream(gw, [("tools/nope", {}), invoke_call()])
    assert _wire_error(unknown)[0] == -32601
    assert "Adapter" not in json.dumps(unknown)
    wire_ok(good)
    assert len(peer.requests) == before + 1


async def _p2_wire_version(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # An unsupported upstream revision is the base -32022 before any
    # dispatch; the same call at the supported revision succeeds.
    await enabled(gw, peer)
    (old,) = await upstream(
        gw, [invoke_call()], envelope={**ENVELOPE, META_VERSION: "2099-01-01"}
    )
    assert _wire_error(old)[0] == -32022
    assert peer.calls("tools/call") == []
    wire_ok((await upstream(gw, [invoke_call()]))[0])


async def _p2_internal(gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch) -> None:
    # A fault on the modern route is the value-free -32603: no cause, no data.
    await enabled(gw, peer)
    adapter = gw.manager._modern

    async def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(SENTINEL)

    with mp.context() as patch:
        patch.setattr(adapter, "call", broken)
        (reply,) = await upstream(gw, [invoke_call()])
    assert reply["error"] == {"code": -32603, "message": "Internal error"}
    no_sentinel(reply)
    wire_ok((await upstream(gw, [invoke_call()]))[0])


def _audit_down(gw: Gateway, mp: pytest.MonkeyPatch) -> None:
    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError

    def unavailable() -> None:
        raise ScopedAdvisorAuditError("audit sink unavailable")

    mp.setattr(gw.server, "_require_scoped_audit", unavailable)


async def _p2_audit(gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch) -> None:
    # Required audit unavailable: the modern call answers -31004
    # unavailable before dispatch; a gateway-only call keeps its own answer.
    await enabled(gw, peer)
    with mp.context() as patch:
        _audit_down(gw, patch)
        refused, local = await upstream(
            gw,
            [
                invoke_call(),
                ("tools/call", {"name": "gateway.health", "arguments": {}}),
            ],
        )
    wire_refused(refused, "unavailable")
    assert "result" in local
    assert peer.calls("tools/call") == []
    wire_ok((await upstream(gw, [invoke_call()]))[0])


async def _p2_audit_policy(gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch) -> None:
    # Audit unavailable and the tool denied: nothing is recorded, so nothing
    # is revealed -- the policy reason is withheld as unavailable too.
    await enabled(gw, peer)
    deny_tool(gw, "peer::echo")
    with mp.context() as patch:
        _audit_down(gw, patch)
        (reply,) = await upstream(gw, [invoke_call()])
    wire_refused(reply, "unavailable")
    (denied,) = await upstream(gw, [invoke_call()])
    wire_refused(denied, "access_denied")


async def _p2_audit_route(gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch) -> None:
    gw.manager.set_modern_upstream_binding(None)
    await enabled(gw, peer)
    with mp.context() as patch:
        _audit_down(gw, patch)
        (reply,) = await upstream(gw, [invoke_call()])
    wire_refused(reply, "unavailable")
    (route,) = await upstream(gw, [invoke_call()])
    wire_refused(route, "unqualified_route")
    assert peer.requests == []


async def _p2_classified(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # A classified resource refusal keeps its own contract on the modern
    # route (whole-response blob admission), not an adapter reason.
    from mcp.types import ReadResourceRequestParams

    from pmcp.resource_routing import ResourceReadRefused

    await enabled(gw, peer, ("resources/read",))
    peer.override["resources/read"] = answer_with(
        {
            "resultType": "complete",
            "contents": [{"uri": "mem://doc", "blob": "not base64!"}],
        }
    )
    with pytest.raises(ResourceReadRefused) as caught:
        await gw.server._handle_read_resource(
            None,  # type: ignore[arg-type]
            ReadResourceRequestParams(uri="mem://doc"),
        )
    assert caught.value.reason == "invalid_blob"
    del peer.override["resources/read"]
    result = await _read_wire(gw, "mem://doc")
    assert [c.text for c in result.contents] == ["doc-body"]


async def _p2_new_schema(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # A schema admitted before and rejected on the next listing: refused
    # schema_unsupported before dispatch; the sibling stays served.
    peer.tools = [{"name": "shift", "inputSchema": {"type": "object"}}, ECHO]
    await enabled(gw, peer)
    wire_ok((await upstream(gw, [invoke_call("shift", a="x")]))[0])
    peer.tools = [{"name": "shift", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
    gw.opt_in(peer.url + "?v=2")
    assert (await gw.refresh()).ok
    rejected, sibling = await upstream(gw, [invoke_call("shift", a="x"), invoke_call()])
    wire_refused(rejected, "schema_unsupported")
    wire_ok(sibling)
    assert [s.body["params"]["name"] for s in peer.calls("tools/call")] == [
        "shift",
        "echo",
    ]


async def _p2_subscriptions(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # The modern route claims no change propagation. A valid upstream listen
    # opens PMCP's own (P3B) stream -- acknowledged with real notifications
    # -- and never opens anything toward the peer.
    import anyio
    from mcp.shared.memory import create_client_server_memory_streams
    from mcp.shared.message import SessionMessage
    from mcp_types.jsonrpc import jsonrpc_message_adapter

    await enabled(gw, peer)
    before = list(peer.requests)
    if gw.server._server is None:
        gw.server._create_server()
    low = gw.server._server
    seen: list[dict[str, Any]] = []
    async with create_client_server_memory_streams() as (client, served):
        read, write = client
        async with anyio.create_task_group() as group:
            group.start_soon(
                low.run, served[0], served[1], low.create_initialization_options()
            )
            message = jsonrpc_message_adapter.validate_python(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "subscriptions/listen",
                    "params": {
                        "notifications": {"toolsListChanged": True},
                        "_meta": dict(ENVELOPE),
                    },
                }
            )
            await write.send(SessionMessage(message))
            with anyio.move_on_after(5):
                while True:
                    received = await read.receive()
                    payload = received.message.model_dump(
                        by_alias=True, exclude_none=True
                    )
                    seen.append(payload)
                    if (
                        payload.get("method")
                        == "notifications/subscriptions/acknowledged"
                    ):
                        break
            group.cancel_scope.cancel()
    methods = [m.get("method") for m in seen]
    assert "notifications/subscriptions/acknowledged" in methods, seen
    assert not any("error" in m for m in seen), seen
    assert peer.requests == before
    assert peer.calls("subscriptions/listen") == []
    assert gw.manager._modern.pending_count() == 0


async def _p2_resource_policy(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    # A modern origin's resource the policy denies: -31004 access_denied
    # (it was "Resource blocked by policy", an internal error on the wire).
    from pmcp.resource_routing import qualify_resource_uri

    await enabled(gw, peer, ("resources/read",))
    gw.server._policy_manager._policy.resources.denylist.append("peer::mem://doc")
    # The qualified form names the origin: access_denied. A bare URI answers
    # what a nonexistent one does (#545, M1c-1).
    assert await _read_wire(gw, qualify_resource_uri("peer", "mem://doc")) == (
        -31004,
        ADAPTER_MESSAGE,
        {"reason": "access_denied"},
    )
    with pytest.raises(ValueError, match="Unknown resource"):
        await _read_wire(gw, "mem://doc")
    assert peer.calls("resources/read") == []
    gw.server._policy_manager._policy.resources.denylist.clear()
    result = await _read_wire(gw, "mem://doc")
    assert [c.text for c in result.contents] == ["doc-body"]


async def _p2_unlisted_resource_deny(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # Another spelling of a denied resource is not listed, so the deny rule
    # refuses it before the read is sent (Consiliency/pmcp#522).
    from pmcp.resource_routing import qualify_resource_uri

    await enabled(gw, peer, ("resources/read",))
    denylist = gw.server._policy_manager._policy.resources.denylist
    denylist.append("peer::mem://secret")
    for spelling in ("mem://./secret", "mem://no-such-resource"):
        assert await _read_wire(gw, qualify_resource_uri("peer", spelling)) == (
            -31004,
            ADAPTER_MESSAGE,
            {"reason": "access_denied"},
        )
    assert peer.calls("resources/read") == []
    # What the peer lists still reads by its qualified URI.
    result = await _read_wire(gw, qualify_resource_uri("peer", "mem://doc"))
    assert [c.text for c in result.contents] == ["doc-body"]


async def _p2_prompt_policy(gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch) -> None:
    await enabled(gw, peer, ("prompts/get",))
    gw.server._policy_manager._policy.prompts.denylist.append("peer::greet")
    assert await _prompt_wire(gw, "peer::greet") == (
        -31004,
        ADAPTER_MESSAGE,
        {"reason": "access_denied"},
    )
    assert peer.calls("prompts/get") == []
    gw.server._policy_manager._policy.prompts.denylist.clear()
    result = await _prompt_wire(gw, "peer::greet")
    assert result.messages[0].content.text == "hi"


async def _p2_resource_route_policy(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # Route before policy on resources too: an unqualified route never
    # reveals the resource policy.
    from pmcp.resource_routing import qualify_resource_uri

    gw.manager.set_modern_upstream_binding(None)
    await enabled(gw, peer, ("resources/read",))
    gw.server._policy_manager._policy.resources.denylist.append("peer::mem://doc")
    uri = qualify_resource_uri("peer", "mem://doc")
    denied = await _read_wire(gw, uri)
    gw.server._policy_manager._policy.resources.denylist.clear()
    allowed = await _read_wire(gw, uri)
    assert (
        denied
        == allowed
        == (
            -31004,
            ADAPTER_MESSAGE,
            {"reason": "unqualified_route"},
        )
    )
    assert peer.requests == []


async def _p2_prompt_policy_unavailable(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # Policy before "installed": a denied prompt of a peer that could not be
    # installed answers access_denied; an allowed one answers unavailable.
    peer.override["server/discover"] = _peer_closes
    gw.opt_in(peer.url, ("prompts/get",))
    await not_applied(gw)
    gw.server._policy_manager._policy.prompts.denylist.append("peer::greet")
    assert (await _prompt_wire(gw, "peer::greet"))[2] == {"reason": "access_denied"}
    gw.server._policy_manager._policy.prompts.denylist.clear()
    assert (await _prompt_wire(gw, "peer::greet"))[2] == {"reason": "unavailable"}


PART2 = {
    "method": _p2_method,
    "wire_version": _p2_wire_version,
    "internal": _p2_internal,
    "audit": _p2_audit,
    "classified": _p2_classified,
    "new_schema": _p2_new_schema,
    "subscriptions": _p2_subscriptions,
    "resource_policy": _p2_resource_policy,
    "unlisted_resource_deny": _p2_unlisted_resource_deny,
    "prompt_policy": _p2_prompt_policy,
    "audit_policy": _p2_audit_policy,
    "audit_route": _p2_audit_route,
    "resource_route_policy": _p2_resource_route_policy,
    "prompt_policy_unavailable": _p2_prompt_policy_unavailable,
}


async def _r1_exclusion_tools_only(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # A tool named like a prompt and excluded at ingestion: the prompt of
    # that name is still served; the exclusion is the tool's alone.
    peer.tools = [{"name": "greet", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
    await enabled(gw, peer, ("tools/call", "prompts/get"))
    (tool,) = await upstream(gw, [invoke_call("greet", a="x")])
    wire_refused(tool, "schema_unsupported")
    result = await _prompt_wire(gw, "peer::greet")
    assert result.messages[0].content.text == "hi"


async def _r1_exclusion_no_cross_route_oracle(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # With the tool hidden by policy, its exclusion does not change what the
    # same-named prompt or resource answers: identical with and without it.
    async def answers(tools: list[dict[str, Any]]) -> tuple[Any, Any]:
        peer.tools = tools
        gw.opt_in(
            peer.url + f"?n={len(peer.requests)}",
            ("tools/call", "prompts/get", "resources/read"),
        )
        assert (await gw.refresh()).ok
        prompt = await _prompt_wire(gw, "peer::greet")
        resource = await _read_wire(gw, "mem://doc")
        return (
            [m.content.text for m in prompt.messages],
            [c.text for c in resource.contents],
        )

    deny_tool(gw, "peer::greet")
    deny_tool(gw, "peer::mem://doc")
    excluded = await answers(
        [
            {"name": "greet", "inputSchema": SCHEMAS["remote"][0]},
            {"name": "mem://doc", "inputSchema": SCHEMAS["remote"][0]},
            ECHO,
        ]
    )
    plain = await answers([ECHO])
    assert excluded == plain == (["hi"], ["doc-body"])


async def _r1_route_allowlist(
    gw: Gateway, peer: Peer, method: str, deny: Callable[[], None]
) -> None:
    from pmcp.resource_routing import qualify_resource_uri

    routes = {
        "resources/read": ("tools/call",),
        "prompts/get": ("tools/call",),
        "tools/call": ("prompts/get",),
    }[method]
    await enabled(gw, peer, routes)

    async def answer() -> Any:
        if method == "resources/read":
            return await _read_wire(gw, qualify_resource_uri("peer", "mem://doc"))
        if method == "prompts/get":
            return await _prompt_wire(gw, "peer::greet")
        (reply,) = await upstream(gw, [invoke_call()])
        error = reply["error"]
        return (error["code"], error["message"], error.get("data"))

    allowed = await answer()
    deny()
    denied = await answer()
    # Route first: the same unqualified_route whatever the policy says.
    assert (
        allowed
        == denied
        == (
            -31004,
            ADAPTER_MESSAGE,
            {"reason": "unqualified_route"},
        )
    )
    assert peer.calls(method) == []


async def _r1_audit_target(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch, kind: str
) -> None:
    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError

    await enabled(gw, peer, ("resources/read", "prompts/get"))
    with mp.context() as patch:
        _audit_down(gw, patch)
        if kind == "resource":
            modern = await _read_wire(gw, "mem://doc")
        else:
            modern = await _prompt_wire(gw, "peer::greet")
        assert modern == (-31004, ADAPTER_MESSAGE, {"reason": "unavailable"})
        # A legacy target keeps its own answer.
        with pytest.raises(ScopedAdvisorAuditError):
            await _prompt_wire(gw, "other::greet")
    assert peer.calls("resources/read") == [] and peer.calls("prompts/get") == []


async def _r1_internal_after_dispatch(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # A fault after dispatch (output processing) is the bare -32603.
    await enabled(gw, peer)

    def broken(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError(SENTINEL)

    with mp.context() as patch:
        patch.setattr(gw.server._policy_manager, "process_output", broken)
        (reply,) = await upstream(gw, [invoke_call()])
    assert reply["error"] == {"code": -32603, "message": "Internal error"}
    no_sentinel(reply)
    assert len(peer.calls("tools/call")) == 1
    wire_ok((await upstream(gw, [invoke_call()]))[0])


async def _r1_audit_malformed_args(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # Audit unavailable and malformed invoke arguments: the answer is the
    # same whichever entry the call names, so it discloses nothing.
    await enabled(gw, peer)

    def malformed(tool_id: str) -> tuple[str, dict[str, Any]]:
        return (
            "tools/call",
            {
                "name": "gateway.invoke",
                # Malformed for the invoke model (`meta` must be an object).
                "arguments": {"tool_id": tool_id, "arguments": {}, "meta": "x"},
            },
        )

    with mp.context() as patch:
        _audit_down(gw, patch)
        modern, legacy = await upstream(
            gw, [malformed("peer::echo"), malformed("other::echo")]
        )
    modern.pop("id")
    legacy.pop("id")
    assert modern == legacy
    assert peer.calls("tools/call") == []


PART2.update(
    {
        "exclusion_tools_only": _r1_exclusion_tools_only,
        "exclusion_no_cross_route_oracle": _r1_exclusion_no_cross_route_oracle,
        "route_allowlist_resource_policy": lambda gw, peer, mp: _r1_route_allowlist(
            gw,
            peer,
            "resources/read",
            lambda: gw.server._policy_manager._policy.resources.denylist.append(
                "peer::mem://doc"
            ),
        ),
        "route_allowlist_prompt_policy": lambda gw, peer, mp: _r1_route_allowlist(
            gw,
            peer,
            "prompts/get",
            lambda: gw.server._policy_manager._policy.prompts.denylist.append(
                "peer::greet"
            ),
        ),
        "route_allowlist_invoke_policy": lambda gw, peer, mp: _r1_route_allowlist(
            gw, peer, "tools/call", lambda: deny_tool(gw, "peer::echo")
        ),
        "audit_resource": lambda gw, peer, mp: _r1_audit_target(
            gw, peer, mp, "resource"
        ),
        "audit_prompt": lambda gw, peer, mp: _r1_audit_target(gw, peer, mp, "prompt"),
        "internal_after_dispatch": _r1_internal_after_dispatch,
        "audit_malformed_args": _r1_audit_malformed_args,
    }
)


#: Gate-invalid shapes a lax model would coerce (#544 r2).
COERCIBLE = {
    "timeout_str": {"options": {"timeout_ms": "5000"}},
    "redact_int": {"options": {"redact_secrets": 1}},
    "redact_str": {"options": {"redact_secrets": "false"}},
    "ttl_str": {"task": {"ttl": "10"}},
    "poll_bool": {"task": {"poll_interval": True}},
    "poll_str": {"task": {"poll_interval": "1.5"}},
}


async def _r2_audit_coercible_args(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # Audit unavailable: a call the allowed path would not dispatch (gate- or
    # strict-model-invalid, or gateway.invoke denied by gateway_tools) is
    # answered the same whichever entry it names.
    await enabled(gw, peer)

    def call(tool_id: str, extra: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        return (
            "tools/call",
            {
                "name": "gateway.invoke",
                "arguments": {"tool_id": tool_id, "arguments": {}, **extra},
            },
        )

    policy = gw.server._policy_manager
    real = policy.is_gateway_tool_allowed
    for invoke_allowed in (True, False):
        with mp.context() as patch:
            _audit_down(gw, patch)
            patch.setattr(
                policy,
                "is_gateway_tool_allowed",
                lambda name: (invoke_allowed or name != "gateway.invoke")
                and real(name),
            )
            for label, extra in COERCIBLE.items():
                modern, legacy = await upstream(
                    gw, [call("peer::echo", extra), call("other::echo", extra)]
                )
                modern.pop("id")
                legacy.pop("id")
                assert modern == legacy, (invoke_allowed, label, modern, legacy)
            if not invoke_allowed:
                # Even a well-formed call: the policy is not disclosed.
                modern, legacy = await upstream(
                    gw, [call("peer::echo", {}), call("other::echo", {})]
                )
                modern.pop("id")
                legacy.pop("id")
                assert modern == legacy
    assert peer.calls("tools/call") == []


async def _r2_audit_uncorrelated(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # Under the scoped-advisor audit an uncorrelated call never passes the
    # allowed path's checks: its answer does not depend on the entry named.
    from pmcp.scoped_advisor_audit import ScopedAdvisorAuditError

    class FailingAudit:
        def require_available(self) -> None:
            raise ScopedAdvisorAuditError("audit sink unavailable")

        def record_invocation(self, **_fields: Any) -> None:
            raise ScopedAdvisorAuditError("audit sink unavailable")

        def record_rejected_arguments(self, **_fields: Any) -> None:
            raise ScopedAdvisorAuditError("audit sink unavailable")

    await enabled(gw, peer)
    mp.setattr(gw.server, "_scoped_advisor_audit", FailingAudit())
    modern, legacy = await upstream(
        gw,
        [
            (
                "tools/call",
                {
                    "name": "gateway.invoke",
                    "arguments": {"tool_id": "peer::echo", "arguments": {}},
                },
            ),
            (
                "tools/call",
                {
                    "name": "gateway.invoke",
                    "arguments": {"tool_id": "other::echo", "arguments": {}},
                },
            ),
        ],
    )
    modern.pop("id")
    legacy.pop("id")
    assert modern == legacy
    assert peer.calls("tools/call") == []


async def _r2_internal_raised(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch, fault: BaseException
) -> None:
    # A connection or timeout error outside the adapter (here in output
    # processing, after dispatch) is a fault on the modern route: bare -32603.
    await enabled(gw, peer)

    def broken(*_a: Any, **_k: Any) -> Any:
        raise fault

    with mp.context() as patch:
        patch.setattr(gw.server._policy_manager, "process_output", broken)
        (reply,) = await upstream(gw, [invoke_call()])
    assert reply["error"] == {"code": -32603, "message": "Internal error"}
    no_sentinel(reply)
    assert len(peer.calls("tools/call")) == 1
    wire_ok((await upstream(gw, [invoke_call()]))[0])


PART2.update(
    {
        "audit_coercible_args": _r2_audit_coercible_args,
        "audit_uncorrelated": _r2_audit_uncorrelated,
        "internal_connection_error": lambda gw, peer, mp: _r2_internal_raised(
            gw, peer, mp, ConnectionError(SENTINEL)
        ),
        "internal_timeout_error": lambda gw, peer, mp: _r2_internal_raised(
            gw, peer, mp, TimeoutError(SENTINEL)
        ),
    }
)


async def _c1_bare_uri_no_oracle(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # A bare URI of a modern resource the policy hides answers exactly what a
    # nonexistent URI answers; only the qualified form names the origin and
    # gets access_denied.
    from pmcp.resource_routing import qualify_resource_uri

    await enabled(gw, peer, ("resources/read",))
    resources = gw.server._policy_manager._policy.resources
    for denied in (["peer::mem://doc"], ["*"]):
        resources.denylist[:] = denied
        answers = []
        for uri in ("mem://doc", "mem://none"):
            with pytest.raises(ValueError) as caught:
                await _read_wire(gw, uri)
            answers.append(str(caught.value).replace(uri, "<uri>"))
        assert answers[0] == answers[1] == "Unknown resource: <uri>"
        assert await _read_wire(gw, qualify_resource_uri("peer", "mem://doc")) == (
            -31004,
            ADAPTER_MESSAGE,
            {"reason": "access_denied"},
        )
        # While the scoped audit is unavailable the two still answer alike.
        with _mp.context() as patch:
            _audit_down(gw, patch)
            down = []
            for uri in ("mem://doc", "mem://none"):
                try:
                    down.append(repr(await _read_wire(gw, uri)).replace(uri, "<uri>"))
                except BaseException as error:  # noqa: BLE001 - compared below
                    down.append(f"{type(error).__name__}:{error}".replace(uri, "<uri>"))
            assert down[0] == down[1], down
    resources.denylist.clear()
    result = await _read_wire(gw, "mem://doc")
    assert [c.text for c in result.contents] == ["doc-body"]
    assert len(peer.calls("resources/read")) == 1


async def _c1_prompts_list_server_policy(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # prompts/list applies the server-level policy, as resources/list does.
    await enabled(gw, peer, ("prompts/get",))

    async def listed() -> list[str]:
        result = await gw.server._handle_list_prompts(None, None)  # type: ignore[arg-type]
        return [p.name for p in result.prompts]

    assert "peer::greet" in await listed()
    deny_server(gw, deny=("peer",))
    assert "peer::greet" not in await listed()
    deny_server(gw)
    assert "peer::greet" in await listed()


async def _c1_audit_integral_float(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # An integral float the gate and the allowed path accept (5000.0 for an
    # integer) is a modern call like 5000 is: audit unavailable answers the
    # modern refusal for the modern entry, the legacy answer for another.
    await enabled(gw, peer)

    def call(tool_id: str, timeout: Any) -> tuple[str, dict[str, Any]]:
        return (
            "tools/call",
            {
                "name": "gateway.invoke",
                "arguments": {
                    "tool_id": tool_id,
                    "arguments": {},
                    "options": {"timeout_ms": timeout},
                },
            },
        )

    with mp.context() as patch:
        _audit_down(gw, patch)
        integral, whole, other = await upstream(
            gw,
            [
                call("peer::echo", 5000.0),
                call("peer::echo", 5000),
                call("other::echo", 5000.0),
            ],
        )
    wire_refused(integral, "unavailable")
    wire_refused(whole, "unavailable")
    assert "error" not in other or other["error"].get("code") != -31004
    assert peer.calls("tools/call") == []


PART2.update(
    {
        "bare_uri_no_oracle": _c1_bare_uri_no_oracle,
        "prompts_list_server_policy": _c1_prompts_list_server_policy,
        "audit_integral_float": _c1_audit_integral_float,
    }
)
# --- test_cache (M1c-1b: per-caller partitions) ---------------------------
#
# The modern catalog lives in partitions keyed by the verified caller, the
# effective definition, its revision and the policy generation. Callers are
# made the way production makes them: a token's verified claims become the
# SDK user (``principal_from_claims``) and the request's user selects the
# partition (``principal_of``); over stdio the caller is the process owner.


class _Request:
    def __init__(self, scope: dict[str, Any]) -> None:
        self.scope = scope


class _Ctx:
    """A request context as a handler sees it: the HTTP request (or None
    over stdio) and the client's own claims, which select nothing."""

    def __init__(
        self,
        user: Any = None,
        *,
        http: bool = True,
        host: str = "gateway.invalid",
        client: tuple[str, int] = ("192.0.2.1", 4000),
        requestor: str = "",
        client_info: str = "",
        auth_mode: str | None = None,
    ) -> None:
        # The transport records the authentication each request passed: a
        # verified token is resource-server; a request without one is, by
        # default here, a shared-secret request (request-local).
        if auth_mode is None:
            auth_mode = "resource-server" if user is not None else "shared-secret"
        scope: dict[str, Any] = {
            "pmcp.auth_mode": auth_mode,
            "type": "http",
            "headers": [
                (b"host", host.encode()),
                (b"x-forwarded-for", client[0].encode()),
                (b"x-pmcp-requestor", requestor.encode()),
            ],
            "client": client,
        }
        if user is not None:
            # As the transport binds a verified token.
            from pmcp.transport.principal import attach_principal

            attach_principal(scope, user)
        self.request = _Request(scope) if http else None
        self.client_info = {"name": client_info or "client", "version": "1"}


def _user(
    issuer: str = "https://issuer.invalid", claim: str = "sub", value: str = "alice"
) -> Any:
    from pmcp.auth import ResourceServerTokenClaims
    from pmcp.transport.principal import principal_from_claims

    claims = ResourceServerTokenClaims(
        issuer=issuer,
        subject=value if claim == "sub" else None,
        audience=["pmcp"],
        scopes=[],
        claims={claim: value},
    )
    return principal_from_claims(claims, claim_name=claim)


async def _as(principal: Any, work: Any) -> Any:
    from pmcp.client.modern_partitions import bound_principal

    with bound_principal(principal):
        return await work()


def _principal(ctx: _Ctx) -> Any:
    from pmcp.client.modern_partitions import principal_of

    return principal_of(ctx)


async def _listed(gw: Gateway, principal: Any) -> list[str]:
    async def search() -> list[str]:
        await gw.tools._ensure_modern()
        return sorted(
            t.tool_id for t in gw.manager.get_all_tools() if t.server_name == "peer"
        )

    return await _as(principal, search)


def _fetches(peer: Peer) -> int:
    return len(peer.calls("tools/list"))


async def _cache_identity_part(gw: Gateway, peer: Peer, users: list[Any]) -> None:
    # Each distinct verified identity gets its own partition: its own fetch,
    # and a later catalog change reaches it without reaching the others.
    await enabled(gw, peer)
    base = _fetches(peer)
    principals = [_principal(_Ctx(user)) for user in users]
    assert len(set(principals)) == len(principals)
    first = await _listed(gw, principals[0])
    assert first == ["peer::echo"] and _fetches(peer) == base + 1
    peer.tools = [ECHO, {"name": "later", "inputSchema": {"type": "object"}}]
    for index, principal in enumerate(principals[1:], start=1):
        assert await _listed(gw, principal) == ["peer::echo", "peer::later"]
        assert _fetches(peer) == base + 1 + index
    # The first caller's partition is its own, still fresh: not reused, not
    # refetched.
    assert await _listed(gw, principals[0]) == first
    assert _fetches(peer) == base + len(principals)


async def _c_issuer(gw: Gateway, peer: Peer, _mp: Any) -> None:
    await _cache_identity_part(
        gw, peer, [_user(issuer="https://a.invalid"), _user(issuer="https://b.invalid")]
    )


async def _c_claim_name(gw: Gateway, peer: Peer, _mp: Any) -> None:
    await _cache_identity_part(gw, peer, [_user(claim="sub"), _user(claim="oid")])


async def _c_original_value(gw: Gateway, peer: Peer, _mp: Any) -> None:
    await _cache_identity_part(gw, peer, [_user(value="alice"), _user(value="bob")])


async def _c_normalization(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Values a normaliser would merge stay distinct callers.
    await _cache_identity_part(
        gw,
        peer,
        [
            _user(value="alice"),
            _user(value="Alice"),
            _user(value="alice "),
            _user(value="café"),
            _user(value="café"),
        ],
    )


async def _c_spoof(gw: Gateway, peer: Peer, field: str) -> None:
    # What a caller controls besides its token selects nothing: the same
    # verified user with spoofed metadata is the same caller, and another
    # user sending the first user's metadata is another caller.
    spoof = {
        "host": {"host": "victim.invalid"},
        "ip": {"client": ("203.0.113.9", 1)},
        "requestor": {"requestor": "victim"},
        "clientinfo": {"client_info": "victim-client"},
    }[field]
    alice, mallory = _user(value="alice"), _user(value="mallory")
    assert _principal(_Ctx(alice)) == _principal(_Ctx(alice, **spoof))
    assert _principal(_Ctx(mallory, **spoof)) != _principal(_Ctx(alice, **spoof))
    # No verified user: a partition of the request's own, never another's.
    assert _principal(_Ctx(None, **spoof)) != _principal(_Ctx(alice))
    await enabled(gw, peer)
    base = _fetches(peer)
    await _listed(gw, _principal(_Ctx(alice)))
    peer.tools = [ECHO, {"name": "later", "inputSchema": {"type": "object"}}]
    assert await _listed(gw, _principal(_Ctx(mallory, **spoof))) == [
        "peer::echo",
        "peer::later",
    ]
    assert await _listed(gw, _principal(_Ctx(alice, **spoof))) == ["peer::echo"]
    assert _fetches(peer) == base + 2


async def _c_origin(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A new effective definition (another endpoint) ends every partition.
    await enabled(gw, peer)
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    base = _fetches(peer)
    gw.opt_in(peer.url + "?v=2")
    assert (await gw.refresh()).ok
    assert gw.manager._modern_partitions.keys() <= {"local-owner"}
    await _listed(gw, alice)
    assert _fetches(peer) == base + 2  # the owner's install, then alice's


async def _c_revision(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # The revision is part of every partition's generation.
    await enabled(gw, peer)
    partition = gw.manager._modern_partitions["local-owner"]
    config = gw.manager._modern.config
    assert partition.generation[:2] == (config.definition_id, config.revision)


async def _c_policy_generation(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A policy change makes every partition stale: refetched on access.
    await enabled(gw, peer)
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    base = _fetches(peer)
    await _listed(gw, alice)
    assert _fetches(peer) == base
    gw.server._policy_manager._policy.tools.denylist.append("unrelated::tool")
    await _listed(gw, alice)
    assert _fetches(peer) == base + 1


async def _c_disconnect(gw: Gateway, peer: Peer, _mp: Any) -> None:
    await enabled(gw, peer)
    await _listed(gw, _principal(_Ctx(_user())))
    assert len(gw.manager._modern_partitions) == 2
    await gw.manager.disconnect_all()
    assert gw.manager._modern_partitions == {}


async def _c_invalidate(gw: Gateway, peer: Peer, _mp: Any) -> None:
    await enabled(gw, peer)
    await _listed(gw, _principal(_Ctx(_user())))
    gw.opt_out()
    assert (await gw.refresh()).ok
    assert gw.manager._modern_partitions == {}


async def _ttl_peer(peer: Peer, ttl: int) -> None:
    peer.override["tools/list"] = lambda seen: http(
        200,
        rpc(seen.body, {"resultType": "complete", "tools": peer.tools, "ttlMs": ttl}),
    )


async def _c_expired(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Past the peer's declared freshness the partition is refetched on
    # access; before it, never.
    await _ttl_peer(peer, 300)
    await enabled(gw, peer)
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    base = _fetches(peer)
    await _listed(gw, alice)
    assert _fetches(peer) == base
    await asyncio.sleep(0.35)
    await _listed(gw, alice)
    assert _fetches(peer) == base + 1


async def _c_stale_failure(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A stale partition whose refetch fails serves nothing, never the stale
    # entries: the call refuses unavailable.
    await _ttl_peer(peer, 100)
    await enabled(gw, peer)
    await asyncio.sleep(0.15)
    peer.override["tools/list"] = answer_with({"resultType": "mystery"})
    assert await _listed(gw, "local-owner") == []
    (reply,) = await upstream(gw, [invoke_call()])
    wire_refused(reply, "unavailable")
    assert peer.calls("tools/call") == []


async def _c_zero_polls(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Nothing refetches on a timer: past the freshness, with no access, the
    # peer sees nothing.
    await _ttl_peer(peer, 50)
    await enabled(gw, peer)
    before = len(peer.requests)
    await asyncio.sleep(0.2)
    assert len(peer.requests) == before


async def _c_listing_refused(gw: Gateway, peer: Peer, kind: str) -> None:
    # A caller's partition is published whole or not at all.
    await enabled(gw, peer)
    if kind == "repeated_cursor":
        peer.list_pages["tools/list"] = [([ECHO], "c-0"), ([ECHO], "c-0")]
    else:
        peer.override["tools/list"] = _peer_closes
    alice = _principal(_Ctx(_user()))
    assert await _listed(gw, alice) == []
    assert alice not in gw.manager._modern_partitions


async def _c_eviction(gw: Gateway, peer: Peer, mp: Any) -> None:
    # At the partition bound only the least recently used cache entry goes;
    # task custody is never touched.
    deleted: list[Any] = []
    mp.setattr(gw.manager._tasks, "drop_server", lambda *a, **k: deleted.append(a))
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, catalog_entries=3
    )
    await enabled(gw, peer)
    users = [_principal(_Ctx(_user(value=name))) for name in ("a", "b", "c")]
    for principal in users:
        await _listed(gw, principal)
    assert list(gw.manager._modern_partitions) == users
    assert "local-owner" not in gw.manager._modern_partitions
    base = _fetches(peer)
    await _listed(gw, users[-1])
    assert _fetches(peer) == base
    assert deleted == []


async def _c_local_restart(gw: Gateway, peer: Peer, mp: Any) -> None:
    # The stdio owner's partition is the process's: a new process (a new
    # manager) starts with none.
    await enabled(gw, peer)
    assert "local-owner" in gw.manager._modern_partitions
    restart = gw.project.parent / "restart"
    restart.mkdir()
    other = Gateway(restart, mp)
    assert other.manager._modern_partitions == {}


async def _c_tighter_ceiling(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # An existing tighter ceiling (tools per server) wins over the adapter's.
    peer.tools = [
        {"name": f"t{i}", "inputSchema": {"type": "object"}} for i in range(5)
    ]
    gw.manager._max_tools_per_server = 2
    await enabled(gw, peer)
    assert len(await _listed(gw, "local-owner")) == 2


async def _c_request_local(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A request with no verified caller (shared secret, unauthenticated
    # loopback) fetches a partition of its own, which dies with the request
    # -- through the registered handler, as production runs it.
    from mcp.types import PaginatedRequestParams

    await enabled(gw, peer, ("tools/call", "prompts/get"))
    if gw.server._server is None:
        gw.server._create_server()
    handler = gw.server._server.get_request_handler("prompts/list")
    base = len(peer.calls("prompts/list"))
    for _ in range(2):
        result = await handler.handler(_Ctx(None), PaginatedRequestParams())
        assert "peer::greet" in [p.name for p in result.prompts]
    assert len(peer.calls("prompts/list")) == base + 2
    assert set(gw.manager._modern_partitions) == {"local-owner"}


async def _c_verified_handler(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Through the registered handler a verified caller keeps its partition
    # across requests (one fetch), and another caller gets its own.
    from mcp.types import PaginatedRequestParams

    await enabled(gw, peer, ("tools/call", "prompts/get"))
    if gw.server._server is None:
        gw.server._create_server()
    handler = gw.server._server.get_request_handler("prompts/list")
    base = len(peer.calls("prompts/list"))
    for user in (_user(value="alice"), _user(value="alice"), _user(value="bob")):
        await handler.handler(_Ctx(user), PaginatedRequestParams())
    assert len(peer.calls("prompts/list")) == base + 2


async def _c_definition(gw: Gateway, peer: Peer) -> None:
    # Same origin and endpoint, another definition (its route allowlist):
    # every partition ends; the caller refetches under the new definition.
    await enabled(gw, peer)
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    before = gw.manager._modern_partitions[alice].generation
    base = _fetches(peer)
    gw.opt_in(peer.url, ("tools/call", "prompts/get"))
    assert (await gw.refresh()).ok
    assert alice not in gw.manager._modern_partitions
    await _listed(gw, alice)
    assert gw.manager._modern_partitions[alice].generation[0] != before[0]
    assert _fetches(peer) == base + 2


async def _c_revision_stale(gw: Gateway, peer: Peer) -> None:
    # The revision is a part of every partition's key: a partition built
    # under another revision is stale on access and refetched.
    await enabled(gw, peer)
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    base = _fetches(peer)
    adapter = gw.manager._modern
    adapter.config = dataclasses.replace(adapter.config, revision="2026-07-29")
    await _listed(gw, alice)
    assert _fetches(peer) == base + 1
    assert gw.manager._modern_partitions[alice].generation[1] == "2026-07-29"


async def _c_ttl_zero(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A peer declaring ttlMs 0 stays usable: what a request fetched serves
    # that whole request; nothing is kept for the next, which refetches.
    await _ttl_peer(peer, 0)
    await enabled(gw, peer)
    assert gw.manager._modern_partitions == {}
    base = _fetches(peer)
    wire_ok((await upstream(gw, [invoke_call()]))[0])
    (search,) = await upstream(
        gw,
        [
            (
                "tools/call",
                {"name": "gateway.catalog_search", "arguments": {"query": "echo"}},
            )
        ],
    )
    assert "peer::echo" in json.dumps(search)
    assert _fetches(peer) == base + 2
    assert gw.manager._modern_partitions == {}


async def _c_ttl_anchor(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Freshness runs from each page's receipt, the earliest winning: a slow
    # second page never widens the first page's window.
    async def pages(seen: Seen) -> bytes:
        cursor = seen.body["params"].get("cursor")
        if cursor is None:
            result = {
                "resultType": "complete",
                "tools": [ECHO],
                "nextCursor": "c-1",
                "ttlMs": 300,
            }
        else:
            await asyncio.sleep(0.25)
            result = {"resultType": "complete", "tools": []}
        return http(200, rpc(seen.body, result))

    peer.override["tools/list"] = pages
    await enabled(gw, peer)
    base = _fetches(peer)
    await asyncio.sleep(0.1)
    await _listed(gw, "local-owner")
    assert _fetches(peer) > base


async def _c_concurrent_builds(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Two callers' builds share no state: A (with a TTL, held after its first
    # page) and B (no TTL, run to the end meanwhile) keep their own expiry
    # and their own descriptors.
    await enabled(gw, peer)
    held, entered = asyncio.Event(), asyncio.Event()
    calls = {"n": 0}

    async def listing(seen: Seen) -> bytes:
        calls["n"] += 1
        cursor = seen.body["params"].get("cursor")
        if calls["n"] == 1:
            result = {
                "resultType": "complete",
                "tools": [ECHO],
                "nextCursor": "a-1",
                "ttlMs": 60000,
            }
        elif cursor == "a-1":
            entered.set()
            await held.wait()
            result = {"resultType": "complete", "tools": []}
        else:
            result = {"resultType": "complete", "tools": [ECHO]}
        return http(200, rpc(seen.body, result))

    peer.override["tools/list"] = listing
    alice = _principal(_Ctx(_user(value="alice")))
    bob = _principal(_Ctx(_user(value="bob")))
    first = asyncio.create_task(_listed(gw, alice))
    await entered.wait()
    await _listed(gw, bob)
    held.set()
    await first
    parts = gw.manager._modern_partitions
    assert parts[alice].expires_at is not None
    assert parts[bob].expires_at is None
    assert parts[alice].descriptor is not parts[bob].descriptor


async def _c_policy_during_fetch(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # The generation is captured before the fetch: a policy change during it
    # is not published under the old policy; the caller refetches.
    await enabled(gw, peer)
    held, entered = asyncio.Event(), asyncio.Event()

    async def slow(seen: Seen) -> bytes:
        if not held.is_set():
            entered.set()
            await held.wait()
        return peer._default(seen)

    peer.override["tools/list"] = slow
    alice = _principal(_Ctx(_user()))
    base = _fetches(peer)
    task = asyncio.create_task(_listed(gw, alice))
    await entered.wait()
    gw.server._policy_manager._policy.tools.denylist.append("unrelated::tool")
    held.set()
    await task
    assert _fetches(peer) == base + 2
    generation = gw.manager._modern_partitions[alice].generation
    assert generation[2] == gw.server._policy_manager.policy_digest


async def _c_deny_before_fetch(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A call the route or policy refuses sends nothing to the peer, even
    # when the caller has no partition yet (ttlMs 0: none is kept).
    from pmcp.resource_routing import qualify_resource_uri

    await _ttl_peer(peer, 0)
    await enabled(gw, peer, ("tools/call", "resources/read", "prompts/get"))
    deny_tool(gw, "peer::echo")
    policy = gw.server._policy_manager._policy
    policy.prompts.denylist.append("peer::greet")
    policy.resources.denylist.append("peer::mem://doc")
    before = len(peer.requests)
    (reply,) = await upstream(gw, [invoke_call()])
    wire_refused(reply, "access_denied")
    assert (await _prompt_wire(gw, "peer::greet"))[2] == {"reason": "access_denied"}
    assert (await _read_wire(gw, qualify_resource_uri("peer", "mem://doc")))[2] == {
        "reason": "access_denied"
    }
    assert len(peer.requests) == before


async def _c_request_local_no_evict(gw: Gateway, peer: Peer, mp: Any) -> None:
    # Unverified requests never enter the shared store: they cannot evict a
    # verified caller's partition, and two overlapping ones each get their own.
    from mcp.types import PaginatedRequestParams

    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, catalog_entries=2
    )
    await enabled(gw, peer, ("tools/call", "prompts/get"))
    alice = _principal(_Ctx(_user()))
    await _listed(gw, alice)
    if gw.server._server is None:
        gw.server._create_server()
    handler = gw.server._server.get_request_handler("prompts/list")
    held, entered = asyncio.Event(), asyncio.Event()
    count = {"n": 0}

    async def slow(seen: Seen) -> bytes:
        count["n"] += 1
        if count["n"] == 1:
            entered.set()
            await held.wait()
        return peer._default(seen)

    peer.override["prompts/list"] = slow
    base = len(peer.calls("prompts/list"))
    first = asyncio.create_task(handler.handler(_Ctx(None), PaginatedRequestParams()))
    # Bounded waits: a regression fails by assertion, never by a long hang.
    await asyncio.wait_for(entered.wait(), 5)
    second = await asyncio.wait_for(
        handler.handler(_Ctx(None), PaginatedRequestParams()), 5
    )
    held.set()
    results = [await asyncio.wait_for(first, 5), second]
    assert all("peer::greet" in [p.name for p in r.prompts] for r in results)
    assert len(peer.calls("prompts/list")) == base + 2
    assert set(gw.manager._modern_partitions) == {"local-owner", alice}
    assert gw.manager._modern_partition_locks == {}


async def _c_lock_reclaim(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Locks are reclaimed once nothing holds or waits for them: after
    # successful, failed and evicted fetches the registry is empty.
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, catalog_entries=2
    )
    await enabled(gw, peer)
    for name in ("a", "b", "c", "d"):
        await _listed(gw, _principal(_Ctx(_user(value=name))))
    peer.override["tools/list"] = _peer_closes
    await _listed(gw, _principal(_Ctx(_user(value="e"))))
    assert gw.manager._modern_partition_locks == {}
    assert len(gw.manager._modern_partitions) == 2


async def _c_byte_bound_total(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # The byte bound is one partition's total across every listing (and its
    # descriptor): each listing under the cap, together over it, refuses the
    # partition, and no other caller's partition is evicted to make room.
    await enabled(gw, peer, ("tools/call", "prompts/get"))
    alice = _principal(_Ctx(_user(value="alice")))
    await _listed(gw, alice)
    size = gw.manager._modern_partitions[alice].size_bytes
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, catalog_bytes=size + 40
    )
    gw.manager._modern.limits = gw.manager._modern_limits
    peer.prompts_padding = "p" * 60
    peer.override["prompts/list"] = lambda seen: http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "prompts": [{"name": "greet", "description": peer.prompts_padding}],
            },
        ),
    )
    bob = _principal(_Ctx(_user(value="bob")))
    assert await _listed(gw, bob) == []
    assert bob not in gw.manager._modern_partitions
    assert alice in gw.manager._modern_partitions


async def _c_owner_only_stdio(gw: Gateway, peer: Peer, mp: Any) -> None:
    # The process owner exists only on the stdio binding: a request with no
    # HTTP request object on another binding has no standing at all
    # (Unauthenticated, fail closed -- #549 r1 ruling 2).
    from mcp.types import PaginatedRequestParams

    from pmcp.client.modern_partitions import (
        OWNER,
        Unauthenticated,
        current_principal,
    )

    await enabled(gw, peer, ("tools/call", "prompts/get"))
    seen: list[Any] = []
    real = gw.manager.ensure_modern_partition

    async def record(method: str | None = None) -> bool:
        seen.append(current_principal())
        return await real(method)

    mp.setattr(gw.manager, "ensure_modern_partition", record)
    if gw.server._server is None:
        gw.server._create_server()
    handler = gw.server._server.get_request_handler("prompts/list")
    await handler.handler(_Ctx(None, http=False), PaginatedRequestParams())
    gw.manager.set_modern_upstream_binding(None)
    await handler.handler(_Ctx(None, http=False), PaginatedRequestParams())
    assert seen[0] == OWNER
    assert len(seen) == 2 and isinstance(seen[1], Unauthenticated)


async def _c_audit_before_listing(gw: Gateway, peer: Peer, mp: Any) -> None:
    # The audit comes first on the listings too: while it is unavailable a
    # listing sends nothing to the peer (ttlMs 0, so nothing is cached).
    from mcp.types import PaginatedRequestParams

    await _ttl_peer(peer, 0)
    await enabled(gw, peer, ("tools/call", "resources/read", "prompts/get"))
    before = len(peer.requests)
    with mp.context() as patch:
        _audit_down(gw, patch)
        for call in (gw.server._handle_list_resources, gw.server._handle_list_prompts):
            with pytest.raises(Exception):
                await call(None, PaginatedRequestParams())  # type: ignore[arg-type]
    assert len(peer.requests) == before


async def _c_fetch_only_modern_targets(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # Only a target of the modern entry reaches the peer: a legacy prompt, a
    # qualified URI of another origin and the gateway's own guidance resource
    # send nothing, allowed or denied.
    from pmcp.resource_routing import qualify_resource_uri
    from pmcp.server import GUIDANCE_RESOURCE_URI

    await _ttl_peer(peer, 0)
    await enabled(gw, peer, ("tools/call", "resources/read", "prompts/get"))
    before = len(peer.requests)
    for denied in (False, True):
        if denied:
            policy = gw.server._policy_manager._policy
            policy.prompts.denylist.append("other::greet")
            policy.resources.denylist.append("other::mem://doc")
        with pytest.raises(Exception):
            await _prompt_wire(gw, "other::greet")
        with pytest.raises(Exception):
            await _read_wire(gw, qualify_resource_uri("other", "mem://doc"))
        try:
            await _read_wire(gw, GUIDANCE_RESOURCE_URI)
        except Exception:
            pass
    assert len(peer.requests) == before


async def _c_deny_server_during_fetch(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A server denied while its partition is being fetched gets no second
    # fetch, and nothing is kept.
    await enabled(gw, peer)
    held, entered = asyncio.Event(), asyncio.Event()

    async def slow(seen: Seen) -> bytes:
        entered.set()
        await held.wait()
        return peer._default(seen)

    peer.override["tools/list"] = slow
    alice = _principal(_Ctx(_user()))
    base = _fetches(peer)
    task = asyncio.create_task(_listed(gw, alice))
    await asyncio.wait_for(entered.wait(), 5)
    deny_server(gw, deny=("peer",))
    held.set()
    assert await asyncio.wait_for(task, 5) == []
    assert _fetches(peer) == base + 1
    assert alice not in gw.manager._modern_partitions


async def _c_key_bytes(gw: Gateway, peer: Peer, _mp: Any) -> None:
    # A partition's size counts its own key: the same catalog under a longer
    # principal is larger by exactly the principal's extra bytes.
    await enabled(gw, peer)
    short = _principal(_Ctx(_user(value="a")))
    long = _principal(_Ctx(_user(value="a" * 50)))
    await _listed(gw, short)
    await _listed(gw, long)
    parts = gw.manager._modern_partitions
    assert parts[long].size_bytes - parts[short].size_bytes == len(repr(long)) - len(
        repr(short)
    )


CACHE = {
    "issuer": _c_issuer,
    "claim_name": _c_claim_name,
    "original_value": _c_original_value,
    "normalization": _c_normalization,
    "host_spoof": lambda gw, peer, mp: _c_spoof(gw, peer, "host"),
    "requestor_spoof": lambda gw, peer, mp: _c_spoof(gw, peer, "requestor"),
    "ip_spoof": lambda gw, peer, mp: _c_spoof(gw, peer, "ip"),
    "clientinfo_spoof": lambda gw, peer, mp: _c_spoof(gw, peer, "clientinfo"),
    "origin": _c_origin,
    "definition": lambda gw, peer, mp: _c_definition(gw, peer),
    "revision": lambda gw, peer, mp: _c_revision_stale(gw, peer),
    "policy_generation": _c_policy_generation,
    "disconnect": _c_disconnect,
    "invalidate": _c_invalidate,
    "expired": _c_expired,
    "stale_refresh": _c_expired,
    "stale_failure": _c_stale_failure,
    "zero_polls": _c_zero_polls,
    "repeated_cursor": lambda gw, peer, mp: _c_listing_refused(
        gw, peer, "repeated_cursor"
    ),
    "incomplete_catalog": lambda gw, peer, mp: _c_listing_refused(
        gw, peer, "incomplete"
    ),
    "eviction": _c_eviction,
    "no_custody_delete": _c_eviction,
    "local_restart": _c_local_restart,
    "tighter_ceiling": _c_tighter_ceiling,
    "request_local": _c_request_local,
    "verified_handler": _c_verified_handler,
    # #547 r1
    "ttl_zero": _c_ttl_zero,
    "ttl_anchor": _c_ttl_anchor,
    "concurrent_builds": _c_concurrent_builds,
    "policy_during_fetch": _c_policy_during_fetch,
    "deny_before_fetch": _c_deny_before_fetch,
    "request_local_no_evict": _c_request_local_no_evict,
    "lock_reclaim": _c_lock_reclaim,
    "byte_bound_total": _c_byte_bound_total,
    "owner_only_stdio": _c_owner_only_stdio,
    # #547 r2
    "audit_before_listing": _c_audit_before_listing,
    "fetch_only_modern_targets": _c_fetch_only_modern_targets,
    "deny_server_during_fetch": _c_deny_server_during_fetch,
    "key_bytes": _c_key_bytes,
}


@pytest.mark.parametrize("case", list(CACHE), ids=list(CACHE))
async def test_cache(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await CACHE[case](gw, peer, monkeypatch)


async def _c2_reserved_uri_before_fetch(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # A malformed or non-canonical reserved URI is refused invalid_uri before
    # anything reaches the peer.
    from pmcp.resource_routing import ResourceReadRefused

    # Nothing kept: every request would refetch the resources listing.
    peer.override["resources/list"] = lambda seen: http(
        200,
        rpc(
            seen.body,
            {
                "resultType": "complete",
                "resources": [{"uri": "mem://doc", "name": "doc"}],
                "ttlMs": 0,
            },
        ),
    )
    await enabled(gw, peer, ("resources/read",))
    assert gw.manager._modern_partitions == {}
    before = len(peer.requests)
    from pmcp.resource_routing import qualify_resource_uri

    for uri in ("pmcp://other/x", "pmcp://resource/bad", "PMCP://resource/abc"):
        with pytest.raises(ResourceReadRefused) as caught:
            await _read_wire(gw, uri)
        assert caught.value.reason == "invalid_uri"

    # Two valid segments behind a non-canonical (uppercase) prefix: refused
    # invalid_uri for the peer, allowed or denied, exactly as for another
    # server -- no fetch, no -31004 oracle.
    def upper(server: str) -> str:
        tail = qualify_resource_uri(server, "mem://doc")[len("pmcp://resource/") :]
        return "PMCP://RESOURCE/" + tail

    answers = []
    for denied in (False, True):
        if denied:
            gw.server._policy_manager._policy.resources.denylist.append(
                "peer::mem://doc"
            )
        for server in ("peer", "other"):
            with pytest.raises(ResourceReadRefused) as caught:
                await _read_wire(gw, upper(server))
            answers.append(caught.value.reason)
    assert answers == ["invalid_uri"] * 4
    assert len(peer.requests) == before


async def _c2_catalog_search_server_filter(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # A search narrowed to another server does not fetch the modern
    # partition; an unfiltered one does.
    await _ttl_peer(peer, 0)
    await enabled(gw, peer)
    before = len(peer.requests)
    await gw.tools.catalog_search({"query": "echo", "filters": {"server": "other"}})
    assert len(peer.requests) == before
    result = await gw.tools.catalog_search({"query": "echo"})
    assert len(peer.requests) > before
    assert "peer::echo" in json.dumps(result.model_dump(mode="json"))


async def _c2_all_hidden_ambiguous(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # A bare URI two origins list, both hidden, answers what a nonexistent
    # URI answers -- not ambiguous_uri.
    from pmcp.resource_routing import ResourceReadRefused

    await enabled(gw, peer, ("resources/read",))
    gw.manager._index_resources("legacy", [{"uri": "mem://doc", "name": "doc"}])
    with pytest.raises(ResourceReadRefused) as visible:
        await _read_wire(gw, "mem://doc")
    assert visible.value.reason == "ambiguous_uri"
    gw.server._policy_manager._policy.resources.denylist[:] = ["*"]
    answers = []
    for uri in ("mem://doc", "mem://none"):
        with pytest.raises(ValueError) as caught:
            await _read_wire(gw, uri)
        answers.append(str(caught.value).replace(uri, "<uri>"))
    assert answers == ["Unknown resource: <uri>"] * 2
    assert peer.calls("resources/read") == []


async def _c2_legacy_prompt_server_policy(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # prompts/get applies the server-level policy to legacy prompts too.
    gw.manager._index_prompts("legacy", [{"name": "hello"}])
    deny_server(gw, deny=("legacy",))
    with pytest.raises(ValueError, match="Prompt blocked by policy"):
        await _prompt_wire(gw, "legacy::hello")
    deny_server(gw)
    with pytest.raises(Exception) as caught:
        await _prompt_wire(gw, "legacy::hello")
    assert "blocked by policy" not in str(caught.value)


async def _c2_inflight_per_caller(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # One caller cannot fill the shared pool: past its own share it is
    # refused budget_exceeded while another caller is still served.
    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, inflight_per_caller=1
    )
    await enabled(gw, peer)
    entered, release = asyncio.Event(), asyncio.Event()

    async def held(seen: Seen) -> bytes:
        if seen.body["params"]["arguments"].get("text") == "held":
            entered.set()
            await release.wait()
        return _text_result(seen, "ok")

    peer.override["tools/call"] = held
    first = asyncio.create_task(gw.invoke(text="held"))
    await asyncio.wait_for(entered.wait(), 5)
    assert refusal(await gw.invoke(text="second")) == "budget_exceeded"
    bob = _principal(_Ctx(_user(value="bob")))
    other = await _as(bob, lambda: gw.invoke(text="bob"))
    assert other.ok
    release.set()
    assert (await asyncio.wait_for(first, 5)).ok


async def _c2_inflight_request_local(
    gw: Gateway, peer: Peer, _mp: pytest.MonkeyPatch
) -> None:
    # Requests without a verified caller share one share of the pool: with a
    # per-caller bound of 1, only one of three concurrent unverified calls is
    # in flight; the others are refused budget_exceeded.
    from pmcp.client.modern_partitions import new_request_local

    gw.manager._modern_limits = dataclasses.replace(
        gw.manager._modern_limits, inflight_per_caller=1
    )
    await enabled(gw, peer)
    entered, release = asyncio.Event(), asyncio.Event()

    async def held(seen: Seen) -> bytes:
        entered.set()
        await release.wait()
        return _text_result(seen, "ok")

    peer.override["tools/call"] = held
    first = asyncio.create_task(_as(new_request_local(), lambda: gw.invoke(text="a")))
    await asyncio.wait_for(entered.wait(), 5)
    others = [
        await _as(new_request_local(), lambda: gw.invoke(text="b")),
        await _as(new_request_local(), lambda: gw.invoke(text="c")),
    ]
    # Each unverified request must first fetch its own catalog, and that
    # fetch is what meets the shared bound, so the call is refused before any
    # dispatch with unavailable (no catalog could be fetched within its
    # share), not budget_exceeded.
    assert [refusal(out) for out in others] == ["unavailable"] * 2
    assert len(peer.calls("tools/call")) == 1
    # Without the shared key each fresh identity had its own share: both
    # would have fetched and dispatched.
    assert len(peer.calls("server/discover")) == 2
    release.set()
    assert (await asyncio.wait_for(first, 5)).ok


async def _c2_initialize_instructions_shared(
    gw: Gateway, peer: Peer, mp: pytest.MonkeyPatch
) -> None:
    # The real initialize, its startup side effects stubbed (no manifest, so
    # no refresher and no spawns; no eager connects; no health monitor): the
    # tools handed to the capability summary -- the initialize instructions
    # every caller receives -- are the shared catalog's only, never the
    # modern peer's, the owner's included.
    import pmcp.server as module

    captured: list[list[str]] = []

    async def summary(tools: Any, **_k: Any) -> str:
        captured.append(sorted(t.tool_id for t in tools))
        return "summary"

    async def no_connect(*_a: Any, **_k: Any) -> list[str]:
        return []

    def no_manifest(*_a: Any, **_k: Any) -> Any:
        raise RuntimeError("no manifest in this test")

    async def no_refresh(*_a: Any, **_k: Any) -> Any:
        raise AssertionError("the refresher must not run")

    mp.setattr(module, "generate_capability_summary", summary)
    mp.setattr(module, "_manifest_for", no_manifest)
    mp.setattr(module, "refresh_all", no_refresh)
    mp.setattr(gw.manager, "connect_all", no_connect)
    mp.setattr(gw.manager, "start_health_monitor", lambda: None)
    gw.manager._index_tools(
        "legacy", [{"name": "shared_tool", "inputSchema": {"type": "object"}}]
    )
    gw.opt_in(peer.url)
    await gw.server.initialize()
    # The owner sees the peer's tool; the summary never did.
    assert gw.manager.get_tool("peer::echo") is not None
    assert captured == [["legacy::shared_tool"]]


PART2.update(
    {
        "reserved_uri_before_fetch": _c2_reserved_uri_before_fetch,
        "catalog_search_server_filter": _c2_catalog_search_server_filter,
        "all_hidden_ambiguous": _c2_all_hidden_ambiguous,
        "legacy_prompt_server_policy": _c2_legacy_prompt_server_policy,
        "inflight_per_caller": _c2_inflight_per_caller,
        "inflight_request_local": _c2_inflight_request_local,
        "initialize_instructions_shared": _c2_initialize_instructions_shared,
    }
)


# --- test_cache over the real HTTP route (M1c-2a part 2) ------------------
#
# The gateway behind its real HTTP app (``create_http_app``) in each
# authentication mode; the recording peer runs on its own loop in a thread,
# so the app (on the test client's portal) and the peer never wait on each
# other. Tokens are signed and verified as in production; only the JWKS
# fetch is patched.


class _PeerThread:
    def __enter__(self) -> Peer:
        import threading

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()
        self.peer = Peer()
        asyncio.run_coroutine_threadsafe(self.peer.__aenter__(), self.loop).result(5)
        return self.peer

    def __exit__(self, *_: Any) -> None:
        asyncio.run_coroutine_threadsafe(self.peer.__aexit__(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()


class _HttpGateway:
    """One gateway behind its real HTTP app in one authentication mode."""

    def __init__(
        self,
        gw: Gateway,
        mode: str,
        *,
        loopback: bool = True,
        scopes: list[str] = (),  # type: ignore[assignment]
    ) -> None:
        from starlette.testclient import TestClient
        from unittest.mock import AsyncMock, patch

        from pmcp.transport.http import create_http_app
        from tests.test_mcp_principal import AUDIENCE, ISSUER, JWKS, JWKS_URL

        self.gw = gw
        gw.manager.set_modern_upstream_binding("http", loopback=loopback)
        if gw.server._server is None:
            gw.server._create_server()
        kwargs: dict[str, Any] = {}
        if mode == "resource-server":
            kwargs = {
                "auth_mode": "resource-server",
                "resource_server_issuer": ISSUER,
                "resource_server_jwks_url": JWKS_URL,
                "resource_server_audience": AUDIENCE,
                "required_scopes": list(scopes) or None,
            }
        elif mode == "shared-secret":
            kwargs = {"auth_token": "shared-secret-value"}
        self._patch = patch(
            "pmcp.transport.http.AsyncJWKS.get_for_token",
            new=AsyncMock(return_value=JWKS),
        )
        self._patch.start()
        self.client = TestClient(
            create_http_app(gw.server._server, **kwargs), base_url="http://127.0.0.1"
        )
        self.client.__enter__()

    def close(self) -> None:
        self.client.__exit__(None, None, None)
        self._patch.stop()

    def post(self, method: str, bearer: str | None = None, **params: Any) -> Any:
        """One modern-era request; the reply message, or the HTTP status."""
        from tests.test_mcp_skills_upstream import _message, _modern

        headers, body = _modern(method, **params)
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        response = self.client.post("/mcp", headers=headers, json=body)
        if response.status_code != 200:
            return response.status_code
        return _message(response)

    def call(self, name: str, bearer: str | None = None, **arguments: Any) -> Any:
        """One gateway tool over the wire."""
        return self.post("tools/call", bearer, name=name, arguments=arguments)

    def invoke(self, bearer: str | None = None, tool: str = "echo") -> Any:
        from tests.test_mcp_skills_upstream import _message, _modern

        headers, body = _modern(
            "tools/call",
            name="gateway.invoke",
            arguments={"tool_id": f"peer::{tool}", "arguments": {"text": "hi"}},
        )
        if bearer is not None:
            headers["Authorization"] = f"Bearer {bearer}"
        response = self.client.post("/mcp", headers=headers, json=body)
        if response.status_code != 200:
            return response.status_code
        return _message(response)


def _bearer(sub: str = "alice", **claims: Any) -> str:
    from tests.test_mcp_principal import token

    return token(sub=sub, **claims)


HTTP_CACHE = [
    "http_per_caller",
    "token_rotation",
    "scope_loss",
    "shared_secret",
    "loopback_fetch_count",
    "no_personal_state",
    "unauth_refusal",
    "zero_ttl",
    "approval_latch",
]


@pytest.mark.parametrize("case", HTTP_CACHE, ids=HTTP_CACHE)
async def test_cache_http(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case == "approval_latch":
        await _http_approval_latch(tmp_path, monkeypatch)
        return
    with _PeerThread() as peer:
        if case == "zero_ttl":
            peer.override["tools/list"] = lambda seen: http(
                200,
                rpc(
                    seen.body,
                    {"resultType": "complete", "tools": peer.tools, "ttlMs": 0},
                ),
            )
        gw = Gateway(tmp_path, monkeypatch)
        mode = {
            "shared_secret": "shared-secret",
            "loopback_fetch_count": "none",
            "unauth_refusal": "none",
            "no_personal_state": "shared-secret",
        }.get(case, "resource-server")
        gw.manager.set_modern_upstream_binding(
            "http", loopback=case != "unauth_refusal"
        )
        await enabled(gw, peer)
        # Over HTTP no owner partition is kept: every caller fetches its own.
        assert gw.manager._modern_partitions == {}
        wire = _HttpGateway(
            gw,
            mode,
            loopback=case != "unauth_refusal",
            scopes=["pmcp.read"] if case == "scope_loss" else [],
        )
        try:
            fetches = _fetches(peer)
            if case == "http_per_caller":
                for sub in ("alice", "alice", "bob"):
                    wire_ok(wire.invoke(_bearer(sub)))
                # One fetch each for alice (kept) and bob.
                assert _fetches(peer) == fetches + 2
                assert len(gw.manager._modern_partitions) == 2
            elif case == "token_rotation":
                # Two different tokens for the same verified caller share its
                # partition: one fetch.
                first, second = _bearer("alice", jti="one"), _bearer("alice", jti="two")
                assert first != second
                wire_ok(wire.invoke(first))
                wire_ok(wire.invoke(second))
                assert _fetches(peer) == fetches + 1
            elif case == "scope_loss":
                # A token without the required scope is refused at the
                # transport, before anything reaches the peer -- first with
                # no partition, then after the caller's partition exists.
                assert wire.invoke(_bearer("alice", scope="other")) == 403
                assert _fetches(peer) == fetches
                wire_ok(wire.invoke(_bearer("alice", scope="pmcp.read")))
                assert _fetches(peer) == fetches + 1
                kept = dict(gw.manager._modern_partitions)
                assert len(kept) == 1
                requests = len(peer.requests)
                # The scope is lost: refused, nothing sent to the peer, and
                # the kept partition is neither used nor dropped.
                assert wire.invoke(_bearer("alice", scope="other")) == 403
                assert wire.invoke(_bearer("alice", scope="")) == 403
                assert len(peer.requests) == requests
                assert gw.manager._modern_partitions == kept
                # The scope is back: served from the kept partition, no new
                # fetch.
                wire_ok(wire.invoke(_bearer("alice", scope="pmcp.read")))
                assert _fetches(peer) == fetches + 1
            elif case in ("shared_secret", "loopback_fetch_count"):
                bearer = "shared-secret-value" if mode == "shared-secret" else None
                for _ in range(2):
                    wire_ok(wire.invoke(bearer))
                # A request-local partition per request: fetched each time,
                # never reused, never kept.
                assert _fetches(peer) == fetches + 2
                assert gw.manager._modern_partitions == {}
                assert gw.manager._modern_partition_locks == {}
            elif case == "no_personal_state":
                # A shared-secret caller tries to leave state behind: a task
                # request, a pending listing, a catalog search. None of it
                # survives the request: no partition, lock, tracked task,
                # pending entry or session.
                secret = "shared-secret-value"
                tasked = wire.call(
                    "gateway.invoke",
                    secret,
                    tool_id="peer::echo",
                    arguments={"text": "hi"},
                    task={"ttl": 60000},
                )
                assert "error" in tasked or "result" in tasked, tasked
                wire_ok(wire.invoke(secret))
                search = wire.call("gateway.catalog_search", secret, query="echo")
                assert "peer::echo" in json.dumps(search)
                listed = wire.call("gateway.list_pending", secret)
                assert "peer::" not in json.dumps(listed)
                assert gw.manager._modern_partitions == {}
                assert gw.manager._modern_partition_locks == {}
                assert gw.manager.get_tracked_tasks() == []
                adapter = gw.manager._modern
                assert adapter is not None and adapter.pending_entries() == []
                # Each request fetched for itself: nothing carried over.
                assert _fetches(peer) >= fetches + 3
            elif case == "unauth_refusal":
                # Unauthenticated, not on loopback: refused before any fetch.
                reply = wire.invoke(None)
                wire_refused(reply, "unqualified_route")
                assert len(peer.requests) == fetches + 1  # the apply-time discovery
                assert _fetches(peer) == fetches
                assert peer.calls("tools/call") == []
            elif case == "zero_ttl":
                # ttlMs 0 over HTTP: usable within each request, refetched by
                # the next.
                wire_ok(wire.invoke(_bearer("alice")))
                wire_ok(wire.invoke(_bearer("alice")))
                assert _fetches(peer) == fetches + 2
                assert gw.manager._modern_partitions == {}
                # PMCP's own answers to a per-caller listing are private and
                # never cacheable.
                for method in ("tools/list", "resources/list", "prompts/list"):
                    reply = wire.post(method, _bearer("alice"))
                    result = reply["result"]
                    assert result["cacheScope"] == "private", (method, result)
                    assert result["ttlMs"] == 0, (method, result)
        finally:
            wire.close()


async def _http_approval_latch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # The S0 Skills approval latch is process-scoped: request-local modern
    # fetches over loopback HTTP never reset it. A changed first-party entry
    # latches approval_changed; restoring its bytes and running two
    # request-local modern requests (two fresh fetches, nothing kept) leaves
    # it latched on resources/read and skills/get alike. (The relay half --
    # a relayed skill's later matching answer -- belongs to S1.)
    import shutil

    from pmcp.skills import upstream
    from tests.test_mcp_skills_upstream import HEALTH, HEALTH_REF, _enable

    root = tmp_path / "package"
    shutil.copytree(str(upstream.packaged_root()), root)
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, upstream.packaged_manifest_sha256(root))
    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager.set_modern_upstream_binding("http", loopback=True)
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "none", loopback=True)
        try:
            base = _fetches(peer)
            assert "result" in wire.post("resources/read", uri=HEALTH_REF)
            target = root / "gateway-health" / "references" / "health-fields.md"
            data = target.read_bytes()
            target.write_bytes(data[:-2] + bytes([data[-2] ^ 1]) + data[-1:])
            first = wire.post("resources/read", uri=HEALTH_REF)
            assert first["error"]["data"]["reason"] == "digest_mismatch"
            target.write_bytes(data)
            wire_ok(wire.invoke(None))
            middle = wire.post("resources/read", uri=HEALTH_REF)
            wire_ok(wire.invoke(None))
            last = wire.post("skills/get", uri=HEALTH)
            assert middle["error"]["data"]["reason"] == "approval_changed"
            assert last["error"]["data"]["reason"] == "approval_changed"
            # Two request-local fetches, nothing kept.
            assert _fetches(peer) == base + 2
            assert gw.manager._modern_partitions == {}
        finally:
            wire.close()


HTTP_ORDER = [
    "http_policy",
    "http_excluded",
    "http_audit",
    "http_route_allowlist",
    "http_initialize_instructions",
]


@pytest.mark.parametrize("case", HTTP_ORDER, ids=HTTP_ORDER)
async def test_refusal_order_http(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The stage order, re-verified over the real HTTP route now that it
    # serves the peer: every refusal is the same -31004 answer as over stdio,
    # before any dispatch, for a verified caller.
    with _PeerThread() as peer:
        peer.tools = [{"name": "bad", "inputSchema": SCHEMAS["remote"][0]}, ECHO]
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager.set_modern_upstream_binding("http", loopback=True)
        routes = ("prompts/get",) if case == "http_route_allowlist" else ("tools/call",)
        await enabled(gw, peer, routes)
        if case == "http_initialize_instructions":
            import pmcp.server as module

            captured: list[list[str]] = []

            async def summary(tools: Any, **_k: Any) -> str:
                captured.append(sorted(t.tool_id for t in tools))
                return "summary"

            async def no_connect(*_a: Any, **_k: Any) -> list[str]:
                return []

            def no_manifest(*_a: Any, **_k: Any) -> Any:
                raise RuntimeError("no manifest in this test")

            monkeypatch.setattr(module, "generate_capability_summary", summary)
            monkeypatch.setattr(module, "_manifest_for", no_manifest)
            monkeypatch.setattr(gw.manager, "connect_all", no_connect)
            monkeypatch.setattr(gw.manager, "start_health_monitor", lambda: None)
            await gw.server.initialize()
            assert captured == [[]]
            return
        wire = _HttpGateway(gw, "resource-server")
        try:
            calls = len(peer.calls("tools/call"))
            if case == "http_policy":
                deny_tool(gw, "peer::echo")
                wire_refused(wire.invoke(_bearer()), "access_denied")
            elif case == "http_excluded":
                wire_refused(wire.invoke(_bearer(), tool="bad"), "schema_unsupported")
            elif case == "http_audit":
                _audit_down(gw, monkeypatch)
                wire_refused(wire.invoke(_bearer()), "unavailable")
            elif case == "http_route_allowlist":
                deny_tool(gw, "peer::echo")
                wire_refused(wire.invoke(_bearer()), "unqualified_route")
            assert len(peer.calls("tools/call")) == calls
        finally:
            wire.close()


# --- HTTP caller guards (#549 r1) ------------------------------------------

HTTP_GUARD = [
    "unauth_refresh_no_contact",
    "principal_allow_list",
    "unrecorded_auth_mode",
    "list_pending_per_caller",
    "loopback_bind_literal",
]


def _scope_ctx(scope: Any) -> Any:
    import types

    return types.SimpleNamespace(request=types.SimpleNamespace(scope=scope))


@pytest.mark.parametrize("case", HTTP_GUARD, ids=HTTP_GUARD)
async def test_http_guards(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if case == "principal_allow_list":
        # An allow-list: only a verified resource-server subject, a
        # shared-secret request, or auth none on a literal loopback bind has
        # standing; everything else is Unauthenticated.
        from pmcp.client.modern_partitions import (
            OWNER,
            RequestLocal,
            Unauthenticated,
            principal_of,
        )

        mode, subject = "pmcp.auth_mode", "pmcp.principal"
        table: list[tuple[Any, bool, Any]] = [
            ({mode: "resource-server", subject: "s"}, False, "verified:s"),
            ({mode: "resource-server", subject: "s"}, True, "verified:s"),
            ({mode: "shared-secret"}, False, RequestLocal),
            ({mode: "none"}, True, RequestLocal),
            ({mode: "none"}, False, Unauthenticated),
            ({mode: "resource-server"}, True, Unauthenticated),
            ({mode: "resource-server", subject: ""}, True, Unauthenticated),
            ({mode: "bogus", subject: "s"}, True, Unauthenticated),
            ({subject: "s"}, True, Unauthenticated),
            ({}, True, Unauthenticated),
            ({}, False, Unauthenticated),
            (None, True, Unauthenticated),
        ]
        for scope, loopback, expected in table:
            got = principal_of(_scope_ctx(scope), loopback_none=loopback)
            if isinstance(expected, str):
                assert got == expected, (scope, loopback, got)
            else:
                assert isinstance(got, expected), (scope, loopback, got)
        import types

        assert principal_of(types.SimpleNamespace(request=None)) == OWNER
        return
    if case == "loopback_bind_literal":
        # The loopback flag the HTTP run binds comes from the literal bind
        # address, never a name: a wildcard or a *.localhost name never
        # serves unauthenticated callers.
        import pmcp.server as module

        class _Stop(Exception):
            pass

        seen: dict[str, bool] = {}
        monkeypatch.setattr(module, "acquire_singleton_lock", lambda *_a: True)
        for host, expected in [
            ("127.0.0.1", True),
            ("127.3.2.1", True),
            ("::1", True),
            ("0.0.0.0", False),
            ("::", False),
            ("localhost", False),
            ("gw.localhost", False),
            ("::ffff:127.0.0.1", False),
            ("192.0.2.7", False),
        ]:
            server = GatewayServer(
                project_root=tmp_path, host=host, lock_dir=tmp_path / "lock"
            )

            async def stop(server: Any = server, host: str = host) -> None:
                manager = server._client_manager
                assert manager._modern_binding == "http"
                seen[host] = manager.modern_loopback_unauthenticated()
                raise _Stop

            async def no_shutdown() -> None:
                return None

            monkeypatch.setattr(server, "initialize", stop)
            monkeypatch.setattr(server, "shutdown", no_shutdown)
            with pytest.raises(_Stop):
                await server._run_http()
            assert seen[host] is expected, (host, seen[host])
        return
    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        if case == "unauth_refresh_no_contact":
            # Non-loopback auth none, the peer down at startup: the delivery
            # stays pending. An unauthenticated gateway.refresh must not
            # rebuild the peer -- no request, no operator Bearer sent -- and
            # leaves the delivery pending for an authorized trigger.
            monkeypatch.setenv("MODERN_PEER_TOKEN", "operator-secret-7e2a")
            gw.manager.set_modern_upstream_binding("http", loopback=False)
            peer.override["server/discover"] = lambda seen: http(503, b"down")
            gw.opt_in(peer.url, credential_ref="MODERN_PEER_TOKEN")
            await not_applied(gw)
            assert gw.tools._modern_dirty is True
            peer.override.pop("server/discover")
            wire = _HttpGateway(gw, "none", loopback=False)
            try:
                before = len(peer.requests)
                reply = wire.call("gateway.refresh")
                assert "result" in reply or "error" in reply, reply
                assert len(peer.requests) == before, [
                    s.body for s in peer.requests[before:]
                ]
                assert gw.manager.modern_server_name() is None
                assert gw.tools._modern_dirty is True
                assert "operator-secret-7e2a" not in json.dumps(reply)
                wire_refused(wire.invoke(None), "unqualified_route")
                assert len(peer.requests) == before
            finally:
                wire.close()
            # The authorized trigger (the owner, in-process) still applies it.
            assert (await gw.refresh()).ok
            assert gw.manager.modern_server_name() == "peer"
            assert {tuple(s.header("authorization")) for s in peer.requests} == {
                ("Bearer operator-secret-7e2a",)
            }
            # The adapter itself refuses an unauthenticated caller, whatever
            # path reached it (defence in depth behind the route stage).
            from pmcp.client.modern_partitions import (
                Unauthenticated,
                bound_principal,
            )

            adapter = gw.manager._modern
            assert adapter is not None
            before = len(peer.requests)
            with bound_principal(Unauthenticated()):
                with pytest.raises(AdapterRefused) as refused:
                    await adapter.call(
                        "tools/call",
                        {"name": "echo", "arguments": {"text": "hi"}},
                        timeout_s=5,
                    )
            assert refused.value.reason == "unqualified_route"
            assert len(peer.requests) == before
            # A definition change delivered by an unauthenticated refresh is
            # refused before anything is touched: the installed peer stays
            # in service, nothing is sent, and the change waits.
            gw.opt_in(
                peer.url,
                ("tools/call", "prompts/get"),
                credential_ref="MODERN_PEER_TOKEN",
            )
            wire = _HttpGateway(gw, "none", loopback=False)
            try:
                wire.call("gateway.refresh")
            finally:
                wire.close()
            assert len(peer.requests) == before
            assert gw.manager._modern is adapter and not adapter.disabled
            assert gw.manager.modern_server_name() == "peer"
            assert gw.tools._modern_dirty is True
            assert (await gw.refresh()).ok
            assert gw.manager._modern is not adapter
            return
        if case == "unrecorded_auth_mode":
            # A request whose transport records no auth mode (a future entry
            # path that forgets it) fails closed: refused before any fetch,
            # even with a valid shared secret on a loopback gateway.
            import pmcp.transport.http as transport

            monkeypatch.setattr(transport, "AUTH_MODE_SCOPE_KEY", "pmcp.unrecorded")
            gw.manager.set_modern_upstream_binding("http", loopback=True)
            await enabled(gw, peer)
            wire = _HttpGateway(gw, "shared-secret", loopback=True)
            try:
                before = len(peer.requests)
                wire_refused(wire.invoke("shared-secret-value"), "unqualified_route")
                assert len(peer.requests) == before
            finally:
                wire.close()
            return
        assert case == "list_pending_per_caller"
        # gateway.list_pending shows a caller only its own in-flight modern
        # requests: Bob never sees Alice's peer::echo, a request-local caller
        # never sees another request's; the gateway-wide view keeps them all.
        import threading

        entered, release = threading.Event(), threading.Event()

        async def slow(seen: Seen) -> bytes:
            entered.set()
            await asyncio.to_thread(release.wait, 10)
            return _text_result(seen, "late")

        peer.override["tools/call"] = slow
        gw.manager.set_modern_upstream_binding("http", loopback=True)
        await enabled(gw, peer)
        for mode, mine, other in [
            ("resource-server", _bearer("alice"), _bearer("bob")),
            ("shared-secret", "shared-secret-value", "shared-secret-value"),
        ]:
            entered.clear()
            release.clear()
            wire = _HttpGateway(gw, mode, loopback=True)
            try:
                replies: list[Any] = []
                worker = threading.Thread(
                    target=lambda: replies.append(wire.invoke(mine)), daemon=True
                )
                worker.start()
                assert entered.wait(10)
                assert len(gw.manager.get_pending_requests()) == 1  # gateway-wide
                theirs = json.dumps(wire.call("gateway.list_pending", other))
                assert "peer::" not in theirs and '"server_name": "peer"' not in theirs
                assert '"total_pending": 0' in theirs or 'total_pending\\": 0' in theirs
                if mode == "resource-server":
                    own = json.dumps(wire.call("gateway.list_pending", mine))
                    assert "peer" in own, own
                release.set()
                worker.join(10)
                assert not worker.is_alive()
                wire_ok(replies[0])
            finally:
                release.set()
                wire.close()


@pytest.mark.parametrize("transport", ["stdio", "http"])
@pytest.mark.parametrize("operation", ["resources/read", "prompts/get"])
@pytest.mark.parametrize(
    "case",
    ["policy", "route", "result", "peer_error", "audit_write", "audit_write_failure"],
)
async def test_resource_prompt_refusal_audit(
    transport: str,
    operation: str,
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Record refusals at the wire boundary without retaining target/argument data."""
    import hashlib

    from pmcp.resource_routing import qualify_resource_uri
    from pmcp.scoped_advisor_audit import (
        ScopedAdvisorAudit,
        ScopedAdvisorAuditError,
        validate_scoped_advisor_audit,
    )

    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer, ("resources/read", "prompts/get"))
        wire = _HttpGateway(gw, "shared-secret") if transport == "http" else None
        params = (
            {"uri": qualify_resource_uri("peer", "mem://doc")}
            if operation == "resources/read"
            else {"name": "peer::greet", "arguments": {"text": SENTINEL}}
        )

        async def call() -> Any:
            if wire is not None:
                return wire.post(operation, "shared-secret-value", **params)
            return (await upstream(gw, [(operation, params)]))[0]

        audit = ScopedAdvisorAudit(
            tmp_path / "audit.jsonl", policy_digest="test-policy"
        )
        gw.server._scoped_advisor_audit = audit
        try:
            # Production positive control, same operation and audit channel.
            assert "result" in await call()
            before = len(peer.calls(operation))
            expected = "access_denied"
            with monkeypatch.context() as patch:
                if case in ("policy", "audit_write"):
                    deny_server(gw, deny=("peer",))
                elif case == "route":
                    gw.opt_in(peer.url, ("tools/call",))
                    assert (await gw.refresh()).ok
                    expected = "unqualified_route"
                elif case == "result":
                    peer.override[operation] = answer_with(
                        {"resultType": "input_required"}
                    )
                    expected = "unsupported_result"
                elif case in ("peer_error", "audit_write_failure"):
                    peer.override[operation] = lambda seen: http(
                        200,
                        json.dumps(
                            {
                                "jsonrpc": "2.0",
                                "id": seen.body["id"],
                                "error": {
                                    "code": -32042,
                                    "message": SENTINEL,
                                    "data": SENTINEL,
                                },
                            }
                        ).encode(),
                    )
                if case in ("audit_write", "audit_write_failure"):

                    def fail_record(**fields: Any) -> None:
                        raise ScopedAdvisorAuditError(SENTINEL)

                    patch.setattr(audit, "record_invocation", fail_record)
                    expected = "unavailable"
                reply = await call()
            if case == "peer_error":
                assert reply["error"] == {
                    "code": -32042,
                    "message": "Downstream request failed",
                }
            else:
                wire_refused(reply, expected)
            assert len(peer.calls(operation)) == before + (
                case in ("result", "peer_error", "audit_write_failure")
            )
            audit.complete()
            records = validate_scoped_advisor_audit(audit.path)
            refusals = [r for r in records if r["event"] == "audit.invocation"]
            if case in ("audit_write", "audit_write_failure"):
                assert refusals == []
            else:
                assert len(refusals) == 1
                record = refusals[0]
                assert record["terminal_status"] == (
                    "denied" if case == "policy" else "failure"
                )
                assert record["gateway_tool"] is None
                assert record["downstream_tool_id"] is None
                assert (
                    record["gateway_tool_digest"]
                    == hashlib.sha256(
                        json.dumps(
                            operation, sort_keys=True, separators=(",", ":")
                        ).encode()
                    ).hexdigest()
                )
            no_sentinel(reply, records, caplog.text)
        finally:
            gw.server._scoped_advisor_audit = None
            audit.complete()
            if wire is not None:
                wire.close()


_MIRROR_VALUES = {
    "string": ("string", "hello", "hello"),
    "bool": ("boolean", True, "true"),
    "int_min": ("integer", -9007199254740991, "-9007199254740991"),
    "int_max": ("integer", 9007199254740991, "9007199254740991"),
    "int_under": ("integer", -9007199254740992, None),
    "int_over": ("integer", 9007199254740992, None),
    "bool_as_int": ("integer", True, None),
    "int_as_bool": ("boolean", 1, None),
    "float_as_int": ("integer", 1.0, None),
    "wrong_type": ("string", {"secret": SENTINEL}, None),
    "null": ("string", None, ""),
    "absent": ("string", None, ""),
    "unicode": ("string", "caf\u00e9", "=?base64?Y2Fmw6k=?="),
    "controls": ("string", "a\x00\x7fb", "=?base64?YQB/Yg==?="),
    "crlf": ("string", "a\r\nb", "=?base64?YQ0KYg==?="),
    "edge_space": ("string", " x ", "=?base64?IHgg?="),
    "literal_sentinel": (
        "string",
        "=?base64?eA==?=",
        "=?base64?PT9iYXNlNjQ/ZUE9PT89?=",
    ),
    "marker_case": ("string", "=?BASE64?eA==?=", "=?BASE64?eA==?="),
}
_OUTBOUND_MIRRORS = list(_MIRROR_VALUES) + [
    "method",
    "version",
    "resolved_tool",
    "resolved_prompt",
    "resolved_resource",
    "alias",
    "header_case",
    "no_bearer",
    "no_arbitrary_headers",
    "log_scrub",
]


_INBOUND_MIRRORS = [
    "raw_octets",
    "malformed_base64",
    "invalid_utf8",
    "missing",
    "duplicate",
    "extra",
    "null_extra",
    "unequal",
]


@pytest.mark.parametrize(
    "case",
    _OUTBOUND_MIRRORS + _INBOUND_MIRRORS,
    ids=_OUTBOUND_MIRRORS + _INBOUND_MIRRORS,
)
async def test_mirrors(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Mirrors through the real HTTP gateway and recording peer."""
    if case in _INBOUND_MIRRORS:
        await _incoming_case(case, tmp_path, monkeypatch, caplog)
        return
    from tests.test_mcp_skills_upstream import _message, _modern
    from pmcp.resource_routing import qualify_resource_uri

    kind, value, expected = _MIRROR_VALUES.get(case, ("string", SENTINEL, SENTINEL))
    if case == "log_scrub":
        import base64

        value = "\n" + SENTINEL
        expected = "=?base64?" + base64.b64encode(value.encode()).decode() + "?="
    with _PeerThread() as peer:
        schema = {
            "type": "object",
            "properties": {"value": {"type": kind, "x-mcp-header": "VaLuE"}},
        }
        if case == "absent":
            schema["properties"]["value"]["default"] = "unused-default"
        peer.tools = [{"name": "mirror", "inputSchema": schema}, ECHO]
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer, ("tools/call", "resources/read", "prompts/get"))
        wire = _HttpGateway(gw, "shared-secret")
        try:

            def send(arguments: dict[str, Any]) -> Any:
                headers, body = _modern(
                    "tools/call",
                    name="gateway.invoke",
                    arguments={"tool_id": "peer::mirror", "arguments": arguments},
                )
                headers["Authorization"] = "Bearer shared-secret-value"
                headers["X-Caller-Only"] = SENTINEL
                return wire.client.post("/mcp", headers=headers, json=body)

            # Each case first proves an annotated dispatch on its own schema.
            good = {"string": "valid", "boolean": False, "integer": 1}[kind]
            response = send({"value": good})
            assert response.status_code == 200, response.text
            wire_ok(_message(response))
            assert peer.calls("tools/call")[-1].header("mcp-param-value") == [
                {"string": "valid", "boolean": "false", "integer": "1"}[kind]
            ]
            before = len(peer.calls("tools/call"))
            caplog.set_level(logging.DEBUG)
            response = send(
                {"other": "value"} if case == "absent" else {"value": value}
            )
            if expected is None:
                assert response.status_code == 400, response.text
                assert response.headers["content-type"].startswith("application/json")
                message = response.json()
                assert message == {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {
                        "code": -32020,
                        "message": ADAPTER_MESSAGE,
                        "data": {"reason": "header_mismatch"},
                    },
                }
                assert len(peer.calls("tools/call")) == before
            else:
                assert response.status_code == 200, response.text
                wire_ok(_message(response))
                sent = peer.calls("tools/call")[-1]
                assert sent.header("mcp-param-value") == (
                    [] if case in ("null", "absent") else [expected]
                )
                assert sent.header("mcp-name") == ["mirror"]
                assert sent.header("mcp-method") == ["tools/call"]
                assert sent.header("mcp-protocol-version") == [REVISION]
                assert sent.header("authorization") == []
                assert sent.header("x-caller-only") == []
                assert sent.body["params"]["name"] == "mirror"
                assert len(peer.calls("tools/call")) == before + 1
            if case == "string":
                wire_ok(_message(send({"value": ""})))
                assert peer.calls("tools/call")[-1].header("mcp-param-value") == [
                    "=?base64??="
                ]
            if case == "log_scrub":
                assert expected not in caplog.text
            if case in ("resolved_prompt", "resolved_resource"):
                method, params, name = (
                    ("prompts/get", {"name": "peer::greet"}, "greet")
                    if case == "resolved_prompt"
                    else (
                        "resources/read",
                        {"uri": qualify_resource_uri("peer", "mem://doc")},
                        "mem://doc",
                    )
                )
                assert "result" in wire.post(method, "shared-secret-value", **params)
                assert peer.calls(method)[-1].header("mcp-name") == [name]
                assert peer.calls(method)[-1].header("mcp-method") == [method]
            no_sentinel(caplog.text)
        finally:
            wire.close()


async def _outgoing_mirror_limits(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, production: bool
) -> None:
    from tests.test_mcp_skills_upstream import _message, _modern

    limits = (
        AdapterLimits()
        if production
        else dataclasses.replace(
            AdapterLimits(),
            header_fields=2,
            header_name_bytes=20,
            header_value_bytes=64,
            header_total=128,
        )
    )
    suffixes = ["P0"]
    good = {"p0": "x"}
    bad = {"p0": "x"}
    bad_tool = "mirror"
    if case == "outgoing_fields":
        suffixes = [f"P{i}" for i in range(limits.header_fields + 1)]
        good = {f"p{i}": "x" for i in range(limits.header_fields)}
        bad = {**good, f"p{limits.header_fields}": "x"}
        # Isolate the count ceiling from the aggregate-byte ceiling.
        limits = dataclasses.replace(limits, header_total=8192)
    elif case == "outgoing_name_bytes":
        suffixes = ["N" * (limits.header_name_bytes - len("Mcp-Param-"))]
        bad_tool = "mirror_bad"
    elif case == "outgoing_value_bytes":
        good = {"p0": "x" * limits.header_value_bytes}
        bad = {"p0": "x" * (limits.header_value_bytes + 1)}
    else:
        fixed = len("Mcp-Name") + len("mirror")
        field_bytes = len("Mcp-Param-P0")
        count = 1
        while (
            limits.header_total - fixed - count * field_bytes
            > count * limits.header_value_bytes
        ):
            count += 1
        suffixes = [f"P{i}" for i in range(count)]
        remaining = limits.header_total - fixed - count * field_bytes
        good = {}
        for i in range(count):
            size = min(remaining, limits.header_value_bytes)
            good[f"p{i}"] = "x" * size
            remaining -= size
        assert remaining == 0
        bad = {**good, f"p{count - 1}": good[f"p{count - 1}"] + "x"}

    def tool(name: str, names: list[str]) -> dict[str, Any]:
        return {
            "name": name,
            "inputSchema": {
                "type": "object",
                "properties": {
                    f"p{i}": {"type": "string", "x-mcp-header": suffix}
                    for i, suffix in enumerate(names)
                },
            },
        }

    with _PeerThread() as peer:
        peer.tools = [tool("mirror", suffixes)]
        if bad_tool != "mirror":
            peer.tools.append(tool(bad_tool, [suffixes[0] + "N"]))
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = limits
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        try:

            def send(name: str, arguments: dict[str, Any]) -> Any:
                headers, body = _modern(
                    "tools/call",
                    name="gateway.invoke",
                    arguments={"tool_id": "peer::" + name, "arguments": arguments},
                )
                headers["Authorization"] = "Bearer shared-secret-value"
                return _message(wire.client.post("/mcp", headers=headers, json=body))

            wire_ok(send("mirror", good))
            headers = [
                (key, value)
                for key, value in peer.calls("tools/call")[-1].headers
                if key == "mcp-name" or key.startswith("mcp-param-")
            ]
            measured = {
                "outgoing_fields": sum(
                    key.startswith("mcp-param-") for key, _ in headers
                ),
                "outgoing_name_bytes": max(len(key) for key, _ in headers),
                "outgoing_value_bytes": max(len(value) for _, value in headers),
                "outgoing_total": sum(len(key) + len(value) for key, value in headers),
            }
            expected = {
                "outgoing_fields": limits.header_fields,
                "outgoing_name_bytes": limits.header_name_bytes,
                "outgoing_value_bytes": limits.header_value_bytes,
                "outgoing_total": limits.header_total,
            }
            assert measured[case] == expected[case]
            wire_refused(send(bad_tool, bad), "budget_exceeded")
            assert len(peer.calls("tools/call")) == 1
            if case == "outgoing_value_bytes":
                # A UTF-8 value that fits in raw bytes but exceeds the encoded cap.
                value = "é" * (limits.header_value_bytes * 3 // 8 + 1)
                assert len(value.encode()) < limits.header_value_bytes
                wire_refused(send("mirror", {"p0": value}), "budget_exceeded")
                assert len(peer.calls("tools/call")) == 1
        finally:
            wire.close()


@pytest.mark.slow
@pytest.mark.parametrize(
    "case",
    [
        "json_bytes",
        "event_bytes",
        "response_bytes",
        "json_depth",
        "json_nodes",
        "inflight",
        "schema_bytes",
        "schema_depth",
        "schema_nodes",
        "ref_edges",
        "catalog_entries",
        "catalog_pages",
        "catalog_bytes",
        "descriptor_count",
        "descriptor_bytes",
        "incoming_fields",
        "incoming_name_bytes",
        "incoming_value_bytes",
        "incoming_total",
        "outgoing_fields",
        "outgoing_name_bytes",
        "outgoing_value_bytes",
        "outgoing_total",
    ],
)
async def test_production_limits(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Designated-host repeats. Collection only on the shared development host."""
    from pmcp.client.modern_adapter import DEFAULT_LIMITS

    if case.startswith("incoming_"):
        await _incoming_limits(case, tmp_path, monkeypatch, production=True)
    elif case.startswith("outgoing_"):
        await _outgoing_mirror_limits(case, tmp_path, monkeypatch, production=True)
    elif case.startswith("descriptor_"):
        await _descriptor_limits(case, tmp_path, monkeypatch, production=True)
    else:
        await _production_bound(case, tmp_path, monkeypatch, DEFAULT_LIMITS)


@pytest.mark.parametrize(
    "case",
    [
        "raw_before_type",
        "count_before_type",
        "nested_nonobject",
        "r2_nested_nonobject_long",
        "surrogate_tool",
        "surrogate_prompt",
        "surrogate_resource",
    ],
)
async def test_review_mirror_order(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with Peer() as peer:
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "bad": {"type": "integer", "x-mcp-header": "Bad"},
                "large": {"type": "string", "x-mcp-header": "Large"},
            },
        }
        if case in ("nested_nonobject", "r2_nested_nonobject_long"):
            schema = {
                "properties": {
                    "a": {"properties": {"b": {"type": "string", "x-mcp-header": "B"}}}
                }
            }
        peer.tools = [{"name": "mirror", "inputSchema": schema}, ECHO]
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(),
            header_fields=1 if case == "count_before_type" else 2,
            header_value_bytes=64,
        )
        await enabled(gw, peer, ("tools/call", "prompts/get", "resources/read"))
        assert (await gw.invoke("mirror")).ok
        before = len(peer.requests)
        if case.startswith("surrogate_"):
            method, key = {
                "surrogate_tool": ("tools/call", "name"),
                "surrogate_prompt": ("prompts/get", "name"),
                "surrogate_resource": ("resources/read", "uri"),
            }[case]
            # The production adapter call boundary is shared by all three routes.
            adapter = gw.manager._modern
            assert adapter is not None
            with pytest.raises(AdapterRefused) as caught:
                await adapter.call(method, {key: "bad\ud800"}, timeout_s=1)
            assert caught.value.reason == "header_mismatch"
        else:
            args = (
                {
                    "a": "x" * 100
                    if case == "r2_nested_nonobject_long"
                    else "not-an-object"
                }
                if case in ("nested_nonobject", "r2_nested_nonobject_long")
                else {
                    "bad": "wrong",
                    "large": "x" * (65 if case == "raw_before_type" else 1),
                }
            )
            result = await gw.invoke("mirror", **args)
            assert refusal(result) == (
                "header_mismatch"
                if case in ("nested_nonobject", "r2_nested_nonobject_long")
                else "budget_exceeded"
            )
        assert len(peer.requests) == before


def _incoming_headers() -> tuple[list[tuple[bytes, bytes]], dict[str, Any]]:
    from tests.test_mcp_skills_upstream import _modern

    headers, body = _modern(
        "tools/call",
        name="gateway.invoke",
        arguments={"tool_id": "peer::echo", "arguments": {"text": "hi"}},
    )
    headers["Authorization"] = "Bearer shared-secret-value"
    return [
        (key.lower().encode(), value.encode()) for key, value in headers.items()
    ], body


def _header_refused(response: Any) -> None:
    assert response.status_code == 400, response.text
    assert response.headers["content-type"].startswith("application/json")
    assert response.json() == {
        "jsonrpc": "2.0",
        "id": 1,
        "error": {
            "code": -32020,
            "message": ADAPTER_MESSAGE,
            "data": {"reason": "header_mismatch"},
        },
    }


async def _incoming_case(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from tests.test_mcp_skills_upstream import _message
    import pmcp.client.modern_adapter as adapter_module
    import mcp.shared.inbound as sdk_inbound

    with _PeerThread() as peer:
        peer.tools = [ECHO, {"name": "bad", "inputSchema": SCHEMAS["remote"][0]}]
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(),
            header_fields=2,
            header_name_bytes=32,
            header_value_bytes=64,
            header_total=128,
        )
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        try:
            headers, body = _incoming_headers()
            existing_partitions = set(gw.manager._modern_partitions)
            wire_ok(_message(wire.client.post("/mcp", headers=headers, json=body)))
            assert set(gw.manager._modern_partitions) == existing_partitions
            requests = len(peer.requests)
            decodes = {"sdk": 0, "pmcp": 0}
            for module, name, key in (
                (sdk_inbound, "decode_header_value", "sdk"),
                (adapter_module, "decode_mirror_value", "pmcp"),
            ):
                original = getattr(module, name, lambda value: value)

                def spy(value: Any, _key: str = key, _original: Any = original) -> Any:
                    decodes[_key] += 1
                    return _original(value)

                monkeypatch.setattr(module, name, spy, raising=False)
            caplog.set_level(logging.DEBUG)
            reason = None
            if case in ("raw_mirrors",):
                headers += [(b"mcp-param-" + str(i).encode(), b"x") for i in range(3)]
                reason = "budget_exceeded"
            elif case == "raw_before_decode":
                headers = [
                    (
                        key,
                        b"=?base64?" + b"!" * 65 + b"?="
                        if key == b"mcp-name"
                        else value,
                    )
                    for key, value in headers
                ]
                reason = "budget_exceeded"
            elif case in (
                "hidden_bad_mirror",
                "excluded_bad_mirror",
                "audit_bad_mirror",
            ):
                headers = [
                    (key, b"=?base64?!!!?=" if key == b"mcp-name" else value)
                    for key, value in headers
                ]
                headers.append((b"mcp-param-extra", SENTINEL.encode() * 10))
                if case == "hidden_bad_mirror":
                    deny_tool(gw, "peer::echo")
                    deny_tool(gw, "peer::missing")
                    reason = "access_denied"
                elif case == "excluded_bad_mirror":
                    body["params"]["arguments"]["tool_id"] = "peer::bad"
                    reason = "schema_unsupported"
                else:
                    _audit_down(gw, monkeypatch)
                    reason = "unavailable"
            elif case == "missing":
                headers = [(key, value) for key, value in headers if key != b"mcp-name"]
            elif case in (
                "malformed_base64",
                "invalid_utf8",
                "unequal",
                "mirror_validation",
            ):
                value = {
                    "malformed_base64": b"=?base64?!!!?=",
                    "invalid_utf8": b"=?base64?/w==?=",
                    "unequal": SENTINEL.encode(),
                    "mirror_validation": b"=?base64?Z2F0ZXdheS5pbnZva2V=?=",
                }[case]
                headers = [
                    (key, value if key == b"mcp-name" else old) for key, old in headers
                ]
            elif case == "raw_octets":
                headers.append((b"mcp-param-extra", b"\xff"))
            elif case == "duplicate":
                headers += [(b"Mcp-Param-Extra", b"one"), (b"mcp-param-extra", b"two")]
            else:
                headers.append((b"mcp-param-text", SENTINEL.encode()))
                if case == "null_extra":
                    body["params"]["arguments"]["arguments"]["text"] = None
            response = wire.client.post("/mcp", headers=headers, json=body)
            if reason is None:
                _header_refused(response)
            else:
                wire_refused(_message(response), reason)
                assert decodes == {"sdk": 0, "pmcp": 0}
            assert len(peer.calls("tools/call")) == 1
            if case in ("hidden_bad_mirror", "audit_bad_mirror"):
                assert len(peer.requests) == requests
            if case == "hidden_bad_mirror":
                body["params"]["arguments"]["tool_id"] = "peer::missing"
                missing = wire.client.post("/mcp", headers=headers, json=body)
                assert _message(missing)["error"] == _message(response)["error"]
            no_sentinel(response.text, caplog.text)
        finally:
            wire.close()


async def _incoming_limits(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, production: bool
) -> None:
    from tests.test_mcp_skills_upstream import _message

    limits = (
        AdapterLimits()
        if production
        else dataclasses.replace(
            AdapterLimits(),
            header_fields=2,
            header_name_bytes=32,
            header_value_bytes=64,
            header_total=128,
        )
    )
    headers, body = _incoming_headers()
    if case == "incoming_fields":
        extras = [
            (b"mcp-param-" + str(i).encode(), b"x") for i in range(limits.header_fields)
        ]
        over = extras + [(b"mcp-param-over", b"x")]
    elif case == "incoming_name_bytes":
        name = b"mcp-param-" + b"n" * (limits.header_name_bytes - len(b"mcp-param-"))
        extras, over = [(name, b"x")], [(name + b"n", b"x")]
    elif case == "incoming_value_bytes":
        extras, over = (
            [(b"mcp-param-a", b"x" * limits.header_value_bytes)],
            [(b"mcp-param-a", b"x" * (limits.header_value_bytes + 1))],
        )
    else:
        base = sum(len(k) + len(v) for k, v in headers if k == b"mcp-name")
        count = 1
        field_bytes = len(b"mcp-param-p0")
        while (
            limits.header_total - base - count * field_bytes
            > count * limits.header_value_bytes
        ):
            count += 1
        remaining = limits.header_total - base - count * field_bytes
        extras = []
        for i in range(count):
            size = min(remaining, limits.header_value_bytes)
            extras.append((f"mcp-param-p{i}".encode(), b"x" * size))
            remaining -= size
        assert remaining == 0
        over = extras[:-1] + [(extras[-1][0], extras[-1][1] + b"x")]
    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = limits
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        try:
            wire_ok(_message(wire.client.post("/mcp", headers=headers, json=body)))
            # Gateway schemas have no annotations: exact-limit raw headers
            # pass the budget and then refuse as extraneous, never dispatch.
            _header_refused(
                wire.client.post("/mcp", headers=headers + extras, json=body)
            )
            wire_refused(
                _message(wire.client.post("/mcp", headers=headers + over, json=body)),
                "budget_exceeded",
            )
            assert len(peer.calls("tools/call")) == 1
        finally:
            wire.close()


@pytest.mark.parametrize(
    "case",
    [
        "header",
        "budget",
        "policy",
        "audit_write",
        "noncanonical",
        "noncanonical_audit_write",
    ],
)
async def test_incoming_refusal_audit(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from tests.test_mcp_skills_upstream import _message
    from pmcp.scoped_advisor_audit import (
        ScopedAdvisorAudit,
        ScopedAdvisorAuditError,
        validate_scoped_advisor_audit,
    )

    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        audit = ScopedAdvisorAudit(
            tmp_path / "audit.jsonl", policy_digest="test-policy"
        )
        gw.server._scoped_advisor_audit = audit
        try:
            headers, body = _incoming_headers()
            body["params"]["arguments"].update(
                run_correlation_id="run",
                seat_correlation_id="seat",
                evidence_label_digest="a" * 64,
            )
            wire_ok(_message(wire.client.post("/mcp", headers=headers, json=body)))
            if case == "policy":
                deny_tool(gw, "peer::echo")
            if case in ("audit_write", "noncanonical_audit_write"):

                def broken(**_: Any) -> None:
                    raise ScopedAdvisorAuditError("fixed failure")

                monkeypatch.setattr(audit, "record_invocation", broken)
            value = (
                b"x" * (gw.manager._modern_limits.header_value_bytes + 1)
                if case == "budget"
                else SENTINEL.encode()
            )
            if case.startswith("noncanonical"):
                headers = [
                    (
                        key,
                        b"=?base64?Z2F0ZXdheS5pbnZva2V=?="
                        if key == b"mcp-name"
                        else val,
                    )
                    for key, val in headers
                ]
                extras = []
            else:
                extras = [(b"mcp-param-extra", value)]
            response = wire.client.post("/mcp", headers=headers + extras, json=body)
            if case in ("header", "noncanonical"):
                _header_refused(response)
            else:
                wire_refused(
                    _message(response),
                    {
                        "policy": "access_denied",
                        "budget": "budget_exceeded",
                        "audit_write": "unavailable",
                        "noncanonical_audit_write": "unavailable",
                    }[case],
                )
            assert len(peer.calls("tools/call")) == 1
            audit.complete()
            records = validate_scoped_advisor_audit(audit.path)
            invocations = [r for r in records if r["event"] == "audit.invocation"]
            assert len(invocations) == (
                1 if case in ("audit_write", "noncanonical_audit_write") else 2
            )
            if case not in ("audit_write", "noncanonical_audit_write"):
                assert invocations[-1]["terminal_status"] == (
                    "denied" if case == "policy" else "failure"
                )
            no_sentinel(response.text, records, caplog.text)
        finally:
            gw.server._scoped_advisor_audit = None
            audit.complete()
            wire.close()


@pytest.mark.parametrize(
    "case",
    [
        "legacy_session",
        "legacy_success",
        "missing_version",
        "bad_accept",
        "missing_sse",
        "bad_content_type",
    ],
)
async def test_preflight_transport_selection(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.test_mcp_skills_upstream import _message

    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        try:
            headers, body = _incoming_headers()
            wire_ok(_message(wire.client.post("/mcp", headers=headers, json=body)))
            if case in ("legacy_session", "legacy_success"):
                legacy_headers = {
                    "Authorization": "Bearer shared-secret-value",
                    "Accept": "application/json, text/event-stream",
                    "MCP-Protocol-Version": "2025-11-25",
                }
                response = wire.client.post(
                    "/mcp",
                    headers=legacy_headers,
                    json={
                        "jsonrpc": "2.0",
                        "id": 10,
                        "method": "initialize",
                        "params": {
                            "protocolVersion": "2025-11-25",
                            "capabilities": {},
                            "clientInfo": {"name": "test", "version": "1"},
                        },
                    },
                )
                legacy_headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
                assert (
                    wire.client.post(
                        "/mcp",
                        headers=legacy_headers,
                        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
                    ).status_code
                    == 202
                )
                headers = [
                    (k.lower().encode(), v.encode()) for k, v in legacy_headers.items()
                ]
                if case == "legacy_session":
                    deny_tool(gw, "peer::echo")
            elif case == "missing_version":
                headers = [
                    (key, value)
                    for key, value in headers
                    if key != b"mcp-protocol-version"
                ] + [(b"mcp-session-id", b"bogus")]
            else:
                key, value = (
                    (b"content-type", b"text/plain")
                    if case == "bad_content_type"
                    else (
                        b"accept",
                        b"application/json" if case == "missing_sse" else b"text/plain",
                    )
                )
                headers = [(k, v) for k, v in headers if k != key] + [(key, value)]
            before = len(peer.requests)
            hook = gw.server._server._pmcp_modern_http_scope
            delattr(gw.server._server, "_pmcp_modern_http_scope")
            try:
                baseline = wire.client.post("/mcp", headers=headers, json=body)
            finally:
                gw.server._server._pmcp_modern_http_scope = hook
            baseline_calls = len(peer.requests) - before
            assert baseline_calls == (3 if case == "legacy_success" else 0)
            before = len(peer.requests)
            response = wire.client.post("/mcp", headers=headers, json=body)
            assert (response.status_code, response.content) == (
                baseline.status_code,
                baseline.content,
            )
            assert len(peer.requests) - before == baseline_calls
        finally:
            wire.close()


@pytest.mark.parametrize(
    ("operation", "case"),
    [
        (operation, case)
        for operation in ("resources/read", "prompts/get")
        for case in (
            "extra",
            "budget",
            "policy",
            "malformed",
            "audit_write",
            "audit_unavailable",
            "audit_write_unexpected",
        )
    ]
    + [("bare-resources/read", case) for case in ("extra", "budget", "malformed")],
)
@pytest.mark.parametrize("mode", ["shared-secret", "none", "resource-server"])
async def test_resource_prompt_mirrors(
    mode: str,
    operation: str,
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    bare = operation == "bare-resources/read"
    if bare:
        operation = "resources/read"
    from tests.test_mcp_skills_upstream import _message, _modern
    from pmcp.resource_routing import qualify_resource_uri
    from pmcp.scoped_advisor_audit import (
        ScopedAdvisorAudit,
        ScopedAdvisorAuditError,
        validate_scoped_advisor_audit,
    )

    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(), header_value_bytes=128
        )
        await enabled(gw, peer, ("resources/read", "prompts/get"))
        wire = _HttpGateway(gw, mode)
        audit = ScopedAdvisorAudit(
            tmp_path / "audit.jsonl", policy_digest="test-policy"
        )
        gw.server._scoped_advisor_audit = audit
        try:
            params = (
                {
                    "uri": "mem://doc"
                    if bare
                    else qualify_resource_uri("peer", "mem://doc")
                }
                if operation == "resources/read"
                else {"name": "peer::greet"}
            )
            headers, body = _modern(operation, **params)
            if mode == "shared-secret":
                headers["Authorization"] = "Bearer shared-secret-value"
            elif mode == "resource-server":
                headers["Authorization"] = f"Bearer {_bearer('warm')}"
            assert "result" in _message(
                wire.client.post("/mcp", headers=headers, json=body)
            )
            if mode == "resource-server":
                # A different verified caller has not fetched its partition.
                headers["Authorization"] = f"Bearer {_bearer('cold')}"
            before = len(peer.requests)
            if case == "policy":
                policy = gw.server._policy_manager._policy
                (
                    policy.resources
                    if operation == "resources/read"
                    else policy.prompts
                ).denylist.append(
                    "peer::mem://doc"
                    if operation == "resources/read"
                    else "peer::greet"
                )
            if case == "audit_unavailable":

                def unavailable() -> None:
                    raise RuntimeError("audit availability sentinel")

                monkeypatch.setattr(gw.server, "_require_scoped_audit", unavailable)
            if case in ("audit_write", "audit_write_unexpected"):

                def broken(**_: Any) -> None:
                    if case == "audit_write_unexpected":
                        raise RuntimeError("audit write sentinel")
                    raise ScopedAdvisorAuditError("fixed failure")

                monkeypatch.setattr(audit, "record_invocation", broken)
            if case in ("policy", "malformed"):
                headers["Mcp-Name"] = "=?base64?!!!?="
            else:
                headers["Mcp-Param-extra"] = "x" * 129 if case == "budget" else SENTINEL
            response = wire.client.post("/mcp", headers=headers, json=body)
            if case in ("extra", "malformed"):
                _header_refused(response)
            else:
                wire_refused(
                    _message(response),
                    {
                        "budget": "budget_exceeded",
                        "policy": "access_denied",
                        "audit_write": "unavailable",
                        "audit_unavailable": "unavailable",
                        "audit_write_unexpected": "unavailable",
                    }[case],
                )
            assert len(peer.requests) == before
            audit.complete()
            records = validate_scoped_advisor_audit(audit.path)
            rows = [r for r in records if r["event"] == "audit.invocation"]
            # Successful resource/prompt operations have no refusal record.
            assert len(rows) == (0 if case.startswith("audit_write") else 1)
            if rows:
                assert rows[0]["terminal_status"] == (
                    "denied" if case == "policy" else "failure"
                )
                assert rows[0]["downstream_tool_id"] is None
            no_sentinel(response.text, records, caplog.text)
        finally:
            gw.server._scoped_advisor_audit = None
            audit.complete()
            wire.close()


@pytest.mark.parametrize("setting", ["0", "1"])
@pytest.mark.parametrize("name", ["gateway.invoke", "gateway_invoke"])
async def test_both_spellings_take_the_modern_route(
    setting: str, name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Consiliency/pmcp#368: the admission checks before dispatch apply to
    `gateway_invoke` too, `Mcp-Name` mirrors the spelling the caller sent, and
    the audit names `gateway.invoke`."""
    from pmcp.scoped_advisor_audit import (
        ScopedAdvisorAudit,
        validate_scoped_advisor_audit,
    )
    from tests.test_mcp_skills_upstream import _message, _modern

    monkeypatch.setenv("PMCP_HOST_SAFE_TOOL_NAMES", setting)
    other = "gateway_invoke" if name == "gateway.invoke" else "gateway.invoke"
    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        wire = _HttpGateway(gw, "shared-secret")
        audit = ScopedAdvisorAudit(tmp_path / "audit.jsonl", policy_digest="test")
        gw.server._scoped_advisor_audit = audit
        try:

            def send(**extra: str) -> Any:
                headers, body = _modern(
                    "tools/call",
                    name=name,
                    arguments={
                        "tool_id": "peer::echo",
                        "arguments": {"text": "hi"},
                        "run_correlation_id": "run",
                        "seat_correlation_id": "seat",
                        "evidence_label_digest": "a" * 64,
                    },
                )
                headers["Authorization"] = "Bearer shared-secret-value"
                headers.update(extra)
                return wire.client.post("/mcp", headers=headers, json=body)

            wire_ok(_message(send()))
            assert len(peer.calls("tools/call")) == 1
            # Only the pre-dispatch check sees an undeclared mirrored header.
            _header_refused(send(**{"Mcp-Param-extra": SENTINEL}))
            assert send(**{"Mcp-Name": other}).status_code == 400
            assert len(peer.calls("tools/call")) == 1
            audit.complete()
            rows = [
                (record["gateway_tool"], record["terminal_status"])
                for record in validate_scoped_advisor_audit(audit.path)
                if record["event"] == "audit.invocation"
            ]
            assert rows == [
                ("gateway.invoke", "success"),
                ("gateway.invoke", "failure"),
                ("gateway.invoke", "failure"),
            ]
        finally:
            gw.server._scoped_advisor_audit = None
            audit.complete()
            wire.close()


def test_mirror_version_matches_body() -> None:
    from pmcp.client.modern_adapter import validate_incoming_mirrors

    headers, _body = _incoming_headers()
    future = "2027-01-01"
    headers = [
        (key, future.encode() if key == b"mcp-protocol-version" else value)
        for key, value in headers
    ]
    validate_incoming_mirrors(
        headers,
        AdapterLimits(),
        method="tools/call",
        name="gateway.invoke",
        version=future,
    )
    with pytest.raises(AdapterRefused) as caught:
        validate_incoming_mirrors(
            headers,
            AdapterLimits(),
            method="tools/call",
            name="gateway.invoke",
            version=REVISION,
        )
    assert caught.value.reason == "header_mismatch"


async def test_guidance_read_keeps_first_party_mirror_handling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.server import GUIDANCE_RESOURCE_URI
    from tests.test_mcp_skills_upstream import _modern

    with _PeerThread() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer, ("resources/read",))
        wire = _HttpGateway(gw, "shared-secret")
        try:
            headers, body = _modern("resources/read", uri=GUIDANCE_RESOURCE_URI)
            headers["Authorization"] = "Bearer shared-secret-value"
            headers["Mcp-Param-extra"] = SENTINEL
            before = len(peer.requests)
            hook = gw.server._server._pmcp_modern_http_scope
            delattr(gw.server._server, "_pmcp_modern_http_scope")
            try:
                baseline = wire.client.post("/mcp", headers=headers, json=body)
            finally:
                gw.server._server._pmcp_modern_http_scope = hook
            response = wire.client.post("/mcp", headers=headers, json=body)
            assert (response.status_code, response.content) == (
                baseline.status_code,
                baseline.content,
            )
            assert len(peer.requests) == before
        finally:
            wire.close()


async def _m1d_lifecycle(
    case: str, gw: Gateway, peer: Peer, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Distinct stream, timer and owner observations, never aliases of success."""
    from pmcp.client import modern_adapter as adapter_module
    from pmcp.client import manager as manager_module

    # In the timeout cases the peer moves the clock of the event loop, and only
    # once the client has read what was sent: a slow host cannot use up a limit.
    loop = asyncio.get_running_loop()
    now = loop.time()
    read = 0
    parse = adapter_module.parse_bounded_json

    def counted(*args: Any, **kwargs: Any) -> Any:
        nonlocal read
        read += 1
        return parse(*args, **kwargs)

    async def pass_time(seconds: float) -> None:
        nonlocal now
        now += seconds
        for _ in range(2):  # a timer that is due runs before the next bytes
            await asyncio.sleep(0)

    async def was_read(before: int) -> bool:
        """False once the call has ended, or if the client stopped reading."""
        give_up = time.monotonic() + 5
        while read == before:
            if not gw.manager.get_pending_requests() or time.monotonic() > give_up:
                return False
            await asyncio.sleep(0)
        return True

    if case in ("control_deadline", "inactivity", "unrelated_progress", "absolute"):
        monkeypatch.setattr(adapter_module, "parse_bounded_json", counted)
        monkeypatch.setattr(loop, "time", lambda: now)

    if case == "control_deadline":
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(), control_seconds=0.06
        )

        async def endless(seen: Seen) -> AsyncIterator[bytes]:
            yield sse_head()
            for _ in range(100):
                before = read
                yield b'data: {"jsonrpc":"2.0","method":"notifications/progress","params":{"progressToken":1,"progress":1}}\n\n'
                if not await was_read(before):
                    return
                await pass_time(0.01)
            yield (
                b"data: "
                + rpc(
                    seen.body,
                    {
                        "resultType": "complete",
                        "supportedVersions": [REVISION],
                        "capabilities": {"tools": {}},
                    },
                )
                + b"\n\n"
            )

        peer.override["server/discover"] = endless
        gw.opt_in(peer.url)
        started = now
        await not_applied(gw)
        assert 0.055 <= now - started < 0.075
        assert len(peer.calls("server/discover")) == 1
        assert peer.calls("tools/list") == []
        del peer.override["server/discover"]
        assert (await gw.refresh()).ok
        assert (await gw.invoke()).ok
        return
    await enabled(gw, peer)
    if case == "owner_context":
        events: list[tuple[str, int, Any]] = []
        real = adapter_module.httpx2.AsyncClient

        class ObservedClient(real):
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                events.append(("create", id(self), asyncio.current_task()))
                super().__init__(*args, **kwargs)

            async def aclose(self) -> None:
                events.append(("close", id(self), asyncio.current_task()))
                await super().aclose()

        monkeypatch.setattr(adapter_module.httpx2, "AsyncClient", ObservedClient)
        release, ids = await _two_concurrent(gw, peer)
        a = asyncio.create_task(gw.invoke(text="A"))
        while not ids:
            await asyncio.sleep(0.005)
        assert (await gw.invoke(text="B")).ok
        release.set()
        assert (await a).ok
        assert len(set(ids)) == 2 and len(events) == 4
        clients = {client for _, client, _ in events}
        assert len(clients) == 2
        for client in clients:
            owned = [(kind, task) for kind, ident, task in events if ident == client]
            assert [kind for kind, _ in owned] == ["create", "close"]
            assert owned[0][1] is owned[1][1]
        assert len({task for kind, _, task in events if kind == "create"}) == 2
    elif case in ("disconnect_a", "no_resume"):
        entered, release = asyncio.Event(), asyncio.Event()

        async def disconnected(seen: Seen) -> bytes:
            if seen.body["params"]["arguments"].get("text") != "A":
                return _text_result(seen, "B")
            entered.set()
            await release.wait()
            if case == "no_resume":
                return (
                    sse_head()
                    + b'id: resume-sentinel\nretry: 1\ndata: {"jsonrpc":"2.0","method":"notifications/message","params":{}}\n\n'
                )
            return b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n{"partial":'

        peer.override["tools/call"] = disconnected
        a = asyncio.create_task(gw.invoke(text="A"))
        await entered.wait()
        assert (await gw.invoke(text="B")).ok
        release.set()
        assert refusal(await a) == "outcome_uncertain"
        assert len(peer.calls("tools/call")) == 2
        assert all(
            s.method == "POST" and not s.header("last-event-id") for s in peer.requests
        )
        del peer.override["tools/call"]
        assert (await gw.invoke()).ok
        assert len({s.body["id"] for s in peer.calls("tools/call")}) == 3
    elif case in ("inactivity", "unrelated_progress", "absolute"):
        monkeypatch.setattr(
            manager_module,
            "_request_ceiling_ms",
            lambda: 95 if case == "absolute" else 1000,
        )

        def progress(matching: bool) -> Responder:
            async def stream(seen: Seen) -> AsyncIterator[bytes]:
                yield sse_head()
                token = seen.body["params"]["_meta"].get(
                    "progressToken", "missing-token"
                )
                for i in range(10):
                    note = {
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {
                            "progressToken": token
                            if matching
                            else seen.body["id"] + 1000,
                            "progress": i,
                        },
                    }
                    before = read
                    yield b"data: " + json.dumps(note).encode() + b"\n\n"
                    if not await was_read(before):
                        return
                    await pass_time(0.03)
                yield b"data: " + rpc(seen.body, _complete()) + b"\n\n"

            return stream

        peer.override["tools/call"] = progress(True)
        if case == "absolute":
            started = now
            assert (
                await refused(gw.manager.call_tool("peer::echo", {}, timeout_ms=50))
                == "request_timeout"
            )
            assert 0.095 <= now - started < 0.13
        else:
            assert (await gw.manager.call_tool("peer::echo", {}, timeout_ms=50))[
                "resultType"
            ] == "complete"

            async def silent(seen: Seen) -> AsyncIterator[bytes]:
                yield sse_head()
                await pass_time(0.06)
                yield b"data: " + rpc(seen.body, _complete()) + b"\n\n"

            peer.override["tools/call"] = (
                silent if case == "inactivity" else progress(False)
            )
            assert (
                await refused(gw.manager.call_tool("peer::echo", {}, timeout_ms=50))
                == "request_timeout"
            )
        del peer.override["tools/call"]
        assert (await gw.invoke()).ok
    elif case == "cancel_completed_child":
        import gc

        loop = asyncio.get_running_loop()
        previous = loop.get_exception_handler()
        reports: list[dict[str, Any]] = []
        loop.set_exception_handler(lambda _loop, context: reports.append(context))
        assert gw.manager._modern is not None
        adapter = gw.manager._modern
        original = adapter.call
        caller: asyncio.Task[Any]

        async def terminal_fault(*_args: Any, **_kwargs: Any) -> Any:
            # Finish with a fault in the same turn that cancels the caller.
            # asyncio.wait must preserve that cancellation and the child
            # failure must never become an unhandled event-loop diagnostic.
            caller.cancel()
            raise RuntimeError(SENTINEL)

        monkeypatch.setattr(adapter, "call", terminal_fault)
        try:
            caller = asyncio.create_task(gw.manager.call_tool("peer::echo", {}))
            try:
                await caller
            except asyncio.CancelledError:
                pass
            else:
                raise AssertionError("caller cancellation was swallowed")
            del caller
            await asyncio.sleep(0)
            gc.collect()
            await asyncio.sleep(0)
            gc.collect()
            assert reports == [], "a completed child failure escaped to the event loop"
        finally:
            loop.set_exception_handler(previous)
            monkeypatch.setattr(adapter, "call", original)
        assert (await gw.invoke()).ok
    elif case in ("cancel_retained_cleanup", "bounded_cleanup"):
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        real = adapter_module.httpx2.AsyncHTTPTransport.aclose
        aborted: list[bool] = []

        async def held_close(transport: Any) -> None:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                aborted.append(True)
                raise
            await real(transport)
            finished.set()

        monkeypatch.setattr(
            adapter_module.httpx2.AsyncHTTPTransport, "aclose", held_close
        )
        monkeypatch.setattr(adapter_module, "_CLEANUP_SECONDS", 0.15, raising=False)
        caller = asyncio.create_task(
            gw.manager.call_tool("peer::echo", {}, timeout_ms=1000)
        )
        await asyncio.wait_for(entered.wait(), timeout=1)
        try:
            if case == "cancel_retained_cleanup":
                caller.cancel()
                done, _ = await asyncio.wait({caller}, timeout=0.1)
                assert caller in done and caller.cancelled()
                await asyncio.sleep(0.05)
                assert gw.manager.get_pending_requests(), "transport close lost custody"
                assert aborted == [] and not finished.is_set()
                release.set()
            else:
                done, _ = await asyncio.wait({caller}, timeout=0.4)
                assert caller in done, "transport cleanup exceeded its finite budget"
                assert isinstance(caller.exception(), AdapterRefused)
                assert caller.exception().reason == "request_timeout"
                assert aborted == [True]
        finally:
            release.set()
            await asyncio.gather(caller, return_exceptions=True)

            async def drained() -> None:
                while gw.manager.get_pending_requests():
                    await asyncio.sleep(0.005)

            await asyncio.wait_for(drained(), 2)
        if case == "cancel_retained_cleanup":
            assert finished.is_set()
        monkeypatch.setattr(adapter_module.httpx2.AsyncHTTPTransport, "aclose", real)
        assert (await gw.invoke()).ok
    elif case == "retained_cleanup":
        entered, release = asyncio.Event(), asyncio.Event()
        real = adapter_module.httpx2.Response.aclose

        async def held_close(response: Any) -> None:
            entered.set()
            await release.wait()
            await real(response)

        monkeypatch.setattr(adapter_module.httpx2.Response, "aclose", held_close)
        pending = asyncio.create_task(
            gw.manager.call_tool("peer::echo", {}, timeout_ms=40)
        )
        await entered.wait()
        try:
            await asyncio.sleep(0.08)
            assert not pending.done(), "cleanup custody was lost at the deadline"
            assert gw.manager.get_pending_requests()
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)
        assert isinstance(pending.exception(), AdapterRefused)
        assert pending.exception().reason == "request_timeout"
        monkeypatch.setattr(adapter_module.httpx2.Response, "aclose", real)
        assert (await gw.invoke()).ok
    elif case in ("cancel_no_writer", "cancel_with_writer"):
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold(seen: Seen) -> bytes:
            entered.set()
            await release.wait()
            return _text_result(seen, "late")

        peer.override["tools/call"] = hold
        pending = asyncio.create_task(upstream(gw, [invoke_call()]))
        await entered.wait()
        try:
            if case == "cancel_no_writer":
                pending.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await pending
            else:
                assert gw.manager._modern is not None
                entry = next(iter(gw.manager._modern._pending.values()))
                assert entry.task is not None
                entry.task.cancel()
                reply = await asyncio.wait_for(pending, 2)
                wire_refused(reply[0], "request_cancelled")
        finally:
            release.set()
            if not pending.done():
                pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
        del peer.override["tools/call"]
        wire_ok((await upstream(gw, [invoke_call()]))[0])
        assert len(peer.calls("tools/call")) == 2
        assert not peer.calls("notifications/cancelled")
    assert gw.manager.get_pending_requests() == []


async def _m1d_results(
    case: str,
    gw: Gateway,
    peer: Peer,
    mp: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from pmcp import secret_registry
    from pmcp.resource_routing import ResourceReadRefused
    from unittest.mock import AsyncMock

    if case == "missing_legacy":
        from tests.test_task_units import _manager, TOOL_ID
        from pmcp.client.result_guard import SUPPORTED_PROTOCOL_VERSIONS

        legacy = _manager()
        for version in SUPPORTED_PROTOCOL_VERSIONS:
            for managed in legacy._clients.values():
                managed.status.protocol_version = version
            sender = AsyncMock(
                return_value={"content": [{"type": "text", "text": "legacy"}]}
            )
            mp.setattr(legacy, "_send_request", sender)
            result = await legacy.call_tool(TOOL_ID, {})
            assert result["content"][0]["text"] == "legacy"
            assert sender.await_count == 1
        await enabled(gw, peer)
        peer.override["tools/call"] = answer_with({"content": []})
        assert refusal(await gw.invoke()) == "unsupported_result"
        return
    if case in ("disabled_declaration", "direct_extension", "unknown_revision"):
        await _consent_intersection(gw, peer)
        assert gw.manager._modern is not None
        for method in ("files/read", "tasks/get", "elicitation/create"):
            assert (
                await refused(
                    gw.manager._modern.call(
                        method, {"name": "echo", "version": "unknown"}, timeout_s=1
                    )
                )
                == "unqualified_route"
            )
            assert peer.calls(method) == []
        return
    if case in ("exact_blob", "whole_blob_refusal"):
        import base64

        raw = bytes(range(256))
        blob = base64.b64encode(raw).decode()
        await enabled(gw, peer, ("resources/read",))
        peer.override["resources/read"] = answer_with(
            {
                "resultType": "complete",
                "contents": [
                    {
                        "uri": "mem://doc",
                        "blob": blob,
                        "mimeType": "application/octet-stream",
                    }
                ],
            }
        )
        out = await gw.manager.read_resource("peer::mem://doc")
        assert out["contents"][0]["blob"] == blob
        secret_registry.register_secret_value("synthetic-blob-secret-123")
        contaminated = base64.b64encode(b"synthetic-blob-secret-123").decode()
        peer.override["resources/read"] = answer_with(
            {
                "resultType": "complete",
                "contents": [
                    {"uri": "mem://doc", "blob": blob},
                    {"uri": "mem://doc", "blob": contaminated},
                ],
            }
        )
        with pytest.raises(ResourceReadRefused):
            await gw.manager.read_resource("peer::mem://doc")
        assert len(peer.calls("resources/read")) == 2
        return
    if case.startswith("secret_"):
        secret_registry.register_secret_value(SENTINEL)
        if case == "secret_discovery":
            peer.override["server/discover"] = answer_with(
                {
                    "resultType": "complete",
                    "supportedVersions": [REVISION],
                    "capabilities": {"tools": {"description": SENTINEL}},
                }
            )
        elif case == "secret_listing":
            peer.tools = [{**ECHO, "description": SENTINEL}]
        await enabled(gw, peer)
        if case == "secret_error":
            peer.override["tools/call"] = lambda seen: http(
                200,
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": seen.body["id"],
                        "error": {
                            "code": -32001,
                            "message": SENTINEL,
                            "data": SENTINEL,
                        },
                    }
                ).encode(),
            )
        elif case == "secret_progress":
            peer.override["tools/call"] = (
                lambda seen: sse_head()
                + b"data: "
                + json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "method": "notifications/progress",
                        "params": {
                            "progressToken": seen.body["id"],
                            "progress": 1,
                            "message": SENTINEL,
                        },
                    }
                ).encode()
                + b"\n\ndata: "
                + rpc(seen.body, _complete())
                + b"\n\n"
            )
        out = await gw.invoke()
        assert out.ok == (case != "secret_error")
        no_sentinel(
            out.model_dump(mode="json"),
            caplog.text,
            repr(gw.manager._modern_partitions),
        )
        if case == "secret_discovery":
            # A redaction marker is longer than an eight-byte secret. The
            # cache must bound what it stores, as well as the original wire
            # descriptor; separated occurrences cannot merge into one span.
            short = "d0cshort"
            secret_registry.register_secret_value(short)
            peer.override["server/discover"] = answer_with(
                {
                    "resultType": "complete",
                    "supportedVersions": [REVISION],
                    "capabilities": {"tools": {"description": (short + " ") * 1000}},
                }
            )
            gw.manager._modern_limits = dataclasses.replace(
                gw.manager._modern_limits, catalog_bytes=10_000
            )
            gw.opt_in(peer.url + "?expanded")
            await not_applied(gw)
            assert gw.manager.get_tool("peer::echo") is None
            gw.manager._modern_limits = dataclasses.replace(
                gw.manager._modern_limits, catalog_bytes=12_000
            )
            assert (await gw.refresh()).ok
        peer.override.pop("tools/call", None)
        assert (await gw.invoke()).ok
        return
    await enabled(gw, peer)
    if case in ("disabled", "no_transfer"):
        peer.override["tools/call"] = answer_with(
            {
                "resultType": "task",
                "task": {"taskId": SENTINEL},
                "_meta": {FILES: {"uri": "https://transfer.invalid/never"}},
            }
        )
        assert refusal(await gw.invoke()) == "unsupported_result"
        assert [s.body["method"] for s in peer.requests] == [
            "server/discover",
            "tools/list",
            "tools/call",
        ]
    elif case == "unsanitizable":
        peer.override["tools/call"] = lambda seen: _nested(seen, 65)
        assert refusal(await gw.invoke()) == "budget_exceeded"
    else:
        secret_registry.register_secret_value(SENTINEL)
        peer.override["tools/call"] = answer_with(
            _complete(content=[{"type": "text", "text": SENTINEL + "safe" * 500}])
        )
        out = await gw.invoke_raw(
            {
                "tool_id": "peer::echo",
                "arguments": {},
                "options": {"max_output_chars": 128},
            }
        )
        assert out.ok
        no_sentinel(out.model_dump(mode="json"), caplog.text)
        assert out.truncated
    del peer.override["tools/call"]
    assert (await gw.invoke()).ok


async def _m1d_body_deadline(gw: Gateway, peer: Peer) -> None:
    from pmcp.transport.http import create_http_app
    from tests.test_mcp_lifetimes import _Wire

    await enabled(gw, peer)
    gw.server._create_server()
    app = create_http_app(gw.server._server, request_timeout=0.05)
    wire = _Wire(
        headers={
            "content-type": "application/json",
            "accept": "application/json, text/event-stream",
            "mcp-protocol-version": REVISION,
        }
    )
    entered = asyncio.Event()

    async def never_body() -> dict[str, Any]:
        entered.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    before = len(peer.requests)
    async with app.router.lifespan_context(app):
        await asyncio.wait_for(app(wire.scope, never_body, wire.send), 2)
    assert entered.is_set() and wire.statuses() == [504]
    assert len(peer.requests) == before
    assert (await gw.invoke()).ok


async def _descriptor_limits(
    case: str, tmp_path: Path, mp: pytest.MonkeyPatch, *, production: bool
) -> None:
    from pmcp.client.modern_adapter import DEFAULT_LIMITS

    limits = (
        DEFAULT_LIMITS
        if production
        else dataclasses.replace(DEFAULT_LIMITS, catalog_entries=3, catalog_bytes=2048)
    )
    async with Peer() as peer:
        gw = Gateway(tmp_path, mp)
        gw.manager._modern_limits = limits
        removed: list[Any] = []
        mp.setattr(gw.manager._tasks, "drop_server", lambda *a, **k: removed.append(a))
        await enabled(gw, peer)
        if case == "descriptor_count":
            users = [
                _principal(_Ctx(_user(value=f"user-{i:04}")))
                for i in range(limits.catalog_entries + 1)
            ]
            gw.manager._modern_partitions.clear()
            for user in users[:-1]:
                assert await _listed(gw, user) == ["peer::echo"]
            assert list(gw.manager._modern_partitions) == users[:-1]
            await _listed(gw, users[-1])
            assert list(gw.manager._modern_partitions) == users[1:]
        else:
            count = 8 if production else 2
            users = [
                _principal(_Ctx(_user(value=f"user-{i:04}"))) for i in range(count)
            ]
            caps = {"tools": {"description": ""}}

            def descriptor(padding: int) -> Responder:
                return answer_with(
                    {
                        "resultType": "complete",
                        "supportedVersions": [REVISION],
                        "capabilities": {"tools": {"description": "x" * padding}},
                    }
                )

            peer.override["server/discover"] = answer_with(
                {
                    "resultType": "complete",
                    "supportedVersions": [REVISION],
                    "capabilities": caps,
                }
            )
            await _listed(gw, users[0])
            base = gw.manager._modern_partitions[users[0]].size_bytes
            target = limits.catalog_bytes // count
            assert target > base
            gw.manager._modern_partitions.clear()
            peer.override["server/discover"] = descriptor(target - base)
            for user in users:
                await _listed(gw, user)
            assert (
                sum(p.size_bytes for p in gw.manager._modern_partitions.values())
                == limits.catalog_bytes
            )
            assert list(gw.manager._modern_partitions) == users
            # Refetch the final entry one byte larger. Only the oldest cache
            # entry is evicted; admission never deletes task custody.
            gw.manager._modern_partitions[users[-1]].expires_at = 0
            peer.override["server/discover"] = descriptor(target - base + 1)
            await _listed(gw, users[-1])
            assert list(gw.manager._modern_partitions) == users[1:]
            assert gw.manager._modern_partitions[users[-1]].size_bytes == target + 1
        assert removed == []
        before = _fetches(peer)
        await _listed(gw, users[-1])
        assert _fetches(peer) == before


async def _production_bound(
    case: str, tmp_path: Path, mp: pytest.MonkeyPatch, limits: AdapterLimits
) -> None:
    """Production ceilings, including stricter enclosing and per-caller caps."""
    async with Peer() as peer:
        gw = Gateway(tmp_path, mp)
        gw.manager._modern_limits = limits
        if case in (
            "json_bytes",
            "event_bytes",
            "response_bytes",
            "json_depth",
            "json_nodes",
        ):
            await enabled(gw, peer)
            factory = {
                "json_bytes": _sized,
                "event_bytes": _sse_event,
                "response_bytes": _sse_total,
                "json_depth": _nested,
                "json_nodes": _nodes,
            }[case]
            bound = getattr(limits, case)
            peer.override["tools/call"] = lambda seen: factory(seen, bound)
            assert (await gw.invoke()).ok
            peer.override["tools/call"] = lambda seen: factory(seen, bound + 1)
            assert refusal(await gw.invoke()) == "budget_exceeded"
            assert len(peer.calls("tools/call")) == 2
            return
        if case == "inflight":
            await enabled(gw, peer)
            release = asyncio.Event()

            async def hold(seen: Seen) -> bytes:
                await release.wait()
                return _text_result(seen, "done")

            peer.override["tools/call"] = hold
            # Distinct verified callers: the stricter per-caller share remains
            # in force, so a single caller cannot occupy the whole peer pool.
            users = [
                _principal(_Ctx(_user(value=f"inflight-{i:04}")))
                for i in range(limits.inflight + 1)
            ]
            for user in users:
                await _listed(gw, user)
            calls = [asyncio.create_task(_as(user, gw.invoke)) for user in users[:-1]]
            try:

                async def started() -> None:
                    while len(peer.calls("tools/call")) < limits.inflight:
                        await asyncio.sleep(0.01)

                await asyncio.wait_for(started(), 10)
                assert refusal(await _as(users[-1], gw.invoke)) == "budget_exceeded"
                assert len(peer.calls("tools/call")) == limits.inflight
            finally:
                release.set()
                results = await asyncio.gather(*calls)
            assert all(r.ok for r in results)
            assert gw.manager.get_pending_requests() == []
            return
        if case.startswith("schema_") or case == "ref_edges":

            def schema(n: int) -> dict[str, Any]:
                if case == "schema_bytes":
                    base = {"type": "object", "description": ""}
                    base["description"] = "x" * (
                        n - len(json.dumps(base, separators=(",", ":")))
                    )
                    return base
                if case == "schema_nodes":
                    return {"type": "object", "default": [0] * (n - 3)}
                if case == "schema_depth":
                    value: Any = 0
                    for _ in range(n - 1):
                        value = [value]
                    return {"type": "object", "default": value}
                return {
                    "type": "object",
                    "$defs": {"s": {"type": "string"}},
                    "properties": {f"p{i}": {"$ref": "#/$defs/s"} for i in range(n)},
                }

            bound = getattr(limits, case)
            at, over = schema(bound), schema(bound + 1)
            assert admit_tool_schema(at, limits) is None
            assert admit_tool_schema(over, limits) == "budget_exceeded"
            if case == "schema_depth":
                # The production JSON envelope has the same depth ceiling:
                # its wrapper is stricter than the schema-local bound.
                peer.tools = [{"name": "deep", "inputSchema": at}]
                gw.opt_in(peer.url)
                await not_applied(gw)
                peer.tools = [ECHO]
                assert (await gw.refresh()).ok and (await gw.invoke()).ok
            else:
                peer.tools = [
                    {"name": "at", "inputSchema": at},
                    {"name": "over", "inputSchema": over},
                ]
                await enabled(gw, peer)
                assert gw.manager.get_tool("peer::at") is not None
                assert gw.manager.get_tool("peer::over") is None
                assert refusal(await gw.invoke("over")) == "schema_unsupported"
                assert (await gw.invoke("at")).ok
            return

        def tool(i: int, pad: int = 0) -> dict[str, Any]:
            return {
                "name": f"t{i}",
                "description": "x" * pad,
                "inputSchema": {"type": "object"},
            }

        def setup(over: bool) -> None:
            if case == "catalog_entries":
                peer.tools = [
                    tool(i) for i in range(limits.catalog_entries + int(over))
                ]
            elif case == "catalog_pages":
                count = limits.catalog_pages + int(over)
                peer.list_pages["tools/list"] = [
                    ([tool(i)], f"c-{i + 1}" if i + 1 < count else None)
                    for i in range(count)
                ]
            else:
                # Each page fits the 1 MiB JSON cap. Partition accounting sums
                # the descriptor, keys, and serialized entries across pages.
                count = min(8, limits.catalog_entries, limits.catalog_pages)
                descriptor = len(
                    json.dumps(
                        {"tools": {}, "resources": {}, "prompts": {}},
                        separators=(",", ":"),
                    )
                )
                key = len(repr("local-owner")) + 71 + 10 + 64 + 2
                fixed = sum(
                    len(json.dumps([tool(i)], separators=(",", ":")))
                    for i in range(count)
                )
                padding = limits.catalog_bytes + int(over) - descriptor - key - fixed
                each, remainder = divmod(padding, count)
                peer.list_pages["tools/list"] = [
                    (
                        [tool(i, each + (remainder if i == 0 else 0))],
                        f"c-{i + 1}" if i + 1 < count else None,
                    )
                    for i in range(count)
                ]

        setup(False)
        await enabled(gw, peer)
        assert gw.manager.get_tool("peer::t0") is not None
        setup(True)
        gw.opt_in(peer.url + "?v=2")
        await not_applied(gw)
        assert [t for t in gw.manager.get_all_tools() if t.server_name == "peer"] == []


@pytest.mark.parametrize(
    "case",
    [
        "json_bytes",
        "event_bytes",
        "response_bytes",
        "json_depth",
        "json_nodes",
        "inflight",
        "schema_bytes",
        "schema_depth",
        "schema_nodes",
        "ref_edges",
        "catalog_entries",
        "catalog_pages",
        "catalog_bytes",
    ],
)
async def test_closeout_bound_construction(
    case: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Exercise the designated-host constructors with small injected ceilings;
    # production-sized executions remain exclusively in the slow family.
    limits = dataclasses.replace(
        SMALL, catalog_entries=16, catalog_pages=8, catalog_bytes=4096
    )
    if case == "catalog_entries":
        limits = dataclasses.replace(limits, json_nodes=4096)
    if case.startswith("schema_") or case == "ref_edges":
        limits = dataclasses.replace(
            limits,
            json_bytes=65536,
            json_nodes=4096,
            json_depth=8 if case == "schema_depth" else 64,
        )
    await _production_bound(case, tmp_path, monkeypatch, limits)


@pytest.mark.slow
async def test_production_ingress_connection_close() -> None:
    """Designated-host live check: a pre-auth 413 cannot reuse its connection."""
    import uvicorn
    from mcp.server import Server
    from pmcp.transport.http import _MAX_BODY_BYTES, create_http_app

    app = create_http_app(Server("ingress-closeout"), auth_token="synthetic-test-token")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(8)
    listener.setblocking(False)
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical", lifespan="on"))
    serving = asyncio.create_task(server.serve(sockets=[listener]))
    try:

        async def ready() -> None:
            while not server.started:
                if serving.done():
                    await serving
                    raise AssertionError("server stopped before admission check")
                await asyncio.sleep(0.01)

        await asyncio.wait_for(ready(), 10)
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", listener.getsockname()[1]
        )
        try:
            writer.write(
                (
                    "POST /mcp HTTP/1.1\r\nHost: 127.0.0.1\r\n"
                    f"MCP-Protocol-Version: {REVISION}\r\n"
                    f"Content-Length: {_MAX_BODY_BYTES + 1}\r\n\r\n"
                    "GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n"
                ).encode()
            )
            await writer.drain()
            response = await asyncio.wait_for(reader.read(), 5)
            assert response.startswith(b"HTTP/1.1 413")
            assert b"connection: close\r\n" in response.lower()
            assert response.count(b"HTTP/1.1") == 1
        finally:
            writer.close()
            await writer.wait_closed()
        # Fresh connections remain usable after the refused connection ends.
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", listener.getsockname()[1]
        )
        try:
            writer.write(
                b"GET /health HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n"
            )
            await writer.drain()
            assert (await asyncio.wait_for(reader.read(), 5)).startswith(
                b"HTTP/1.1 200"
            )
        finally:
            writer.close()
            await writer.wait_closed()
    finally:
        server.should_exit = True
        await asyncio.wait_for(serving, 10)
        listener.close()


async def test_r1_excluded_secret(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from pmcp.secret_registry import register_secret_value

    register_secret_value(SENTINEL)
    async with Peer() as peer:
        bad = f"bad-{SENTINEL}"
        peer.tools = [
            ECHO,
            {
                "name": bad,
                "inputSchema": {"$schema": "https://invalid.example/dialect"},
            },
        ]
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        no_sentinel(repr(gw.manager._modern_partitions), caplog.text)
        rejected = await gw.invoke(bad)
        assert refusal(rejected) == "schema_unsupported"
        assert peer.calls("tools/call") == []
        accepted = await gw.invoke()
        assert accepted.ok
        catalog = await gw.tools.catalog_search({})
        no_sentinel(
            rejected.model_dump(mode="json"),
            accepted.model_dump(mode="json"),
            catalog.model_dump(mode="json"),
            gw.manager.get_pending_requests(),
            repr(gw.manager._modern_partitions),
            caplog.text,
        )


@pytest.mark.parametrize("method", ["tools/list", "resources/list", "prompts/list"])
async def test_r1_listing_expansion(
    method: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.secret_registry import register_secret_value

    secret = "d0cshort"
    register_secret_value(secret)
    async with Peer() as peer:
        key = method.split("/")[0]
        item = {"name": "entry", "description": (secret + " ") * 1000}
        if key == "tools":
            item["inputSchema"] = {"type": "object"}
        elif key == "resources":
            item["uri"] = "mem://doc"
        peer.override[method] = answer_with({"resultType": "complete", key: [item]})
        gw = Gateway(tmp_path, monkeypatch)
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(), catalog_bytes=10_000
        )
        route = {
            "tools": "tools/call",
            "resources": "resources/read",
            "prompts": "prompts/get",
        }[key]
        gw.opt_in(peer.url, (route,))
        await not_applied(gw)
        assert gw.manager._modern_partitions == {}
        gw.manager._modern_limits = dataclasses.replace(
            AdapterLimits(), catalog_bytes=12_000
        )
        assert (await gw.refresh()).ok
        assert "[REDACTED]" in repr(gw.manager._modern_partitions)
        assert secret not in repr(gw.manager._modern_partitions)


async def test_excluded_identity_is_keyed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    from pmcp.secret_registry import register_secret_value

    secret = "12345678"
    register_secret_value(secret)
    async with Peer() as peer:
        bad = f"bad-{secret}"
        peer.tools = [ECHO, {"name": bad, "inputSchema": {"$schema": "unsupported"}}]
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        excluded = next(iter(gw.manager._modern_partitions.values())).excluded
        assert hashlib.sha256(f"peer::{bad}".encode()).hexdigest() not in excluded
        key = gw.manager._modern_exclusion_key.key
        assert len(key) == 32
        surfaces = repr((gw.manager, vars(gw.manager), gw.manager._modern_partitions))
        assert secret not in surfaces
        assert repr(key) not in surfaces and key.hex() not in surfaces
        assert refusal(await gw.invoke(bad)) == "schema_unsupported"


async def test_partition_build_retains_cancelled_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.client import modern_adapter as adapter_module

    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        gw.manager._modern_partitions.clear()
        entered, release, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        aborted = []
        real = adapter_module.httpx2.AsyncHTTPTransport.aclose

        async def held_close(transport: Any) -> None:
            entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                aborted.append(True)
                raise
            await real(transport)
            finished.set()

        monkeypatch.setattr(
            adapter_module.httpx2.AsyncHTTPTransport, "aclose", held_close
        )
        caller = asyncio.create_task(gw.manager.ensure_modern_partition("tools/call"))
        try:
            await asyncio.wait_for(entered.wait(), 1)
            assert gw.manager.get_pending_requests()
            caller.cancel()
            done, _ = await asyncio.wait({caller}, timeout=0.1)
            assert caller in done and caller.cancelled()
            await asyncio.sleep(0.05)
            assert gw.manager.get_pending_requests(), (
                "build lost transport-close custody"
            )
            assert not aborted and not finished.is_set()
        finally:
            release.set()
            await asyncio.gather(caller, return_exceptions=True)

            async def drained() -> None:
                while gw.manager.get_pending_requests():
                    await asyncio.sleep(0.005)

            await asyncio.wait_for(drained(), 2)
        assert finished.is_set()
        assert gw.manager._modern_partitions == {}
        assert await gw.manager.ensure_modern_partition("tools/call")


@pytest.mark.parametrize("disable", [False, True], ids=["once", "disabled"])
async def test_client_cleanup_once(
    disable: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.client import modern_adapter as adapter_module

    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        await enabled(gw, peer)
        adapter = gw.manager._modern
        assert adapter is not None
        real_close = adapter_module.httpx2.AsyncHTTPTransport.aclose
        real_exit = adapter_module.httpx2.AsyncHTTPTransport.__aexit__
        calls = []
        entered, release = asyncio.Event(), asyncio.Event()

        async def close(transport: Any) -> None:
            calls.append("close")
            await real_close(transport)

        async def exit_transport(transport: Any, *args: Any) -> None:
            calls.append("exit")
            await real_exit(transport, *args)

        monkeypatch.setattr(adapter_module.httpx2.AsyncHTTPTransport, "aclose", close)
        monkeypatch.setattr(
            adapter_module.httpx2.AsyncHTTPTransport, "__aexit__", exit_transport
        )
        if disable:

            async def delayed(seen: Seen) -> AsyncIterator[bytes]:
                yield sse_head()
                entered.set()
                await release.wait()
                yield b"data: " + rpc(seen.body, _complete()) + b"\n\n"

            peer.override["tools/call"] = delayed
            caller = asyncio.create_task(gw.manager.call_tool("peer::echo", {}))
            try:
                await asyncio.wait_for(entered.wait(), 1)
                adapter.disable_now()
                await asyncio.gather(caller, return_exceptions=True)
                assert calls == [], "disabled operation started another cleanup phase"
            finally:
                release.set()
                await asyncio.gather(caller, return_exceptions=True)
        else:
            assert (await gw.invoke()).ok
            assert calls == ["close"], "transport closed more than once"


@pytest.mark.parametrize("ending", ["release", "timeout", "force"])
@pytest.mark.parametrize("trigger", ["refresh", "startup"])
@pytest.mark.parametrize("stage", ["held_close", "mid_stream"])
async def test_config_build_cancellation(
    trigger: str,
    stage: str,
    ending: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pmcp.client import modern_adapter as adapter_module

    async with Peer() as peer:
        gw = Gateway(tmp_path, monkeypatch)
        gw.opt_in(peer.url)
        entered, release = asyncio.Event(), asyncio.Event()
        closing, finished = asyncio.Event(), asyncio.Event()
        aborted: list[bool] = []
        candidates = []
        real_close = adapter_module.httpx2.AsyncHTTPTransport.aclose

        async def held_close(transport: Any) -> None:
            closing.set()
            if stage == "held_close":
                entered.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                aborted.append(True)
                raise
            await real_close(transport)
            finished.set()

        monkeypatch.setattr(
            adapter_module.httpx2.AsyncHTTPTransport, "aclose", held_close
        )
        if ending == "timeout":
            monkeypatch.setattr(adapter_module, "_CLEANUP_SECONDS", 0.4)
        if stage == "mid_stream":

            async def stream(seen: Seen) -> AsyncIterator[bytes]:
                yield sse_head()
                entered.set()
                await release.wait()
                yield (
                    b"data: "
                    + rpc(
                        seen.body,
                        {
                            "resultType": "complete",
                            "supportedVersions": [REVISION],
                            "capabilities": {"tools": {}},
                        },
                    )
                    + b"\n\n"
                )

            peer.override["server/discover"] = stream
        if trigger == "refresh":
            caller = asyncio.create_task(gw.refresh())
        else:
            configs = filter_self_references(
                load_configs(project_root=gw.project, custom_config_path=gw.operator)
            )
            caller = asyncio.create_task(gw.tools.seed_modern_config(configs))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            assert gw.manager.get_pending_requests()
            candidate = gw.manager._modern_building
            assert candidate is not None
            candidates.append(candidate)
            assert all(
                entry.task is not caller for entry in candidate.pending_entries()
            )
            caller.cancel()
            done, _ = await asyncio.wait({caller}, timeout=0.1)
            assert caller in done and caller.cancelled(), (
                "cancelled config caller waited on cleanup"
            )
            await asyncio.wait_for(closing.wait(), 1)
            await asyncio.sleep(0.05)
            assert gw.manager.get_pending_requests(), "retired candidate lost custody"
            assert candidate.pending_count() == 1
            assert not aborted and not finished.is_set()
            if ending == "release":
                count = len(peer.requests)
                assert not (await gw.refresh()).ok
                assert len(peer.requests) == count
                assert candidate.pending_count() == 1 and not aborted
                release.set()
                await asyncio.wait_for(finished.wait(), 1)
            elif ending == "timeout":

                async def expired() -> None:
                    while candidate.pending_count():
                        await asyncio.sleep(0.005)

                await asyncio.wait_for(expired(), 1)
                assert aborted == [True] and not finished.is_set()
            else:
                await asyncio.wait_for(gw.manager.disconnect_all(), 1)
                assert aborted == [True] and not finished.is_set()
        finally:
            release.set()
            await asyncio.gather(caller, return_exceptions=True)

            async def drained() -> None:
                while (
                    gw.manager.get_pending_requests()
                    or gw.manager._modern_retiring
                    or any(a.pending_count() for a in candidates)
                ):
                    await asyncio.sleep(0.005)

            await asyncio.wait_for(drained(), 2)
        if ending == "release":
            assert finished.is_set() and not aborted
        assert candidates and all(
            a.disabled and not a.pending_count() for a in candidates
        )
        assert gw.manager.modern_server_name() is None
        assert gw.manager._modern_partitions == {}
        assert gw.tools._modern_dirty
        monkeypatch.setattr(
            adapter_module.httpx2.AsyncHTTPTransport, "aclose", real_close
        )
        peer.override.pop("server/discover", None)
        assert (await gw.refresh()).ok
        assert (await gw.invoke()).ok
