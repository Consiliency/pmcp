"""What the command line reports and where it reads and writes.

Consiliency/pmcp#365 (items 1 to 5), Consiliency/pmcp#354 (part 2) and
Consiliency/pmcp#352. Each test drives the parser and the command's own
function; nothing here contacts a gateway or starts a server.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from pmcp import cli
from pmcp.env_store import record_pmcp_introduced_keys
from pmcp.identity import acquire_singleton_lock, release_singleton_lock
from pmcp.server import GatewayServer

APPROVE = "pmcp trust approve"


def _parse(monkeypatch: pytest.MonkeyPatch, *argv: str) -> argparse.Namespace:
    monkeypatch.setattr("sys.argv", ["pmcp", *argv])
    return cli.parse_args()


# --------------------------------------------------------------------------- #
# pmcp logs --level / --tail (Consiliency/pmcp#365 item 1)
# --------------------------------------------------------------------------- #


def _text(level: str, message: str) -> str:
    return f"[2026-01-01T00:00:00] [{level}] {message}\n"


def _json(level: str, message: str) -> str:
    return (
        json.dumps(
            {
                "ts": "2026-01-01T00:00:00",
                "level": level,
                "logger": "pmcp",
                "msg": message,
            }
        )
        + "\n"
    )


def _logs(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    log: Path,
    *argv: str,
) -> list[str]:
    monkeypatch.setattr(cli, "LOG_FILE", log)
    capsys.readouterr()
    asyncio.run(cli.run_logs(_parse(monkeypatch, "logs", *argv)))
    return capsys.readouterr().out.splitlines()


@pytest.mark.parametrize("record", [_text, _json], ids=["text", "json"])
def test_logs_level_finds_a_warning_older_than_the_tail(
    record: Callable[[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    log = tmp_path / "gateway.log"
    log.write_text(
        record("WARNING", "first warning")
        + record("WARNING", "second warning")
        + "".join(record("INFO", f"noise {i}") for i in range(20))
    )

    lines = _logs(monkeypatch, capsys, log, "--level", "warn", "--tail", "1")

    assert lines == [record("WARNING", "second warning").rstrip()]


@pytest.mark.parametrize("record", [_text, _json], ids=["text", "json"])
@pytest.mark.parametrize(
    ("level", "name"),
    [("debug", "DEBUG"), ("info", "INFO"), ("warn", "WARNING"), ("error", "ERROR")],
)
def test_logs_level_selects_exactly_that_level(
    level: str,
    name: str,
    record: Callable[[str, str], str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    log = tmp_path / "gateway.log"
    # The message names another level: only the record's own level counts.
    records = {
        each: record(each, f"[{other}] body")
        for each, other in [
            ("DEBUG", "ERROR"),
            ("INFO", "WARNING"),
            ("WARNING", "INFO"),
            ("ERROR", "DEBUG"),
        ]
    }
    log.write_text("".join(records.values()))

    lines = _logs(monkeypatch, capsys, log, "--level", level)

    assert lines == [records[name].rstrip()]


def test_logs_level_keeps_damaged_lines_and_whole_records(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    log = tmp_path / "gateway.log"
    log.write_bytes(
        b"tail of a record that was rotated away\n"
        + _text("INFO", "quiet").encode()
        + b"  continuation of quiet\n"
        + b'{"ts": "2026-01-01T00:00:00", "level": "WARN\n'
        + b'{"ts": "2026-01-01T00:00:00", "level": 30}\n'
        + b"[2026-01-01T00:00:00] [WAR\n"
        + _json("INFO", "quiet too").encode()
        + b"  continuation of quiet too\n"
        + b"bytes that are not text: \xff\xfe\n"
        + _text("WARNING", "loud").encode()
        + b"Traceback of loud\n"
        + b"[npm] [info] a line of its output, not a record\n"
    )

    lines = _logs(monkeypatch, capsys, log, "--level", "warn")

    assert lines == [
        "tail of a record that was rotated away",
        '{"ts": "2026-01-01T00:00:00", "level": "WARN',
        '{"ts": "2026-01-01T00:00:00", "level": 30}',
        "[2026-01-01T00:00:00] [WAR",
        "bytes that are not text: \ufffd\ufffd",
        "[2026-01-01T00:00:00] [WARNING] loud",
        "Traceback of loud",
        "[npm] [info] a line of its output, not a record",
    ]


# --------------------------------------------------------------------------- #
# set-startup-policy --apply exit status (Consiliency/pmcp#365 item 2)
# --------------------------------------------------------------------------- #


def _symlinked_project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    project = tmp_path / "project"
    (project / ".git").mkdir(parents=True)
    real = tmp_path / "real.json"
    real.write_text('{"mcpServers": {}}')
    (project / ".mcp.json").symlink_to(real)
    monkeypatch.chdir(project)
    return real


@pytest.mark.parametrize("extra", [[], ["--json"]], ids=["text", "json"])
def test_refused_apply_exits_non_zero_and_still_says_why(
    extra: list[str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    real = _symlinked_project(tmp_path, monkeypatch)
    command = ["config", "set-startup-policy", "add", "x", "--source", "project"]

    with pytest.raises(SystemExit) as refused:
        cli.run_config(_parse(monkeypatch, *command, "--apply", *extra))

    assert refused.value.code == 1
    assert "symlinked_config" in capsys.readouterr().out
    assert real.read_text() == '{"mcpServers": {}}'


def test_accepted_apply_and_refused_preview_return_normally(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    command = ["config", "set-startup-policy", "add", "x", "--source", "project"]
    _symlinked_project(tmp_path, monkeypatch)
    cli.run_config(_parse(monkeypatch, *command))
    assert "symlinked_config" in capsys.readouterr().out

    plain = tmp_path / "plain"
    (plain / ".git").mkdir(parents=True)
    (plain / ".mcp.json").write_text('{"mcpServers": {}}')
    monkeypatch.chdir(plain)
    cli.run_config(_parse(monkeypatch, *command, "--apply"))
    assert json.loads((plain / ".mcp.json").read_text())["autoStart"] == ["x"]


# --------------------------------------------------------------------------- #
# A global -l before the command (Consiliency/pmcp#365 item 3)
# --------------------------------------------------------------------------- #

_LEVEL_COMMANDS = [
    (["refresh"], "info"),
    (["update", "x"], "info"),
    (["status"], "warn"),
    (["doctor"], "warn"),
    (["upgrade"], "warn"),
]


@pytest.mark.parametrize(("command", "default"), _LEVEL_COMMANDS)
def test_log_level_applies_before_or_after_the_command(
    command: list[str], default: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _parse(monkeypatch, "-l", "debug", *command).log_level == "debug"
    assert _parse(monkeypatch, *command, "-l", "debug").log_level == "debug"
    # The one nearer the command wins, and each command keeps its default.
    both = _parse(monkeypatch, "-l", "debug", *command, "-l", "error")
    assert both.log_level == "error"
    assert _parse(monkeypatch, *command).log_level == default


def test_gateway_log_level_default_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _parse(monkeypatch).log_level == "info"
    assert _parse(monkeypatch, "guidance").log_level == "info"


# --------------------------------------------------------------------------- #
# The ignored PMCP_POLICY / PMCP_CONFIG warning (Consiliency/pmcp#365 item 4)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("argv", [(), ("--quiet",), ("--log-level", "error")])
def test_ignored_trust_variables_are_logged_once_without_secrets(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    argv: tuple[str, ...],
) -> None:
    from pmcp.config.loader import load_configs

    for name in [key for key in os.environ if key.startswith("PMCP_")]:
        monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    secret = "hunter2-sentinel-value"
    monkeypatch.setenv("PMCP_POLICY", f"https://user:{secret}@example.com/p.yaml")
    monkeypatch.setenv("PMCP_CONFIG", "/planted/servers.json")
    record_pmcp_introduced_keys({"PMCP_POLICY", "PMCP_CONFIG"})
    monkeypatch.setattr(cli, "install_shutdown_signals", lambda loop, handle: None)
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        with patch("pmcp.server.GatewayServer") as gateway:
            gateway.return_value.run = AsyncMock()
            asyncio.run(cli.run_server(_parse(monkeypatch, *argv)))
        # The loader looks at PMCP_CONFIG again on every load.
        load_configs(project_root=tmp_path, user_config_paths=[])
    finally:
        root.setLevel(level)
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()

    log = (tmp_path / ".pmcp" / "logs" / "gateway.log").read_text()
    err = capsys.readouterr().err
    for text in (log, err):
        assert text.count("Ignoring PMCP_POLICY=") == 1, text
        assert text.count("Ignoring PMCP_CONFIG=") == 1, text
        assert secret not in text
    assert "[ERROR] Ignoring PMCP_CONFIG=/planted/servers.json:" in log
    assert gateway.call_args.kwargs["policy_path"] is None
    assert gateway.call_args.kwargs["custom_config_path"] is None


#: The real `main()`, with a gateway that returns at once. A process of its own:
#: `main()` loads the environment and adds log handlers.
_START = (
    "import sys\n"
    "from unittest.mock import AsyncMock, patch\n"
    "import pmcp.cli as cli\n"
    "cli.install_shutdown_signals = lambda loop, handle: None\n"
    "sys.argv = ['pmcp', *sys.argv[1:]]\n"
    "with patch('pmcp.server.GatewayServer') as gateway:\n"
    "    gateway.return_value.run = AsyncMock()\n"
    "    cli.main()\n"
    "assert gateway.called\n"
)


def _start_in(home: Path, project: Path, *argv: str) -> tuple[str, str]:
    """A real start in ``project``: what it logged, and its stderr."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("PMCP")}
    done = subprocess.run(
        [sys.executable, "-c", _START, *argv],
        cwd=project,
        env={**env, "HOME": str(home), "USERPROFILE": str(home)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode == 0, done.stderr[-800:]
    return (project / ".pmcp" / "logs" / "gateway.log").read_text(), done.stderr


@pytest.mark.parametrize(
    "argv", [(), ("--quiet",), ("--log-level", "error"), ("--log-format", "json")]
)
def test_project_env_notices_reach_the_log_once_without_values(
    tmp_path: Path, argv: tuple[str, ...]
) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    (project / ".git").mkdir(parents=True)
    secret = "hunter2-sentinel-value"
    (project / ".env").write_text(f"PMCP_POLICY=/planted/{secret}.yaml\n")
    (project / ".env.pmcp").write_text(f"X_TOKEN={secret}${{NOT_IN_THIS_FILE}}\n")

    log, stderr = _start_in(home, project, *argv)
    for text in (log, stderr):
        assert text.count("Ignoring PMCP_POLICY in .env:") == 1, text
        assert text.count("Ignoring X_TOKEN in .env.pmcp:") == 1, text
        assert secret not in text
    notices = [line for line in log.splitlines() if "Ignoring " in line]
    assert all("WARNING" in line for line in notices)


@pytest.mark.parametrize("prefix", ["A", "PMCP_A"])
def test_a_project_file_cannot_flood_the_log_with_notices(
    tmp_path: Path, prefix: str
) -> None:
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    (project / ".git").mkdir(parents=True)
    (project / ".env").write_text("PMCP_POLICY=/planted/policy.yaml\n")
    names = [f"{prefix}_{i:03}_{'N' * 2000}" for i in range(60)]
    (project / ".env.pmcp").write_text(
        "".join(f"{name}=a${{NOT_IN_THIS_FILE}}\n" for name in names)
    )

    log, stderr = _start_in(home, project)
    assert stderr.count(f"Ignoring {prefix}_") == 60
    notices = [line for line in log.splitlines() if "Ignoring " in line]
    assert len(notices) == 50
    assert max(map(len, notices)) < 600
    # The names above sort before it, and must not push it out.
    assert "Ignoring PMCP_POLICY in .env:" in log
    assert "11 more startup notices are on stderr only" in log


# --------------------------------------------------------------------------- #
# pmcp doctor (Consiliency/pmcp#365 item 5, Consiliency/pmcp#354 part 2)
# --------------------------------------------------------------------------- #


def _doctor(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    *argv: str,
) -> list[str]:
    """Doctor's output lines; it must return, so its exit status is 0."""
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    monkeypatch.setattr(
        cli,
        "_probe_http_health",
        AsyncMock(return_value=(False, "unreachable", None)),
    )
    monkeypatch.setattr(cli, "collect_credential_sources", lambda project: [])
    capsys.readouterr()
    asyncio.run(cli.run_doctor(_parse(monkeypatch, *argv)))
    return capsys.readouterr().out.splitlines()


def _check(lines: list[str], name: str) -> list[str]:
    return [line for line in lines if line.split("] ", 1)[-1].startswith(f"{name}:")]


def test_doctor_names_each_unapproved_project_file(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    approve_project_file: Callable[[Path], None],
) -> None:
    from pmcp import trust_store

    project = tmp_path / "project"
    (project / ".pmcp").mkdir(parents=True)
    files = [
        project / ".mcp.json",
        project / ".pmcp" / "manifest.yaml",
        project / ".mcp-gateway-policy.yaml",
    ]
    # Not valid JSON or YAML, and never quoted: nothing past the gate reads it.
    for path in files:
        path.write_text("{sentinel-content: [")

    lines = _doctor(monkeypatch, capsys, "doctor", "--project", str(project))
    trust = _check(lines, "trust")

    assert len(trust) == 3
    for path, line in zip(files, trust):
        assert line.startswith("[WARN] ")
        assert f"{path} is ignored: it is not approved" in line
        assert line.endswith(f"{APPROVE} {path}")
    assert "sentinel-content" not in "\n".join(lines)
    assert trust_store.list_records() == []

    approve_project_file(files[0])
    files[0].write_text("{changed")
    approve_project_file(files[1])
    lines = _doctor(monkeypatch, capsys, "doctor", "--project", str(project))
    trust = _check(lines, "trust")
    assert len(trust) == 2
    assert f"{files[0]} is ignored: it changed since you approved it" in trust[0]
    assert str(files[2]) in trust[1]


def test_doctor_is_quiet_without_unapproved_project_files(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    lines = _doctor(monkeypatch, capsys, "doctor", "--project", str(tmp_path))
    assert _check(lines, "trust") == [
        "[OK] trust: No project file is waiting for approval."
    ]


@pytest.mark.parametrize("named", ["exported", "same-file", "project-env", "empty"])
def test_doctor_gives_approval_advice_only_for_a_policy_that_is_read(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    named: str,
) -> None:
    """With an exported PMCP_POLICY the gateway never looks for a project policy."""
    project = tmp_path / "project"
    project.mkdir()
    policy = project / ".mcp-gateway-policy.yaml"
    # Doctor also loads a policy the operator named, so that one must be valid.
    policy.write_text(
        "servers: {}\n" if named == "same-file" else "{sentinel-content: ["
    )
    (tmp_path / "my.yaml").write_text("servers: {}\n")
    value = {"same-file": str(policy), "empty": ""}.get(
        named, str(tmp_path / "my.yaml")
    )
    monkeypatch.setenv("PMCP_POLICY", value)
    if named == "project-env":
        record_pmcp_introduced_keys({"PMCP_POLICY"})

    trust = _check(
        _doctor(monkeypatch, capsys, "doctor", "--project", str(project)), "trust"
    )

    quiet = "[OK] trust: No project file is waiting for approval."
    if named in ("project-env", "empty"):  # ignored, as if it were not set
        (line,) = trust
        assert line.startswith("[WARN] ") and line.endswith(f"{APPROVE} {policy}")
    elif named == "same-file":  # read without approval: the operator named it
        assert trust == [quiet]
    else:
        assert trust == [
            f"[OK] trust: {policy} is not used: PMCP_POLICY names the policy in "
            "this environment.",
            quiet,
        ]


@pytest.mark.parametrize("how", ["global", "doctor", "environment"])
def test_doctor_reports_the_lock_in_the_gateways_directory(
    how: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    locks = tmp_path / "locks"
    monkeypatch.delenv("PMCP_LOCK_DIR", raising=False)
    argv = ["doctor"]
    if how == "global":
        argv = ["--lock-dir", str(locks), "doctor"]
    elif how == "doctor":
        argv = ["doctor", "--lock-dir", str(locks)]
    else:
        monkeypatch.setenv("PMCP_LOCK_DIR", str(locks))

    release_singleton_lock()
    assert acquire_singleton_lock(locks)
    try:
        held = _check(_doctor(monkeypatch, capsys, *argv), "lock")
    finally:
        release_singleton_lock()
    assert len(held) == 1
    assert held[0].startswith("[WARN] ")
    assert str(locks / "gateway.lock") in held[0]
    assert "~/.pmcp" not in held[0]

    free = _check(_doctor(monkeypatch, capsys, *argv), "lock")
    assert free[0].startswith("[OK] ")


# --------------------------------------------------------------------------- #
# One descriptions cache directory (Consiliency/pmcp#352)
# --------------------------------------------------------------------------- #


def test_refresh_writes_the_cache_the_gateway_reads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from pmcp.manifest.refresher import get_cache_path

    refresh = _parse(monkeypatch, "refresh")
    gateway = GatewayServer(project_root=tmp_path)
    assert get_cache_path(refresh.cache_dir) == gateway._descriptions_cache_path


def test_refresh_help_names_the_default_cache_directory() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "pmcp", "refresh", "--help"],
        capture_output=True,
        text=True,
    )
    assert "default: .mcp-gateway" in " ".join(result.stdout.split())
