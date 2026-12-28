"""Settings that used to fail without a word: what pmcp says about each now.

The starts are real ones in a process of their own, with an empty home: what
matters is what lands on stdout, on stderr and in ``gateway.log``.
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
from typing import Any
from unittest.mock import patch

import pytest

from pmcp import cli, env_store
from pmcp.cli_commands.doctor import collect_config_entry_diagnostics
from pmcp.manifest.code_patterns_loader import CodePatternsLoader
from pmcp.policy.policy import PolicyManager
from pmcp.templates.code_snippets_loader import CodeSnippetsLoader

_ISSUERS = "PMCP_AUTHORIZATION_SERVER_ISSUERS"
_RESOURCE_SERVER = (
    *("--transport", "http", "--auth-mode", "resource-server"),
    *("--oauth-issuer", "https://issuer.example"),
    *("--oauth-audience", "https://pmcp.example/mcp"),
    *("--oauth-jwks-url", "https://hunter2-sentinel@127.0.0.1/jwks"),
)
_NOT_AN_AUTH_URL = "Public auth URL host is a non-public IP literal or loopback name."
_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def _empty_home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))


def _start(
    tmp_path: Path, *argv: str, stdin: str = "", **settings: str
) -> tuple[subprocess.CompletedProcess[str], str]:
    """``pmcp`` in an empty project, and what it wrote to ``gateway.log``."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir(exist_ok=True)
    (project / ".git").mkdir(parents=True, exist_ok=True)
    env = {k: v for k, v in os.environ.items() if not k.startswith("PMCP")}
    done = subprocess.run(
        [sys.executable, "-m", "pmcp.cli", *argv],
        cwd=project,
        env={**env, "HOME": str(home), "USERPROFILE": str(home), **settings},
        input=stdin,
        capture_output=True,
        text=True,
        timeout=60,
    )
    log = project / ".pmcp" / "logs" / "gateway.log"
    return done, log.read_text() if log.exists() else ""


# --- refusals, on stderr and in the log ----------------------------------------


@pytest.mark.parametrize("quiet", [(), ("--quiet",)], ids=["", "quiet"])
@pytest.mark.parametrize(
    ("argv", "settings", "reason"),
    [
        (
            (),
            {"PMCP_TRANSPORT": "HTTP"},
            "PMCP_TRANSPORT must be stdio or http, in lower case.",
        ),
        ((), {"PMCP_PORT": "eighty"}, "PMCP_PORT must be a port number."),
        (
            ("--transport", "http"),
            {_ISSUERS: ""},
            f"{_ISSUERS} must be a JSON array of issuer URL strings. "
            "It is empty: unset it to use the default.",
        ),
        (
            ("--auth-token", "t", "--auth-token-file", "f"),
            {},
            "--auth-token and --auth-token-file are mutually exclusive",
        ),
        # The argument can be the token itself, given here by mistake.
        (
            ("--auth-token-file", "hunter2-sentinel"),
            {},
            "Cannot read --auth-token-file: No such file or directory.",
        ),
        (
            ("--transport", "http", "--auth-token", "op://v/i/f"),
            {},
            "PMCP_AUTH_TOKEN (or --auth-token/--auth-token-file) is a secret "
            "reference (op://...); pmcp's own token is never resolved. Refusing "
            "to start.",
        ),
        (
            _RESOURCE_SERVER,
            {},
            _NOT_AN_AUTH_URL,
        ),
    ],
    ids=[
        "transport",
        "port",
        "issuers",
        "both tokens",
        "token file",
        "reference",
        "jwks",
    ],
)
def test_a_refused_setting_is_on_stderr_and_in_the_log_once(
    tmp_path: Path,
    quiet: tuple[str, ...],
    argv: tuple[str, ...],
    settings: dict[str, str],
    reason: str,
) -> None:
    done, log = _start(tmp_path, *quiet, *argv, **settings)
    assert done.returncode == 1
    assert done.stdout == ""
    assert done.stderr.splitlines() == [f"error: {reason}"]
    assert [line.split("] ", 2)[1:] for line in log.splitlines()] == [
        ["[ERROR", reason]
    ]


@pytest.mark.parametrize("value", ["HTTP", "sse", "http ", "streamable-http"])
def test_an_unknown_transport_does_not_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    value: str,
) -> None:
    with pytest.raises(SystemExit) as stopped:
        _run_server(monkeypatch, tmp_path, PMCP_TRANSPORT=value)
    assert stopped.value.code == 1
    said = capsys.readouterr().err.splitlines()[-1]
    assert said == "error: PMCP_TRANSPORT must be stdio or http, in lower case."


@pytest.mark.parametrize(
    ("value", "transport"), [("", "stdio"), ("stdio", "stdio"), ("http", "http")]
)
def test_a_known_or_empty_transport_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, value: str, transport: str
) -> None:
    assert _run_server(monkeypatch, tmp_path, PMCP_TRANSPORT=value) == transport


def test_an_empty_issuer_list_is_not_read_for_stdio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    assert _run_server(monkeypatch, tmp_path, **{_ISSUERS: ""}) == "stdio"


# --- an empty login token --------------------------------------------------------


@pytest.mark.parametrize("transport", ["http", "stdio"])
@pytest.mark.parametrize(
    ("argv", "variable", "reason"),
    [
        (("--auth-token", ""), None, "--auth-token is empty. "),
        (("--auth-token", " \t"), None, "--auth-token is empty. "),
        # It stops the start also where the variable could stand in.
        (("--auth-token", ""), "sesame", "--auth-token is empty. "),
        (("--auth-token-file", "empty"), None, "--auth-token-file names is empty. "),
        (("--auth-token-file", "blank"), "sesame", "--auth-token-file names is empty"),
        (("--auth-token-file", "binary"), None, "it is not a text file."),
        ((), " \n", "PMCP_AUTH_TOKEN has only white space in it. "),
    ],
)
def test_an_empty_token_stops_the_start_over_http(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    argv: tuple[str, ...],
    variable: str | None,
    reason: str,
    transport: str,
) -> None:
    (tmp_path / "empty").write_text("")
    (tmp_path / "blank").write_text(" \n\n")
    (tmp_path / "binary").write_bytes(b"\xff\xfe\x00")
    settings = {} if variable is None else {"PMCP_AUTH_TOKEN": variable}
    start = ("--transport", transport, *argv)
    if transport == "stdio" and "binary" not in argv:
        assert _run_server(monkeypatch, tmp_path, *start, **settings) == "stdio"
        return
    with pytest.raises(SystemExit) as stopped:
        _run_server(monkeypatch, tmp_path, *start, **settings)
    assert stopped.value.code == 1
    assert reason in capsys.readouterr().err.splitlines()[-1]
    log = (tmp_path / ".pmcp" / "logs" / "gateway.log").read_text()
    assert reason in log.splitlines()[-1]


@pytest.mark.parametrize(
    ("argv", "variable", "warnings"),
    [
        ((), "", 1),
        (("--host", "0.0.0.0"), "", 1),
        ((), None, 0),
        ((), "sesame", 0),
        (("--auth-token", "sesame"), "", 0),
        (("--auth-mode", "resource-server"), "", 0),
        (("--transport", "stdio"), "", 0),
    ],
)
def test_an_empty_variable_starts_without_a_login_and_warns_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    argv: tuple[str, ...],
    variable: str | None,
    warnings: int,
) -> None:
    settings = {} if variable is None else {"PMCP_AUTH_TOKEN": variable}
    _run_server(monkeypatch, tmp_path, "--transport", "http", *argv, **settings)
    log = (tmp_path / ".pmcp" / "logs" / "gateway.log").read_text()
    said = "PMCP_AUTH_TOKEN is empty, so this gateway runs without a login. Set it"
    assert log.count(said) == warnings


@pytest.mark.parametrize(
    ("exported", "stored", "hides"),
    [("", "sesame", True), ("", "' '", False), ("other", "sesame", False)],
)
def test_the_warning_says_that_a_stored_token_is_hidden(
    monkeypatch: pytest.MonkeyPatch, exported: str, stored: str, hides: bool
) -> None:
    monkeypatch.setenv("PMCP_AUTH_TOKEN", exported)
    for origin, named in (
        ("user_store", "your credential store (~/.config/pmcp/pmcp.env)"),
        ("home_dotenv", "~/.env (or a .env in a folder above your home directory)"),
    ):
        monkeypatch.setattr(env_store, "_PASSED_OVER", {})
        env_store._load_operator_text(
            f"PMCP_AUTH_TOKEN={stored}\n",
            "file",
            origin,  # type: ignore[arg-type]
        )
        records: list[str] = []
        logger = logging.getLogger("pmcp.cli")
        monkeypatch.setattr(
            logger, "warning", lambda text, *args: records.append(text % args)
        )
        cli._warn_empty_auth_token(
            argparse.Namespace(auth_mode=None, auth_token=exported or None)
        )
        if exported:
            assert records == []
            continue
        (said,) = records
        assert (f"hides the token in {named}" in said) is hides
        assert "sesame" not in said


@pytest.mark.parametrize("blank", ["", " ", "\t\n"])
async def test_an_app_never_accepts_an_empty_token(blank: str) -> None:
    """Called below any HTTP client and server, with exactly these bytes."""
    from mcp.server import Server

    from pmcp.transport.http import create_http_app

    async def post(app: Any) -> int:
        sent: list[dict[str, Any]] = []

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def send(message: Any) -> None:
            sent.append(message)

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "root_path": "",
            "headers": [
                (b"host", b"localhost"),
                (b"authorization", b"Bearer " + blank.encode()),
            ],
            "client": ("127.0.0.1", 1),
            "server": ("127.0.0.1", 3344),
        }
        with patch("pmcp.transport.http.StreamableHTTPSessionManager.handle_request"):
            await app(scope, receive, send)
        return int(sent[0]["status"]) if sent else 200

    for mode in (None, "shared-secret"):
        with pytest.raises(ValueError, match="auth_token is required"):
            app = create_http_app(Server("t"), auth_token=blank, auth_mode=mode)
            pytest.fail(f"accepted, and answered {await post(app)}")
    # With a real token, as many bytes are no login.
    assert await post(create_http_app(Server("t"), auth_token="sesame")) == 401


def _run_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *argv: str, **settings: str
) -> str:
    """The transport ``run_server`` starts a stand-in gateway with."""
    started: list[str] = []

    class Gateway:
        def __init__(self, **kwargs: object) -> None:
            pass

        async def run(self, transport: str) -> None:
            started.append(transport)

    for name in [key for key in os.environ if key.startswith("PMCP_")]:
        monkeypatch.delenv(name)
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pmcp.server.GatewayServer", Gateway)
    monkeypatch.setattr(cli, "install_shutdown_signals", lambda loop, handle: None)
    monkeypatch.setattr("sys.argv", ["pmcp", *argv])
    root = logging.getLogger()
    before, level = list(root.handlers), root.level
    try:
        asyncio.run(cli.run_server(cli.parse_args()))
    finally:
        root.setLevel(level)
        for handler in [h for h in root.handlers if h not in before]:
            root.removeHandler(handler)
            handler.close()
    (transport,) = started
    return transport


# --- stdout is the protocol stream ----------------------------------------------


def test_a_bad_guidance_file_leaves_stdout_to_the_protocol(tmp_path: Path) -> None:
    guidance = tmp_path / "home" / ".claude" / "gateway-guidance.yaml"
    guidance.parent.mkdir(parents=True)
    guidance.write_text("guidance: {level: bogus}\n")
    done, log = _start(tmp_path, stdin=json.dumps(_INITIALIZE) + "\n")
    messages = [json.loads(line) for line in done.stdout.splitlines()]
    assert [message["id"] for message in messages] == [1]
    warning = f"Failed to load guidance config from {guidance}: "
    assert done.stderr.count(warning) == log.count(warning) == 1


@pytest.mark.parametrize("loader", [CodePatternsLoader, CodeSnippetsLoader])
def test_a_shipped_file_that_does_not_load_is_logged_not_printed(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
    loader: Callable[[Path], object],
) -> None:
    broken = tmp_path / "broken.yaml"
    broken.write_text("[\n")
    loader(broken)
    assert capsys.readouterr().out == ""
    (record,) = caplog.records
    assert record.levelno == logging.WARNING
    assert str(broken) in record.getMessage()


# --- who set an ignored variable --------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "named"),
    [
        ("user_store", "your credential store (~/.config/pmcp/pmcp.env)"),
        ("home_dotenv", "~/.env (or a .env in a folder above your home directory)"),
        (None, "a file that pmcp loaded"),
    ],
)
def test_an_ignored_variable_names_the_file_that_set_it(
    monkeypatch: pytest.MonkeyPatch,
    origin: env_store.EnvOrigin | None,
    named: str,
) -> None:
    monkeypatch.setattr(
        env_store, "_ENV_ORIGINS", {} if origin is None else {"PMCP_CONFIG": origin}
    )
    said = env_store.describe_ignored_trust_env_var("PMCP_CONFIG", "/a/b.json")
    assert said.startswith(f"Ignoring PMCP_CONFIG=/a/b.json: it was set by {named}. ")
    assert "project" not in said and "checkout" not in said


def test_a_config_named_in_the_user_store_is_not_blamed_on_the_project(
    tmp_path: Path,
) -> None:
    store = tmp_path / "home" / ".config" / "pmcp" / "pmcp.env"
    store.parent.mkdir(parents=True)
    store.write_text("PMCP_CONFIG=/a/b.json\n")
    store.chmod(0o600)
    _done, log = _start(tmp_path)
    assert "it was set by your credential store (~/.config/pmcp/pmcp.env)" in log
    assert "project file" not in log


# --- doctor -----------------------------------------------------------------------


def test_an_ignored_reference_in_a_pmcp_variable_is_in_the_log(
    tmp_path: Path,
) -> None:
    done, log = _start(tmp_path, PMCP_TRANSPORT="op://v/i/hunter2-sentinel")
    said = "refusing PMCP_TRANSPORT: pmcp's own variables are never secret references"
    assert done.stderr.count(said) == log.count(said) == 1
    assert "hunter2" not in done.stderr + log


def test_doctor_warns_of_a_missing_file_that_pmcp_config_names(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _empty_home(monkeypatch, tmp_path)
    named = tmp_path / "mcp.json"
    monkeypatch.setenv("PMCP_CONFIG", str(named))
    project = tmp_path / "project"
    project.mkdir()
    (check,) = collect_config_entry_diagnostics(project)
    assert check[:2] == ("config", "warn")
    assert str(named) in check[2] and "does not exist" in check[2]
    # An empty one names no server that is missing, and one that loads is fine.
    for content in ("", '{"mcpServers": {}}'):
        named.write_text(content)
        assert collect_config_entry_diagnostics(project) == []


@pytest.mark.skipif(
    os.name != "posix" or os.geteuid() == 0, reason="needs a folder pmcp may not search"
)
def test_doctor_reports_a_project_folder_it_may_not_search(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        done, _log = _start(
            tmp_path,
            *("doctor", "--timeout", "0.1", "--project", str(locked)),
            PMCP_GATEWAY_URL="http://127.0.0.1:9/mcp",
        )
    finally:
        locked.chmod(0o700)
    assert "Fatal error" not in done.stderr
    assert (
        f"[FAIL] config: The project config {locked / '.mcp.json'} cannot be read"
        in done.stdout
    )
    assert "] install: " in done.stdout  # it went on to the end
    assert done.returncode == 1


# --- the policy warning -------------------------------------------------------------


def test_a_projects_invalid_pattern_does_not_read_as_an_ignored_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    approve_project_file: Callable[[Path], None],
) -> None:
    _empty_home(monkeypatch, tmp_path)
    policy = tmp_path / ".mcp-gateway-policy.json"
    policy.write_text('{"redaction": {"patterns": ["ok", "PIN["]}}')
    approve_project_file(policy)
    (warning,) = PolicyManager(project_root=tmp_path).file_warnings
    assert warning == (
        f"Policy file {policy}: ignoring only what is not a valid regular "
        "expression: entry 2 of redaction.patterns (at character 4). The rest of "
        "the file applies."
    )
