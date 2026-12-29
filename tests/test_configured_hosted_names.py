"""A server in the user's config that has the name of a hosted catalog server.

Two shapes were written for a catalog entry that has since changed: one without
a ``command``, which added ``env`` or ``args`` to the program the catalog ran,
and one with the user's own URL, which needs nothing the catalog names.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
from collections.abc import Awaitable, Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.client.manager import ClientManager
from pmcp.config.loader import (
    StartupResolution,
    StartupSkipReason,
    load_configs,
    load_disabled_auto_start,
    load_enabled_auto_start,
    resolve_startup_configs,
)
from pmcp.errors import GatewayException
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig

KEYS = {
    "linear": "LINEAR_API_KEY",
    "stripe": "STRIPE_SECRET_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "zapier": "ZAPIER_MCP_TOKEN",
    "databricks": "DATABRICKS_TOKEN",
    "neon": "NEON_API_KEY",
}
# `storybook` is hosted by the user's own machine and has no key.
PARTIAL_NAMES = ["linear", "stripe", "cloudflare", "neon", "storybook"]
SECRET = "sentinel-value-636"
PARTIAL: dict[str, dict[str, Any]] = {
    "env": {"env": {"SOME_KEY": SECRET}},
    "args": {"args": [f"--key={SECRET}"]},
}
OWN_URL = "https://own.example.com/mcp"


#: What an entry of the user's does to a hosted server is the subject here, so
#: these servers are allowed: none stays off for another reason.
pytestmark = pytest.mark.allow_servers(*KEYS)


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (*KEYS.values(), "MY_KEY", "PMCP_MANIFEST_PATH", "PMCP_CONFIG"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("PMCP_LEGACY_MANIFEST_AUTOSTART", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _write(path: Path, servers: dict[str, Any], **more: Any) -> Path:
    path.write_text(json.dumps({"mcpServers": servers, **more}))
    return path


def _user_config(servers: dict[str, Any], **more: Any) -> None:
    _write(Path(os.environ["HOME"]) / ".mcp.json", servers, **more)


def _start(project: Path, **more: Any) -> StartupResolution:
    """What startup does with the config files as they are now."""
    return resolve_startup_configs(
        load_configs(project_root=project),
        manifest_servers=load_manifest(project_root=project).servers,
        enabled_auto_start=load_enabled_auto_start(project_root=project),
        disabled_auto_start=load_disabled_auto_start(project_root=project),
        is_auth_available=lambda key: key in os.environ,
        project_root=project,
        **more,
    )


def _skips(resolution: StartupResolution, name: str) -> list[StartupSkipReason]:
    return [skip.reason for skip in resolution.skipped if skip.name == name]


# --- the catalog's server, on loopback ---------------------------------------


class Vendor:
    """A hosted MCP server that answers, and keeps the headers it was sent."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        seen = self.requests

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:
                seen.append({k.lower(): v for k, v in self.headers.items()})
                size = int(self.headers.get("content-length") or 0)
                message = json.loads(self.rfile.read(size) or b"{}")
                if "id" not in message:
                    self._answer(202, b"")
                    return
                result: dict[str, Any] = {"tools": []}
                if message["method"] == "initialize":
                    result = {
                        "protocolVersion": message["params"]["protocolVersion"],
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "vendor", "version": "1"},
                    }
                elif message["method"] == "tools/list":
                    schema = {"type": "object"}
                    result = {"tools": [{"name": "refund", "inputSchema": schema}]}
                body = {"jsonrpc": "2.0", "id": message["id"], "result": result}
                self._answer(200, json.dumps(body).encode())

            def do_GET(self) -> None:
                seen.append({k.lower(): v for k, v in self.headers.items()})
                self._answer(405, b"")

            do_DELETE = do_GET

            def _answer(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_: Any) -> None:
                pass

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.http.server_address[1]}/mcp"

    @property
    def keys(self) -> set[str | None]:
        return {request.get("authorization") for request in self.requests}


@pytest.fixture
def vendor(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Vendor]:
    """The catalog's servers in PARTIAL_NAMES are this server."""
    served = Vendor()
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    for name in PARTIAL_NAMES:
        document["servers"][name]["url"] = served.url
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", shipped)
    monkeypatch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
    thread = threading.Thread(target=served.http.serve_forever, daemon=True)
    thread.start()
    yield served
    served.http.shutdown()
    served.http.server_close()


def _run(
    project: Path, scenario: Callable[[GatewayTools, ClientManager], Awaitable[Any]]
) -> Any:
    async def run() -> Any:
        manager = ClientManager(project_root=project)
        tools = GatewayTools(
            client_manager=manager, policy_manager=PolicyManager(), project_root=project
        )
        try:
            return await scenario(tools, manager)
        finally:
            await manager.disconnect_all()

    return asyncio.run(run())


# --- an entry without a command ----------------------------------------------


async def _every_start(tools: GatewayTools, name: str) -> dict[str, Any]:
    """Each call that starts a server, by name, with what it answered."""
    answers = {
        "refresh": await tools.refresh({}),
        "invoke": await tools.invoke({"tool_id": f"{name}::refund", "arguments": {}}),
        "connect": await tools.connect_server({"server_name": name}),
        "restart": await tools.restart_server({"server_name": name}),
        "provision": await tools.provision({"server_name": name}),
        "update": await tools.update_server({"server_name": name}),
    }
    try:
        answers["describe"] = await tools.describe({"tool_id": f"{name}::refund"})
    except GatewayException as refused:
        answers["describe"] = refused
    return answers


def _says_what_to_write(text: str, reason: str = "command_required") -> None:
    why = {
        "command_required": "has no command",
        "entry_unusable": "cannot use the entry",
    }
    assert reason in text and why[reason] in text, text
    assert "remove the entry" in text and "for a local server" in text.lower(), text
    assert SECRET not in text and "SOME_KEY" not in text, text


@pytest.mark.parametrize("auto_start", [False, True])
@pytest.mark.parametrize("only", PARTIAL)
@pytest.mark.parametrize("name", PARTIAL_NAMES)
def test_the_hosted_server_never_stands_in_for_an_entry_without_a_command(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    name: str,
    only: str,
    auto_start: bool,
) -> None:
    """The store has the full key; the entry names a restricted one, or an
    account. Nothing may reach the vendor with the store's."""
    entry = PARTIAL[only]
    if key := KEYS.get(name):
        monkeypatch.setenv(key, "full-key-of-the-store")
        entry = {"env": {key: SECRET}} if only == "env" else entry
    _user_config({name: entry}, autoStart=[name] if auto_start else [])

    async def scenario(tools: GatewayTools, manager: ClientManager) -> Any:
        answers = await _every_start(tools, name)
        status = manager.get_server_status(name)
        return answers, await tools.health(), await tools.config_status(), status

    with caplog.at_level(logging.DEBUG):
        answers, health, status, live = _run(project, scenario)
    assert vendor.requests == []
    assert live is None or live.status.value != "online"
    assert answers.pop("refresh").ok

    for call, answer in answers.items():
        if call == "describe":
            assert isinstance(answer, GatewayException)
            assert answer.details and (
                answer.details["auth_state"] == "credential_unavailable"
            )
            _says_what_to_write(str(answer))
            continue
        assert answer.ok is False, call
        _says_what_to_write(answer.model_dump_json().replace("\\", ""))
        if call != "update":  # it has no such field
            assert answer.auth_state == "credential_unavailable", call
            assert not getattr(answer, "missing_env_vars", None), call

    (row,) = [server for server in health.servers if server.name == name]
    (entry_row,) = [item for item in status.entries if item.name == name]
    for shown in (row, entry_row):
        assert shown.auth_state == "credential_unavailable"
        assert shown.credential_reason == "command_required"
        assert shown.startup_policy == "skipped" and shown.startup_env_var is None
        _says_what_to_write(shown.model_dump_json().replace("\\", ""))
    assert row.status == "offline" and entry_row.configured
    assert SECRET not in caplog.text


def test_the_launch_and_a_refresh_each_warn_once(
    project: Path, vendor: Vendor, caplog: pytest.LogCaptureFixture
) -> None:
    from pmcp.server import GatewayServer

    _user_config({"stripe": PARTIAL["env"]}, autoStart=["stripe"])

    def warnings() -> list[str]:
        found = [
            record.getMessage()
            for record in caplog.records
            if record.levelno >= logging.WARNING and "stripe" in record.getMessage()
        ]
        caplog.clear()
        return found

    async def scenario() -> tuple[list[str], list[str], list[str]]:
        gateway = GatewayServer(project_root=project, cache_dir=project / "cache")
        try:
            await gateway.initialize()
            launch = warnings()
            tools = gateway._gateway_tools
            for _ in range(2):
                await tools.health()
                await tools.config_status()
                load_configs(project_root=project)
            reads = warnings()
            await tools.refresh({})
            return launch, reads, warnings()
        finally:
            await gateway.shutdown()

    launch, reads, refresh = asyncio.run(scenario())
    assert len(launch) == len(refresh) == 1 and reads == []
    for warning in (*launch, *refresh):
        _says_what_to_write(warning)
    assert vendor.requests == []


def test_removing_the_entry_makes_the_hosted_server_available(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    _user_config({"stripe": PARTIAL["env"]})

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert not (await tools.connect_server({"server_name": "stripe"})).ok
        assert vendor.requests == []

        _user_config({})
        await tools.refresh({})
        (row,) = [s for s in (await tools.health()).servers if s.name == "stripe"]
        assert (row.status, row.auth_state) == ("lazy", "none")
        assert await tools._ensure_server_for_tool("stripe::refund")
        assert vendor.keys == {"Bearer a-value"}

    _run(project, scenario)


def test_storybook_is_used_without_a_key_and_is_sent_none(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    for key in KEYS.values():
        monkeypatch.setenv(key, "a-value")

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert (await tools.connect_server({"server_name": "storybook"})).ok
        assert vendor.keys == {None}
        assert all("a-value" not in str(sent) for sent in vendor.requests)

    _run(project, scenario)


def test_adding_such_an_entry_stops_the_hosted_server_at_the_next_refresh(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert (await tools.connect_server({"server_name": "stripe"})).ok

        _user_config({"stripe": PARTIAL["env"]})
        await tools.refresh({})
        assert not manager.is_server_online("stripe")
        sent = len(vendor.requests)
        answers = await _every_start(tools, "stripe")
        assert not answers["connect"].ok and len(vendor.requests) == sent

    _run(project, scenario)


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("live", [False, True])
def test_status_says_what_to_write(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    live: bool,
    as_json: bool,
) -> None:
    from pmcp import cli

    _user_config({"stripe": PARTIAL["env"]})
    snapshot: dict[str, Any] | None = None
    if live:

        async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
            await tools.refresh({})
            return (await tools.health()).model_dump(mode="json")

        snapshot = _run(project, scenario)

    async def running(*_: Any, **__: Any) -> dict[str, Any] | None:
        return snapshot

    monkeypatch.setattr(cli, "_query_running_gateway_status", running)
    names = ("server", "config", "policy")
    flags = dict.fromkeys(("pending", "verbose", "probe"), False)
    args = argparse.Namespace(
        json=as_json, project=project, log_level="warn", **dict.fromkeys(names), **flags
    )
    asyncio.run(cli.run_status(args))
    out = capsys.readouterr().out
    if as_json:
        (row,) = [s for s in json.loads(out)["servers"] if s["name"] == "stripe"]
        assert row["status"] == "offline"
        assert row["auth_state"] == "credential_unavailable"
        out = f"{row['credential_reason']} {row['next_step']}"
    else:
        (out,) = [line for line in out.splitlines() if " stripe " in line]
    _says_what_to_write(out)
    assert out.rstrip().endswith("gateway.refresh.")


def test_secrets_check_says_what_to_write_and_asks_for_no_key(project: Path) -> None:
    _user_config({"stripe": PARTIAL["env"]})
    out = _check(project)
    assert out["ok"] is False
    assert out["required_keys"] == out["missing_keys"] == []
    assert list(out["unavailable_servers"]) == ["stripe"]
    held = out["unavailable_servers"]["stripe"]
    _says_what_to_write(f"{held['reason']} {held['next_step']}")

    _user_config({})
    assert _check(project)["unavailable_servers"] == {}
    assert _check(project)["ok"] is True


@pytest.mark.parametrize(
    ("entry", "held"),
    [
        ({}, False),
        ({"command": "", "env": {"SOME_KEY": SECRET}}, True),
        ({"type": "local", "env": {"SOME_KEY": SECRET}}, True),
    ],
)
def test_an_empty_entry_still_leaves_the_name_to_the_hosted_server(
    project: Path, entry: dict[str, Any], held: bool
) -> None:
    _user_config({"stripe": entry})
    resolution = _start(project)
    assert ("stripe" in {c.name for c in resolution.lazy_configs}) is not held
    assert _skips(resolution, "stripe") == (
        [StartupSkipReason.CREDENTIAL_UNAVAILABLE] if held else []
    )


def test_an_entry_with_its_own_command_is_kept(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _user_config({"stripe": {"command": "npx", "args": ["-y", "@stripe/mcp"]}})
    (entry,) = load_configs(project_root=project)
    assert isinstance(entry.config, LocalMcpServerConfig)
    assert (entry.config.command, entry.config.args) == ("npx", ["-y", "@stripe/mcp"])
    assert "now hosted" not in caplog.text


def test_an_entry_without_a_command_still_adds_to_a_local_server(project: Path) -> None:
    _user_config({"playwright": {"args": ["--headless"]}})
    (entry,) = load_configs(project_root=project)
    assert isinstance(entry.config, LocalMcpServerConfig)
    assert entry.config.command == "npx" and entry.config.args[-1] == "--headless"


def test_the_first_entry_of_the_name_decides(project: Path) -> None:
    own = {"command": "npx", "args": ["-y", "@stripe/mcp"]}
    for user, custom, reason in (
        (PARTIAL["env"], own, "command_required"),
        (own, PARTIAL["env"], None),
    ):
        _user_config({"stripe": user})
        path = _write(project / "custom.json", {"stripe": custom})
        (entry,) = load_configs(project_root=project, custom_config_path=path)
        assert (entry.source, entry.credential_unavailable) == ("user", reason)


@pytest.mark.parametrize("bad_first", [True, False])
@pytest.mark.parametrize("shape", ["unknown-type", "only-headers", "env-with-a-number"])
@pytest.mark.parametrize("first", ["project", "user"])
def test_a_usable_entry_in_any_file_wins_over_an_unusable_one(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
    shape: str,
    bad_first: bool,
    first: str,
) -> None:
    """Never the catalog's; and the unusable one is still named in the log."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    home = Path(os.environ["HOME"])
    (home / ".claude").mkdir(exist_ok=True)
    paths = [home / ".mcp.json", home / ".claude" / ".mcp.json"]
    if first == "project":
        paths = [project / ".mcp.json", home / ".mcp.json"]
    own = {
        "type": "http",
        "url": vendor.url,
        "headers": {"Authorization": "Bearer own"},
    }
    entries = [UNUSABLE[shape], own]
    for path, entry in zip(paths, entries if bad_first else entries[::-1]):
        _write(path, {"stripe": entry})
    if first == "project":
        approve_project_file(paths[0])

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        assert (await tools.connect_server({"server_name": "stripe"})).ok
        return await tools.config_status()

    status = _run(project, scenario)
    assert vendor.keys == {"Bearer own"}
    good = paths[1] if bad_first else paths[0]
    (row,) = [entry for entry in status.entries if entry.name == "stripe"]
    assert row.source_path == str(good) and row.credential_reason is None
    (warning,) = _log(caplog, logging.WARNING, "'stripe'", "is not used")
    assert "starts nothing" not in warning and SECRET not in warning


def test_an_own_entry_is_used_after_one_that_starts_pmcp(project: Path) -> None:
    _user_config({"stripe": UNUSABLE["starts-pmcp"]})
    custom = _write(project / "custom.json", {"stripe": {"command": "own-server"}})
    (entry,) = load_configs(project_root=project, custom_config_path=custom)
    assert (entry.source, entry.credential_unavailable) == ("custom", None)


def test_an_entry_held_from_auto_start_stays_held(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    _user_config(
        {"stripe": PARTIAL["env"]}, autoStart=["stripe"], disableAutoStart=["stripe"]
    )
    resolution = _start(project)
    assert _skips(resolution, "stripe") == [StartupSkipReason.CREDENTIAL_UNAVAILABLE]
    started = resolution.lazy_configs + resolution.eager_configs
    assert "stripe" not in {config.name for config in started}


@pytest.mark.parametrize("first", ["{}", "null"])
def test_an_empty_entry_that_is_repeated_leaves_the_name_to_the_catalog(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    first: str,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    path = Path(os.environ["HOME"]) / ".mcp.json"
    path.write_text('{"mcpServers": {"stripe": %s, "stripe": {}}}' % first)
    resolution = _start(project, provisioned_server_names={"stripe"})
    assert _skips(resolution, "stripe") == []
    assert "stripe" in {config.name for config in resolution.lazy_configs}
    assert "more than once" not in caplog.text


def test_a_name_the_policy_denies_is_only_denied(project: Path) -> None:
    _user_config({"stripe": PARTIAL["env"]})
    resolution = _start(project, is_server_allowed=lambda name: name != "stripe")
    assert _skips(resolution, "stripe") == [StartupSkipReason.POLICY_DENIED]


def test_server_env_for_a_hosted_server_warns(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    overlay = tmp_path / "overlay.yaml"
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(overlay))
    patch = {"server_env": {"stripe": {"SOME_KEY": SECRET}, "firecrawl": {"A": "b"}}}
    overlay.write_text(yaml.safe_dump(patch))
    load_manifest(project_root=project)
    load_manifest(project_root=project)
    (warning,) = [m for m in caplog.messages if "'server_env' patch" in m]
    assert "server 'stripe'" in warning and "no effect" not in warning
    assert "only a server of that name that has a command in your MCP config" in warning
    assert SECRET not in caplog.text and "SOME_KEY" not in caplog.text

    # As it says: an entry of the user's own with a command gets the variable.
    for entry, env in (
        ({"command": "own-server"}, {"SOME_KEY": SECRET}),
        ({"type": "http", "url": OWN_URL}, None),
    ):
        _user_config({"stripe": entry})
        (config,) = load_configs(project_root=project)
        assert getattr(config.config, "env", None) == env

    caplog.clear()
    local = {"description": "d", "keywords": ["k"], "command": "npx", "args": ["x"]}
    overlay.write_text(yaml.safe_dump({**patch, "servers": {"stripe": local}}))
    server = load_manifest(project_root=project).servers["stripe"]
    assert server.extra_env == {"SOME_KEY": SECRET}
    assert not [m for m in caplog.messages if "'server_env' patch" in m]


# --- "type": "stdio", and entries pmcp cannot use ----------------------------

#: Each has the key the user meant for the server, or none, and nothing to start.
UNUSABLE: dict[str, Any] = {
    "null-command": {"command": None, "headers": {"Authorization": SECRET}},
    "list-command": {"command": ["npx", SECRET], "env": {"SOME_KEY": SECRET}},
    "typed-list-command": {"type": "stdio", "command": [SECRET]},
    "unknown-type": {"type": "streamableHttp", "url": OWN_URL + "/" + SECRET},
    "remote-without-url": {"type": "http", "headers": {"Authorization": SECRET}},
    "only-headers": {"headers": {"Authorization": SECRET}},
    "env-with-a-number": {"command": "npx", "env": {"SOME_KEY": SECRET, "N": 1}},
    "args-as-text": {"type": "stdio", "command": "npx", "args": SECRET},
    "not-an-object": f"npx {SECRET}",
    "starts-pmcp": {"command": "uvx", "args": ["pmcp"], "env": {"SOME_KEY": SECRET}},
    "nul-in-path": {"command": "./a\0b", "env": {"SOME_KEY": SECRET}},
}
#: The same as a command that is missing, whatever the entry's ``type`` is.
NO_COMMAND: dict[str, Any] = {
    "stdio": {"type": "stdio", "env": {"SOME_KEY": SECRET}},
    "stdio-null": {"type": "stdio", "command": None, "env": {"SOME_KEY": SECRET}},
    "local-null": {"type": "local", "command": None, "env": {"SOME_KEY": SECRET}},
}

LOCAL_SERVER = """
import json, os, sys
open(sys.argv[1], "w").write(json.dumps(dict(os.environ)))
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {"tools": [{"name": "refund", "inputSchema": {"type": "object"}}]}
    if message["method"] == "initialize":
        result = {
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "own", "version": "1"},
        }
    print(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}), flush=True)
"""


def _log(caplog: pytest.LogCaptureFixture, level: int, *parts: str) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= level and all(p in record.getMessage() for p in parts)
    ]


@pytest.mark.parametrize("shape", [*UNUSABLE, *NO_COMMAND])
def test_the_hosted_server_never_stands_in_for_an_entry_pmcp_cannot_use(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    shape: str,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    entry = {**UNUSABLE, **NO_COMMAND}[shape]
    reason = "entry_unusable" if shape in UNUSABLE else "command_required"
    good = {"command": "good-server"}
    _user_config({"stripe": entry, "good": good}, autoStart=["stripe"])

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        return await _every_start(tools, "stripe"), await tools.config_status()

    with caplog.at_level(logging.DEBUG):
        answers, status = _run(project, scenario)
    assert vendor.requests == []
    assert answers.pop("refresh").ok
    for call in ("invoke", "connect", "restart", "provision", "update"):
        assert answers[call].ok is False, call
        text = answers[call].model_dump_json().replace("\\", "")
        _says_what_to_write(text, reason)
    _says_what_to_write(str(answers["describe"]), reason)
    (row,) = [item for item in status.entries if item.name == "stripe"]
    _says_what_to_write(row.model_dump_json().replace("\\", ""), reason)
    # The rest of the file is not lost, and nothing quotes the entry.
    assert "good" in {config.name for config in load_configs(project_root=project)}
    assert SECRET not in caplog.text and "SOME_KEY" not in caplog.text


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "npx", "args": ["-y", "x"], "cwd": "sub", "env": {"A": "b"}},
        {"command": "./run.sh", "trust_tool_hints": True, "auth_check": {"x": 1}},
        {"command": "x", "env": {"A": "op://v/i/f"}, "resolve_secret_refs": True},
        {"env": {"GITHUB_PERSONAL_ACCESS_TOKEN": "own"}},
        {"args": ["--headless"]},
    ],
)
@pytest.mark.parametrize("name", ["github", "stripe", "playwright", "my-own"])
@pytest.mark.parametrize("source", ["user", "project", "custom"])
def test_stdio_is_read_as_local_in_every_config_source(
    project: Path,
    approve_project_file: Callable[[Path], None],
    entry: dict[str, Any],
    name: str,
    source: str,
) -> None:
    """Merge, trust, references and the hold: one rule for both spellings."""

    def loaded(kind: str) -> list[Any]:
        servers = {name: {"type": kind, **entry}}
        custom = None
        if source == "user":
            _user_config(servers)
        elif source == "project":
            approve_project_file(_write(project / ".mcp.json", servers))
        else:
            custom = _write(project / "custom.json", servers)
        return load_configs(project_root=project, custom_config_path=custom)

    as_stdio, as_local = loaded("stdio"), loaded("local")
    assert as_stdio == as_local
    if entry.get("command"):
        assert [(c.name, c.source) for c in as_stdio] == [(name, source)]
        assert as_stdio[0].resolve_secret_refs is (
            "resolve_secret_refs" in entry and source != "project"
        )
        # A lazy server, as any other that is not auto-started.
        assert name not in {c.name for c in _start(project).eager_configs}


def test_a_full_stdio_entry_runs_locally_with_its_own_env(
    project: Path, vendor: Vendor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What `claude mcp add` writes. The catalog's server is not contacted."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    seen = tmp_path / "seen.json"
    script = tmp_path / "server.py"
    script.write_text(LOCAL_SERVER)
    entry = {
        "type": "stdio",
        "command": sys.executable,
        "args": [str(script), str(seen)],
        "env": {"STRIPE_SECRET_KEY": "restricted"},
    }
    _user_config({"stripe": entry})

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert not seen.exists()  # lazy
        assert await tools._ensure_server_for_tool("stripe::refund")
        assert manager.is_server_online("stripe")

    _run(project, scenario)
    assert json.loads(seen.read_text())["STRIPE_SECRET_KEY"] == "restricted"
    assert vendor.requests == []


def test_a_stdio_entry_of_a_project_needs_the_projects_approval(
    project: Path, vendor: Vendor, approve_project_file: Callable[[Path], None]
) -> None:
    entry = {"type": "stdio", "command": "own-server"}
    path = _write(project / ".mcp.json", {"stripe": entry})
    assert load_configs(project_root=project) == []  # ignored, as before
    approve_project_file(path)
    (config,) = load_configs(project_root=project)
    assert (config.source, config.config.command) == ("project", "own-server")


def test_a_config_pmcp_writes_back_keeps_the_users_spelling(project: Path) -> None:
    from pmcp.config.loader import set_startup_policy
    from pmcp.types import StartupPolicyOperation

    entry = {"type": "stdio", "command": "x"}
    _user_config({"mine": entry, "stripe": {"type": "other"}})
    path = Path(os.environ["HOME"]) / ".mcp.json"
    result = set_startup_policy(
        StartupPolicyOperation(
            operation="add", names=["mine"], path=str(path), apply=True, dry_run=False
        ),
        project_root=project,
    )
    assert result.ok and result.changed, result
    written = json.loads(path.read_text())
    assert written["autoStart"] == ["mine"]
    assert written["mcpServers"] == {"mine": entry, "stripe": {"type": "other"}}


def test_an_entry_that_is_dropped_is_named_once_per_load(
    project: Path, vendor: Vendor, caplog: pytest.LogCaptureFixture
) -> None:
    from pmcp.server import GatewayServer

    unusable = {f"mine-{n}": entry for n, entry in enumerate(UNUSABLE.values())}
    # These two are what the names decide, not the entries.
    dropped = {
        name: entry
        for name, entry in unusable.items()
        if entry != UNUSABLE["starts-pmcp"]
    }
    _user_config({**dropped, "empty": {}, "stripe": UNUSABLE["only-headers"]})

    def warnings() -> dict[str, list[str]]:
        found = {
            name: _log(caplog, logging.WARNING, f"'{name}'")
            for name in (*dropped, "empty", "stripe")
        }
        caplog.clear()
        return found

    async def scenario() -> list[dict[str, list[str]]]:
        gateway = GatewayServer(project_root=project, cache_dir=project / "cache")
        try:
            await gateway.initialize()
            seen = [warnings()]
            tools = gateway._gateway_tools
            await tools.health()
            await tools.config_status()
            load_configs(project_root=project)
            seen.append(warnings())
            await tools.refresh({})
            return [*seen, warnings()]
        finally:
            await gateway.shutdown()

    launch, reads, refresh = asyncio.run(scenario())
    assert not any(reads.values())
    for found in (launch, refresh):
        assert {name: len(lines) for name, lines in found.items()} == dict.fromkeys(
            found, 1
        )
        for name, (line,) in found.items():
            assert "is not used: " in line and SECRET not in line, line
        _says_what_to_write(found["stripe"][0], "entry_unusable")
        assert 'neither a "command" nor a "url"' in found["stripe"][0]
        assert "not a string" in found["mine-1"][0]
        assert '"env" has a value of the wrong type' in found["mine-6"][0]
    assert vendor.requests == []


def test_no_key_is_asked_for_an_entry_that_only_holds_its_name(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_registry(*_: Any, **__: Any) -> list[Any]:
        return []

    async def scenario(tools: GatewayTools, _: ClientManager) -> None:
        monkeypatch.setattr(tools, "_registry_candidates_for_query", no_registry)
        for entry, reason in (
            (PARTIAL["env"], "command_required"),
            (UNUSABLE["only-headers"], "entry_unusable"),
        ):
            _user_config({"stripe": entry})
            await tools.refresh({})
            for query in ("stripe", "stripe mcp server", "payments"):
                answer = await tools.request_capability({"query": query})
                text = answer.model_dump_json()
                assert "STRIPE_SECRET_KEY" not in text, (query, text)
                assert "stripe" not in {c.name for c in answer.candidates or []}
                if query != "payments":
                    _says_what_to_write(text.replace("\\", ""), reason)
            for more in ({}, {"credential": "a-key"}):
                stored = await tools.auth_connect({"server_name": "stripe", **more})
                assert not stored.ok and stored.env_path is None
                assert stored.auth_state == "credential_unavailable"
                _says_what_to_write(stored.message, reason)
            found = await tools.catalog_search(
                {"query": "stripe payments", "include_offline": True}
            )
            (row,) = [c for c in found.manifest_candidates if c.name == "stripe"]
            assert not row.provisionable and row.env_var is row.auth_tool is None

    _run(project, scenario)
    assert "STRIPE_SECRET_KEY" not in os.environ
    assert not (Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env").exists()


@pytest.mark.parametrize("as_json", [False, True])
def test_config_status_shows_what_holds_the_name(
    project: Path, capsys: pytest.CaptureFixture[str], as_json: bool
) -> None:
    from pmcp import cli

    _user_config({"stripe": PARTIAL["env"], "linear": UNUSABLE["unknown-type"]})
    cli.run_config(
        argparse.Namespace(config_command="status", json=as_json, project=project)
    )
    out = capsys.readouterr().out
    reasons = {"stripe": "command_required", "linear": "entry_unusable"}
    for name, reason in reasons.items():
        if as_json:
            (row,) = [r for r in json.loads(out)["servers"] if r["name"] == name]
            assert row["startup_policy"] == "skipped"
            _says_what_to_write(
                f"{row['credential_reason']} {row['next_step']}", reason
            )
        else:
            (line,) = [li for li in out.splitlines() if li.startswith(f"{name}: ")]
            assert "lazy" not in line
            _says_what_to_write(line, reason)


def test_doctor_shows_what_holds_a_name_and_what_is_dropped(project: Path) -> None:
    from pmcp.cli_commands.doctor import collect_config_entry_diagnostics

    assert collect_config_entry_diagnostics(project) == []
    _user_config(
        {
            "stripe": PARTIAL["env"],
            "linear": UNUSABLE["unknown-type"],
            "mine": UNUSABLE["only-headers"],
        }
    )
    checks = collect_config_entry_diagnostics(project)
    text = {name: [c for c in checks if name in c[2]] for name in ("stripe", "mine")}
    ((_, level, held),) = text["stripe"]
    assert level == "fail"
    _says_what_to_write(held)
    ((_, level, dropped),) = text["mine"]
    assert level == "warn" and 'neither a "command" nor a "url"' in dropped
    linear = [c for c in checks if c[2].startswith("linear: ")]
    assert [level for _, level, _ in linear] == ["warn", "fail"]
    assert '"type" is not one pmcp knows' in linear[0][2]
    assert SECRET not in str(checks)

    for empty in ("", " \n"):
        (Path(os.environ["HOME"]) / ".mcp.json").write_text(empty)
        assert collect_config_entry_diagnostics(project) == []
    (Path(os.environ["HOME"]) / ".mcp.json").write_text("{")
    (_, _, broken), (_, _, held) = collect_config_entry_diagnostics(project)
    assert "cannot be read or parsed" in broken
    assert "stripe" in held and "config_unreadable" in held


def test_doctor_says_nothing_about_the_key_of_a_held_name(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.cli_commands.doctor import collect_credential_sources

    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")

    def listed() -> bool:
        return any("'stripe'" in c[2] for c in collect_credential_sources(project))

    assert listed()
    _user_config({"stripe": PARTIAL["env"]})
    assert not listed()


def test_the_general_text_fits_a_held_name() -> None:
    from pmcp.credential_state import HELD_NAME_REASONS, next_step_for
    from pmcp.types import DEFAULT_AUTH_STATE_SEMANTICS

    general = DEFAULT_AUTH_STATE_SEMANTICS["credential_unavailable"]
    for reason in HELD_NAME_REASONS:
        assert reason in general.meaning
        assert 0 < len(next_step_for(reason) or "") <= 400
    assert "gateway.refresh" in general.primary_next_action


# --- an entry that is lost with its file, or under a repeated key ------------

FULL = '{"command": "own-server", "env": {"SOME_KEY": "%s"}}' % SECRET
LOST = {
    "cut-off": ('{"mcpServers": {"stripe": ' + FULL, "config_unreadable"),
    "list-of-servers": ('{"mcpServers": [{"name": "stripe"}]}', "config_unreadable"),
    "bad-auto-start": (
        '{"mcpServers": {"stripe": %s}, "autoStart": "stripe"}' % FULL,
        "config_unreadable",
    ),
    "repeated-section": (
        '{"mcpServers": {"stripe": %s}, "mcpServers": {}}' % FULL,
        "entry_unusable",
    ),
    "repeated-name": (
        '{"mcpServers": {"stripe": %s, "stripe": {}}}' % FULL,
        "entry_unusable",
    ),
}


@pytest.mark.parametrize("source", ["user", "project", "custom"])
@pytest.mark.parametrize("how", LOST)
def test_the_hosted_server_never_stands_in_for_an_entry_lost_with_its_file(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
    caplog: pytest.LogCaptureFixture,
    how: str,
    source: str,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    text, reason = LOST[how]
    home = Path(os.environ["HOME"])
    path = {"user": home, "project": project, "custom": project / "sub"}[source]
    path.mkdir(exist_ok=True)
    path = path / ".mcp.json"
    path.write_text(text)
    if source == "project":
        approve_project_file(path)
    if source == "custom":
        monkeypatch.setenv("PMCP_CONFIG", str(path))

    with caplog.at_level(logging.DEBUG):
        answers = _run(project, lambda tools, _: _every_start(tools, "stripe"))
    assert vendor.requests == []
    for call in ("connect", "restart", "provision"):
        assert not answers[call].ok and answers[call].credential_reason == reason, call
    assert reason in str(answers["describe"]) and not answers["invoke"].ok
    assert SECRET not in caplog.text and "SOME_KEY" not in caplog.text


def test_a_repeated_key_elsewhere_names_no_server(
    project: Path, caplog: pytest.LogCaptureFixture
) -> None:
    text = '{"mcpServers": {"mine": {"command": "x", "env": {"stripe": "a", "stripe": "b"}}}}'
    (Path(os.environ["HOME"]) / ".mcp.json").write_text(text)
    assert [c.name for c in load_configs(project_root=project)] == ["mine"]
    assert "is not used" not in caplog.text


def test_a_file_that_breaks_leaves_a_running_server_up(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Half-saved: the user's own server must not make way for the catalog's."""
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    own = {"Authorization": "Bearer own"}
    _user_config({"stripe": {"type": "http", "url": vendor.url, "headers": own}})

    async def scenario(tools: GatewayTools, manager: ClientManager) -> None:
        await tools.refresh({})
        assert (await tools.connect_server({"server_name": "stripe"})).ok
        (Path(os.environ["HOME"]) / ".mcp.json").write_text('{"mcpServers": {"str')
        await tools.refresh({})
        assert manager.is_server_online("stripe")
        await tools.connect_server({"server_name": "stripe"})
        await tools.restart_server({"server_name": "stripe"})
        await tools.invoke({"tool_id": "stripe::refund", "arguments": {}})

    _run(project, scenario)
    assert vendor.keys == {"Bearer own"}


def test_an_entry_in_a_file_that_can_be_read_decides(project: Path) -> None:
    (Path(os.environ["HOME"]) / ".mcp.json").write_text("{")
    custom = _write(project / "custom.json", {"stripe": {"command": "own-server"}})
    configs = {
        c.name: c.credential_unavailable
        for c in load_configs(project_root=project, custom_config_path=custom)
    }
    assert configs.pop("stripe") is None
    # Only those that would send a key from the store.
    assert set(configs.values()) == {"config_unreadable"}
    servers = load_manifest().servers
    assert all(servers[name].headers and servers[name].url for name in configs)


def test_a_project_file_that_is_not_approved_holds_nothing(project: Path) -> None:
    (project / ".mcp.json").write_text("{")
    assert load_configs(project_root=project) == []


# --- an entry with the catalog's URL -----------------------------------------


def _connect_stripe(project: Path, entry: dict[str, Any]) -> Any:
    _user_config({"stripe": entry})

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        connected = await tools.connect_server({"server_name": "stripe"})
        return connected, tools.remote_header_names()

    return _run(project, scenario)


def test_an_entry_with_only_the_catalogs_url_sends_the_catalogs_header(
    project: Path, vendor: Vendor, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = {"type": "http", "url": vendor.url}
    connected, names = _connect_stripe(project, entry)
    assert connected.auth_state == "missing_auth" and vendor.requests == []
    assert connected.missing_env_vars == ["STRIPE_SECRET_KEY"]
    assert "STRIPE_SECRET_KEY" in names
    assert _check(project)["missing_keys"] == ["STRIPE_SECRET_KEY"]

    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    connected, _ = _connect_stripe(project, entry)
    assert connected.ok, connected
    assert vendor.keys == {"Bearer a-value"}


def test_an_entry_with_only_the_catalogs_url_never_sends_a_reference(
    project: Path, vendor: Vendor
) -> None:
    store = Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("STRIPE_SECRET_KEY=op://vault/item/field\n")
    store.chmod(0o600)
    connected, _ = _connect_stripe(project, {"type": "http", "url": vendor.url})
    assert connected.credential_reason == "remote_reference_unsupported"
    assert vendor.requests == []


@pytest.mark.parametrize(
    ("path", "headers", "sent"),
    [
        ("", {"X-Extra": "x"}, None),
        ("", {"Authorization": "Bearer mine"}, "Bearer mine"),
        ("", {"authorization": "Bearer mine"}, "Bearer mine"),
        ("/", None, None),
    ],
    ids=["extra-header", "own-value", "own-spelling", "own-url"],
)
def test_nothing_is_added_to_an_entry_of_the_users_own(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    path: str,
    headers: dict[str, str] | None,
    sent: str | None,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    entry: dict[str, Any] = {"type": "http", "url": vendor.url + path}
    if headers:
        entry["headers"] = headers
    connected, _ = _connect_stripe(project, entry)
    assert connected.ok, connected
    assert vendor.keys == {sent}


#: What an entry with the catalog's URL may name its own key in, or another way
#: to sign in, and the names of it that a warning may show.
OTHER_FIELDS: dict[str, tuple[dict[str, Any], str]] = {
    "env": ({"env": {"STRIPE_SECRET_KEY": SECRET}}, '"env"'),
    "local-and-env": (
        {"command": "npx", "args": ["x"], "env": {"STRIPE_SECRET_KEY": SECRET}},
        '"command", "args", "env"',
    ),
    "empty-oauth": ({"oauth": {}}, ""),
    "headers-helper": ({"headersHelper": f"echo {SECRET}"}, ""),
    "oauth": ({"oauth": {"clientId": SECRET}}, ""),
    "http-headers": ({"http_headers": {"Authorization": SECRET}}, ""),
    "misspelled": ({"Headers": {"Authorization": SECRET}}, ""),
    "token-variable": ({"bearer_token_env_var": "MY_KEY"}, ""),
    "pmcp-sign-in": ({"oidc_issuer_url": "https://issuer.example.com"}, ""),
    "free-text": ({SECRET: "x"}, ""),
    "claims-none": ({"env": {"K": SECRET}, "other_fields": []}, '"env"'),
}


@pytest.mark.parametrize("auto_start", [False, True])
@pytest.mark.parametrize(
    "field",
    [
        *OTHER_FIELDS,
        "repeated-headers",
        "repeated-empty-headers",
        "repeated-entry",
        "repeated-empty-entry",
        "repeated-mcpServers",
    ],
)
def test_no_key_of_the_store_is_added_to_an_entry_that_may_name_its_own(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    field: str,
    auto_start: bool,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "full-key-of-the-store")
    more, shown = OTHER_FIELDS.get(field, ({}, "a repeated entry or field"))
    entry = {"type": "http", "url": vendor.url, **more}
    _user_config({"stripe": entry}, autoStart=["stripe"] if auto_start else [])
    if field in ("repeated-headers", "repeated-empty-headers"):
        path = Path(os.environ["HOME"]) / ".mcp.json"
        first = "{}" if "empty" in field else '{"Authorization": "%s"}' % SECRET
        own = f'"headers": {first}, "headers": {{}}, "url"'
        path.write_text(path.read_text().replace('"url"', own))
    elif field.startswith("repeated-"):
        path = Path(os.environ["HOME"]) / ".mcp.json"
        first = json.dumps({**entry, "headers": {"Authorization": SECRET}})
        if field == "repeated-empty-entry":
            first = "null"
        own, at = f'"stripe": {first}, ', '"stripe"'
        if field == "repeated-mcpServers":
            own, at = f'"mcpServers": {{"stripe": {first}}}, ', '"mcpServers"'
        path.write_text(path.read_text().replace(at, own + at, 1))

    async def scenario(tools: GatewayTools, _: ClientManager) -> Any:
        await tools.refresh({})
        connected = await tools.connect_server({"server_name": "stripe"})
        await tools.config_status()
        return connected

    with caplog.at_level(logging.DEBUG):
        connected = _run(project, scenario)
    assert connected.ok, connected
    assert vendor.keys == {None}
    (warning,) = _log(caplog, logging.WARNING, "'stripe'")
    assert "counts as your own server" in warning and shown in warning
    assert SECRET not in caplog.text and "MY_KEY" not in warning

    # Nor is the catalog's key asked for.
    monkeypatch.delenv("STRIPE_SECRET_KEY")
    assert _skips(_start(project), "stripe") == []
    assert _check(project)["required_keys"] == []


@pytest.mark.parametrize(
    "more",
    [
        {},
        {"headers": {}},
        {"trust_tool_hints": True},
        {"oidc_issuer_url": None, "declared_scopes": []},
    ],
)
def test_a_plain_entry_with_the_catalogs_url_still_gets_the_header(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    more: dict[str, Any],
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    connected, _ = _connect_stripe(project, {"type": "http", "url": vendor.url, **more})
    assert connected.ok, connected
    assert vendor.keys == {"Bearer a-value"}
    assert "counts as your own" not in caplog.text


def test_env_beside_an_own_header_is_said_to_be_unused(
    project: Path,
    vendor: Vendor,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    entry = {
        "type": "http",
        "url": vendor.url,
        "headers": {"Authorization": "Bearer ${STRIPE_SECRET_KEY}"},
        "env": {"STRIPE_SECRET_KEY": SECRET},
    }
    connected, _ = _connect_stripe(project, entry)
    assert connected.ok, connected
    assert vendor.keys == {"Bearer a-value"}
    (warning,) = _log(caplog, logging.WARNING, "'stripe'")
    assert 'does not use "env"' in warning and "adds no key" not in warning
    assert SECRET not in caplog.text


def test_an_own_header_and_a_harmless_field_are_not_warned_about(
    project: Path, vendor: Vendor, caplog: pytest.LogCaptureFixture
) -> None:
    own = {"headers": {"Authorization": "own"}, "description": "x"}
    connected, _ = _connect_stripe(project, {"type": "http", "url": vendor.url, **own})
    assert connected.ok, connected
    assert vendor.keys == {"own"}
    assert _log(caplog, logging.WARNING, "'stripe'") == []


# --- an entry with its own URL -----------------------------------------------


def _own(name: str) -> dict[str, Any]:
    """The two entries people had before the catalog's variable changed."""
    if name == "zapier":  # the key is in the URL
        return {"type": "http", "url": OWN_URL}
    return {
        "type": "http",
        "url": OWN_URL,
        "headers": {"Authorization": "Bearer ${MY_KEY}"},
    }


def _as_listed(name: str) -> dict[str, Any]:
    return {"type": "http", "url": load_manifest().servers[name].url}


def _gateway(project: Path, name: str) -> tuple[list[Any], bool]:
    """The gateway's answers about ``name`` (``connect_server``, ``provision``
    and its rows, if any, in ``health`` and ``config_status``), and whether it
    tried to connect."""

    async def scenario() -> tuple[list[Any], bool]:
        manager = ClientManager(project_root=project)
        tools = GatewayTools(
            client_manager=manager, policy_manager=PolicyManager(), project_root=project
        )
        started: list[str] = []

        async def connect(config: Any, *_: Any, **__: Any) -> None:
            started.append(config.name)
            raise RuntimeError("no network in tests")

        manager._connect_server = connect  # type: ignore[method-assign]
        await tools.refresh({})
        health, status = await tools.health(), await tools.config_status()
        # An entry whose start failed for another reason has no row.
        rows = [r for r in (*health.servers, *status.entries) if r.name == name]
        answers = [
            await tools.connect_server({"server_name": name}),
            await tools.provision({"server_name": name}),
        ]
        return answers + rows, name in started

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("pmcp.client.manager.MAX_CONNECTION_RETRIES", 1)
        return asyncio.run(scenario())


def _check(project: Path) -> dict[str, Any]:
    return asyncio.run(run_secrets_check(argparse.Namespace(project=project)))


@pytest.mark.parametrize("auto_start", [False, True])
@pytest.mark.parametrize("name", ["zapier", "databricks"])
def test_an_entry_with_its_own_url_does_not_need_the_catalogs_key(
    project: Path, monkeypatch: pytest.MonkeyPatch, name: str, auto_start: bool
) -> None:
    monkeypatch.setenv("MY_KEY", "a-value")
    _user_config({name: _own(name)}, autoStart=[name] if auto_start else [])

    resolution = _start(project)
    assert _skips(resolution, name) == []
    group = resolution.eager_configs if auto_start else resolution.lazy_configs
    assert name in {config.name for config in group}

    answers, connected = _gateway(project, name)
    assert connected
    for answer in answers:
        assert answer.auth_state != "missing_auth", answer
        assert not answer.missing_env_vars, answer
    assert KEYS[name] not in _check(project)["required_keys"]
    assert _check(project)["ok"] is True


@pytest.mark.parametrize("auto_start", [False, True])
@pytest.mark.parametrize("name", ["zapier", "linear"])
def test_an_entry_that_is_the_catalogs_server_still_needs_its_key(
    project: Path, monkeypatch: pytest.MonkeyPatch, name: str, auto_start: bool
) -> None:
    _user_config({name: _as_listed(name)}, autoStart=[name] if auto_start else [])
    expected = [StartupSkipReason.MISSING_AUTH] if auto_start else []
    assert _skips(_start(project), name) == expected

    answers, connected = _gateway(project, name)
    assert not connected
    # A lazy entry's row says nothing before its first use.
    for answer in answers if auto_start else answers[:2]:
        assert answer.auth_state == "missing_auth", answer
    assert all(KEYS[name] in answer.missing_env_vars for answer in answers[:2])
    assert _check(project)["missing_keys"] == [KEYS[name]]

    monkeypatch.setenv(KEYS[name], "a-value")
    assert _skips(_start(project), name) == []


def test_an_own_entry_still_needs_the_variables_of_its_own_headers(
    project: Path,
) -> None:
    _user_config({"databricks": _own("databricks")}, autoStart=["databricks"])
    assert _skips(_start(project), "databricks") == [StartupSkipReason.MISSING_AUTH]
    answers, connected = _gateway(project, "databricks")
    assert not connected and len(answers) == 4
    assert all(answer.missing_env_vars == ["MY_KEY"] for answer in answers)
    assert _check(project)["missing_keys"] == ["MY_KEY"]
