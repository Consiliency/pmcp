"""pmcp's catalog offers servers; their keys are needed only once one is used.

A remote entry names its credential in ``headers``. The shipped manifest may
hold any number of such entries, so nothing may report the key of one that the
operator has not configured, auto-started or provisioned as missing.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.cli_commands.secrets import run_secrets_check
from pmcp.client.manager import ClientManager
from pmcp.config.loader import load_configs, resolve_startup_configs
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools

NAMES = [f"hosted-{n}" for n in range(8)]
KEYS = [f"HOSTED_{n}_API_KEY" for n in range(8)]
NAME, KEY = NAMES[0], KEYS[0]


def _url(name: str) -> str:
    return f"https://{name}.example.com/mcp"


def _entry(name: str, key: str) -> dict[str, Any]:
    return {
        "description": name,
        "keywords": [name],
        "transport": "streamable-http",
        "url": _url(name),
        "headers": {"Authorization": f"Bearer ${{{key}}}"},
        "requires_api_key": True,
        "env_var": key,
        "declared_scopes": ["read"],
    }


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An empty project, and eight more shipped remote entries that need keys."""
    for key in (*KEYS, "LINEAR_API_KEY", "PMCP_LEGACY_MANIFEST_AUTOSTART"):
        monkeypatch.delenv(key, raising=False)
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    for name, key in zip(NAMES, KEYS):
        document["servers"][name] = _entry(name, key)
    shipped = tmp_path / "shipped.yaml"
    shipped.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", shipped)
    monkeypatch.delenv("PMCP_MANIFEST_PATH", raising=False)
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _user_config(**document: Any) -> None:
    (Path(os.environ["HOME"]) / ".mcp.json").write_text(json.dumps(document))


def _provisioned(*names: str) -> None:
    path = Path(os.environ["HOME"]) / ".config" / "pmcp" / "provisioned.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({name: None for name in names}))


def _check(project: Path) -> dict[str, Any]:
    return asyncio.run(run_secrets_check(argparse.Namespace(project=project)))


def test_the_entries_are_in_the_manifest(project: Path) -> None:
    servers = load_manifest(project_root=project).servers
    assert set(NAMES) <= set(servers) and servers["linear"].headers


def test_secrets_check_needs_no_key_of_an_unused_entry(project: Path) -> None:
    out = _check(project)
    assert out["ok"] is True
    assert out["required_keys"] == out["missing_keys"] == []
    assert out["required_by_server"] == {}
    # What the manifest says about them is still listed.
    assert set(NAMES) <= set(out["auth_metadata_by_server"])


def test_the_gateway_reports_no_unused_entry_as_missing(project: Path) -> None:
    async def scenario() -> tuple[Any, Any]:
        manager = ClientManager(project_root=project)
        tools = GatewayTools(
            client_manager=manager, policy_manager=PolicyManager(), project_root=project
        )
        await tools.refresh({})
        return await tools.health(), await tools.config_status()

    health, status = asyncio.run(scenario())
    rows = {row.name: row for row in health.servers}
    entries = {entry.name: entry for entry in status.entries}
    for name in (*NAMES, "linear"):
        for row in (rows[name], entries[name]):
            assert row.auth_state == "none", name
            assert not row.missing_env_vars and row.startup_skip_reason is None
            assert row.startup_policy == "lazy"


def test_startup_skips_no_unused_entry(project: Path) -> None:
    resolution = resolve_startup_configs(
        load_configs(project_root=project),
        manifest_servers=load_manifest(project_root=project).servers,
        project_root=project,
    )
    assert resolution.skipped == []


def _auto_start(_: pytest.MonkeyPatch) -> None:
    _user_config(mcpServers={}, autoStart=[NAME])


def _auto_start_and_disabled(_: pytest.MonkeyPatch) -> None:
    _user_config(mcpServers={}, autoStart=[NAME], disableAutoStart=[NAME])


def _was_provisioned(_: pytest.MonkeyPatch) -> None:
    _provisioned(NAME)


def _configured_as_the_manifest_has_it(_: pytest.MonkeyPatch) -> None:
    _user_config(mcpServers={NAME: {"type": "http", "url": _url(NAME)}})


def _configured_with_its_own_key(_: pytest.MonkeyPatch) -> None:
    headers = {"Authorization": "Bearer ${MY_OWN_KEY}"}
    _user_config(
        mcpServers={NAME: {"type": "http", "url": _url(NAME), "headers": headers}}
    )


def _configured_elsewhere(_: pytest.MonkeyPatch) -> None:
    _user_config(
        mcpServers={NAME: {"type": "http", "url": "https://other.example.com/mcp"}}
    )


def _configured_elsewhere_and_auto_started(_: pytest.MonkeyPatch) -> None:
    _user_config(
        mcpServers={NAME: {"type": "http", "url": "https://other.example.com/mcp"}},
        autoStart=[NAME],
    )


@pytest.mark.parametrize(
    ("use", "required"),
    [
        (_auto_start, [KEY]),
        (_auto_start_and_disabled, []),
        (_was_provisioned, [KEY]),
        (_configured_as_the_manifest_has_it, [KEY]),
        (_configured_with_its_own_key, ["MY_OWN_KEY"]),
        (_configured_elsewhere, []),
        # The gateway asks for the manifest's key by name before it auto-starts.
        (_configured_elsewhere_and_auto_started, [KEY]),
    ],
)
def test_secrets_check_needs_the_key_of_a_used_entry_only(
    project: Path, monkeypatch: pytest.MonkeyPatch, use: Any, required: list[str]
) -> None:
    use(monkeypatch)
    out = _check(project)
    assert out["required_keys"] == out["missing_keys"] == required
    assert out["required_by_server"] == ({NAME: required} if required else {})
    assert out["ok"] is (not required)
    if required:
        monkeypatch.setenv(required[0], "a-value")
        assert _check(project)["ok"] is True


@pytest.mark.parametrize(
    ("switch", "disabled", "required"),
    [(None, False, []), ("1", False, [KEY]), ("1", True, [])],
)
def test_a_legacy_auto_start_entry_counts_only_while_it_would_start(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    switch: str | None,
    disabled: bool,
    required: list[str],
) -> None:
    shipped = loader._SHIPPED_MANIFEST_PATH
    document = yaml.safe_load(shipped.read_text())
    document["servers"][NAME]["auto_start"] = True
    shipped.write_text(yaml.safe_dump(document))
    if switch:
        monkeypatch.setenv("PMCP_LEGACY_MANIFEST_AUTOSTART", switch)
    if disabled:
        _user_config(mcpServers={}, disableAutoStart=[NAME])
    assert _check(project)["required_keys"] == required


def test_an_entry_the_operator_added_in_an_overlay_always_counts(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    overlay = tmp_path / "overlay.yaml"
    overlay.write_text(yaml.safe_dump({"servers": {"mine": _entry("mine", "MY_KEY")}}))
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(overlay))
    assert _check(project)["missing_keys"] == ["MY_KEY"]
