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
from pathlib import Path
from typing import Any

import pytest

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
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig

KEYS = {
    "linear": "LINEAR_API_KEY",
    "stripe": "STRIPE_SECRET_KEY",
    "cloudflare": "CLOUDFLARE_API_TOKEN",
    "zapier": "ZAPIER_MCP_TOKEN",
    "databricks": "DATABRICKS_TOKEN",
}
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


# --- an entry without a command ----------------------------------------------


@pytest.mark.parametrize("only", PARTIAL)
@pytest.mark.parametrize("name", ["linear", "stripe", "cloudflare"])
def test_an_entry_without_a_command_gives_way_to_the_hosted_server(
    project: Path, caplog: pytest.LogCaptureFixture, name: str, only: str
) -> None:
    _user_config({name: PARTIAL[only]})
    with caplog.at_level(logging.DEBUG):
        assert load_configs(project_root=project) == []
    (warning,) = [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
    ]
    assert f"'{name}'" in warning and "now hosted" in warning
    assert '"command" and "args"' in warning
    assert SECRET not in caplog.text and "SOME_KEY" not in caplog.text

    (lazy,) = [c for c in _start(project).lazy_configs if c.name == name]
    assert lazy.source == "manifest"
    assert isinstance(lazy.config, RemoteMcpServerConfig)
    assert lazy.config.url == load_manifest().servers[name].url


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


def test_a_skipped_entry_hides_no_entry_of_another_config_file(project: Path) -> None:
    """As for every entry that is skipped at load: the next file's counts."""
    own = {"command": "npx", "args": ["-y", "@stripe/mcp"]}
    _user_config({"stripe": PARTIAL["env"]})
    custom = _write(project / "custom.json", {"stripe": own})
    (entry,) = load_configs(project_root=project, custom_config_path=custom)
    assert entry.source == "custom" and entry.config.command == "npx"  # type: ignore[union-attr]

    _user_config({"stripe": own})
    custom = _write(project / "custom.json", {"stripe": PARTIAL["env"]})
    (entry,) = load_configs(project_root=project, custom_config_path=custom)
    assert entry.source == "user" and entry.config.command == "npx"  # type: ignore[union-attr]


@pytest.mark.parametrize("disabled", [False, True])
def test_the_auto_start_lists_apply_to_the_hosted_server(
    project: Path, monkeypatch: pytest.MonkeyPatch, disabled: bool
) -> None:
    held = ["stripe"] if disabled else []
    _user_config(
        {"stripe": PARTIAL["env"]}, autoStart=["stripe"], disableAutoStart=held
    )
    # The entry's own env does not reach the hosted server: its key is missing.
    expected = [] if disabled else [StartupSkipReason.MISSING_AUTH]
    assert _skips(_start(project), "stripe") == expected

    monkeypatch.setenv("STRIPE_SECRET_KEY", "a-value")
    resolution = _start(project)
    assert ("stripe" in {c.name for c in resolution.eager_configs}) is not disabled
    assert ("stripe" in {c.name for c in resolution.lazy_configs}) is disabled


def test_the_policys_server_list_applies_to_the_hosted_server(project: Path) -> None:
    _user_config({"stripe": PARTIAL["env"]})
    resolution = _start(project, is_server_allowed=lambda name: name != "stripe")
    assert _skips(resolution, "stripe") == [StartupSkipReason.POLICY_DENIED]
    started = resolution.lazy_configs + resolution.eager_configs
    assert "stripe" not in {config.name for config in started}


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
