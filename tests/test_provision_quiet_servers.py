"""``gateway.provision`` of npx servers, whatever they print.

The gateway, its client manager and the installer are the real ones. ``npx`` is
a script that logs what it is sent, and leaves a child running if told to.
"""

from __future__ import annotations

import asyncio
import json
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
from pmcp.manifest.loader import ServerConfig
from pmcp.policy.policy import PolicyManager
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
    while True:  # `_run` has a time limit
        status = await tools.provision_status({"job_id": started.job_id})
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
    ],
    ids=["no such package", "exits when asked", "answers with an error"],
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
    ("command", "asked"),
    [("npx", True), ("npx.cmd", True), ("uvx", False), ("node", False)],
)
def test_only_npx_is_asked(
    tmp_path: Path, npx: Npx, monkeypatch: pytest.MonkeyPatch, command: str, asked: bool
) -> None:
    monkeypatch.setattr(installer, "UVX_STARTUP_SECONDS", 0.5)
    npx.runs(
        "import select\n"
        'note("asked", str(bool(select.select([sys.stdin], [], [], 0.5)[0])))\n'
        'print("Server running on stdio", flush=True)\n'
        "serve()"
    )
    program = npx.directory / "npx"
    program = program.rename(npx.directory / command)
    server = ServerConfig(
        name="quiet",
        description="A stand-in",
        keywords=["quiet"],
        install={"linux": [str(program), "quiet"]},
        command=str(program),
        args=["quiet"],
        requires_api_key=False,
    )

    async def scenario(tools: GatewayTools) -> None:
        manager = installer.get_job_manager()
        job = manager.get_job(await manager.start_install(server, "linux"))
        assert job is not None
        await eventually(lambda: job.status == "server_ready" and npx.lines("asked"))
        assert npx.lines("asked") == [str(asked)]
        assert (job.answered is not None) is asked
        assert await manager.cancel_job(job.id)

    _run(tmp_path, scenario)
    assert npx.alive() == []
