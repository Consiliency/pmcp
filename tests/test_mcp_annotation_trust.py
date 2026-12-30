"""R5: hints remain discovery metadata; authority belongs to operator definitions."""

import pytest

from pmcp.client.manager import ClientManager
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools


@pytest.mark.asyncio
async def test_default_filtering_preserved_low_unverified(tmp_path, monkeypatch):
    monkeypatch.delenv("PMCP_STRICT_TOOL_HINTS", raising=False)
    manager = ClientManager()
    manager._index_tools(
        "sample",
        [{"name": "read", "inputSchema": {}, "annotations": {"readOnlyHint": True}}],
    )
    monkeypatch.setattr(manager, "is_server_online", lambda name: True)
    gateway = GatewayTools(
        manager, PolicyManager(project_root=tmp_path), project_root=tmp_path
    )
    result = (
        await gateway.catalog_search({"filters": {"risk_max": "low"}})
    ).model_dump()
    assert len(result["results"]) == 1
    card = result["results"][0]
    assert card["risk_hint"] == "low"
    assert card["risk_hint_source"] == "server"
    assert card["risk_hint_trusted"] is False
    assert card["risk_hint_basis"] == "server"
    described = (await gateway.describe({"tool_id": "sample::read"})).model_dump()
    for key in (
        "risk_hint",
        "risk_hint_source",
        "risk_hint_trusted",
        "risk_hint_basis",
    ):
        assert described[key] == card[key]


def _cached_tool(**updates):
    from pmcp.manifest.refresher import _infer_risk
    from pmcp.types import PrebuiltToolInfo

    fields = dict(
        name="read",
        description="Read records",
        short_description="Read records",
        tags=[],
        risk_hint=_infer_risk("read", "Read records"),
        risk_hint_source="heuristic",
    )
    fields.update(updates)
    return PrebuiltToolInfo(**fields)


def _cache(tool):
    from pmcp.types import DescriptionsCache, GeneratedServerDescriptions

    return DescriptionsCache(
        generated_at="",
        gateway_version="test",
        servers={
            "sample": GeneratedServerDescriptions(
                package="sample",
                version="1",
                generated_at="",
                capability_summary="",
                tools=[tool],
            )
        },
    )


def _gateway(tmp_path, monkeypatch, *, cached=False, config=None, annotations=None):
    from pmcp.client.manager import ManagedClient

    manager = ClientManager()
    if config:
        manager.publish_config(config)
        if cached:
            manager.register_lazy_configs([config])
            # Describe's lazy connection attempt is a fake, never a real server.
            from unittest.mock import AsyncMock

            monkeypatch.setattr(
                manager, "ensure_connected", AsyncMock(return_value=False)
            )
        else:
            manager._clients["sample"] = ManagedClient(config=config)
    if not cached:
        manager._index_tools(
            "sample",
            [
                {
                    "name": "read",
                    "description": "Read records",
                    "inputSchema": {},
                    "annotations": annotations
                    if annotations is not None
                    else {"readOnlyHint": True},
                    "risk_hint_source": "operator",
                    "risk_hint_basis": "operator",
                    "risk_hint_trusted": True,
                }
            ],
        )
    monkeypatch.setattr(manager, "is_server_online", lambda name: not cached)
    gateway = GatewayTools(
        manager,
        PolicyManager(project_root=tmp_path),
        project_root=tmp_path,
        descriptions_cache=_cache(_cached_tool()) if cached else None,
    )
    return gateway, manager


async def _assert_cards(gateway, risk, source, trusted):
    found = (await gateway.catalog_search({"include_offline": True})).model_dump()[
        "results"
    ]
    assert len(found) == 1
    described = (await gateway.describe({"tool_id": "sample::read"})).model_dump()
    expected = {
        "risk_hint": risk,
        "risk_hint_source": source,
        "risk_hint_trusted": trusted,
        "risk_hint_basis": "operator"
        if trusted
        else ("server" if source == "server" else "heuristic"),
    }
    for card in (found[0], described):
        assert {key: card[key] for key in expected} == expected
    low = await gateway.catalog_search(
        {"include_offline": True, "filters": {"risk_max": "low"}}
    )
    assert bool(low.results) == (risk == "low")


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_strict_floors_live_and_cached_low(tmp_path, monkeypatch, cached):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    gateway, manager = _gateway(tmp_path, monkeypatch, cached=cached)
    await _assert_cards(gateway, "medium", "heuristic" if cached else "server", False)
    # Consumption never bakes the floor into either raw inference store.
    raw = (
        gateway._descriptions_cache.servers["sample"].tools[0]
        if cached
        else manager.get_tool("sample::read")
    )
    assert raw.risk_hint == "low"
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "0")
    await _assert_cards(gateway, "low", "heuristic" if cached else "server", False)


def _load_config(tmp_path, *, source="user", trusted=True, remote=False):
    import json
    from pmcp.config.loader import load_configs

    config_path = tmp_path / "operator.json"
    entry = (
        {"type": "http", "url": "https://example.invalid/mcp"}
        if remote
        else {"command": "fake-server"}
    )
    entry["trust_tool_hints"] = trusted
    config_path.write_text(json.dumps({"mcpServers": {"sample": entry}}))
    kwargs = (
        {"user_config_paths": [config_path]}
        if source == "user"
        else {"user_config_paths": [], "custom_config_path": config_path}
    )
    return load_configs(project_root=tmp_path, **kwargs)[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["user", "custom"])
@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("cached", [False, True])
async def test_operator_trust_restores_low_only_for_effective_definition(
    tmp_path, monkeypatch, source, remote, cached
):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    config = _load_config(tmp_path, source=source, remote=remote)
    assert config.trust_tool_hints is True
    assert "trust_tool_hints" not in config.model_dump()
    gateway, manager = _gateway(tmp_path, monkeypatch, cached=cached, config=config)
    await _assert_cards(gateway, "low", "heuristic" if cached else "server", True)
    # A config reload removing trust, even with identical transport, revokes it.
    from pmcp.tools.handlers import _refresh_config_unchanged

    replacement = _load_config(tmp_path, source=source, trusted=False, remote=remote)
    assert not _refresh_config_unchanged(config, replacement)
    assert manager._fingerprint(config) != manager._fingerprint(replacement)
    if cached:
        manager.register_lazy_configs([replacement])
    else:
        manager._clients["sample"].config = replacement
    await _assert_cards(gateway, "medium", "heuristic" if cached else "server", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("remote", [False, True])
async def test_project_shadow_cannot_inherit_operator_trust(
    tmp_path, monkeypatch, approve_project_file, remote
):
    import json
    from pmcp.config.loader import load_configs

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    original = _load_config(tmp_path, remote=remote)
    project = tmp_path / ".mcp.json"
    # Even identical definitions and explicit true cannot inherit user authority.
    project.write_text(
        json.dumps({"mcpServers": {"sample": original.config.model_dump()}})
    )
    approve_project_file(project)
    config = load_configs(
        project_root=tmp_path, user_config_paths=[tmp_path / "operator.json"]
    )[0]
    assert config.source == "project"
    assert config.trust_tool_hints is False
    assert original.config == config.config
    assert ClientManager._fingerprint(original) != ClientManager._fingerprint(config)
    gateway, _ = _gateway(tmp_path, monkeypatch, config=config)
    await _assert_cards(gateway, "medium", "server", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("provisioned", [False, True])
async def test_manifest_and_provisioning_cannot_supply_trust(
    tmp_path, monkeypatch, provisioned
):
    from pmcp.config.loader import resolve_startup_configs
    from pmcp.manifest.loader import load_manifest

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    manifest_path = tmp_path / "manifest.yaml"
    manifest_path.write_text(
        "servers:\n  sample:\n    command: fake-server\n"
        "    description: Read\n    keywords: []\n    install: {}\n    trust_tool_hints: true\n"
    )
    server = load_manifest(manifest_path).servers["sample"]
    resolution = resolve_startup_configs(
        [],
        {"sample": server},
        provisioned_server_names={"sample"} if provisioned else set(),
    )
    config = (resolution.eager_configs + resolution.lazy_configs)[0]
    assert not config.trust_tool_hints
    gateway, _ = _gateway(tmp_path, monkeypatch, cached=True, config=config)
    await _assert_cards(gateway, "medium", "heuristic", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["server", "heuristic", None])
async def test_provenance_cache_roundtrip_and_old_cache(tmp_path, monkeypatch, source):
    import yaml
    from pmcp.manifest.refresher import load_descriptions_cache, save_descriptions_cache

    path = tmp_path / "descriptions.yaml"
    save_descriptions_cache(_cache(_cached_tool(risk_hint_source=source)), path)
    data = yaml.safe_load(path.read_text())
    persisted = data["servers"]["sample"]["tools"][0]
    assert "risk_hint_trusted" not in persisted
    assert "risk_hint_basis" not in persisted
    if source is None:
        del persisted["risk_hint_source"]
        path.write_text(yaml.safe_dump(data))
    restored = load_descriptions_cache(path)
    assert restored.servers["sample"].tools[0].risk_hint_source == (source or "unknown")
    gateway, _ = _gateway(tmp_path, monkeypatch, cached=True)
    gateway._descriptions_cache = restored
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    await _assert_cards(gateway, "medium", source or "unknown", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("forged_source", ["server", "operator", {"operator": True}])
async def test_cached_operator_spoof_is_not_authority(
    tmp_path, monkeypatch, forged_source
):
    import yaml
    from pmcp.manifest.refresher import load_descriptions_cache

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    data = _cache(_cached_tool()).model_dump()
    data["servers"]["sample"]["tools"][0].update(
        risk_hint_source=forged_source,
        risk_hint_basis="operator",
        risk_hint_trusted=True,
    )
    path = tmp_path / "forged.yaml"
    path.write_text(yaml.safe_dump(data))
    gateway, _ = _gateway(tmp_path, monkeypatch, cached=True)
    gateway._descriptions_cache = load_descriptions_cache(path)
    await _assert_cards(
        gateway, "medium", "server" if forged_source == "server" else "unknown", False
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("trusted", [False, True])
@pytest.mark.parametrize("strict", ["0", "1"])
async def test_destructive_wins(tmp_path, monkeypatch, trusted, strict):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", strict)
    config = _load_config(tmp_path, trusted=trusted)
    gateway, _ = _gateway(
        tmp_path,
        monkeypatch,
        config=config,
        annotations={"readOnlyHint": True, "destructiveHint": True},
    )
    await _assert_cards(gateway, "high", "server", trusted)


@pytest.mark.parametrize("origin", ["dotenv", "pmcp"])
@pytest.mark.parametrize("value", ["1", "SECRET_SENTINEL"])
def test_strict_env_rejects_nonoperator_sources(monkeypatch, caplog, origin, value):
    from pmcp import env_store

    monkeypatch.setattr(env_store, "_STRICT_TOOL_HINTS_WARNED", False, raising=False)
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", value)
    record = (
        env_store.record_dotenv_keys
        if origin == "dotenv"
        else env_store.record_pmcp_introduced_keys
    )
    record({"PMCP_STRICT_TOOL_HINTS"})
    assert env_store.strict_tool_hints_enabled() is False
    assert env_store.strict_tool_hints_enabled() is False
    assert "Ignoring PMCP_STRICT_TOOL_HINTS from a nonoperator source" in caplog.text
    assert caplog.text.count("Ignoring PMCP_STRICT_TOOL_HINTS") == 1
    assert "SECRET_SENTINEL" not in caplog.text
    assert "PMCP_STRICT_TOOL_HINTS" in env_store.PROVENANCE_GATED_ENV_VARS


@pytest.mark.parametrize("value", ["true", "false", "", " 1", "SECRET_SENTINEL"])
def test_strict_env_invalid_operator_input_is_value_free(monkeypatch, value):
    from pmcp.env_store import strict_tool_hints_enabled

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", value)
    with pytest.raises(ValueError) as exc:
        strict_tool_hints_enabled()
    assert str(exc.value) == "PMCP_STRICT_TOOL_HINTS must be 0 or 1"


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
@pytest.mark.parametrize("strict", ["0", "1"])
@pytest.mark.parametrize("trusted", [False, True])
async def test_search_describe_agree(tmp_path, monkeypatch, cached, strict, trusted):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", strict)
    config = _load_config(tmp_path, trusted=trusted)
    # Unknown annotation keys and false hints use prose inference.
    gateway, _ = _gateway(
        tmp_path,
        monkeypatch,
        cached=cached,
        config=config,
        annotations={"readOnlyHint": False, "unknownHint": True},
    )
    risk = "medium" if strict == "1" and not trusted else "low"
    await _assert_cards(gateway, risk, "heuristic", trusted)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["user", "project"])
@pytest.mark.parametrize("strict", ["0", "1"])
async def test_trust_never_overrides_policy_denial(
    tmp_path, monkeypatch, scope, strict
):
    from pmcp.errors import GatewayException
    from pmcp.types import GatewayPolicy

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", strict)
    config = _load_config(tmp_path)
    gateway, _ = _gateway(tmp_path, monkeypatch, config=config)
    policy = GatewayPolicy()
    policy.tools.denylist = ["sample::*"]
    if scope == "user":
        gateway._policy_manager._policy = policy
    else:
        gateway._policy_manager._project_policy = policy
    assert not (await gateway.catalog_search({})).results
    with pytest.raises(GatewayException):
        await gateway.describe({"tool_id": "sample::read"})
    invoked = await gateway.invoke({"tool_id": "sample::read", "arguments": {}})
    assert invoked.ok is False
    assert invoked.auth_state == "policy_denied"


@pytest.mark.asyncio
@pytest.mark.parametrize("destructive", [None, False, True, "true", 1])
async def test_refresher_persists_raw_prose_inference(
    tmp_path, monkeypatch, destructive
):
    """Enter the real refresh path with fake SDK peers and no external process."""
    from contextlib import asynccontextmanager
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from pmcp.manifest.loader import ServerConfig
    from pmcp.manifest import refresher
    import mcp
    import mcp.client.stdio

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    session = SimpleNamespace(
        initialize=AsyncMock(),
        list_tools=AsyncMock(
            return_value=SimpleNamespace(
                tools=[
                    SimpleNamespace(
                        name="read",
                        description="Read records",
                        annotations=SimpleNamespace(destructiveHint=destructive),
                    )
                ]
            )
        ),
    )

    @asynccontextmanager
    async def fake_stdio(*args, **kwargs):
        yield (None, None)

    @asynccontextmanager
    async def fake_session(*args, **kwargs):
        yield session

    monkeypatch.setattr(mcp.client.stdio, "stdio_client", fake_stdio)
    monkeypatch.setattr(mcp, "ClientSession", fake_session)
    monkeypatch.setattr(
        refresher, "get_package_version", AsyncMock(return_value=("1.0.0", "npm"))
    )
    server = ServerConfig(
        name="sample",
        command="npx",
        args=["-y", "sample"],
        description="Read",
        keywords=[],
        install={},
    )
    result = await refresher.refresh_server(server, force=True)
    assert result is not None
    risk = "high" if destructive is True else "low"
    source = "server" if destructive is True else "heuristic"
    assert result.tools[0].risk_hint == risk
    assert result.tools[0].risk_hint_source == source
    path = tmp_path / "cache.yaml"
    refresher.save_descriptions_cache(_cache(result.tools[0]), path)
    gateway, _ = _gateway(tmp_path, monkeypatch, cached=True)
    gateway._descriptions_cache = refresher.load_descriptions_cache(path)
    await _assert_cards(
        gateway, "high" if destructive is True else "medium", source, False
    )
    described = await gateway.describe({"tool_id": "sample::read"})
    assert (
        "Offline cached summary; argument schema unavailable." in described.safety_notes
    )


@pytest.mark.parametrize("origin", ["user_store", "home_dotenv", "project_store"])
def test_strict_env_loaded_files_are_not_operator_exports(
    tmp_path, monkeypatch, caplog, origin
):
    from pathlib import Path
    from pmcp import env_store

    monkeypatch.delenv("PMCP_STRICT_TOOL_HINTS", raising=False)
    if origin == "user_store":
        path = Path.home() / ".config" / "pmcp" / "pmcp.env"
    elif origin == "home_dotenv":
        path = Path.home() / ".env"
    else:
        path = tmp_path / "project" / ".pmcp" / "pmcp.env"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("PMCP_STRICT_TOOL_HINTS=1\n")
    if origin == "home_dotenv":
        env_store.load_discovered_dotenv(path)
    elif origin == "user_store":
        env_store.load_store("user")
    else:
        env_store.load_store("project", project=tmp_path / "project")
    if origin != "project_store":
        assert env_store.env_origin("PMCP_STRICT_TOOL_HINTS") == origin
    assert not env_store.strict_tool_hints_enabled()


@pytest.mark.parametrize("remote", [False, True])
@pytest.mark.parametrize("invalid", ["true", 1, None])
def test_trust_setting_requires_an_explicit_boolean(remote, invalid):
    from pydantic import ValidationError
    from pmcp.types import LocalMcpServerConfig, RemoteMcpServerConfig

    config_type = RemoteMcpServerConfig if remote else LocalMcpServerConfig
    fields = (
        {"url": "https://example.invalid/mcp"} if remote else {"command": "fake-server"}
    )
    with pytest.raises(ValidationError):
        config_type(**fields, trust_tool_hints=invalid)


@pytest.mark.asyncio
async def test_gateway_refresh_revokes_connected_definition_trust(
    tmp_path, monkeypatch
):
    from tests.test_tools import MockClientManager, patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    old = _load_config(tmp_path)
    _, real_manager = _gateway(tmp_path, monkeypatch, config=old)
    manager = MockClientManager(real_manager.get_all_tools())
    manager.add_connected_server(old)
    gateway = GatewayTools(
        manager, PolicyManager(project_root=tmp_path), project_root=tmp_path
    )
    await _assert_cards(gateway, "low", "server", True)
    replacement = _load_config(tmp_path, trusted=False)
    patch_refresh_config_sources(monkeypatch, [replacement])
    monkeypatch.setattr(
        "pmcp.tools.handlers.load_enabled_auto_start", lambda **_: {"sample"}
    )
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})
    result = await gateway.refresh({"reason": "operator removed hint trust"})
    assert result.ok
    assert "disconnect_server:sample:True" in manager.events
    assert manager.connected_config_map["sample"].trust_tool_hints is False
    await _assert_cards(gateway, "medium", "server", False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario", ["refresh_failure", "refresh_drop", "restart_failure"]
)
@pytest.mark.parametrize("shadow", [False, True])
async def test_lifecycle_replacement_revokes_offline_trust(
    tmp_path, monkeypatch, approve_project_file, scenario, shadow
):
    """Real manager lifecycle; only the transport handshake is replaced."""
    import json
    from pmcp.client.manager import ManagedClient
    from pmcp.config.loader import load_configs
    from pmcp.types import ServerStatus, ServerStatusEnum
    from tests.test_tools import patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    old = _load_config(tmp_path)
    manager = ClientManager()
    manager.publish_config(old)

    async def connected(config, *args, **kwargs):
        managed = ManagedClient(config=config)
        managed.status = ServerStatus(
            name="sample", status=ServerStatusEnum.ONLINE, tool_count=1
        )
        manager._clients["sample"] = managed
        manager._servers["sample"] = managed.status
        manager._index_tools(
            "sample",
            [
                {
                    "name": "read",
                    "inputSchema": {},
                    "annotations": {"readOnlyHint": True},
                }
            ],
        )

    await connected(old)
    gateway = GatewayTools(
        manager,
        PolicyManager(project_root=tmp_path),
        project_root=tmp_path,
        descriptions_cache=_cache(_cached_tool()),
    )
    await _assert_cards(gateway, "low", "server", True)
    if shadow:
        project = tmp_path / ".mcp.json"
        project.write_text(
            json.dumps({"mcpServers": {"sample": old.config.model_dump()}})
        )
        approve_project_file(project)
        replacement = load_configs(
            project_root=tmp_path, user_config_paths=[tmp_path / "operator.json"]
        )[0]
        assert replacement.source == "project"
        assert replacement.config == old.config
    else:
        replacement = _load_config(tmp_path, trusted=False)
    assert not replacement.trust_tool_hints
    patch_refresh_config_sources(monkeypatch, [replacement])
    monkeypatch.setattr(
        "pmcp.tools.handlers.load_enabled_auto_start", lambda **_: {"sample"}
    )
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})

    async def failed(*args, **kwargs):
        raise ConnectionError("fake handshake failed")

    monkeypatch.setattr(
        manager,
        "_connect_with_retry",
        connected if scenario == "refresh_drop" else failed,
    )
    if scenario == "restart_failure":
        result = await gateway.restart_server({"server_name": "sample"})
    else:
        result = await gateway.refresh({})
    assert result.ok == (scenario == "refresh_drop")
    assert manager.published_configs()["sample"] == replacement
    if scenario == "refresh_drop":
        # A transport drop forgets the client and its indexes, not lazy configs.
        await _assert_cards(gateway, "medium", "server", False)
        manager._forget_client("sample")
    # Avoid another handshake from describe if a regression left a lazy config.
    from unittest.mock import AsyncMock

    monkeypatch.setattr(manager, "ensure_connected", AsyncMock(return_value=False))
    await _assert_cards(gateway, "medium", "heuristic", False)
    assert "sample" not in manager.lazy_configs()


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_published_definition_overrides_stale_discovery_config(
    tmp_path, monkeypatch, cached
):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    old = _load_config(tmp_path)
    gateway, manager = _gateway(tmp_path, monkeypatch, config=old, cached=cached)
    manager.publish_config(_load_config(tmp_path, trusted=False))
    await _assert_cards(gateway, "medium", "heuristic" if cached else "server", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True])
async def test_unserved_published_definition_cannot_grant_trust(
    tmp_path, monkeypatch, cached
):
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    old = _load_config(tmp_path)
    gateway, manager = _gateway(tmp_path, monkeypatch, config=old, cached=cached)
    await _assert_cards(gateway, "low", "heuristic" if cached else "server", True)
    replacement = old.model_copy(deep=True)
    replacement.config.command = "different-fake-server"
    manager.publish_config(replacement)
    await _assert_cards(gateway, "medium", "heuristic" if cached else "server", False)


def _connected_trust_gateway(tmp_path, config):
    """A real manager with an already-completed fake transport handshake."""
    from pmcp.client.manager import ManagedClient
    from pmcp.types import ServerStatus, ServerStatusEnum

    manager = ClientManager()
    manager.publish_config(config)
    managed = ManagedClient(config=config)
    managed.status = ServerStatus(
        name="sample", status=ServerStatusEnum.ONLINE, tool_count=1
    )
    manager._clients["sample"] = managed
    manager._servers["sample"] = managed.status
    manager._index_tools(
        "sample",
        [{"name": "read", "inputSchema": {}, "annotations": {"readOnlyHint": True}}],
    )
    gateway = GatewayTools(
        manager,
        PolicyManager(project_root=tmp_path),
        project_root=tmp_path,
        descriptions_cache=_cache(_cached_tool()),
    )
    return gateway, manager


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "action", ["delete_refresh", "missing_auth", "manager_refresh"]
)
async def test_withdrawn_definition_revokes_cached_trust(tmp_path, monkeypatch, action):
    from pmcp.config.loader import load_configs
    from tests.test_tools import patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    monkeypatch.delenv("SAMPLE_REMOTE_TOKEN", raising=False)
    old = _load_config(tmp_path, remote=True)
    old.config.headers = {"Authorization": "Bearer ${SAMPLE_REMOTE_TOKEN}"}
    gateway, manager = _connected_trust_gateway(tmp_path, old)
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})
    await _assert_cards(gateway, "low", "server", True)

    if action == "delete_refresh":
        (tmp_path / "operator.json").unlink()
        configs = load_configs(
            project_root=tmp_path, user_config_paths=[tmp_path / "operator.json"]
        )
        assert not configs
        patch_refresh_config_sources(monkeypatch, configs)
        assert (await gateway.refresh({})).ok
    elif action == "missing_auth":
        patch_refresh_config_sources(monkeypatch, [old])
        result = await gateway.restart_server({"server_name": "sample"})
        assert not result.ok
        assert result.auth_state == "missing_auth"
        assert result.missing_env_vars == ["SAMPLE_REMOTE_TOKEN"]
        assert "running instance was stopped" in result.message
    else:
        assert await manager.refresh([]) == []

    assert not manager.get_connected_configs()
    assert not manager.lazy_configs()
    # Header-name history remains sticky even though it grants no hint authority.
    assert gateway.remote_header_names() == ["SAMPLE_REMOTE_TOKEN"]
    await _assert_cards(gateway, "medium", "heuristic", False)
    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "0")
    await _assert_cards(gateway, "low", "heuristic", False)


@pytest.mark.asyncio
async def test_lazy_replacement_revokes_trust_after_failed_disconnect(
    tmp_path, monkeypatch
):
    from unittest.mock import ANY, AsyncMock
    from tests.test_tools import patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    old = _load_config(tmp_path)
    gateway, manager = _connected_trust_gateway(tmp_path, old)
    await _assert_cards(gateway, "low", "server", True)
    replacement = _load_config(tmp_path, trusted=False)
    patch_refresh_config_sources(monkeypatch, [replacement])
    monkeypatch.setattr(gateway, "_load_provisioned_registry", lambda: {})
    disconnect = AsyncMock(return_value=(False, 0, "forced disconnect failure"))
    monkeypatch.setattr(manager, "disconnect_server", disconnect)

    result = await gateway.refresh({})
    assert not result.ok
    assert any("forced disconnect failure" in error for error in result.errors)
    disconnect.assert_awaited_once_with(
        "sample", force=True, request=ANY, replacing=False
    )
    assert manager.is_server_online("sample")
    assert manager.get_connected_configs()["sample"] == old
    assert not manager.lazy_configs()
    assert manager.published_configs()["sample"] == replacement
    await _assert_cards(gateway, "medium", "server", False)


@pytest.mark.asyncio
@pytest.mark.parametrize("trusted", [False, True])
@pytest.mark.parametrize(
    "path", ["running", "lazy", "status_complete", "status_finalized"]
)
async def test_provision_cards_match_catalog(tmp_path, monkeypatch, trusted, path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from tests.test_tools import patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    config = _load_config(tmp_path, trusted=trusted)
    gateway, manager = _gateway(tmp_path, monkeypatch, config=config)
    patch_refresh_config_sources(monkeypatch, [config])
    if path.startswith("status"):
        job = SimpleNamespace(
            id="job",
            server_name="sample",
            status="complete",
            progress=100,
            error=None,
            output_lines=[],
            started_at=0,
        )
        monkeypatch.setattr(
            "pmcp.tools.handlers.get_job_manager",
            lambda: SimpleNamespace(get_job=lambda _: job),
        )
        monkeypatch.setattr(gateway, "refresh", AsyncMock())
        if path == "status_finalized":
            gateway._provision_finalized.add("job")
        result = await gateway.provision_status({"job_id": "job"})
    else:
        if path == "lazy":
            monkeypatch.setattr(manager, "is_server_online", lambda _: False)
            monkeypatch.setattr(
                manager, "ensure_connected", AsyncMock(return_value=True)
            )
        result = await gateway.provision({"server_name": "sample"})
    monkeypatch.setattr(manager, "is_server_online", lambda _: True)
    catalog = await gateway.catalog_search({})
    assert result.new_tools
    card = result.new_tools[0].model_dump()
    expected = catalog.results[0].model_dump()
    for field in (
        "risk_hint",
        "risk_hint_source",
        "risk_hint_trusted",
        "risk_hint_basis",
    ):
        assert card[field] == expected[field]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["remote", "adopt"])
async def test_manifest_provision_cards_match_catalog(tmp_path, monkeypatch, path):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from pmcp.manifest.loader import ServerConfig
    from tests.test_tools import patch_refresh_config_sources

    monkeypatch.setenv("PMCP_STRICT_TOOL_HINTS", "1")
    gateway, manager = _gateway(tmp_path, monkeypatch)
    patch_refresh_config_sources(monkeypatch, [])
    server = ServerConfig(
        name="sample",
        command="fake-server",
        args=[],
        description="Read",
        keywords=[],
        install={},
        url="https://example.invalid/mcp" if path == "remote" else None,
        transport="http" if path == "remote" else "local",
    )
    monkeypatch.setattr(
        gateway, "_read_manifest", lambda: SimpleNamespace(get_server=lambda _: server)
    )
    monkeypatch.setattr(gateway, "_register_provisioned_server", lambda *_: None)
    if path == "remote":
        monkeypatch.setattr(manager, "is_server_online", lambda _: False)
        monkeypatch.setattr(manager, "connect_all", AsyncMock(return_value=[]))
        result = await gateway.provision({"server_name": "sample"})
    else:
        job = SimpleNamespace(
            id="job",
            server_name="sample",
            status="server_ready",
            progress=90,
            error=None,
            output_lines=[],
            started_at=0,
            process=SimpleNamespace(returncode=None),
        )
        monkeypatch.setattr(
            "pmcp.tools.handlers.get_job_manager",
            lambda: SimpleNamespace(get_job=lambda _: job),
        )
        monkeypatch.setattr(manager, "adopt_process", AsyncMock())
        result = await gateway.provision_status({"job_id": "job"})
    monkeypatch.setattr(manager, "is_server_online", lambda _: True)
    catalog = await gateway.catalog_search({})
    assert result.new_tools
    card = result.new_tools[0].model_dump()
    expected = catalog.results[0].model_dump()
    for field in (
        "risk_hint",
        "risk_hint_source",
        "risk_hint_trusted",
        "risk_hint_basis",
    ):
        assert card[field] == expected[field]


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["connect_server", "connect_all"])
@pytest.mark.parametrize("change", ["none", "credential", "trust"])
async def test_eager_failure_preserves_recovery_unless_hint_authority_changed(
    tmp_path, monkeypatch, method, change
):
    """Hint revocation must not change unrelated failed-start recovery."""
    old = _load_config(tmp_path)
    replacement = _load_config(tmp_path, trusted=change != "trust")
    if change == "credential":
        replacement.config.env = {"API_KEY": "rotated-test-value"}
    manager = ClientManager()
    manager.register_lazy_configs([old])

    async def failed(*args, **kwargs):
        raise ConnectionError("fake handshake failed")

    monkeypatch.setattr(manager, "_connect_with_retry", failed)
    target = [replacement] if method == "connect_all" else replacement
    errors = await getattr(manager, method)(target)
    assert errors
    assert manager.published_configs()["sample"] == replacement
    assert manager.is_lazy_server("sample") == (change != "trust")
