"""Server installer - platform-specific MCP server installation with background jobs."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shlex
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from collections.abc import Mapping
from typing import Any, Literal

from pmcp.child_output import (
    abandon_pending_spawns,
    detached,
    kill_tree,
    owned,
    release,
    spawn_owned,
)
from pmcp.argument_errors import exception_text, safe_exc_info
from pmcp.env_store import (
    resolve_scope_path,
    package_key_values,
    sanitized_subprocess_env,
)
from pmcp.auth import sanitize_auth_diagnostic
from pmcp.auth_check import SpawnEvidence, spawn_credential
from pmcp.config.loader import (
    add_further_vars,
    catalog_key_lookup,
    consumer_source_kind,
    failed_start_hint,
    has_further_vars,
    has_own_settings,
    project_decides,
    mixes_command_lines,
    manifest_auth_check,
    missing_vars,
    var_hint,
    only_for_npx,
    report_failed_start,
    withheld_at_start,
    withheld_keys,
)
from pmcp.credential_state import (
    OWN_COMMAND_LINE,
    CredentialUnavailableError,
    VariableReason,
)
from pmcp.manifest.environment import Platform
from pmcp.secret_refs import (
    SpawnSecrets,
    require_resolved,
    resolve_spawn_env,
    static_failure,
)
from pmcp.secret_registry import redact_registered, register_secret_value
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from pmcp.manifest.loader import (
    ServerConfig,
    auth_check_env_vars,
    credential_lookup_keys,
    credential_name,
    found_server_keys,
    own_overlay_key,
    requires_credential,
    is_usable_credential_value,
    key_argument,
    users_overlay_vars,
    with_usable_key,
    withheld_env_vars,
)
from pmcp.npx_start import npx_directory
from pmcp.parsing import load_json
from pmcp.validation import (
    is_valid_package_version,
    normalized_executable_name,
    parse_package_spec,
    unwrapped_argv,
)
from pmcp.waits import bounded_wait

logger = logging.getLogger(__name__)

# Heartbeat timeout - kill if no output for this long
HEARTBEAT_TIMEOUT = 120  # seconds

# How long an npx job may take in all until its server answers. It ends one that
# keeps writing output and never answers.
NPX_ANSWER_SECONDS = 600.0

# Time to wait before assuming uvx server is ready (it is not asked, as npx is)
UVX_STARTUP_SECONDS = 3

# How often the monitor looks at the process and its timers while the output is
# quiet. An exit is not always announced: on Python 3.12 `Process.wait()` also
# waits for the pipes to close, which a grandchild can hold open.
MONITOR_POLL_SECONDS = 1.0

# How long, after the installer exited, the monitor may take to read what it
# left in its pipes. A grandchild that keeps a pipe open delays the result by
# this much at most.
EXIT_DRAIN_SECONDS = 2.0

# How long a `server_ready` job's running server waits to be adopted by
# `gateway.provision_status` before it is killed with its group (round 9,
# grok F001): the job owns the process until the handoff, and an owner that
# is never asked for it must not keep it running forever.
HANDOFF_DEADLINE_SECONDS = 600.0

_REDACTED = "<redacted>"

# The longest line of output that is kept and shown.
KEPT_LINE_BYTES = 64 * 1024

# Kept in place of a longer line, or of what follows a cut in one.
_CUT_LINE_END = "(the end of an over-long line was left out)"

# Flag literals shown as themselves wherever they appear. Frozen: widening this set
# widens what an install log line can disclose.
_SHOWN_FLAGS = frozenset({"-y", "--yes", "--quiet"})
# Shown by NAME only; its value -- the next argument, or the text after ``=`` --
# is always redacted, because a registry URL can carry ``user:password@``.
_REGISTRY_FLAG = "--registry"


def _operator_safe(value: str) -> str:
    """Render a manifest- or agent-supplied string for an operator's log line.

    Each non-printable character (CR, LF, ESC, C1 controls such as U+009B, bidi
    overrides, zero-width characters) is replaced by its backslash escape, so the
    value cannot overwrite, split or reorder the line; the result is then always
    shell-quoted, because operators copy log lines. Escape first, quote last.
    """
    from pmcp.display import display_safe

    return shlex.quote(display_safe(value))


def _pinned_package_spec(arg: str) -> str | None:
    """*arg* if it is a pinned ``name@resolved_version`` fit to show, else None."""
    try:
        _name, version = parse_package_spec(arg)
    except ValueError:
        return None
    if version is None or not is_valid_package_version(version):
        return None
    return arg


#: Ends the error of an npx job that ran out of time.
_NO_ANSWER = (
    ": the server did not answer pmcp's `initialize` request. If the package was "
    "still being downloaded, try again."
)


def _runs_npx(argv: list[str]) -> bool:
    return normalized_executable_name(unwrapped_argv(argv)[0]) == "npx"


def _read_limit(asks: bool) -> int:
    """How long a line of a job's output may be to be read: a server's answer is
    read under the limit of the client that would otherwise read it."""
    from pmcp.client.manager import _stdio_read_limit

    return _stdio_read_limit() if asks else KEPT_LINE_BYTES


def _ask(process: asyncio.subprocess.Process) -> int | None:
    """Send the server ``initialize``; the request's id. It is random, so that
    printed text cannot pass for the answer (Consiliency/pmcp#328)."""
    from pmcp.client.manager import initialize_params, new_request_id

    if process.stdin is None:
        return None
    request_id = new_request_id()
    request = {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "initialize",
        "params": initialize_params(),
    }
    process.stdin.write(json.dumps(request).encode() + b"\n")
    return request_id


def _answer_ping(process: asyncio.subprocess.Process, request_id: object) -> None:
    """A server may wait for this before it answers. The client that adopts the
    process answers what comes later."""
    stdin = process.stdin
    # Not for a server that sends and does not read.
    if stdin is None or stdin.transport.get_write_buffer_size() > KEPT_LINE_BYTES:
        return
    reply = {"jsonrpc": "2.0", "id": request_id, "result": {}}
    stdin.write(json.dumps(reply).encode() + b"\n")


def _frame(line: bytes) -> dict[str, Any]:
    """The JSON object that ``line`` is, or an empty one."""
    try:
        frame = load_json(line.decode("utf-8", "replace"), source="server output")
    except (ValueError, RecursionError):
        return {}
    return frame if isinstance(frame, dict) else {}


def refusal_in(answered: tuple[int, bytes] | None) -> str | None:
    """What a server said that answered ``initialize`` with an error, for one
    that exited before a client could read it."""
    error = _frame(answered[1]).get("error") if answered else None
    if not isinstance(error, dict):
        return None
    return sanitize_auth_diagnostic(error.get("message") or "it gave no reason")


def _render_install_argv(argv: list[str]) -> str:
    """The argv an install spawn is about to execute, secret-safe by construction.

    Shown: the executable (escaped), the frozen flag literals, ``--registry``'s
    name, and the package slot when it holds a pinned ``name@resolved_version``.
    Everything else is ``<redacted>``.

    The package slot is identified by POSITION -- the first argument after the
    leading run of frozen flags (and ``--registry``'s value), which is where
    registration pins the spec (``["npx", "-y", "name@version"]``) -- and never
    by what an argument looks like. In ``npx -y pkg@1.2.3 --token abcdef0123456789``
    the token is a valid package name, so a "looks like a package" rule would log
    the credential. A credential ahead of the package takes the slot itself, and
    then nothing but frozen literals is shown.
    """
    if not argv:
        return ""
    rendered = [_operator_safe(argv[0])]
    slot_open = True
    registry_value_next = False
    for arg in argv[1:]:
        if registry_value_next:
            registry_value_next = False
            rendered.append(_REDACTED)
        elif arg in _SHOWN_FLAGS:
            rendered.append(arg)
        elif arg == _REGISTRY_FLAG:
            rendered.append(arg)
            registry_value_next = True
        elif arg.startswith(_REGISTRY_FLAG + "="):
            rendered.append(f"{_REGISTRY_FLAG}={_REDACTED}")
        elif slot_open:
            slot_open = False
            spec = _pinned_package_spec(arg)
            rendered.append(_operator_safe(spec) if spec is not None else _REDACTED)
        else:
            rendered.append(_REDACTED)
    return " ".join(rendered)


class InstallError(Exception):
    """Error during server installation."""

    pass


class MissingApiKeyError(Exception):
    """API key required but not set."""

    def __init__(
        self,
        env_var: str,
        env_instructions: str,
        env_path: Path,
        next_step: str | None = None,
    ):
        self.env_var = env_var
        self.next_step = next_step
        self.env_instructions = env_instructions
        self.env_path = env_path
        super().__init__(
            f"Missing required environment variable: {env_var}. Add it to {env_path}."
        )


@dataclass
class InstallJob:
    """Tracks a running installation job."""

    id: str
    server_name: str
    # `adopting`: handed to ClientManager, which owns the process from that
    # moment (round 10); the job no longer kills it.
    status: Literal[
        "pending",
        "installing",
        "server_ready",
        "adopting",
        "complete",
        "failed",
        "timeout",
    ] = "pending"
    progress: int = 0  # 0-100
    output_lines: list[str] = field(default_factory=list)
    last_heartbeat: float = field(default_factory=time.time)
    started_at: float = field(default_factory=time.time)
    process: asyncio.subprocess.Process | None = None
    error: str | None = None
    command: str = ""  # The command used (e.g., "uvx", "npx")
    # It runs npx, by that name or as `cmd /c npx`: its server is asked.
    asks: bool = False
    server_config: ServerConfig | None = field(default=None, repr=False)
    # What the spawned server was really started with, for the provider check,
    # kept until the handoff (Consiliency/pmcp#487 plan 3.8).
    spawn_evidence: SpawnEvidence | None = field(default=None, repr=False)
    # An npx server's answer to the `initialize` that the job sent: the request's
    # id and the line, for the client that adopts the process.
    answered: tuple[int, bytes] | None = field(default=None, repr=False)
    # What the log says beside the error if its server does not start, and
    # whether it was said (`config.loader.failed_start_hint`).
    left_out: str = ""
    keys_left_out: bool = False
    _monitor_task: asyncio.Task | None = field(default=None, repr=False)
    _handoff_deadline: asyncio.Task | None = field(default=None, repr=False)

    def report_failed_start(self) -> None:
        """Its process ended, or was ended, before its server was ready."""
        report_failed_start(self.server_name, self.left_out)
        self.keys_left_out = bool(self.left_out)


class JobManager:
    """Manages background installation jobs."""

    _instance: JobManager | None = None
    _jobs: dict[str, InstallJob]

    def __new__(cls) -> JobManager:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._jobs = {}
        return cls._instance

    @classmethod
    def get_instance(cls) -> JobManager:
        """Get the singleton instance."""
        return cls()

    def get_job(self, job_id: str) -> InstallJob | None:
        """Get a job by ID."""
        return self._jobs.get(job_id)

    def get_all_jobs(self) -> list[InstallJob]:
        """Get all jobs."""
        return list(self._jobs.values())

    async def start_install(
        self,
        server_config: ServerConfig,
        platform: Platform,
        project_root: Path | None = None,
    ) -> str:
        """Start a background installation job.

        Returns:
            Job ID for tracking progress
        """
        # Check API key first
        await check_api_key(server_config, project_root)

        # Get platform-specific install command
        install_cmd = server_config.install.get(platform)
        if not install_cmd:
            if platform == "wsl":
                install_cmd = server_config.install.get("linux")

        if not install_cmd:
            raise InstallError(
                f"No install command for {server_config.name} on {platform}"
            )

        # Create job
        job_id = str(uuid.uuid4())[:8]
        job = InstallJob(
            id=job_id,
            server_name=server_config.name,
            status="pending",
            command=install_cmd[0] if install_cmd else "",
            asks=_runs_npx(install_cmd),
            server_config=server_config,
        )
        self._jobs[job_id] = job

        try:
            # Logged inside the try and ahead of the spawn, so a spawn that raises
            # (e.g. FileNotFoundError) still leaves a record of what was attempted.
            logger.warning(
                f"Starting install job {job_id} for {_operator_safe(server_config.name)}: "
                f"{_render_install_argv(install_cmd)}"
            )
            # Start subprocess with stdin/stdout/stderr pipes
            # stdin is needed for JSON-RPC communication after server starts
            # stderr is separate so ClientManager can read it independently
            # References resolved first, outside any lock, failing closed
            # before the spawn (Consiliency/pmcp#487 plan 3.5).
            secrets = await resolve_install_secrets(server_config, project_root)
            captured: list[SpawnEvidence] = []
            child_env = build_install_child_env(
                server_config, project_root, secrets=secrets, captured=captured
            )
            argv = spawn_argv(
                install_cmd,
                key_argument(server_config, install_cmd),
                child_env,
                project_root,
            )
            cwd = npx_directory(
                argv,
                None,
                child_env,
                _only_for_npx(server_config, project_root),
                project_decides(server_config),
            )
            job.left_out = failed_start_hint(
                _install_spawn_config(server_config, project_root), project_root
            )
            process = await spawn_owned(
                lambda: asyncio.create_subprocess_exec(
                    *argv,
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=child_env,
                    cwd=cwd,
                    limit=_read_limit(job.asks),
                    # No controlling terminal (Consiliency/pmcp#388 round 5).
                    **detached(),
                )
            )
            job.process = process
            job.spawn_evidence = captured[0] if captured else None
            job.status = "installing"
            job.last_heartbeat = time.time()

            # Start monitoring task with exception isolation
            job._monitor_task = asyncio.create_task(
                self._monitor_install(job),
                name=f"install-monitor-{job_id}",
            )
            # Add callback to handle task exceptions without crashing gateway
            job._monitor_task.add_done_callback(
                lambda t: self._handle_task_exception(t, job)
            )

        except FileNotFoundError as e:
            job.status = "failed"
            job.error = f"Command not found: {exception_text(e)}"
            logger.error(f"Install job {job_id} failed: {job.error}")

        except Exception as e:
            job.status = "failed"
            job.error = exception_text(e)[:300]
            logger.error(f"Install job {job_id} failed: {job.error}")

        return job_id

    def _handle_task_exception(self, task: asyncio.Task, job: InstallJob) -> None:
        """Handle exceptions from monitor task without crashing gateway."""
        if job.status not in ("server_ready", "adopting"):
            job.spawn_evidence = None  # nothing will be adopted
            job.answered = None
        try:
            exc = task.exception()
            if exc:
                logger.error(
                    f"Install job {job.id} task crashed: {exception_text(exc)}"
                )
                if job.status == "installing":
                    job.status = "failed"
                    job.error = f"Monitor task crashed: {exception_text(exc)}"
                # Kill subprocess if still running (but NOT if server_ready - it's being handed off)
                if (
                    job.status != "server_ready"
                    and job.process
                    and job.process.returncode is None
                ):
                    try:
                        # The whole group: an npm lifecycle script or a
                        # node-gyp build it started too (round 6, claude N-B).
                        kill_tree(job.process)
                        release(job.process)
                    except Exception as e:
                        logger.debug(f"task cleanup error: {exception_text(e)}")
        except asyncio.CancelledError:
            # Task was cancelled, not an error
            pass
        except asyncio.InvalidStateError:
            # Task not done yet, shouldn't happen in done callback
            pass

    async def _monitor_install(self, job: InstallJob) -> None:
        """Monitor subprocess output as heartbeat, kill on timeout.

        Reads from both stdout and stderr - npx writes progress to stderr,
        but the MCP server writes startup message to stdout.

        An npx command downloads a package and runs its server, and neither has
        to say so. It is asked with `initialize`, as a server that the client
        manager starts is: the request waits in the pipe until the server reads
        it, and its answer, not a text, says that the server is ready.

        This method is fully isolated - all exceptions are caught and logged,
        never propagated to crash the gateway.
        """
        process = job.process
        if not process or not process.stdout:
            job.status = "failed"
            job.error = "No process to monitor"
            return

        asked = _ask(process) if job.asks else None
        # Detect uvx-based servers (they don't output startup messages)
        is_uvx = asked is None and "uvx" in job.command.lower()
        # Durations are monotonic: after a suspend or a clock change, wall time
        # would make a healthy installer look stalled.
        start_time = last_output = time.monotonic()

        # Create tasks to read from both streams
        async def read_line(
            stream: asyncio.StreamReader, name: str
        ) -> tuple[str, bytes | None]:
            """Read a line from a stream, return (stream_name, line)."""
            try:
                line = await stream.readline()
                return (name, line)
            except Exception as e:
                logger.debug(f"stream reader error: {exception_text(e)}")
                return (name, None)

        # The pipes still open, and the one pending read of each. A pipe at its
        # end is dropped: reading it again returns at once, forever.
        streams = {
            name: stream
            for name, stream in (("stdout", process.stdout), ("stderr", process.stderr))
            if stream is not None
        }
        reads: dict[str, asyncio.Task[tuple[str, bytes | None]]] = {}
        last_stderr: str | None = None
        # The pipes inside a line that passed the reader's limit. The reader
        # drops what it held and returns the rest as if it were a line. A
        # secret across the cut is only partly in it, which the exact-value
        # redaction does not match, so that rest is never kept or logged.
        cut: set[str] = set()

        def start_reads() -> None:
            for name, stream in streams.items():
                if name not in reads:
                    reads[name] = asyncio.create_task(read_line(stream, name))

        def take_line(name: str) -> str | None:
            """Keep the line a finished read returned, redacted; return it."""
            nonlocal last_stderr, last_output
            line = reads.pop(name).result()[1]
            if not line:
                broken = streams[name].exception()
                if line is not None or broken is not None:
                    del streams[name]  # at its end, or broken for good
                else:  # a line over the reader's limit is output all the same
                    last_output = time.monotonic()
                    # Again for each further cut in the same line. If the
                    # reader had its newline already, the next whole line is
                    # left out needlessly: the reader does not tell.
                    cut.add(name)
                return None
            # Got output - update heartbeat
            job.last_heartbeat = time.time()
            last_output = time.monotonic()
            if asked is not None and name == "stdout":
                frame = _frame(line)
                if "method" not in frame and frame.get("id") == asked:
                    job.answered = (asked, line)
                    return None
                if frame.get("method") == "ping" and "id" in frame:
                    _answer_ping(process, frame["id"])
            try:
                decoded = line.decode().strip()
            except Exception:
                decoded = str(line)
            # Exact-value redaction of resolved secrets before
            # the line is kept, logged or shown (plan 3.7).
            decoded = redact_registered(decoded)
            rest_of_cut_line = name in cut or len(line) > KEPT_LINE_BYTES
            cut.discard(name)  # it ended here, at a newline or with the pipe
            if not decoded:
                return None
            shown = _CUT_LINE_END if rest_of_cut_line else decoded
            job.output_lines.append(f"[{name}] {shown}")
            # Keep last 20 lines
            job.output_lines = job.output_lines[-20:]
            if name == "stderr" and not rest_of_cut_line:
                last_stderr = job.output_lines[-1]
            # Try to parse progress from npm output
            try:
                job.progress = self._parse_progress(decoded, job.progress)
            except Exception:
                pass
            logger.debug(f"Install {job.id} [{name}]: {shown}")
            return decoded  # only to recognise a server start; never shown

        exited = asyncio.create_task(process.wait())
        try:
            try:
                while process.returncode is None and not exited.done():
                    start_reads()

                    # Wait for output, the exit, or the next look at the timers
                    quiet_limit = UVX_STARTUP_SECONDS if is_uvx else HEARTBEAT_TIMEOUT
                    done, _ = await asyncio.wait(
                        {exited, *reads.values()},
                        timeout=min(MONITOR_POLL_SECONDS, quiet_limit),
                        return_when=asyncio.FIRST_COMPLETED,
                    )

                    if not done:
                        # Timeout - no output from either stream
                        elapsed_since_heartbeat = time.monotonic() - last_output
                        elapsed_since_start = time.monotonic() - start_time

                        # For uvx servers: ready after process runs stable for UVX_STARTUP_SECONDS
                        if is_uvx and elapsed_since_start >= UVX_STARTUP_SECONDS:
                            if process.returncode is None:
                                logger.info(
                                    f"Install {job.id}: uvx server ready (process stable for {elapsed_since_start:.1f}s)"
                                )
                                job.status = "server_ready"
                                job.progress = 100
                                return
                            # Process exited - will be handled below

                        # For uvx, keep polling until UVX_STARTUP_SECONDS
                        if is_uvx and elapsed_since_start < UVX_STARTUP_SECONDS:
                            continue

                        # Regular heartbeat timeout check
                        if (
                            process.returncode is None
                            and elapsed_since_heartbeat >= HEARTBEAT_TIMEOUT
                        ):
                            logger.warning(
                                f"Install job {job.id} stalled (no output for {elapsed_since_heartbeat:.0f}s), killing"
                            )
                            try:
                                await self._safe_terminate_process(
                                    process, job.id, force=True
                                )
                            finally:  # also when this wait is cancelled
                                job.status = "timeout"
                                job.error = f"Installation stalled (no output for {HEARTBEAT_TIMEOUT}s)"
                                if asked is not None:
                                    job.error += _NO_ANSWER
                                job.report_failed_start()
                            return

                    if (
                        asked is not None
                        and time.monotonic() - start_time >= NPX_ANSWER_SECONDS
                    ):
                        try:
                            await self._safe_terminate_process(
                                process, job.id, force=True
                            )
                        finally:
                            job.status = "timeout"
                            job.error = (
                                f"Not ready after {NPX_ANSWER_SECONDS:.0f}s{_NO_ANSWER}"
                            )
                            job.report_failed_start()
                        return

                    # Process completed reads
                    for name in [n for n, read in reads.items() if read in done]:
                        decoded = take_line(name)
                        # Check both stdout AND stderr for server started
                        # (some servers like memory-mcp write startup to stderr)
                        if job.answered or (
                            asked is None
                            and decoded
                            and self._is_server_started(decoded)
                        ):
                            logger.info(
                                f"Install {job.id}: Server started on {name}, ready for handoff"
                            )
                            job.status = "server_ready"
                            job.progress = 100
                            # DON'T terminate - process stays running for ClientManager
                            return

                # Exited. What it wrote last -- for a fast failure, all it
                # wrote -- may still be unread: read on to the end of both
                # pipes. An unfinished line in a pipe still held open at the
                # bound is not shown: cut there, it could hold part of a
                # secret, which the exact-value redaction does not match.
                loop = asyncio.get_running_loop()
                drain_until = loop.time() + EXIT_DRAIN_SECONDS
                while streams and (left := drain_until - loop.time()) > 0:
                    start_reads()
                    finished, _ = await asyncio.wait(
                        reads.values(),
                        timeout=left,
                        return_when=asyncio.FIRST_COMPLETED,
                    )
                    for name in [n for n, read in reads.items() if read in finished]:
                        take_line(name)

            except asyncio.CancelledError:
                raise  # the job is ended by the handler below

            finally:
                # On every exit, the handoff included: no read left behind may
                # take a line from the process's next owner.
                for task in (exited, *reads.values()):
                    task.cancel()

            # Process finished - check return code
            try:
                await bounded_wait(process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                logger.warning(f"Install {job.id}: Process didn't exit cleanly")
                await self._safe_terminate_process(process, job.id, force=True)

            refusal = refusal_in(job.answered)
            if process.returncode == 0 and refusal is None:
                job.status = "complete"
                job.progress = 100
                logger.info(f"Install job {job.id} completed successfully")
            else:
                job.status = "failed"
                job.error = f"Process exited with code {process.returncode}"
                # The last stderr line, where installers put the reason, and
                # the last line of all when that is another one: the two pipes
                # are read independently, so their relative order is not known.
                last = job.output_lines[-1:]
                reason = [refusal] if refusal else []
                reason += [last_stderr] if last_stderr else []
                reason += [line for line in last if line != last_stderr]
                if reason:
                    job.error += f": {'; '.join(reason)}"
                logger.error(f"Install job {job.id} failed: {job.error}")
                job.report_failed_start()

        except asyncio.CancelledError:
            # Task was cancelled - clean up
            logger.info(f"Install job {job.id} monitor cancelled")
            try:
                await self._safe_terminate_process(process, job.id, force=True)
            finally:  # a second cancel must not leave the job "installing"
                job.status = "failed"
                job.error = "Installation cancelled"

        except Exception as e:
            logger.error(
                f"Install job {job.id} monitor error: {exception_text(e)}",
                exc_info=safe_exc_info(e),
            )
            job.status = "failed"
            job.error = exception_text(e)
            # Try to clean up process
            await self._safe_terminate_process(process, job.id, force=True)

        finally:
            if job.status == "server_ready":
                self._start_handoff_deadline(job)
            # Only clear process if NOT server_ready (process needed for handoff)
            if job.status != "server_ready":
                # Every exit but the handoff: whatever the install left
                # running is killed, synchronously (round 8, codex F003),
                # and its pipes closed (round 10, codex F001).
                kill_tree(process)
                release(process)
                job.process = None  # Allow GC

    def _start_handoff_deadline(self, job: InstallJob) -> None:
        """Kill a `server_ready` job's server, with its group, if it is not
        adopted within :data:`HANDOFF_DEADLINE_SECONDS` (round 9, grok F001).
        The adoption cancels this."""

        async def expire() -> None:
            expired = False
            try:
                await asyncio.sleep(HANDOFF_DEADLINE_SECONDS)
                expired = True
            finally:
                # On expiry -- and on any other end of this task while the
                # job still owns its server: a cancellation at gateway
                # shutdown (round 13, claude F001). The handoff and
                # `cancel_job` take the process from the job before they
                # cancel this, so for them there is nothing left here.
                if job.status == "server_ready" and job.process is not None:
                    logger.warning(
                        f"Install job {job.id}: server was not adopted"
                        + (
                            f" within {HANDOFF_DEADLINE_SECONDS:.0f}s"
                            if expired
                            else " before shutdown"
                        )
                        + "; killing it"
                    )
                    kill_tree(job.process)
                    release(job.process)  # a flooded, paused pipe too (round 10)
                    job.process = None
                    job.spawn_evidence = None
                    job.answered = None
                    job.status = "failed"
                    job.error = (
                        "Server was not adopted in time"
                        if expired
                        else "The gateway shut down before the server was adopted"
                    )

        with contextlib.suppress(RuntimeError):  # no running loop
            job._handoff_deadline = asyncio.create_task(
                expire(), name=f"install-handoff-{job.id}"
            )

    async def _safe_terminate_process(
        self, process: asyncio.subprocess.Process, job_id: str, force: bool = False
    ) -> None:
        """Safely terminate a subprocess with timeout and fallback to kill."""
        try:
            if process.returncode is not None:
                # Exited -- but a descendant may still run in its group,
                # holding its pipes (round 7, codex F002).
                kill_tree(process)
                return

            if force:
                kill_tree(process)
            else:
                kill_tree(process, terminate=True)

            try:
                await bounded_wait(process.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                if not force:
                    logger.warning(
                        f"Install {job_id}: Process didn't terminate, killing"
                    )
                    kill_tree(process)
                    try:
                        await bounded_wait(process.wait(), timeout=2.0)
                    except asyncio.TimeoutError:
                        logger.error(f"Install {job_id}: Process won't die!")
        except Exception as e:
            logger.warning(
                f"Install {job_id}: Error terminating process: {exception_text(e)}"
            )

    def _parse_progress(self, line: str, current: int) -> int:
        """Try to parse progress percentage from output line."""
        # npm shows progress like "⸨███████████████████░░░░░░░░░░░░░░░░░░░░░⸩ 45%"
        # or "reify:lodash: timing reifyNode:node_modules/lodash Completed in 234ms"
        import re

        # Look for percentage
        match = re.search(r"(\d{1,3})%", line)
        if match:
            return min(int(match.group(1)), 99)  # Cap at 99 until complete

        # Increment slightly for activity
        if current < 90:
            return current + 1

        return current

    def _is_server_started(self, line: str) -> bool:
        """Detect if an MCP server has started running.

        For an install command that also runs the server, and is neither npx
        nor uvx, common startup patterns tell when to stop monitoring.
        """
        line_lower = line.lower()

        # Common MCP server startup messages
        startup_patterns = [
            "running on stdio",
            "server running",
            "server started",
            "starting server",
            "listening on stdio",
            "mcp server ready",
            "ready to accept connections",
            "waiting for connection",
            "initialized",  # Many servers log this when ready
        ]

        for pattern in startup_patterns:
            if pattern in line_lower:
                return True

        return False

    async def cancel_job(self, job_id: str) -> bool:
        """Cancel a running installation job."""
        job = self._jobs.get(job_id)
        if not job:
            return False

        process = job.process
        # Ownership is taken before the first await (round 12, claude), as the
        # handoff does: nothing else acts on this process from here on.
        job.process = None
        job.spawn_evidence = None
        job.answered = None
        try:
            if process is not None and process.returncode is None:
                logger.info(f"Cancelling install job {job_id}")
                kill_tree(process, terminate=True)
                # A moment to terminate gracefully. A cancellation of this
                # wait is the caller's to have; the kill is not (round 11,
                # codex F001): it follows in the `finally`.
                with contextlib.suppress(asyncio.TimeoutError):
                    await bounded_wait(process.wait(), timeout=2.0)
        finally:
            # Synchronous, on every exit, a cancellation included: the job and
            # everything it started are killed and their pipes closed. Exited
            # already, the group is still checked (round 9, grok F001).
            if process is not None:
                kill_tree(process)
                release(process)  # round 10, codex F001
                if job.status not in ("complete", "adopting"):
                    job.status = "failed"
                    job.error = "Cancelled by user"
            # The backstop is disarmed only now, after the kill it guards
            # (round 11): a cancelled wait above must not leave a server
            # running with no deadline either.
            if job._handoff_deadline is not None:
                job._handoff_deadline.cancel()
            if job._monitor_task:
                job._monitor_task.cancel()

        return True

    def shutdown(self) -> None:
        """Kill every job's process with its group, synchronously, and stop
        the job's tasks: an install in progress, or a started server waiting
        to be adopted (round 13, claude F001: ClientManager's shutdown sweep
        did not reach them, and a cancelled handoff deadline left the server
        running past the gateway). Called from the gateway's teardown, on
        every exit. Never raises."""
        # An install whose spawn is still in flight has no `job.process`
        # yet: it is owned and killed when the spawn completes (round 14).
        abandon_pending_spawns()
        for job in list(self._jobs.values()):
            process, job.process = job.process, None
            job.spawn_evidence = None
            job.answered = None
            if process is not None:
                with contextlib.suppress(Exception):
                    kill_tree(process)
                    release(process)
                if job.status not in ("complete", "adopting", "failed", "timeout"):
                    job.status = "failed"
                    job.error = "The gateway shut down"
            for task in (job._handoff_deadline, job._monitor_task):
                if task is not None:
                    task.cancel()

    def cleanup_old_jobs(self, max_age: float = 3600) -> int:
        """Remove jobs older than max_age seconds."""
        now = time.time()
        old_jobs = [
            job_id
            for job_id, job in self._jobs.items()
            if now - job.started_at > max_age
            and job.status in ("complete", "failed", "timeout")
        ]
        for job_id in old_jobs:
            del self._jobs[job_id]
        return len(old_jobs)


# Module-level singleton accessor
def get_job_manager() -> JobManager:
    """Get the global job manager instance."""
    return JobManager.get_instance()


def spawn_argv(
    argv: list[str],
    variable: str | None,
    env: Mapping[str, str],
    project_root: Path | None = None,
) -> list[str]:
    """``argv`` as one spawn needs it: ``${NAME}`` of the server's own key
    (``manifest.loader.key_argument``) is replaced by the value the child gets.

    Only for the call that starts the process. What pmcp keeps, logs and answers
    has the name; the value is registered, so that it is redacted where a server
    repeats it. The system's own process list shows it.
    """
    if variable is None:
        return [*argv]  # the caller's own: `npx_directory` may change it
    value = env.get(variable, "")
    if not is_usable_credential_value(value, variable):
        path = resolve_scope_path("project", project_root)
        raise MissingApiKeyError(variable, f"Set {variable} in {path}", path)
    register_secret_value(value)
    return [value if arg == f"${{{variable}}}" else arg for arg in argv]


def build_install_child_env(
    server_config: ServerConfig,
    project_root: Path | None = None,
    *,
    secrets: Mapping[str, str] | None = None,
    captured: list[SpawnEvidence] | None = None,
) -> dict[str, str]:
    """Build the subprocess environment for a server's install/run command.

    Injects the server's runtime ``env_var`` with the credential resolved from
    its (optionally namespaced) storage key — namespaced ``secret_key`` first,
    then the legacy ``env_var`` as a fallback. This matters for install-and-run
    servers whose install command IS the server (e.g. ``npx @brightdata/mcp``):
    the spawned process is adopted as the live connection, so if it does not
    receive its ``env_var`` at spawn time it starts without its credential. The
    gateway's own ``os.environ`` only holds the namespaced storage key after
    ``auth_connect``, so a bare inherited environment would omit the runtime var.

    Also applies the server's declared ``extra_env`` — non-secret vars such as a
    base URL selecting a self-hosted deployment. Without this, the only way to
    reach a non-default endpoint is to start the whole gateway with the variable
    already exported, which is process-global and invisible to the manifest.

    ``project_root`` is the root the GATEWAY was given (``pmcp --project X``),
    and it must be supplied by every production caller. Omitted, the strip below
    resolves the project store by walking up from ``Path.cwd()``, while
    ``_write_secret`` writes through the gateway's own root -- so a gateway started
    from another directory would strip the wrong store and spawn the install child
    holding another server's credential (Consiliency/pmcp#230). The parameter is
    optional only so that existing test call sites keep working;
    ``tests/test_install_child_env_project_root.py`` asserts that no production
    call omits it.
    """
    spawn = _install_spawn_config(server_config, project_root)
    own_env = (
        dict(spawn.config.env or {})
        if isinstance(spawn.config, LocalMcpServerConfig)
        else {}
    )
    # ``secrets``: the values its references resolved to
    # (:func:`resolve_install_secrets`, awaited before the spawn). A reference
    # due for resolution with no resolved value fails CLOSED
    # (``resolution_required``): the child never gets the literal reference.
    own_env.update(
        require_resolved(
            spawn, None if secrets is None else SpawnSecrets(dict(secrets))
        )
    )
    # Inherit the gateway env minus PMCP-managed secrets (no cross-server bleed),
    # then apply this server's own resolved credential.
    env = sanitized_subprocess_env(
        own_env,
        project_root,
        withheld=withheld_at_start(spawn, project_root),
        found=spawn.found,
    )
    if captured is not None:
        # ``captured`` (an out-parameter) receives what exactly this
        # environment holds, for the provider check after the handoff.
        captured.append(
            SpawnEvidence(
                {name: env.get(name) for name in auth_check_env_vars()},
                spawn_credential(spawn.auth_check, env),
                spawn,
            )
        )
    return env


def _only_for_npx(
    server_config: ServerConfig, project_root: Path | None
) -> dict[str, str]:
    spawn = _install_spawn_config(server_config, project_root)
    return only_for_npx(spawn, withheld_keys(spawn, project_root))


def _install_spawn_config(
    server_config: ServerConfig, project_root: Path | None
) -> ResolvedServerConfig:
    """The install child's own env, as a config with its provenance (plan 3.2.3).

    Declared non-secret vars first (e.g. a self-hosted base URL), then the
    credential, which always wins a collision. Raises
    :class:`CredentialUnavailableError` for a typed lookup failure or a static
    reference failure (grammar, source, token file).
    """
    if mixes_command_lines(server_config):
        raise CredentialUnavailableError(OWN_COMMAND_LINE)
    listed, server_config = server_config, with_usable_key(server_config)
    own_env: dict[str, str] = dict(getattr(server_config, "extra_env", {}) or {})
    sources: dict[str, str] = {}
    opted_in = bool(getattr(server_config, "resolve_secret_refs", False)) and (
        getattr(server_config, "entry_origin", None)
        in ("operator_overlay", "env_overlay")
    )
    if opted_in:
        extra_sources = getattr(server_config, "extra_env_sources", {}) or {}
        sources.update({key: extra_sources.get(key, "unknown") for key in own_env})
    env_var = server_config.env_var
    looked_up = False
    found_keys = found_server_keys(server_config)
    if found_keys is not None:
        own_env.update(package_key_values(server_config.package or "", found_keys))
        sources.update(dict.fromkeys(own_env, "discovered"))
    # The key in the operator's own overlay wins, as in a later start.
    elif env_var and own_overlay_key(server_config) is None:
        # For the root the gateway serves, not the working directory
        # (Consiliency/pmcp#372 round 9). A typed answer (an unreadable user
        # store) raises CredentialUnavailableError out of the first key's
        # lookup: the spawn is refused, never made without the credential or
        # with the legacy key's (Consiliency/pmcp#487).
        find = catalog_key_lookup(listed, project_root)
        for key in credential_lookup_keys(server_config):
            value = find(key)
            if value:
                own_env[env_var] = str(value)
                sources[env_var] = consumer_source_kind(
                    server_config, getattr(value, "source", "unknown")
                )
                looked_up = True
                break
    spawn = ResolvedServerConfig(
        name=server_config.name,
        source="manifest",
        config=LocalMcpServerConfig(
            command=server_config.command, args=list(server_config.args), env=own_env
        ),
        credential_sources=sources,
        resolve_secret_refs=opted_in,
        withheld_env=withheld_env_vars(
            server_config, server_config.command, server_config.args
        ),
        found=found_keys is not None,
        project_decides=(decides := project_decides(listed)),
        own_settings=has_own_settings(listed, decides, project_root),
        overlay_vars=users_overlay_vars(listed),
    )
    add_further_vars(spawn, server_config, project_root)
    if looked_up:
        spawn.auth_check = manifest_auth_check(server_config)
    reason = static_failure(spawn)
    if reason is not None:
        raise CredentialUnavailableError(reason)
    return spawn


async def resolve_install_secrets(
    server_config: ServerConfig, project_root: Path | None = None
) -> dict[str, str]:
    """Resolve the install child's references BEFORE its spawn (plan 3.5).

    Covers install-and-run (Bright Data's provision path), ``install_server``
    and ``verify_installation``. Raises :class:`CredentialUnavailableError`.
    """
    return await resolve_spawn_env(_install_spawn_config(server_config, project_root))


async def check_api_key(
    server_config: ServerConfig, project_root: Path | None = None
) -> None:
    """Check if required API key is set, for project ``project_root``.

    ``project_root`` is the root the gateway serves (``None``: the served root,
    ``env_store.serve_project_root``), as for :func:`build_install_child_env`.

    Raises:
        MissingApiKeyError: If API key is required but not set
        CredentialUnavailableError: If the lookup gave a typed failure (an
            unreadable user store); the walk stops there and never tries
            the legacy key (Consiliency/pmcp#487)
    """
    _check_main_key(server_config, project_root)
    if not (has_further_vars(server_config.name) or project_decides(server_config)):
        return
    try:
        spawn = _install_spawn_config(server_config, project_root)
    except CredentialUnavailableError as exc:
        if isinstance(exc.reason, VariableReason):
            raise
        return  # the spawn itself is refused with it
    if missing := missing_vars(spawn):
        raise MissingApiKeyError(
            env_var=missing[0],
            env_instructions=server_config.env_instructions or f"Set {missing[0]}",
            env_path=resolve_scope_path("user"),
            next_step=var_hint(spawn, missing[0]),
        )


def _check_main_key(server_config: ServerConfig, project_root: Path | None) -> None:
    """:func:`check_api_key` for the server's own ``env_var``."""
    required = requires_credential(server_config)
    # Without a required key it starts, unless a project's server cannot get the one
    # that is stored: that is said here, and not by a failed install.
    if not required and not project_decides(server_config):
        return

    env_var = server_config.env_var
    if not env_var:
        return

    if found_server_keys(server_config) is not None:
        return  # the gateway tools ask for its keys, before and after the install

    # Resolve through the server's credential lookup keys (namespaced storage
    # key first, runtime env_var as legacy fallback) so a credential stored under
    # a namespaced secret_key satisfies the provision gate. Checking only the raw
    # runtime env_var would wrongly raise for namespaced-only credentials.
    lookup_keys = credential_lookup_keys(server_config) or [env_var]
    env_var = credential_name(server_config) or env_var
    there = any(map(catalog_key_lookup(server_config, project_root), lookup_keys))
    if required and not there:
        env_path = resolve_scope_path("project", project_root)
        raise MissingApiKeyError(
            env_var=env_var,
            env_instructions=server_config.env_instructions
            or f"Set {env_var} in {env_path}",
            env_path=env_path,
        )


async def install_server(
    server_config: ServerConfig,
    platform: Platform,
    timeout: float = 120.0,
    project_root: Path | None = None,
) -> None:
    """Install an MCP server using platform-specific commands (blocking).

    This is the legacy synchronous interface. For background installation
    with progress tracking, use JobManager.start_install() instead.

    Args:
        server_config: Server configuration from manifest
        platform: Current platform (mac, wsl, linux, windows)
        timeout: Installation timeout in seconds

    Raises:
        InstallError: If installation fails
        MissingApiKeyError: If API key is required but not set
    """
    # Check API key first
    await check_api_key(server_config, project_root)

    # Get platform-specific install command
    install_cmd = server_config.install.get(platform)
    if not install_cmd:
        # Try linux as fallback for wsl
        if platform == "wsl":
            install_cmd = server_config.install.get("linux")

    if not install_cmd:
        raise InstallError(f"No install command for {server_config.name} on {platform}")

    process: asyncio.subprocess.Process | None = None
    try:
        logger.warning(
            f"Installing {_operator_safe(server_config.name)}: "
            f"{_render_install_argv(install_cmd)}"
        )
        secrets = await resolve_install_secrets(server_config, project_root)
        env = build_install_child_env(server_config, project_root, secrets=secrets)
        argv = spawn_argv(
            install_cmd, key_argument(server_config, install_cmd), env, project_root
        )
        cwd = npx_directory(
            argv,
            None,
            env,
            _only_for_npx(server_config, project_root),
            project_decides(server_config),
        )
        process = await spawn_owned(
            lambda: asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=cwd,
                **detached(),
            )
        )

        # Owned: killed with everything it started on every exit, a
        # cancelled caller included (round 8, codex F003).
        with owned(process):
            stdout, stderr = await bounded_wait(
                process.communicate(),
                timeout=timeout,
            )

        if process.returncode != 0:
            error_output = redact_registered(
                stderr.decode("utf-8", "replace") or stdout.decode("utf-8", "replace")
            )
            raise InstallError(
                f"Installation of {server_config.name} failed: {error_output[:500]}"
            )

        logger.info(f"Successfully installed {server_config.name}")

    except asyncio.TimeoutError:
        # Kill the process on timeout
        if process:
            # Killed by `owned` above, also when it exited first and a
            # descendant still held its pipes (round 7, codex F002); reaped.
            if process.returncode is None:
                await process.wait()
        raise InstallError(
            f"Installation of {server_config.name} timed out after {timeout}s"
        )
    except FileNotFoundError as e:
        not_found: str | None = exception_text(e)
    else:
        not_found = None
    if not_found is not None:
        raise InstallError(f"Command not found for {server_config.name}: {not_found}")


async def verify_installation(
    server_config: ServerConfig, project_root: Path | None = None
) -> bool:
    """Verify that a server is installed and runnable.

    Returns:
        True if server can be started, False otherwise
    """
    try:
        # Try to start the server briefly. Sanitized env: this executes the
        # server's own package code, so it must not inherit other servers'
        # credentials from the gateway environment.
        verify_cmd = [
            server_config.command,
            *server_config.args[:1],  # Just first arg to test
            "--help",
        ]
        logger.warning(
            f"Verifying installation of {_operator_safe(server_config.name)}: "
            f"{_render_install_argv(verify_cmd)}"
        )
        secrets = await resolve_install_secrets(server_config, project_root)
        env = build_install_child_env(server_config, project_root, secrets=secrets)
        cwd = npx_directory(
            verify_cmd, None, env, of_project=project_decides(server_config)
        )
        process = await spawn_owned(
            lambda: asyncio.create_subprocess_exec(
                *verify_cmd,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=env,
                cwd=cwd,
                **detached(),
            )
        )

        # Owned: a verification that times out is killed with everything it
        # started, not left running (round 8, codex F003).
        with owned(process):
            await bounded_wait(process.communicate(), timeout=5.0)
        # Runnable means it ran: a command that fails `--help` is not
        # (round 9, grok).
        return process.returncode == 0

    except Exception:
        return False
