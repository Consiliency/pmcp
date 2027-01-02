"""Bounded, disposable wire observations for an already authorized server.

Eligibility and credential resolution belong to the caller. This module never
looks up a server, resolves credentials, or accesses a running manager. Discovery
and initialize use separate connections; advertisements in errors prove nothing.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, AsyncIterator, Iterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from functools import partial
from io import BytesIO
import json
import logging
import math
from pathlib import Path
from typing import Any, Literal

import anyio
import httpcore2
import httpx2
import mcp.types as types
from mcp.client.sse import sse_client
from mcp.client.streamable_http import streamable_http_client
from mcp.shared.message import ClientMessageMetadata, SessionMessage
from pydantic import ValidationError

from pmcp.argument_errors import jsonrpc_envelope_problem
from pmcp.child_output import (
    detached,
    kill_process_tree_now,
    process_groups_supported,
    release,
    spawn_owned,
    trust_group,
)
from pmcp.client.manager import (
    ClientManager,
    DownstreamError,
    ManagedClient,
    _is_protocol_version_initialize_error,
    _PACKAGE_RUNNER_EXECUTABLES,
)
from pmcp.client.result_guard import (
    SUPPORTED_PROTOCOL_VERSIONS,
    UnsupportedProtocolVersion,
    UnsupportedResult,
    require_complete_result,
)
from pmcp.client.modern_adapter import (
    DEFAULT_LIMITS,
    AdapterRefused,
    ModernAdapter,
    ModernDescriptor,
)
from pmcp.config.loader import only_for_npx, withheld_beside_project
from pmcp.env_store import bind_project_root, sanitized_subprocess_env
from pmcp.manifest.installer import (
    _operator_safe,
    _render_install_argv,
    spawn_argv,
)
from pmcp.npx_start import npx_directory
from pmcp.parsing import load_json
from pmcp.types import LocalMcpServerConfig, ModernPeerConfig, ResolvedServerConfig
from pmcp.validation import normalized_executable_name

logger = logging.getLogger(__name__)

Transport = Literal["streamable-http", "sse", "stdio", "unknown"]
Reason = Literal[
    "none",
    "unavailable",
    "credential_unavailable",
    "timeout",
    "cancelled",
    "malformed",
    "unsupported",
]
_MODERN = "2026-07-28"
_MAX_SERVER_REQUESTS = 16
_MAX_LINE_BYTES = 1 << 20
_MAX_PEER_BYTES = DEFAULT_LIMITS.response_bytes
# Strong ownership through bounded cleanup after an abandoned doctor call.
# The cap includes retiring owners, so repeated cancellation cannot accumulate
# unlimited clients. No descriptors or credentials are retained after exit.
_modern_probes: set[asyncio.Task[ModernDescriptor]] = set()


def _modern_probe_done(task: asyncio.Task[ModernDescriptor]) -> None:
    _modern_probes.discard(task)
    if not task.cancelled():
        task.exception()


async def probe_modern_server(
    config: ModernPeerConfig, *, credential: str | None, timeout: float
) -> ProbeReport:
    """Observe an operator-selected HTTP peer using its actual adapter wire.

    Eligibility and credential resolution precede entry. Discovery only: no
    legacy fallback, catalog, tool execution or live-manager mutation. The
    child owns its transport; caller cancellation signals its entry scope and
    leaves bounded cleanup in custody instead of piercing it with Task.cancel.
    """
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("probe timeout must be finite and nonnegative")
    report = ProbeReport(config.server_name, "streamable-http")
    if timeout == 0:
        return replace(report, reason="timeout")
    if len(_modern_probes) >= DEFAULT_LIMITS.inflight:
        return replace(report, reason="unavailable")
    adapter = ModernAdapter(
        config,
        credential=credential,
        limits=replace(
            DEFAULT_LIMITS, control_seconds=min(timeout, DEFAULT_LIMITS.control_seconds)
        ),
    )
    operation = asyncio.create_task(adapter.discover())
    _modern_probes.add(operation)
    operation.add_done_callback(_modern_probe_done)
    try:
        done, _ = await asyncio.wait({operation}, timeout=timeout)
        if not done:
            adapter.retire_now()
            return replace(report, reason="timeout")
        operation.result()
    except asyncio.CancelledError:
        adapter.retire_now()
        raise
    except AdapterRefused as error:
        reasons: dict[str, Reason] = {
            "request_timeout": "timeout",
            "request_cancelled": "cancelled",
            "malformed_peer": "malformed",
            "budget_exceeded": "malformed",
            "unsupported_result": "unsupported",
            "unqualified_route": "unsupported",
            "redirect_refused": "unsupported",
        }
        return replace(report, reason=reasons.get(error.reason, "unavailable"))
    except Exception as error:
        return replace(report, reason=_failure_reason(error))
    return replace(report, modern_versions=[_MODERN], modern_status="observed")


@dataclass(frozen=True)
class ProbeReport:
    """Fixed, value-free diagnostics except for the caller's selected alias."""

    server: str
    transport: Transport
    modern_versions: list[str] = field(default_factory=list)
    legacy_versions: list[str] = field(default_factory=list)
    modern_status: Literal["observed", "unknown"] = "unknown"
    legacy_status: Literal["observed", "unknown"] = "unknown"
    reason: Reason = "none"


class _PeerByteBudget:
    """Count all input on one disposable connection, including initialize retries."""

    def __init__(self, scope: anyio.CancelScope | None = None) -> None:
        self.remaining = _MAX_PEER_BYTES
        self.scope = scope

    def charge(self, size: int) -> None:
        self.remaining -= size
        if self.remaining < 0:
            if self.scope is not None:
                # SDK background readers may swallow an exception or try to send
                # it before the probe has a receive stream (SSE setup).
                self.scope.cancel()
            raise ValueError("probe byte budget exceeded")


async def _stdout_lines(stdout: asyncio.StreamReader) -> AsyncIterator[bytes]:
    """Charge partial lines as they arrive, even if the peer never finishes one."""
    budget = _PeerByteBudget()
    line = bytearray()
    while chunk := await stdout.read(min(64 << 10, budget.remaining + 1)):
        for part in BytesIO(chunk):
            budget.charge(len(part))
            line.extend(part)
            terminated = part.endswith(b"\n")
            if len(line) > _MAX_LINE_BYTES + int(terminated):
                raise ValueError("probe line too long")
            if terminated:
                yield bytes(line)
                line.clear()
    if line:
        yield bytes(line)


class _BudgetedStream(httpx2.AsyncByteStream):
    def __init__(self, stream: httpx2.AsyncByteStream, budget: _PeerByteBudget) -> None:
        self.stream = stream
        self.budget = budget

    async def __aiter__(self) -> AsyncIterator[bytes]:
        chunks = self.stream.__aiter__()
        try:
            async for chunk in chunks:
                self.budget.charge(len(chunk))
                yield chunk
        finally:
            if isinstance(chunks, AsyncGenerator):
                await chunks.aclose()

    async def aclose(self) -> None:
        await self.stream.aclose()


class _Connection(ClientManager):
    """Only adapt R6's handshake I/O; never initialize a manager or its caches."""

    def __init__(self, managed: ManagedClient, read_stream: Any = None) -> None:
        self.managed = managed
        self.read_stream = read_stream
        self.request_id = 0
        self.replies_lost = False
        self.stdout_lines = (
            _stdout_lines(managed.process.stdout)
            if managed.process is not None and managed.process.stdout is not None
            else None
        )

    async def _send_request(
        self,
        managed: ManagedClient,
        method: str,
        params: dict[str, Any],
        tool_id: str = "",
        timeout_ms: int = 30000,
    ) -> dict[str, Any]:
        self.request_id += 1
        request = {
            "jsonrpc": "2.0",
            "id": self.request_id,
            "method": method,
            "params": params,
        }
        if managed.is_remote:
            assert managed.write_stream is not None
            metadata = (
                ClientMessageMetadata(
                    headers={
                        "Mcp-Protocol-Version": _MODERN,
                        "Mcp-Method": method,
                    }
                )
                if method == "server/discover"
                else None
            )
            await managed.write_stream.send(
                SessionMessage(
                    types.jsonrpc_message_adapter.validate_python(request),
                    metadata,
                )
            )
        else:
            assert managed.process is not None and managed.process.stdin is not None
            managed.process.stdin.write((json.dumps(request) + "\n").encode())
            await managed.process.stdin.drain()
        answered = 0
        while True:
            if managed.is_remote:
                incoming = await self.read_stream.receive()
                if isinstance(incoming, Exception):
                    # SDK errors can contain peer values, including prose that
                    # R6 would interpret as permission to retry initialize.
                    reason = _failure_reason(incoming)
                    if reason == "timeout":
                        raise TimeoutError("timeout probe stream") from None
                    if reason == "malformed":
                        raise ValueError("malformed probe stream") from None
                    if reason == "unsupported":
                        raise UnsupportedProtocolVersion() from None
                    raise ConnectionError("unavailable probe stream") from None
                frame = incoming.message.model_dump(by_alias=True, exclude_none=True)
            else:
                assert self.stdout_lines is not None
                line = await anext(self.stdout_lines, b"")
                if not line:
                    raise ConnectionError("probe stream closed")
                try:
                    frame = load_json(line, source="probe frame")
                except (ValueError, RecursionError):
                    # Match the live reader: banners are not protocol evidence.
                    await asyncio.sleep(0)
                    continue
            if jsonrpc_envelope_problem(frame) is not None:
                raise ValueError("malformed probe frame")
            if "method" in frame:
                if frame.get("id") is not None:
                    if answered >= _MAX_SERVER_REQUESTS:
                        raise ValueError("too many probe server requests")
                    answered += 1
                    reply = {"jsonrpc": "2.0", "id": frame["id"]}
                    if frame["method"] == "ping":
                        reply["result"] = {}
                    else:
                        reply["error"] = {"code": -32601, "message": "Method not found"}
                    if managed.is_remote:
                        assert managed.write_stream is not None
                        await managed.write_stream.send(
                            SessionMessage(
                                types.jsonrpc_message_adapter.validate_python(reply)
                            )
                        )
                    elif not self.replies_lost:
                        assert (
                            managed.process is not None
                            and managed.process.stdin is not None
                        )
                        try:
                            managed.process.stdin.write(
                                (json.dumps(reply) + "\n").encode()
                            )
                            await managed.process.stdin.drain()
                        except TimeoutError:
                            raise
                        except OSError:
                            # A reply is a courtesy, not evidence. A peer that
                            # stops reading must not turn what it already wrote
                            # (e.g. one request too many) into "unavailable";
                            # keep classifying its output until EOF or deadline.
                            self.replies_lost = True
                continue
            if "error" in frame and frame.get("id") is None:
                raise ValueError("malformed probe frame")
            if frame.get("id") != self.request_id:
                continue
            if "error" in frame:
                # Reduce peer prose/data to R6's bounded negotiation signals.
                error = _probe_error(frame["error"])
                raise error
            result = frame["result"]
            if not isinstance(result, dict):
                raise ValueError("malformed probe result")
            # Evidence cannot be an omitted selection: pmcp's offer is not a
            # revision observed on the wire.
            if method == "initialize" and not isinstance(
                result.get("protocolVersion"), str
            ):
                raise ValueError("missing probe selection")
            _validate_result(result, modern=method == "server/discover")
            return result

    async def observe(self, modern: bool) -> list[str]:
        if modern:
            result = await self._send_request(
                self.managed,
                "server/discover",
                {
                    "_meta": {
                        "io.modelcontextprotocol/protocolVersion": _MODERN,
                        "io.modelcontextprotocol/clientInfo": {
                            "name": "pmcp-probe",
                            "version": "1",
                        },
                        "io.modelcontextprotocol/clientCapabilities": {},
                    },
                },
            )
            discovery = types.DiscoverResult.model_validate(result, by_name=False)
            # Only recognized revisions may leave the module: arbitrary peer
            # strings in a supportedVersions list can themselves be secrets.
            versions = [v for v in discovery.supported_versions if v == _MODERN]
            if not versions or discovery.result_type != "complete":
                raise UnsupportedProtocolVersion()
            return list(dict.fromkeys(versions))
        await self._send_initialize(self.managed)
        assert self.managed.status.protocol_version is not None
        return [self.managed.status.protocol_version]


@asynccontextmanager
async def _connection(
    config: ResolvedServerConfig,
    *,
    project_root: Path | None = None,
    timeout: float = 3.0,
) -> AsyncIterator[_Connection]:
    effective = config.config
    if isinstance(effective, LocalMcpServerConfig):
        if normalized_executable_name(effective.command) in _PACKAGE_RUNNER_EXECUTABLES:
            logger.warning(
                f"Spawning {_operator_safe(config.name)}: "
                f"{_render_install_argv([effective.command, *effective.args])}"
            )
        beside = withheld_beside_project(config, project_root)
        env = sanitized_subprocess_env(
            effective.env,
            bind_project_root(project_root),
            withheld=(*config.withheld_env, *beside),
        )
        argv = spawn_argv(
            [effective.command, *effective.args],
            config.key_argument,
            env,
            project_root,
        )
        cwd = npx_directory(
            argv,
            effective.cwd,
            env,
            only_for_npx(config, beside),
            config.of_project,
        )
        process = await spawn_owned(
            lambda: asyncio.create_subprocess_exec(
                *argv,
                cwd=cwd,
                env=env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                limit=_MAX_LINE_BYTES,
                **detached(),
            )
        )
        pgid = process.pid if process_groups_supported() else None
        trust_group(process, pgid)
        try:
            yield _Connection(ManagedClient(config=config, process=process))
        finally:
            # Synchronous first, including cancellation: no child can keep
            # running or hold a pipe while a cancelled caller unwinds.
            kill_process_tree_now(process, group_pgid=pgid)
            release(process)
    else:
        async with AsyncExitStack() as stack:
            scope = stack.enter_context(anyio.CancelScope())
            client_factory = partial(_http_client, budget=_PeerByteBudget(scope))
            if effective.type in ("http", "streamable-http"):
                client = await stack.enter_async_context(
                    client_factory(effective.headers)
                )
                context = streamable_http_client(
                    effective.url,
                    http_client=client,
                    terminate_on_close=True,
                )
            else:
                context = sse_client(
                    effective.url,
                    headers=effective.headers,
                    httpx_client_factory=client_factory,
                    timeout=timeout,
                    sse_read_timeout=timeout,
                )
            streams = await stack.enter_async_context(context)
            read_stream, write_stream = streams[:2]
            yield _Connection(
                ManagedClient(
                    config=config,
                    is_remote=True,
                    write_stream=write_stream,
                ),
                read_stream,
            )
        if scope.cancel_called:
            raise ValueError("probe byte budget exceeded")


def _http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    *,
    budget: _PeerByteBudget,
) -> httpx2.AsyncClient:
    async def bound_body(response: httpx2.Response) -> None:
        if response.headers.get("content-encoding", "identity").strip().lower() not in (
            "",
            "identity",
        ):
            # A compressed body could expand beyond the raw stream budget.
            assert budget.scope is not None
            budget.scope.cancel()
            raise ValueError("encoded probe response")
        if response.is_stream_consumed:
            budget.charge(len(response.content))
        else:
            assert isinstance(response.stream, httpx2.AsyncByteStream)
            response.stream = _BudgetedStream(response.stream, budget)

    request_headers = httpx2.Headers(headers)
    request_headers["Accept-Encoding"] = "identity"
    return httpx2.AsyncClient(
        headers=request_headers,
        timeout=timeout,
        auth=auth,
        event_hooks={"response": [bound_body]},
    )


def _probe_error(error: dict[str, Any]) -> DownstreamError:
    """Keep only fixed code/prose and recognized fallback revisions."""
    code = next(
        (
            known
            for known in (-32700, -32600, -32601, -32602, -32001, -32022)
            if error["code"] == known
        ),
        -32603,
    )
    data = error.get("data")
    supported = data.get("supported") if isinstance(data, dict) else None
    hints = None
    if code == -32602:
        if (
            isinstance(supported, list)
            and supported
            and all(isinstance(v, str) for v in supported)
        ):
            # Preserve a typed refusal when none of our legacy revisions match.
            hints = {
                "supported": [v for v in SUPPORTED_PROTOCOL_VERSIONS if v in supported]
                or [_MODERN]
            }
        elif _is_protocol_version_initialize_error(
            DownstreamError(error["message"], code=code)
        ):
            hints = {"supported": ["2024-11-05"]}
    return DownstreamError("probe request failed", code=code, data=hints)


def _validate_result(result: dict[str, Any], *, modern: bool) -> None:
    invalid = False
    try:
        if modern:
            types.DiscoverResult.model_validate(result, by_name=False)
        else:
            types.InitializeResult.model_validate(result, by_name=False)
    except ValidationError:
        invalid = True
    # Outside the handler: neither context nor prose may feed R6's fallback.
    if invalid:
        raise ValueError("malformed probe result") from None
    unsupported = None
    try:
        # The envelope classifier is revision-independent after its legacy gate.
        require_complete_result(
            result, method="tools/call", protocol_version="2025-11-25"
        )
    except UnsupportedResult as error:
        unsupported = error.reason
    if unsupported is not None:
        raise UnsupportedResult(unsupported) from None


async def _attempt(
    config: ResolvedServerConfig, modern: bool, *, project_root: Path, timeout: float
) -> list[str]:
    async with _connection(
        config, project_root=project_root, timeout=timeout
    ) as connection:
        return await connection.observe(modern)


def _probe_exception_leaves(error: BaseException) -> Iterator[BaseException]:
    """Walk every group leaf without recursion or reading exception text."""
    pending: list[BaseException] = [error]
    while pending:
        leaf = pending.pop()
        nested = getattr(leaf, "exceptions", None)
        if (
            isinstance(nested, (tuple, list))
            and nested
            and all(isinstance(item, BaseException) for item in nested)
        ):
            pending.extend(nested)
            continue
        yield leaf


def _failure_reason(error: Exception) -> Reason:
    # Within one attempt: timeout > malformed > unsupported > unavailable.
    # A transport/cleanup leaf must not hide a more specific sibling failure.
    reasons: set[Reason] = {"unavailable"}
    for leaf in _probe_exception_leaves(error):
        if isinstance(
            leaf,
            (
                asyncio.TimeoutError,
                TimeoutError,
                httpx2.TimeoutException,
                httpcore2.TimeoutException,
            ),
        ):
            reasons.add("timeout")
        elif isinstance(leaf, (UnsupportedProtocolVersion, UnsupportedResult)):
            reasons.add("unsupported")
        elif isinstance(leaf, DownstreamError):
            if leaf.code in (-32022, -32601, -32602):
                reasons.add("unsupported")
            elif leaf.code == -32001:
                reasons.add("timeout")
            elif leaf.code in (-32700, -32600):
                reasons.add("malformed")
        elif isinstance(leaf, ValueError):
            reasons.add("malformed")
    for reason in ("timeout", "malformed", "unsupported"):
        if reason in reasons:
            return reason
    return "unavailable"


def probe_transport(config: ResolvedServerConfig) -> Transport:
    """Transport of a selected eligible definition, even if auth is unavailable."""
    effective = config.config
    return (
        "stdio"
        if isinstance(effective, LocalMcpServerConfig)
        else (
            "streamable-http"
            if effective.type in ("http", "streamable-http")
            else "sse"
        )
    )


async def probe_server(
    config: ResolvedServerConfig,
    *,
    timeout: float = 3.0,
    project_root: Path | None = None,
) -> ProbeReport:
    """Observe a preauthorized, fully resolved target within one total budget.

    Callers must enforce policy/trust and resolve env/headers before entry. No
    credentials are resolved here; child env uses the standard secret stripping.
    External cancellation propagates after disposal; our deadline returns a
    metadata-only timeout report, preserving earlier observations.
    """
    transport = probe_transport(config)
    if config.credential_unavailable is not None:
        return ProbeReport(config.name, transport, reason="credential_unavailable")
    if not math.isfinite(timeout) or timeout < 0:
        raise ValueError("probe timeout must be finite and nonnegative")
    project_root = bind_project_root(project_root)
    deadline = asyncio.get_running_loop().time() + timeout
    observed: list[list[str]] = [[], []]
    reason: Reason = "none"
    for index, modern in enumerate((True, False)):
        remaining = deadline - asyncio.get_running_loop().time()
        failure: Reason = "none"
        if remaining <= 0:
            failure = "timeout"
        else:
            try:
                # The deadline's cancel scope and every transport context have
                # the same owner task. Unwind before producing any report.
                # AnyIO owns and clears only its deadline cancellation count
                # (Task.uncancel); external cancellation propagates.
                with anyio.fail_after(remaining):
                    observed[index] = await _attempt(
                        config, modern, project_root=project_root, timeout=remaining
                    )
            except Exception as error:
                failure = _failure_reason(error)
        if reason == "none" and failure != "none":
            reason = failure
    return ProbeReport(
        config.name,
        transport,
        observed[0],
        observed[1],
        "observed" if observed[0] else "unknown",
        "observed" if observed[1] else "unknown",
        reason,
    )
