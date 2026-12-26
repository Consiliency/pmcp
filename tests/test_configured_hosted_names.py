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
}
PARTIAL_NAMES = ["linear", "stripe", "cloudflare"]
SECRET = "sentinel-value-636"
PARTIAL: dict[str, dict[str, Any]] = {
    "env": {"env": {"SOME_KEY": SECRET}},
    "args": {"args": [f"--key={SECRET}"]},
}
OWN_URL = "https://own.example.com/mcp"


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
    """The catalog's `stripe`, `linear` and `cloudflare` are this server."""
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


def _says_what_to_write(text: str) -> None:
    assert "command_required" in text and "has no command" in text, text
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
    monkeypatch.setenv(KEYS[name], "full-key-of-the-store")
    entry = {"env": {KEYS[name]: SECRET}} if only == "env" else PARTIAL["args"]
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
    assert "server 'stripe'" in warning and "has no effect" in warning
    assert SECRET not in caplog.text and "SOME_KEY" not in caplog.text

    caplog.clear()
    local = {"description": "d", "keywords": ["k"], "command": "npx", "args": ["x"]}
    overlay.write_text(yaml.safe_dump({**patch, "servers": {"stripe": local}}))
    server = load_manifest(project_root=project).servers["stripe"]
    assert server.extra_env == {"SOME_KEY": SECRET}
    assert not [m for m in caplog.messages if "'server_env' patch" in m]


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
