"""``gateway.provision`` of npx servers, whatever they print.

The gateway, its client manager and the installer are the real ones. ``npx`` is
a script that logs what it is sent, and leaves a child running if told to.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import stat
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pmcp.client.manager import ClientManager
from pmcp.manifest import installer
from pmcp.manifest.loader import ServerConfig, shipped_servers
from pmcp.policy.policy import PolicyManager
from pmcp.secret_registry import register_secret_value
from pmcp.tools.handlers import GatewayTools
from tests._timing import eventually

FAKE_NPX = """#!{python} -I
import json, os, subprocess, sys, time
HERE = {here!r}
def note(name, text):
    with open(os.path.join(HERE, name), "a") as out:
        out.write(text + "\\n")
def say(message):
    print(json.dumps(message), flush=True)
def answer(message, **answer):
    say({{"jsonrpc": "2.0", "id": message["id"], **answer}})
def serve(first=None):
    for line in sys.stdin:
        message = json.loads(line)
        note("received", message["method"])
        if "id" not in message:
            continue
        if message["method"] == "initialize" and first is not None:
            respond, first = first, None
            respond(message)
            continue
        result = {{"tools": [{{"name": "t", "inputSchema": {{"type": "object"}}}}]}}
        if message["method"] == "initialize":
            result = {{
                "protocolVersion": message["params"]["protocolVersion"],
                "capabilities": {{"tools": {{}}}},
                "serverInfo": {{"name": "fake", "version": "1"}},
            }}
        answer(message, result=result)
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(300)"])
note("pids", str(os.getpid()))
note("pids", str(child.pid))
{body}
"""


class Npx:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        directory.mkdir()

    def runs(self, body: str) -> None:
        script = self.directory / "npx"
        here = str(self.directory)
        script.write_text(FAKE_NPX.format(python=sys.executable, here=here, body=body))
        script.chmod(script.stat().st_mode | stat.S_IXUSR)

    def lines(self, name: str) -> list[str]:
        path = self.directory / name
        return path.read_text().splitlines() if path.exists() else []

    def alive(self) -> list[str]:
        """Which of the processes it started still run. A killed one may take a
        moment to end; one that was left behind would run for 300 seconds."""

        def runs(pid: str) -> bool:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1]
            except OSError:
                return False
            return state.split()[0] != "Z"

        until = time.monotonic() + 10
        while (left := [pid for pid in self.lines("pids") if runs(pid)]) and (
            time.monotonic() < until
        ):
            time.sleep(0.02)
        return left


@pytest.fixture
def npx(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Npx:
    fake = Npx(tmp_path / "bin")
    monkeypatch.setenv("PATH", str(fake.directory), prepend=os.pathsep)
    overlay = Path(os.environ["HOME"]) / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir(exist_ok=True)
    entry = {
        "description": "A stand-in",
        "keywords": ["quiet"],
        "install": {"linux": ["npx", "-y", "quiet"], "mac": ["npx", "-y", "quiet"]},
        "command": "npx",
        "args": ["-y", "quiet"],
    }
    overlay.write_text(json.dumps({"servers": {"quiet": entry}}))
    return fake


async def _provision(tools: GatewayTools) -> Any:
    """The last answer of ``gateway.provision_status``."""
    started = await tools.provision({"server_name": "quiet"})
    assert started.ok and started.job_id, started.message
    return await _finished(tools, started.job_id)


async def _finished(tools: GatewayTools, job_id: str) -> Any:
    while True:  # `_run` has a time limit
        status = await tools.provision_status({"job_id": job_id})
        if status.status in ("complete", "failed", "timeout", "not_found"):
            return status
        await asyncio.sleep(0.02)


def _run(tmp_path: Path, scenario: Callable[[GatewayTools], Any]) -> Any:
    async def session() -> Any:
        manager = ClientManager(project_root=tmp_path)
        tools = GatewayTools(manager, PolicyManager(), project_root=tmp_path)
        try:
            return await scenario(tools)
        finally:
            await manager.disconnect_all()

    return asyncio.run(asyncio.wait_for(session(), 45))


#: What the program does before it serves, or while it answers `initialize`.
SERVERS = {
    "quiet at once": "serve()",
    "quiet after a slow silent download": "time.sleep(2)\nserve()",
    "prints a message": 'print("Server running on stdio", file=sys.stderr)\nserve()',
    "prints a message long before it reads": (
        'print("Server running on stdio", flush=True)\ntime.sleep(2)\nserve()'
    ),
    "writes to stdout early": (
        'print("Loading 40%")\n'
        'say({"jsonrpc": "2.0", "method": "notifications/message", "params": {}})\n'
        'say({"jsonrpc": "2.0", "id": 1, "result": {}})\n'
        'say({"jsonrpc": "2.0", "id": 0, "error": {"code": 1, "message": "no"}})\n'
        "serve()"
    ),
    "closes stderr": "os.close(2)\nserve()",
    "answers in a very long line": (
        "def long(message):\n"
        '    answer(message, result={"protocolVersion": "2025-06-18",\n'
        '        "capabilities": {"tools": {}}, "instructions": "x" * 300_000})\n'
        "serve(long)"
    ),
    "waits for a ping reply before it reads on": (
        'say({"jsonrpc": "2.0", "id": "p", "method": "ping"})\n'
        "request = sys.stdin.readline()\n"
        "reply = json.loads(sys.stdin.readline())\n"
        'assert reply == {"jsonrpc": "2.0", "id": "p", "result": {}}\n'
        "sys.stdin = [request]\n"
        "serve()\n"
        "sys.stdin = sys.__stdin__\n"
        "serve()"
    ),
    "wants an older protocol": (
        "def older(message):\n"
        '    answer(message, error={"code": -32602, "message": "Unsupported",\n'
        '        "data": {"supported": ["2024-11-05"]}})\n'
        "serve(older)"
    ),
}


@pytest.mark.parametrize("server", SERVERS)
def test_an_npx_server_is_connected_whatever_it_prints(
    tmp_path: Path, npx: Npx, server: str
) -> None:
    npx.runs(SERVERS[server])
    online: list[bool] = []

    async def scenario(tools: GatewayTools) -> Any:
        status = await _provision(tools)
        online.append(tools._client_manager.is_server_online("quiet"))
        return status

    done = _run(tmp_path, scenario)
    assert done.status == "complete", done.message
    assert "with 1 tools" in done.message
    assert online == [True]
    asked = 2 if server == "wants an older protocol" else 1
    received = npx.lines("received")
    assert received[: asked + 1] == ["initialize"] * asked + [
        "notifications/initialized"
    ]
    assert received.count("initialize") == asked
    assert len(npx.lines("pids")) == 2  # started once
    assert npx.alive() == []


NEVER = {
    "is silent": "time.sleep(300)",
    "reads and does not answer": "serve(lambda message: None)",
    "says it runs": 'print("Server running on stdio", flush=True)\ntime.sleep(300)',
    "answers something else": (
        'say({"jsonrpc": "2.0", "id": 1, "result": {}})\ntime.sleep(300)'
    ),
    "answers on stderr": ("sys.stdout = sys.stderr\nserve()"),
    "repeats the request": "print(sys.stdin.readline(), flush=True)\ntime.sleep(300)",
}


@pytest.mark.parametrize("server", NEVER)
def test_a_server_that_never_answers_is_stopped(
    tmp_path: Path, npx: Npx, monkeypatch: pytest.MonkeyPatch, server: str
) -> None:
    monkeypatch.setattr(installer, "HEARTBEAT_TIMEOUT", 1)
    npx.runs(NEVER[server])
    done = _run(tmp_path, _provision)
    assert done.status == "timeout"
    assert "no output for 1s" in done.message
    assert "did not answer pmcp's `initialize` request" in done.message
    assert npx.alive() == []


def test_a_server_that_only_writes_is_stopped(
    tmp_path: Path, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(installer, "NPX_ANSWER_SECONDS", 1.0)
    npx.runs('while True:\n    print("busy", flush=True)\n    time.sleep(0.05)')
    done = _run(tmp_path, _provision)
    assert done.status == "timeout"
    assert "Not ready after 1s: the server did not answer" in done.message
    assert npx.alive() == []


@pytest.mark.parametrize(
    ("body", "words"),
    [
        (
            'print("npm error 404 Not Found", file=sys.stderr)\nsys.exit(1)',
            ["Process exited with code 1", "npm error 404 Not Found"],
        ),
        (
            'sys.stdin.readline()\nprint("no key", file=sys.stderr)\nsys.exit(3)',
            ["Process exited with code 3", "no key"],
        ),
        (
            'serve(lambda m: answer(m, error={"code": -32000, "message": "no key"}))',
            ["Failed to connect", "no key"],
        ),
        (
            'serve(lambda m: answer(m, result={"capabilities": {"tools": {}}}))',
            ["Failed to connect", "no protocolVersion"],
        ),
    ],
    ids=[
        "no such package",
        "exits when asked",
        "answers with an error",
        "answers without a version",
    ],
)
def test_a_failure_says_why(
    tmp_path: Path, npx: Npx, body: str, words: list[str]
) -> None:
    npx.runs(body)
    done = _run(tmp_path, _provision)
    assert done.status == "failed"
    for word in words:
        assert word in done.message
    assert npx.alive() == []


@pytest.mark.parametrize("code", [0, 1])
def test_an_answer_after_the_exit_keeps_its_reason(
    tmp_path: Path, npx: Npx, monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    """The launcher exits, then the program it started answers."""
    monitor = installer.JobManager._monitor_install

    async def after_the_exit(self: installer.JobManager, job: Any) -> None:
        await eventually(lambda: job.process.returncode is not None)
        await monitor(self, job)

    monkeypatch.setattr(installer.JobManager, "_monitor_install", after_the_exit)
    # Reading ends sooner: with the last process that holds the pipes.
    monkeypatch.setattr(installer, "EXIT_DRAIN_SECONDS", 30.0)
    npx.runs(
        "child.kill()\n"
        "child.wait()\n"
        f"if os.fork():\n    os._exit({code})\n"
        'note("pids", str(os.getpid()))\n'
        "def refuse(message):\n"
        '    answer(message, error={"code": -32000, "message": "no key"})\n'
        "    os._exit(0)\n"
        "serve(refuse)"
    )
    done = _run(tmp_path, _provision)
    assert done.status == "failed"
    assert f"exited with code {code}: no key" in done.message
    assert npx.alive() == []


def test_a_server_that_exits_before_the_poll_keeps_its_reason(
    tmp_path: Path, npx: Npx
) -> None:
    npx.runs(
        "def refuse(message):\n"
        '    answer(message, error={"code": -32000, "message": "no key"})\n'
        '    while not os.path.exists(os.path.join(HERE, "exit")):\n'
        "        time.sleep(0.01)\n"
        "    os._exit(1)\n"
        "serve(refuse)"
    )

    async def scenario(tools: GatewayTools) -> Any:
        started = await tools.provision({"server_name": "quiet"})
        job = installer.get_job_manager().get_job(started.job_id)
        assert job is not None and job.process is not None
        process = job.process
        await eventually(lambda: job.status == "server_ready")
        (npx.directory / "exit").touch()
        await eventually(lambda: process.returncode is not None)
        done = await tools.provision_status({"job_id": started.job_id})
        assert job.answered is None
        return done

    done = _run(tmp_path, scenario)
    assert done.status == "failed"
    assert "exited unexpectedly: no key" in done.message
    assert npx.alive() == []


def test_replies_to_a_server_that_does_not_read_are_limited(
    tmp_path: Path, npx: Npx
) -> None:
    npx.runs(
        "for _ in range(1000):\n"
        '    say({"jsonrpc": "2.0", "id": "p" * 1000, "method": "ping"})\n'
        'print("sent", flush=True)\n'
        "time.sleep(300)"
    )

    async def scenario(tools: GatewayTools) -> None:
        started = await tools.provision({"server_name": "quiet"})
        job = installer.get_job_manager().get_job(started.job_id)
        assert job is not None and job.process is not None and job.process.stdin
        waiting = job.process.stdin.transport.get_write_buffer_size
        await eventually(lambda: "[stdout] sent" in job.output_lines)
        limit = installer.KEPT_LINE_BYTES
        assert limit < waiting() < limit + 2000
        assert await installer.get_job_manager().cancel_job(started.job_id)

    _run(tmp_path, scenario)
    assert npx.alive() == []


@pytest.mark.parametrize("then", ["serve()", "sys.exit(1)"])
@pytest.mark.parametrize("stream", ["stdout", "stderr"])
def test_a_very_long_line_is_not_shown(
    tmp_path: Path,
    npx: Npx,
    caplog: pytest.LogCaptureFixture,
    stream: str,
    then: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    register_secret_value("SECRETzz-registered")
    npx.runs(
        f'print("before", file=sys.{stream})\n'
        f'print("SECRETzz-registered SECRETzz-other " * 9000, file=sys.{stream})\n'
        f'print("after", file=sys.{stream}, flush=True)\n'
        'while not os.path.exists(os.path.join(HERE, "seen")):\n'
        f"    time.sleep(0.01)\n{then}"
    )

    async def scenario(tools: GatewayTools) -> Any:
        """It answers only once all it wrote was read: pmcp stops reading then."""
        started = await tools.provision({"server_name": "quiet"})
        job = installer.get_job_manager().get_job(started.job_id)
        assert job is not None
        await eventually(lambda: f"[{stream}] after" in job.output_lines, timeout=30)
        (npx.directory / "seen").touch()
        return await _finished(tools, started.job_id)

    done = _run(tmp_path, scenario)
    assert done.status == ("failed" if "exit" in then else "complete")
    assert done.output_tail == [
        f"[{stream}] before",
        f"[{stream}] {installer._CUT_LINE_END}",
        f"[{stream}] after",
    ]
    assert len(done.model_dump_json()) < 2000
    assert "SECRETzz" not in done.model_dump_json() + caplog.text


def test_a_ready_server_that_nobody_polls_is_stopped(
    tmp_path: Path, npx: Npx, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(installer, "HANDOFF_DEADLINE_SECONDS", 0.5)
    npx.runs("serve()")

    async def scenario(tools: GatewayTools) -> Any:
        started = await tools.provision({"server_name": "quiet"})
        job = installer.get_job_manager().get_job(started.job_id)
        assert job is not None
        await eventually(lambda: job.status == "server_ready")
        assert npx.lines("received") == ["initialize"]
        await eventually(lambda: job.status == "failed")
        return await tools.provision_status({"job_id": started.job_id})

    done = _run(tmp_path, scenario)
    assert "not adopted in time" in done.message
    assert npx.alive() == []


def test_a_cancelled_installation_leaves_nothing(tmp_path: Path, npx: Npx) -> None:
    """As ``gateway.refresh`` ends that of a server that is off by now."""
    npx.runs("time.sleep(300)")

    async def scenario(tools: GatewayTools) -> None:
        started = await tools.provision({"server_name": "quiet"})
        await eventually(lambda: len(npx.lines("pids")) == 2)
        assert await installer.get_job_manager().cancel_job(started.job_id)

    _run(tmp_path, scenario)
    assert npx.alive() == []


@pytest.mark.parametrize(
    ("argv", "asked"),
    [
        (["npx", "quiet"], True),
        (["npx.cmd", "quiet"], True),
        (["uvx-tools/npx", "quiet"], True),
        (["cmd", "/c", "npx", "quiet"], True),
        (["cmd.exe", "/C", "npx.cmd", "quiet"], True),
        (["cmd", "/c", "uvx", "quiet"], False),
        (["uvx", "npx"], False),
        (["node", "npx"], False),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, list) else str(value),
)
def test_only_npx_is_asked(
    tmp_path: Path,
    npx: Npx,
    monkeypatch: pytest.MonkeyPatch,
    argv: list[str],
    asked: bool,
) -> None:
    """`argv[0]` is a script whatever its name, so `cmd` runs the server too."""
    monkeypatch.setattr(installer, "UVX_STARTUP_SECONDS", 0.0)
    npx.runs(
        "import select\n"
        'note("asked", str(bool(select.select([sys.stdin], [], [], 1.5)[0])))\n'
        'print("Server running on stdio", flush=True)\n'
        "serve()"
    )
    program = npx.directory / argv[0]
    program.parent.mkdir(exist_ok=True)
    (npx.directory / "npx").rename(program)
    server = ServerConfig(
        name="quiet",
        description="A stand-in",
        keywords=["quiet"],
        install={"windows": [str(program), *argv[1:]]},
        command=str(program),
        args=argv[1:],
        requires_api_key=False,
    )

    async def scenario(tools: GatewayTools) -> None:
        manager = installer.get_job_manager()
        job = manager.get_job(await manager.start_install(server, "windows"))
        assert job is not None
        await eventually(lambda: job.status == "server_ready" and npx.lines("asked"))
        assert npx.lines("asked") == [str(asked)]
        assert (job.answered is not None) is asked
        assert await manager.cancel_job(job.id)
        assert job.answered is None

    _run(tmp_path, scenario)
    assert npx.alive() == []


def test_every_catalog_command_that_runs_npx_is_recognised() -> None:
    """On every platform, `cmd /c npx` on Windows included."""
    seen = {
        (platform, argv[0], installer._runs_npx(argv))
        for server in shipped_servers().values()
        for platform, argv in server.install.items()
        if any("npx" in word for word in argv)
    }
    assert {recognised for *_, recognised in seen} == {True}
    assert ("windows", "cmd", True) in seen
