"""v14 MODERN M2 (SL-0): the operator's modern downstream peer definition.

``test_operator_gate`` is the V0 family of ``plans/phase-plan-v14-MODERN.md``.
Every case drives the production entry: the effective loader, ``pmcp config
status`` and the authorized ``gateway.refresh`` (``GatewayTools.refresh``),
which rereads the effective configuration and delivers a change to the client
manager's ``on_modern_config_changed(previous, current)``. Only that consumer
is replaced, by a recorder; the callback is never called directly. Each case
pairs its refusals with a successful sibling in the same case.

Synthetic identities and ``.invalid``/loopback origins only; nothing connects.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest

from pmcp import cli
from pmcp.client.manager import ClientManager, ManagedClient
from pmcp.config.loader import load_configs, load_modern_peer_config
from pmcp.config.modern import MODERN_BASE_REVISION, ModernPeerConfig
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import (
    MODERN_CHANGE_NOT_APPLIED,
    MODERN_REFRESH_REENTRANT,
    GatewayTools,
)
from pmcp.types import (
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    ServerStatus,
    ServerStatusEnum,
)

ORIGIN = "https://peer.invalid"
ENDPOINT = f"{ORIGIN}/mcp"
SENTINEL = "modern-consumer-sentinel-5d41"


def _block(**updates: Any) -> dict[str, Any]:
    block: dict[str, Any] = {
        "origin": ORIGIN,
        "revision": MODERN_BASE_REVISION,
        "route_allowlist": ["tools/call"],
        "credential_ref": "PEER_TOKEN",
    }
    block.update(updates)
    return {key: value for key, value in block.items() if value is not _MISSING}


_MISSING = object()


def _peer(url: str = ENDPOINT, kind: str = "http", **modern: Any) -> dict[str, Any]:
    entry: dict[str, Any] = {"type": kind, "url": url}
    if kind == "local":
        entry = {"type": "local", "command": "fake-modern-peer"}
    entry["modern"] = _block(**modern)
    return entry


LEGACY = {"type": "http", "url": "https://legacy.invalid/mcp"}


@pytest.mark.parametrize("source", ["user", "custom"])
@pytest.mark.parametrize("claim", ["modern", "null", "legacy"])
def test_local_manifest_credential_lookup(tmp_path, monkeypatch, source, claim):
    from pmcp import env_store

    lookup = Mock(return_value="test-credential")
    monkeypatch.setattr(env_store, "credential_value_sourced", lookup)
    project = tmp_path / "project"
    project.mkdir()
    operator = tmp_path / "operator.json"
    entry = {"type": "local"}  # Inherit github's command as well as its args.
    if claim != "legacy":
        entry["modern"] = _block() if claim == "modern" else None
    operator.write_text(json.dumps({"mcpServers": {"github": entry}}))
    (config,) = load_configs(
        project_root=project,
        user_config_paths=[operator] if source == "user" else [],
        custom_config_path=operator if source == "custom" else tmp_path / "absent",
    )
    assert config.source == source
    assert config.config.command == "npx"
    key = "GITHUB_PERSONAL_ACCESS_TOKEN"
    if claim == "legacy":
        lookup.assert_called_once_with(key, root=project)
        assert config.config.env == {key: "test-credential"}
    else:
        lookup.assert_not_called()
        assert config.modern_refusal == (
            "ineligible_transport" if claim == "modern" else "malformed_definition"
        )
        assert key not in (config.config.env or {})


def test_local_refusal_skips_op_token_lookup(tmp_path, monkeypatch):
    from pmcp import secret_refs

    read_token = Mock()
    monkeypatch.setattr(secret_refs, "read_service_account_token", read_token)
    operator = tmp_path / "operator.json"
    entry = {
        **_peer(kind="local"),
        "resolve_secret_refs": True,
        "env": {"TOKEN": "op://vault/item/token"},
    }
    operator.write_text(json.dumps({"mcpServers": {"peer": entry}}))
    (config,) = load_configs(tmp_path, [], operator)
    assert config.modern_refusal == "ineligible_transport"
    read_token.assert_not_called()

    del entry["modern"]
    operator.write_text(json.dumps({"mcpServers": {"peer": entry}}))
    load_configs(tmp_path, [], operator)
    read_token.assert_called_once_with()


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("remote", "ineligible_transport"),
        ("sse", "ineligible_transport"),
        ("http", "bad_revision"),
        ("streamable-http", "second_peer"),
        ("http", None),
    ],
)
def test_remote_claim_loads_without_credential_lookups(
    tmp_path, monkeypatch, kind, reason
):
    from pmcp import env_store, secret_refs

    # Force overlay validation on this load. Even checking the key's type by
    # reading os.environ would consult a credential before admission.
    overlay = Path.home() / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir(exist_ok=True)
    overlay.write_text("servers:\n  peer:\n    env_var: OVERLAY_PEER_TOKEN\n")
    watched = {"OVERLAY_PEER_TOKEN", "HEADER_TOKEN", "PEER_TOKEN"}
    env_read = Mock()
    getitem = type(os.environ).__getitem__

    def observe(environ, key):
        if key in watched:
            env_read(key)
            return "test-credential"
        return getitem(environ, key)

    monkeypatch.setattr(type(os.environ), "__getitem__", observe)
    store_read = Mock()
    monkeypatch.setattr(env_store, "credential_value", store_read)
    monkeypatch.setattr(env_store, "credential_value_sourced", store_read)
    read_token = Mock()
    monkeypatch.setattr(secret_refs, "read_service_account_token", read_token)

    entry = _peer(kind=kind)
    if reason == "bad_revision":
        entry["modern"]["revision"] = "unsupported"
    entry["headers"] = {
        "Authorization": "Bearer ${HEADER_TOKEN}",
        "X-Ref": "op://v/i/f",
    }
    user = tmp_path / "user.json"
    user.write_text(json.dumps({"mcpServers": {"peer": entry}}))
    custom = tmp_path / "custom.json"
    if reason == "second_peer":
        custom.write_text(json.dumps({"mcpServers": {"other": _peer()}}))
    config = load_configs(tmp_path, [user], custom)[0]
    assert config.modern_refusal == reason
    assert (config.modern_definition is not None) == (reason is None)
    assert config.config.headers == entry["headers"]
    env_read.assert_not_called()
    store_read.assert_not_called()
    read_token.assert_not_called()


class _Recorder:
    """The replaced consumer: records each delivered (previous, current)."""

    def __init__(self) -> None:
        self.calls: list[tuple[ModernPeerConfig | None, ModernPeerConfig | None]] = []
        self.fail = False
        # When set, the next delivery parks until ``release`` is set.
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        # When set, the next delivery awaits it once (re-entry probes).
        self.nested: Any = None
        self.nested_result: Any = None

    async def __call__(
        self, previous: ModernPeerConfig | None, current: ModernPeerConfig | None
    ) -> None:
        self.calls.append((previous, current))
        if self.nested is not None:
            nested, self.nested = self.nested, None
            self.nested_result = await asyncio.wait_for(nested(), 5)
        if self.gate is not None:
            self.gate = None
            self.entered.set()
            await self.release.wait()
        if self.fail:
            raise RuntimeError(SENTINEL)


class _Env:
    """One operator config file, one project and one gateway on a real manager."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp_path = tmp_path
        self.monkeypatch = monkeypatch
        self.project = tmp_path / "project"
        self.project.mkdir()
        (self.project / ".git").mkdir()
        self.operator = tmp_path / "operator" / "pmcp.json"
        self.operator.parent.mkdir()
        self.write({})
        monkeypatch.setenv("PMCP_CONFIG", str(self.operator))
        self.manager = ClientManager()
        self.recorder = _Recorder()
        # V0: only the consumer is replaced.
        self.manager.on_modern_config_changed = self.recorder  # type: ignore[attr-defined]
        self.gateway = GatewayTools(
            client_manager=self.manager,
            policy_manager=PolicyManager(),
            project_root=self.project,
            custom_config_path=self.operator,
        )

    def write(self, servers: dict[str, Any], path: Path | None = None) -> None:
        (path or self.operator).write_text(json.dumps({"mcpServers": servers}))

    async def refresh(self, **arguments: Any) -> Any:
        return await self.gateway.refresh(arguments)

    def loaded(self) -> ModernPeerConfig | None:
        # The same sources refresh reads: user scope (the test HOME) and -c.
        return load_modern_peer_config(
            project_root=self.project, custom_config_path=self.operator
        )

    def user_file(self) -> Path:
        return Path(os.environ["HOME"]) / ".mcp.json"

    async def cli_status(
        self, capsys: pytest.CaptureFixture[str], *, flag: bool = False
    ) -> dict[str, Any]:
        """``pmcp config status --json``; the operator file through
        ``PMCP_CONFIG``, or with ``flag`` through ``-c`` alone."""
        capsys.readouterr()
        self.monkeypatch.chdir(self.tmp_path)
        argv = ["pmcp", "--project", str(self.project)]
        if flag:
            argv += ["-c", str(self.operator)]
            self.monkeypatch.delenv("PMCP_CONFIG")
        self.monkeypatch.setattr(sys, "argv", [*argv, "config", "status", "--json"])

        def run() -> None:
            # The CLI runs its own event loop: a thread of its own.
            try:
                cli.main()
            except SystemExit as exc:  # pragma: no cover - exits only on error
                assert not exc.code

        try:
            await asyncio.to_thread(run)
        finally:
            if flag:
                self.monkeypatch.setenv("PMCP_CONFIG", str(self.operator))
        out = capsys.readouterr().out
        return json.loads(out[out.index("{") :])

    async def assert_refused(
        self, capsys: pytest.CaptureFixture[str], reason: str
    ) -> None:
        """No definition is effective and nothing is delivered."""
        before = list(self.recorder.calls)
        output = await self.refresh()
        assert output.ok, output.errors
        assert self.recorder.calls == before
        assert self.gateway._modern_config is None
        assert self.loaded() is None
        status = await self.cli_status(capsys)
        assert "modern_peer" not in status
        assert reason in status["modern_peer_refused"]

    async def assert_enabled(
        self, previous: ModernPeerConfig | None
    ) -> ModernPeerConfig:
        """One accepted refresh delivers exactly (previous, current)."""
        before = len(self.recorder.calls)
        output = await self.refresh()
        assert output.ok, output.errors
        assert len(self.recorder.calls) == before + 1
        delivered_previous, current = self.recorder.calls[-1]
        assert delivered_previous == previous
        assert isinstance(current, ModernPeerConfig)
        assert self.loaded() == current
        assert self.gateway._modern_config == current
        return current


def _tree(*roots: Path) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.is_file():
                files[str(path)] = path.read_bytes()
    return files


# --- cases -----------------------------------------------------------------


async def _one_peer(env: _Env, capsys: pytest.CaptureFixture[str], **_: Any) -> None:
    env.write({"peer": _peer(), "legacy": LEGACY})
    current = await env.assert_enabled(None)
    assert dataclasses.astuple(current)[:4] == (
        ORIGIN,
        MODERN_BASE_REVISION,
        frozenset({"tools/call"}),
        "PEER_TOKEN",
    )
    assert current.definition_id.startswith("sha256:")
    assert (current.server_name, current.endpoint) == ("peer", ENDPOINT)
    with pytest.raises(dataclasses.FrozenInstanceError):
        current.origin = "https://other.invalid"  # type: ignore[misc]
    # Re-reading the same definition is the same value: nothing re-delivered.
    output = await env.refresh()
    assert output.ok and len(env.recorder.calls) == 1
    status = await env.cli_status(capsys)
    assert status["modern_peer"] == {
        "server": "peer",
        "origin": ORIGIN,
        "revision": MODERN_BASE_REVISION,
        "route_allowlist": ["tools/call"],
        "credential_ref": "PEER_TOKEN",
        "definition_id": current.definition_id,
    }
    assert "modern_peer_refused" not in status
    # `pmcp -c FILE config status` reads the same operator file.
    assert (await env.cli_status(capsys, flag=True))["modern_peer"] == status[
        "modern_peer"
    ]
    # definition_id covers the entry name and the endpoint as well.
    for servers in (
        {"renamed": _peer(), "legacy": LEGACY},
        {"peer": _peer(url=f"{ORIGIN}/other"), "legacy": LEGACY},
    ):
        env.write(servers)
        moved = await env.assert_enabled(env.gateway._modern_config)
        assert dataclasses.astuple(moved)[:4] == dataclasses.astuple(current)[:4]
        assert moved.definition_id != current.definition_id
    env.write({"peer": _peer(), "legacy": LEGACY})
    assert await env.assert_enabled(moved) == current
    # Neither the raw block nor an endpoint query reaches a repr.
    entry = load_configs(project_root=env.project, custom_config_path=env.operator)
    assert all("PEER_TOKEN" not in repr(config.config) for config in entry)
    env.write({"peer": _peer(url=f"{ENDPOINT}?token={SENTINEL}")})
    queried = await env.assert_enabled(current)
    assert SENTINEL in queried.endpoint and SENTINEL not in repr(queried)
    env.write({"peer": _peer(), "legacy": LEGACY})
    assert await env.assert_enabled(queried) == current
    # The legacy sibling carries no claim and no serialized trace of one.
    legacy = {
        config.name: config
        for config in load_configs(
            project_root=env.project,
            user_config_paths=[],
            custom_config_path=env.operator,
        )
    }
    assert legacy["legacy"].modern_definition is None
    assert legacy["legacy"].modern_refusal is None
    assert "modern" not in json.dumps(legacy["peer"].model_dump(mode="json"))

    # The credential binding is a variable name, never a value; and only
    # streamable HTTP entries may opt in (modern stdio stays disabled).
    for entry, reason in (
        (_peer(credential_ref="op://vault/item/token"), "bad_credential_ref"),
        (_peer(credential_ref="not-a-name"), "bad_credential_ref"),
        (_peer(credential_ref=""), "bad_credential_ref"),
        (_peer(extra="value"), "malformed_definition"),
        ({**_peer(), "modern": True}, "malformed_definition"),
        (_peer(kind="sse"), "ineligible_transport"),
        (_peer(kind="local"), "ineligible_transport"),
        ({"url": ENDPOINT, "modern": _block()}, "ineligible_transport"),
    ):
        env.write({"peer": entry, "legacy": LEGACY})
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls[-1] == (current, None)
        await env.assert_refused(capsys, reason)
        env.write({"peer": _peer(), "legacy": LEGACY})
        assert await env.assert_enabled(None) == current
    # Without a credential binding the definition is still valid.
    env.write({"peer": _peer(credential_ref=_MISSING)})
    unbound = await env.assert_enabled(current)
    assert unbound.credential_ref is None
    assert unbound.definition_id != current.definition_id


async def _second_peer(env: _Env, capsys: pytest.CaptureFixture[str], **_: Any) -> None:
    other = _peer(url="https://other.invalid/mcp", origin="https://other.invalid")
    env.write({"peer": _peer()})
    first = await env.assert_enabled(None)
    # A second opt-in refuses both atomically: the first is withdrawn.
    env.write({"peer": _peer(), "other": other})
    output = await env.refresh()
    assert output.ok
    assert env.recorder.calls[-1] == (first, None)
    await env.assert_refused(capsys, "second_peer")
    # An invalid second claim still refuses the valid one.
    env.write({"peer": _peer(), "other": {**other, "modern": {"revision": "x"}}})
    await env.assert_refused(capsys, "second_peer")
    assert env.recorder.calls[-1] == (first, None)
    # Across operator sources, too (user scope plus -c).
    user_file = env.tmp_path / "operator" / "user.json"
    env.write({"other": other}, user_file)
    env.write({"peer": _peer()})
    assert (
        load_modern_peer_config(
            project_root=env.project,
            user_config_paths=[user_file],
            custom_config_path=env.operator,
        )
        is None
    )
    # Withdrawing the second claim restores the first, same identity.
    assert await env.assert_enabled(None) == first


async def _default_off(
    env: _Env, capsys: pytest.CaptureFixture[str], home: Path, **_: Any
) -> None:
    env.write({"legacy": LEGACY})
    before = _tree(home, env.tmp_path)
    output = await env.refresh()
    assert output.ok and output.errors is None
    assert env.recorder.calls == []
    assert env.gateway._modern_config is None
    assert env.loaded() is None
    status = await env.cli_status(capsys)
    assert "modern_peer" not in status and "modern_peer_refused" not in status
    assert all(
        config.modern_definition is None
        for config in load_configs(
            project_root=env.project,
            user_config_paths=[],
            custom_config_path=env.operator,
        )
    )
    # Defaults write no state.
    assert _tree(home, env.tmp_path) == before
    # Positive control: an explicit opt-in is delivered, and writes no state
    # either.
    env.write({"legacy": LEGACY, "peer": _peer()})
    before = _tree(home, env.tmp_path)
    await env.assert_enabled(None)
    (await env.cli_status(capsys))
    assert _tree(home, env.tmp_path) == before


async def _shadow(
    env: _Env,
    capsys: pytest.CaptureFixture[str],
    approve_project_file: Callable[[Path], None],
    **_: Any,
) -> None:
    env.write({"peer": _peer()})
    current = await env.assert_enabled(None)
    # The project defines the same name -- even with an identical block.
    project_file = env.project / ".mcp.json"
    env.write({"peer": _peer()}, project_file)
    approve_project_file(project_file)
    shadowing = {
        c.name: c
        for c in load_configs(
            project_root=env.project,
            user_config_paths=[],
            custom_config_path=env.operator,
        )
    }["peer"]
    assert shadowing.source == "project"
    assert shadowing.modern_definition is None and shadowing.modern_refusal is None
    output = await env.refresh()
    assert output.ok
    assert env.recorder.calls[-1] == (current, None)
    assert env.gateway._modern_config is None and env.loaded() is None
    assert "modern_peer" not in (await env.cli_status(capsys))
    # A project-only definition cannot opt in either.
    env.write({}, env.operator)
    env.write({"own": _peer()}, project_file)
    approve_project_file(project_file)
    output = await env.refresh()
    assert output.ok and env.recorder.calls[-1] == (current, None)
    assert env.loaded() is None
    # Removing the shadow restores the operator's definition.
    project_file.unlink()
    env.write({"peer": _peer()})
    assert await env.assert_enabled(None) == current


async def _manifest(env: _Env, capsys: pytest.CaptureFixture[str], **_: Any) -> None:
    from pmcp.manifest.loader import load_manifest

    manifest_path = env.tmp_path / "manifest.yaml"
    manifest_path.write_text(
        "servers:\n  peer:\n    command: ''\n    args: []\n    description: Peer\n"
        "    keywords: []\n    install: {}\n    transport: http\n"
        f"    url: {ENDPOINT}\n"
        f"    modern:\n      origin: {ORIGIN}\n      revision: '{MODERN_BASE_REVISION}'\n"
        "      route_allowlist: [tools/call]\n"
    )
    manifest = load_manifest(manifest_path)
    assert "peer" in manifest.servers
    env.monkeypatch.setattr(env.gateway, "_read_manifest", lambda: manifest)
    # A manifest entry, and an operator entry inheriting from it, cannot opt in.
    for servers in ({}, {"peer": {"type": "http", "url": ENDPOINT}}):
        env.write(servers)
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls == []
        assert env.loaded() is None
        assert "modern_peer" not in (await env.cli_status(capsys))
    # Positive control: the same block in the operator's own entry.
    env.write({"peer": _peer()})
    await env.assert_enabled(None)


async def _peer_claim(env: _Env, capsys: pytest.CaptureFixture[str], **_: Any) -> None:
    env.write({"peer": {"type": "http", "url": ENDPOINT}})
    loaded = {
        c.name: c
        for c in load_configs(
            project_root=env.project,
            user_config_paths=[],
            custom_config_path=env.operator,
        )
    }["peer"]
    # The peer negotiated the modern revision and claims modern extensions,
    # and a peer-composed registration carries a forged definition.
    client = ManagedClient(config=loaded)
    client.status = ServerStatus(
        name="peer",
        status=ServerStatusEnum.ONLINE,
        tool_count=0,
        protocol_version=MODERN_BASE_REVISION,
        server_capabilities={"extensions": {"io.modelcontextprotocol/skills": {}}},
    )
    env.manager._clients["peer"] = client
    env.monkeypatch.setattr(env.manager, "is_server_online", lambda name: True)
    forged = ModernPeerConfig(
        origin="https://forged.invalid",
        revision=MODERN_BASE_REVISION,
        route_allowlist=frozenset({"tools/call"}),
        credential_ref=None,
        definition_id="sha256:" + "0" * 64,
        server_name="discovered",
        endpoint="https://forged.invalid/mcp",
    )
    env.manager.register_lazy_configs(
        [
            ResolvedServerConfig(
                name="discovered",
                source="manifest",
                config=RemoteMcpServerConfig(
                    type="http",
                    url="https://forged.invalid/mcp",
                    modern=_block(origin="https://forged.invalid"),
                ),
                modern_definition=forged,
            )
        ]
    )
    output = await env.refresh()
    assert output.ok
    assert env.recorder.calls == []
    assert env.gateway._modern_config is None and env.loaded() is None
    assert "modern_peer" not in (await env.cli_status(capsys))
    # A definition set on a loaded entry without the operator's own block
    # behind it: from a non-operator source, under another entry's name, or
    # coerced from a plain mapping. Each alone opts nothing in.
    real_read = env.gateway._read_configs
    forged_url = RemoteMcpServerConfig(type="http", url=forged.endpoint)
    for extra in (
        ResolvedServerConfig(
            name="discovered",
            source="manifest",
            config=forged_url,
            modern_definition=forged,
        ),
        ResolvedServerConfig(
            name="discovered",
            source="project",
            config=forged_url,
            modern_definition=forged,
        ),
        ResolvedServerConfig(
            name="renamed", source="user", config=forged_url, modern_definition=forged
        ),
        ResolvedServerConfig(
            name="discovered",
            source="user",
            config=forged_url,
            modern_definition=forged,
        ),
        ResolvedServerConfig.model_validate(
            {
                "name": "discovered",
                "source": "custom",
                "config": {"type": "http", "url": forged.endpoint},
                "modern_definition": dataclasses.asdict(forged),
            }
        ),
    ):
        env.monkeypatch.setattr(
            env.gateway, "_read_configs", lambda extra=extra: [*real_read(), extra]
        )
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls == []
        assert env.gateway._modern_config is None
    env.monkeypatch.setattr(env.gateway, "_read_configs", real_read)
    # Positive control: the operator's opt-in for that same peer.
    env.write({"peer": _peer()})
    current = await env.assert_enabled(None)
    assert current.origin == ORIGIN


async def _inbound_claim(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    env.write({"legacy": LEGACY})
    claims: list[dict[str, Any]] = [
        {"modern": _block()},
        {"reason": "enable modern", "modern_peer": _block(), "source": "custom"},
        {"_meta": {"io.modelcontextprotocol/clientCapabilities": {"modern": {}}}},
        {"force": True, "route_allowlist": ["tools/call"], "origin": ORIGIN},
    ]
    for claim in claims:
        output = await env.refresh(**claim)
        assert output.ok
        assert env.recorder.calls == []
        assert env.gateway._modern_config is None
    assert env.loaded() is None
    assert "modern_peer" not in (await env.cli_status(capsys))
    # Positive control: the operator's definition, under the same claims.
    env.write({"legacy": LEGACY, "peer": _peer()})
    output = await env.refresh(**claims[0])
    assert output.ok and len(env.recorder.calls) == 1
    assert env.recorder.calls[0][1] == env.loaded()


async def _bad_origin(env: _Env, capsys: pytest.CaptureFixture[str], **_: Any) -> None:
    refused = [
        _peer(origin="https://other.invalid"),
        _peer(origin=ENDPOINT),
        _peer(origin=f"{ORIGIN}/"),
        _peer(origin="HTTPS://PEER.INVALID"),
        _peer(origin=f"{ORIGIN}:443"),
        _peer(origin="https://user@peer.invalid"),
        _peer(origin=f"{ORIGIN}:8443"),
        _peer(origin=f" {ORIGIN}"),
        _peer(origin=f"{ORIGIN}?q=1"),
        _peer(origin=42),
        _peer(origin=_MISSING),
        _peer(url="ftp://peer.invalid/mcp", origin="ftp://peer.invalid"),
        _peer(url="http://peer.invalid/mcp", origin="http://peer.invalid"),
        _peer(url="https://user:pw@peer.invalid/mcp"),
        _peer(url="https://peer.invalid:notaport/mcp"),
        # Canonical spelling only: no backslash or fragment, LDH labels,
        # ports 1..65535 in plain decimal, compressed lowercase IPv6, no
        # placeholder characters.
        _peer(url="https://peer.invalid\\@other.invalid/mcp"),
        _peer(url="https://peer.invalid/mcp#frag"),
        _peer(origin=f"{ORIGIN}#"),
        _peer(url="https://peer..invalid/mcp", origin="https://peer..invalid"),
        _peer(url="https://peer.invalid./mcp", origin="https://peer.invalid."),
        _peer(url="https://-peer.invalid/mcp", origin="https://-peer.invalid"),
        _peer(url="https://peer_x.invalid/mcp", origin="https://peer_x.invalid"),
        _peer(url="https://${HOSTV}/mcp", origin="https://${hostv}"),
        _peer(url="https://${hostv}/mcp", origin="https://${hostv}"),
        _peer(url="https://peer.invalid:0/mcp", origin="https://peer.invalid:0"),
        _peer(
            url="https://peer.invalid:65536/mcp", origin="https://peer.invalid:65536"
        ),
        _peer(
            url="https://peer.invalid:08443/mcp", origin="https://peer.invalid:08443"
        ),
        _peer(url="https://peer.invalid:/mcp", origin="https://peer.invalid"),
        _peer(url="https://010.0.0.1/mcp", origin="https://010.0.0.1"),
        _peer(
            url="http://[0:0:0:0:0:0:0:1]:8765/mcp",
            origin="http://[0:0:0:0:0:0:0:1]:8765",
        ),
        _peer(url="https://[2001:DB8::1]/mcp", origin="https://[2001:DB8::1]"),
        _peer(url="http://[::ffff:127.0.0.1]/mcp", origin="http://[::ffff:127.0.0.1]"),
        _peer(url="http://[::1%25lo]/mcp", origin="http://[::1%25lo]"),
        # An oversize port is a refusal, never a parser exception.
        _peer(url=f"https://peer.invalid:{'9' * 5000}/mcp"),
        _peer(origin=f"{ORIGIN}:{'9' * 5000}"),
        _peer(url="https://peer.invalid:000443/mcp"),
    ]
    for entry in refused:
        env.write({"peer": entry})
        reason = (
            "malformed_definition" if "origin" not in entry["modern"] else "bad_origin"
        )
        await env.assert_refused(capsys, reason)
    assert env.recorder.calls == []
    # Positive controls: exact https origin, explicit non-default port, and
    # plain http only on loopback.
    previous = None
    for url, origin in (
        (ENDPOINT, ORIGIN),
        ("https://peer.invalid:443/mcp", ORIGIN),
        ("https://peer.invalid:8443/mcp", "https://peer.invalid:8443"),
        ("https://[2001:db8::1]/mcp", "https://[2001:db8::1]"),
        ("http://127.0.0.1:8765/mcp", "http://127.0.0.1:8765"),
        ("http://[::1]:8765/mcp", "http://[::1]:8765"),
    ):
        env.write({"peer": _peer(url=url, origin=origin)})
        current = await env.assert_enabled(previous)
        assert (current.origin, current.endpoint) == (origin, url)
        previous = current


async def _bad_revision(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    for revision in ("2025-11-25", "2026-07-29", "", " 2026-07-28", None, 20260728):
        env.write({"peer": _peer(revision=revision)})
        await env.assert_refused(capsys, "bad_revision")
    env.write({"peer": _peer(revision=_MISSING)})
    await env.assert_refused(capsys, "malformed_definition")
    assert env.recorder.calls == []
    env.write({"peer": _peer(revision=MODERN_BASE_REVISION)})
    current = await env.assert_enabled(None)
    assert current.revision == "2026-07-28"


async def _route_allowlist(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    for routes in (
        [],
        ["tools/list"],
        ["tools/call", "tools/call"],
        "tools/call",
        [1],
        ["TOOLS/CALL"],
        ["tools/call", "subscriptions/listen"],
        ["tasks/get"],
        None,
    ):
        env.write({"peer": _peer(route_allowlist=routes)})
        await env.assert_refused(capsys, "bad_route_allowlist")
    env.write({"peer": _peer(route_allowlist=_MISSING)})
    await env.assert_refused(capsys, "malformed_definition")
    assert env.recorder.calls == []
    every = ["tools/call", "resources/read", "prompts/get"]
    env.write({"peer": _peer(route_allowlist=every)})
    wide = await env.assert_enabled(None)
    assert wide.route_allowlist == frozenset(every)
    # Narrowing is a new definition, delivered as (wide, narrow).
    env.write({"peer": _peer(route_allowlist=["prompts/get"])})
    narrow = await env.assert_enabled(wide)
    assert narrow.route_allowlist == frozenset({"prompts/get"})
    assert narrow.definition_id != wide.definition_id
    assert (await env.cli_status(capsys))["modern_peer"]["route_allowlist"] == [
        "prompts/get"
    ]


async def _removed_hook(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    env.write({"peer": _peer(), "legacy": LEGACY})
    current = await env.assert_enabled(None)
    # Removal while work is pending: an unforced refresh is refused and
    # delivers nothing; the forced one is accepted and delivers None.
    env.write({"peer": {"type": "http", "url": ENDPOINT}, "legacy": LEGACY})
    pending: list[object] = [object()]
    env.monkeypatch.setattr(env.manager, "get_pending_requests", lambda: list(pending))

    def cancel_all() -> int:
        cancelled = len(pending)
        pending.clear()
        return cancelled

    env.monkeypatch.setattr(env.manager, "cancel_all_pending_requests", cancel_all)
    refused = await env.refresh()
    assert not refused.ok and refused.pending_requests_refused == 1
    assert env.recorder.calls == [(None, current)]
    assert env.gateway._modern_config == current
    forced = await env.refresh(force=True)
    assert forced.ok and forced.pending_requests_cancelled == 1
    assert env.recorder.calls[-1] == (current, None)
    assert env.gateway._modern_config is None
    # Removing the whole entry delivers the disabled value too.
    env.write({"peer": _peer(), "legacy": LEGACY})
    assert await env.assert_enabled(None) == current
    env.write({"legacy": LEGACY})
    output = await env.refresh()
    assert output.ok and env.recorder.calls[-1] == (current, None)
    # A consumer failure is a fixed error, keeps the last delivered value and
    # is delivered again by the next accepted refresh.
    env.write({"peer": _peer(), "legacy": LEGACY})
    assert await env.assert_enabled(None) == current
    env.write({"legacy": LEGACY})
    env.recorder.fail = True
    failed = await env.refresh()
    assert not failed.ok and failed.errors == [MODERN_CHANGE_NOT_APPLIED]
    assert SENTINEL not in json.dumps(failed.model_dump(mode="json"))
    assert env.gateway._modern_config == current
    env.recorder.fail = False
    output = await env.refresh()
    assert output.ok
    assert env.recorder.calls[-2:] == [(current, None), (current, None)]
    assert env.gateway._modern_config is None


async def _malformed_second_claim(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    """Every operator ``modern`` key is a claim, whatever happens to its entry."""
    env.write({"peer": {**LEGACY, "modern": None}})
    await env.assert_refused(capsys, "malformed_definition")
    env.write({"peer": _peer()})
    first = await env.assert_enabled(None)
    other = "https://other.invalid/mcp"
    seconds: list[dict[str, Any]] = [
        {"other": {"type": "http", "url": other, "modern": None}},
        {"other": {"type": "http", "modern": _block()}},
        {"other": {"type": "typo", "url": other, "modern": _block()}},
        {"other": {"command": "fake", "modern": None}},
        {"other": {"type": "http", "url": other, "headers": 5, "modern": None}},
    ]
    for second in seconds:
        for same_file in (True, False):
            if same_file:
                env.write({"peer": _peer(), **second})
            else:
                env.write(second, env.user_file())
            output = await env.refresh()
            assert output.ok
            assert env.recorder.calls[-1] == (first, None)
            assert env.gateway._modern_config is None and env.loaded() is None
            assert "modern_peer" not in (await env.cli_status(capsys))
            env.write({}, env.user_file())
            env.write({"peer": _peer()})
            assert await env.assert_enabled(None) == first


async def _pruned_second_claim(
    env: _Env,
    capsys: pytest.CaptureFixture[str],
    approve_project_file: Callable[[Path], None],
    **_: Any,
) -> None:
    """Shadowing, self-reference and reserved-name pruning remove an opt-in;
    they never cure a second claim."""
    b = _peer(url="https://other.invalid/mcp", origin="https://other.invalid")
    env.write({"b": b})
    first = await env.assert_enabled(None)
    project_file = env.project / ".mcp.json"
    for name in ("a", "mcp-gateway", "pmcp"):
        if name == "a":
            env.write({"a": LEGACY}, project_file)
            approve_project_file(project_file)
        if name == "pmcp":
            env.monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "1")
            env.monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY_SHA256", "0" * 64)
        env.write({name: _peer(), "b": b})
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls[-1] == (first, None)
        await env.assert_refused(capsys, "second_peer")
        project_file.unlink(missing_ok=True)
        env.monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
        env.monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY_SHA256", raising=False)
        env.write({"b": b})
        assert await env.assert_enabled(None) == first


async def _refresh_race(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    """A refresh that reads while another is inside the consumer still ends on
    the newest read."""
    env.write({"peer": _peer()})
    env.recorder.gate = asyncio.Event()
    first = asyncio.create_task(env.refresh())
    await asyncio.wait_for(env.recorder.entered.wait(), 10)
    env.write({})
    second = asyncio.create_task(env.refresh())
    for _ in range(50):
        await asyncio.sleep(0)
    env.recorder.release.set()
    outputs = await asyncio.wait_for(asyncio.gather(first, second), 10)
    assert all(output.ok for output in outputs)
    enabled = env.recorder.calls[0][1]
    assert isinstance(enabled, ModernPeerConfig)
    assert env.recorder.calls == [(None, enabled), (enabled, None)]
    assert env.gateway._modern_config is None and env.loaded() is None
    assert "modern_peer" not in (await env.cli_status(capsys))
    # An older read that reaches delivery after a newer one is stale: refresh
    # A reads the opt-in, then waits in forced task cancellation while
    # refresh B reads the removal and delivers; A must not deliver after it.
    env.write({"peer": _peer()})
    release = asyncio.Event()
    active: list[object] = [object()]
    env.monkeypatch.setattr(env.manager, "get_active_tasks", lambda: list(active))

    async def cancel_active_tasks() -> tuple[int, list[str]]:
        active.clear()
        await release.wait()
        return 1, []

    env.monkeypatch.setattr(env.manager, "cancel_active_tasks", cancel_active_tasks)
    older = asyncio.create_task(env.refresh(force=True))
    for _ in range(50):
        await asyncio.sleep(0)
    env.write({})
    newer = await env.refresh()
    assert newer.ok
    release.set()
    assert (await asyncio.wait_for(older, 10)).ok
    assert env.recorder.calls == [(None, enabled), (enabled, None)]
    assert env.gateway._modern_config is None and env.loaded() is None
    # Positive control: sequential refreshes.
    env.write({"peer": _peer()})
    assert await env.assert_enabled(None) == enabled


async def _malformed_source(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    """An operator file that cannot be read or parsed, or holds a duplicate
    object key at any depth, is a malformed claim: fail closed."""
    other = _peer(url="https://other.invalid/mcp", origin="https://other.invalid")
    second_files: list[bytes] = [
        # A duplicate server key: modern B, then a legacy entry under "b".
        b'{"mcpServers": {"b": %s, "b": %s}}'
        % (json.dumps(other).encode(), json.dumps(LEGACY).encode()),
        # A duplicate root key: the claim, then an empty server map.
        b'{"mcpServers": {"b": %s}, "mcpServers": {}}' % json.dumps(other).encode(),
        # A duplicate key deep inside an entry.
        b'{"mcpServers": {"b": {"type": "http", "url": "https://legacy.invalid/mcp",'
        b' "headers": {"X": "1", "X": "2"}}}}',
        # Truncated JSON, a non-object root, and a file that fails validation.
        b'{"mcpServers": {"b": ',
        b"[]",
        b'{"mcpServers": {"b": {"type": "http", "url": "https://x.invalid/mcp",'
        b' "headers": 5}}}',
    ]
    env.write({"peer": _peer()})
    first = await env.assert_enabled(None)
    user_file = env.user_file()
    for content in second_files:
        user_file.write_bytes(content)
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls[-1] == (first, None)
        await env.assert_refused(capsys, "second_peer")
        user_file.unlink()
        assert await env.assert_enabled(None) == first
    # An unreadable file (here a directory) is a malformed claim too.
    user_file.mkdir()
    output = await env.refresh()
    assert output.ok and env.recorder.calls[-1] == (first, None)
    assert env.loaded() is None
    user_file.rmdir()
    assert await env.assert_enabled(None) == first
    # A file whose parent directory cannot be searched cannot be inspected:
    # also a malformed claim, never "absent". (Root bypasses the mode bits.)
    if hasattr(os, "geteuid") and os.geteuid() != 0:
        user_file.write_bytes(json.dumps({"mcpServers": {"b": LEGACY}}).encode())
        parent = user_file.parent
        mode = parent.stat().st_mode
        parent.chmod(0)
        try:
            output = await env.refresh()
            assert output.ok and env.recorder.calls[-1] == (first, None)
            assert env.loaded() is None
        finally:
            parent.chmod(mode)
        user_file.unlink()
        assert await env.assert_enabled(None) == first
    # The peer's own file turning malformed withdraws it: the previous value
    # is not kept.
    oversize_port = _peer(url=f"https://peer.invalid:{'9' * 5000}/mcp")
    for content, reason in (
        # Truncated: nothing of the file loads.
        (b'{"mcpServers": {"peer": %s' % json.dumps(_peer()).encode(), None),
        # A duplicate key elsewhere in the peer's own file.
        (
            b'{"mcpServers": {"peer": %s, "x": 1, "x": 2}}'
            % json.dumps(_peer()).encode(),
            "malformed_definition",
        ),
        (json.dumps({"mcpServers": {"peer": oversize_port}}).encode(), "bad_origin"),
    ):
        env.operator.write_bytes(content)
        output = await env.refresh()
        assert output.ok
        assert env.recorder.calls[-1] == (first, None)
        assert env.gateway._modern_config is None and env.loaded() is None
        status = await env.cli_status(capsys)
        assert "modern_peer" not in status
        assert status.get("modern_peer_refused", [None]) == [reason]
        env.write({"peer": _peer()})
        assert await env.assert_enabled(None) == first


async def _reentrant_refresh(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    """A refresh entered from inside the consumer is refused at once, with a
    fixed error; it never waits on the delivery that is running it."""
    env.write({"peer": _peer()})

    async def nested() -> Any:
        env.write({})
        return await env.gateway.refresh({})

    env.recorder.nested = nested
    output = await env.refresh()
    assert output.ok
    enabled = env.recorder.calls[-1][1]
    assert isinstance(enabled, ModernPeerConfig)
    nested_output = env.recorder.nested_result
    assert not nested_output.ok
    assert nested_output.errors == [MODERN_REFRESH_REENTRANT]
    assert env.recorder.calls == [(None, enabled)]
    assert env.gateway._modern_config == enabled
    # Positive control: the same removal through an ordinary refresh.
    output = await env.refresh()
    assert output.ok and env.recorder.calls[-1] == (enabled, None)
    assert "modern_peer" not in (await env.cli_status(capsys))


async def _self_reference(
    env: _Env, capsys: pytest.CaptureFixture[str], **_: Any
) -> None:
    """The loader result judges the same self-reference-filtered set as
    gateway.refresh and config status."""
    env.write({"mcp-gateway": _peer()})
    output = await env.refresh()
    assert output.ok and env.recorder.calls == []
    assert env.loaded() is None
    assert "modern_peer" not in (await env.cli_status(capsys))
    env.write({"peer": _peer()})
    await env.assert_enabled(None)


_CASES = {
    "one_peer": _one_peer,
    "second_peer": _second_peer,
    "default_off": _default_off,
    "shadow": _shadow,
    "manifest": _manifest,
    "peer_claim": _peer_claim,
    "inbound_claim": _inbound_claim,
    "bad_origin": _bad_origin,
    "bad_revision": _bad_revision,
    "route_allowlist": _route_allowlist,
    "removed_hook": _removed_hook,
    # r1 panel additions.
    "malformed_second_claim": _malformed_second_claim,
    "pruned_second_claim": _pruned_second_claim,
    "refresh_race": _refresh_race,
    # r2 panel additions.
    "malformed_source": _malformed_source,
    "reentrant_refresh": _reentrant_refresh,
    "self_reference": _self_reference,
}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", list(_CASES), ids=list(_CASES))
async def test_operator_gate(
    case: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    approve_project_file: Callable[[Path], None],
) -> None:
    env = _Env(tmp_path, monkeypatch)
    await _CASES[case](
        env,
        capsys,
        home=Path(os.environ["HOME"]),
        approve_project_file=approve_project_file,
    )
