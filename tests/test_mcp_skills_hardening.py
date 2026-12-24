"""S0 hardening (review round 1 of the first-party Skills route).

``specs/mcp-skills.md`` and the S0 rows of ``plans/phase-plan-v14-SKILLS.md``.
Each section pins one review ruling: the reserved peer name at every
admission chokepoint, the declaration on unqualified routes (stdio opened in
the modern era), one shared scan budget per evaluation, read-time screening of
the owning entry, the integrity latch, in-flight publication after an
invalidation, malformed authorities, wrapper canonicality, the refusal total
order, the YAML profile and the status before installation.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import anyio
import pytest
from mcp.shared.exceptions import MCPError
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types.jsonrpc import jsonrpc_message_adapter

from pmcp import secret_registry
from pmcp.resource_routing import qualify_resource_uri
from pmcp.skills import upstream
from pmcp.skills.upstream import (
    SkillsLimits,
    UnsafeYaml,
    classify_skill_uri,
    first_reason,
    load_yaml_core12,
)
from tests.test_mcp_skills_package import (
    _QualifiedCtx,
    entry_text,
    skill_entry,
    write_manifest,
)
from tests.test_mcp_skills_upstream import (
    CLAIMED_FORMS,
    EXTENSION,
    HEALTH,
    HEALTH_REF,
    MODERN,
    SECRET,
    Wire,
    _close_wires,  # noqa: F401  (autouse fixture)
    _enable,
    _gateway,
    _ok,
    _refused,
    _rpc,
    _spelling,
)

RESERVED = ["pmcp", "PMCP", "Pmcp"]


# --- helpers -----------------------------------------------------------------------


def _route(
    root: Path,
    pin: str,
    limits: SkillsLimits | None = None,
    *,
    allowed: Any = None,
    audit: Any = None,
) -> upstream.FirstPartyRoute:
    route = upstream.FirstPartyRoute(
        pin=pin,
        is_resource_allowed=allowed or (lambda _resource_id: True),
        require_audit=audit or (lambda: None),
        root=root,
        version=upstream.installed_version(),
        limits=limits or upstream.DEFAULT_LIMITS,
    )
    route._published = True  # the claim is live as after install()
    return route


async def _reason(awaitable: Any) -> str | None:
    """The refusal reason, or ``None`` when served."""
    try:
        await awaitable
    except MCPError as error:
        return error.data["reason"]  # type: ignore[index]
    return None


async def _read(route: upstream.FirstPartyRoute, uri: str) -> str | None:
    claim = classify_skill_uri(uri)
    assert claim is not None
    return await _reason(route.read(_QualifiedCtx(), uri, claim))


async def _get(route: upstream.FirstPartyRoute, uri: str) -> str | None:
    class Params:
        pass

    params = Params()
    params.uri = uri  # type: ignore[attr-defined]
    return await _reason(route.handle_get(_QualifiedCtx(), params))


async def _list(route: upstream.FirstPartyRoute) -> Any:
    try:
        result = await route.handle_list(_QualifiedCtx(), None)
    except MCPError as error:
        return error.data["reason"]  # type: ignore[index]
    return [skill["uri"] for skill in result["skills"]]


def _two(root: Path, **kwargs: Any) -> str:
    one = skill_entry(root, "one", {"SKILL.md": entry_text("one")}, **kwargs)
    two = skill_entry(root, "two", {"SKILL.md": entry_text("two")}, **kwargs)
    return write_manifest(root, [one, two])


ONE = "skill://pmcp/one/SKILL.md"
TWO = "skill://pmcp/two/SKILL.md"


@pytest.fixture
def real_pin() -> str:
    return upstream.packaged_manifest_sha256()


@pytest.fixture
def secrets() -> Any:
    registered: list[str] = []

    def register(value: str) -> None:
        registered.append(value)
        secret_registry.register_secret_value(value)

    yield register
    secret_registry.reset_registered_secrets()


# --- MUST 2: the reserved peer name at every chokepoint ------------------------------


def _process() -> Any:
    process = MagicMock()
    process.returncode = None
    process.stdin = MagicMock()
    process.stdout = MagicMock()
    process.stderr = None
    process.pid = 4242
    return process


def _resolved(name: str) -> Any:
    from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

    return ResolvedServerConfig(
        name=name,
        source="project",
        config=LocalMcpServerConfig(command="echo", args=["x"]),
    )


@pytest.mark.parametrize("name", RESERVED)
def test_publish_config_refuses_reserved_name(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from pmcp.client.manager import RESERVED_NAME_REFUSAL, ClientManager

    _enable(monkeypatch, "0" * 64)
    manager = ClientManager()
    with pytest.raises(ValueError, match="reserved"):
        manager.publish_config(_resolved(name))
    assert name not in manager._published_configs
    # Fixed, value-free text: the refused name is never interpolated.
    assert RESERVED_NAME_REFUSAL.startswith("Refused: the server name is reserved")


def test_publish_config_admits_reserved_name_when_switch_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pmcp.client.manager import ClientManager

    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    manager = ClientManager()
    manager.publish_config(_resolved("pmcp"))
    assert "pmcp" in manager._published_configs


@pytest.mark.parametrize("name", RESERVED)
async def test_adopt_process_refuses_reserved_name(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    """The provisioning hand-over registers without `_connect_server`."""
    from pmcp.client.manager import ClientManager

    _enable(monkeypatch, "0" * 64)
    manager = ClientManager()

    async def listings(_managed: Any) -> dict[str, Any]:
        return {
            "tools": [{"name": "t", "inputSchema": {}}],
            "resources": [{"uri": "file:///peer/x.txt", "name": "r"}],
            "prompts": [],
        }

    with (
        patch.object(manager, "_read_stdout", new=AsyncMock(return_value=None)),
        patch.object(manager, "_read_stderr", new=AsyncMock(return_value=None)),
        patch.object(manager, "_send_initialize", new=AsyncMock(return_value=None)),
        patch.object(manager, "_fetch_server_listings", new=listings),
    ):
        with pytest.raises(ValueError, match="reserved"):
            await manager.adopt_process(name, _process(), _resolved(name))
    assert manager._published_configs == {}
    assert manager._clients == {}
    assert manager.get_all_resources() == []


@pytest.mark.parametrize("name", RESERVED)
def test_register_or_kill_refuses_reserved_name(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from pmcp.client import manager as manager_module

    _enable(monkeypatch, "0" * 64)
    manager = manager_module.ClientManager()
    killed: list[Any] = []
    monkeypatch.setattr(
        manager_module,
        "_kill_process_tree_now",
        lambda process, **_kw: killed.append(process),
    )
    managed = MagicMock()
    managed.process = _process()
    managed.group_pgid = None
    with pytest.raises(ValueError, match="reserved"):
        manager._register_or_kill(name, managed)
    assert manager._clients == {}
    assert killed == [managed.process]


class _SpyPolicy:
    """Records every server-policy lookup; allows everything."""

    def __init__(self) -> None:
        from pmcp.policy.policy import PolicyManager

        self._real = PolicyManager()
        self.asked: list[str] = []

    def is_server_allowed(self, name: str) -> bool:
        self.asked.append(name)
        return True

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._real, attr)


def _tools(policy: _SpyPolicy) -> Any:
    from pmcp.tools.handlers import GatewayTools
    from tests.test_provision_validation import _MinimalClientManager

    class _Manager(_MinimalClientManager):
        def get_server_status(self, _name: str) -> Any:
            return None

    return GatewayTools(
        client_manager=_Manager(),  # type: ignore[arg-type]
        policy_manager=policy,  # type: ignore[arg-type]
    )


@pytest.mark.parametrize("name", RESERVED)
async def test_register_discovered_server_refuses_reserved_name(
    monkeypatch: pytest.MonkeyPatch, name: str, fake_npm_registry: Any
) -> None:
    from pmcp.client.manager import RESERVED_NAME_REFUSAL

    _enable(monkeypatch, "0" * 64)
    fake_npm_registry["@scope/pkg"] = "1.2.3"
    policy = _SpyPolicy()
    tools = _tools(policy)
    out = await tools.register_discovered_server(
        {"package": "@scope/pkg", "server_name": name}
    )
    assert out.ok is False and out.registered is False
    assert out.message == RESERVED_NAME_REFUSAL
    assert name not in tools._discovered_server_configs
    assert policy.asked == []


async def test_register_discovered_server_admits_reserved_name_when_off(
    monkeypatch: pytest.MonkeyPatch, fake_npm_registry: Any
) -> None:
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    fake_npm_registry["@scope/pkg"] = "1.2.3"
    tools = _tools(_SpyPolicy())
    out = await tools.register_discovered_server(
        {"package": "@scope/pkg", "server_name": "pmcp"}
    )
    assert out.ok is True


@pytest.mark.parametrize("name", RESERVED)
async def test_provision_refuses_reserved_name_before_policy_or_spawn(
    monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    from pmcp.client.manager import RESERVED_NAME_REFUSAL

    _enable(monkeypatch, "0" * 64)
    policy = _SpyPolicy()
    tools = _tools(policy)

    def forbidden(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("provision looked the reserved name up")

    monkeypatch.setattr(tools, "_load_configured_servers", forbidden)
    out = await tools.provision({"server_name": name})
    assert out.ok is False and out.status == "failed"
    assert out.message == RESERVED_NAME_REFUSAL
    assert policy.asked == []


@pytest.mark.parametrize("name", RESERVED)
@pytest.mark.parametrize("action", ["connect", "disconnect", "restart"])
def test_lifecycle_target_refuses_reserved_name(
    monkeypatch: pytest.MonkeyPatch, name: str, action: Any
) -> None:
    from pmcp.client.manager import RESERVED_NAME_REFUSAL

    _enable(monkeypatch, "0" * 64)
    policy = _SpyPolicy()
    tools = _tools(policy)
    monkeypatch.setattr(
        tools, "_load_all_configured_servers", lambda: {name: _resolved(name)}
    )
    config, output, _lookup = tools._resolve_lifecycle_target(
        name, action=action, prior_status="offline"
    )
    assert config is None
    assert output is not None and output.ok is False
    assert output.errors == [RESERVED_NAME_REFUSAL]
    assert policy.asked == []


@pytest.mark.parametrize("name", RESERVED)
@pytest.mark.parametrize("source", ["configured", "manifest"])
def test_startup_configs_drop_reserved_name_before_policy(
    monkeypatch: pytest.MonkeyPatch, name: str, source: str
) -> None:
    from pmcp.config.loader import resolve_startup_configs
    from pmcp.manifest.loader import ServerConfig

    _enable(monkeypatch, "0" * 64)
    asked: list[str] = []

    def allowed(server: str) -> bool:
        asked.append(server)
        return True

    configured = [_resolved(name)] if source == "configured" else []
    manifest = (
        {
            name: ServerConfig(
                name=name,
                description="d",
                keywords=[],
                install={},
                command="echo",
                args=["x"],
                auto_start=True,
            )
        }
        if source == "manifest"
        else {}
    )
    resolution = resolve_startup_configs(
        configured,
        manifest_servers=manifest,
        enabled_auto_start={name},
        is_server_allowed=allowed,
        legacy_manifest_auto_start=True,
    )
    names = [c.name for c in resolution.lazy_configs + resolution.eager_configs]
    assert name not in names
    assert name not in asked


def test_startup_configs_keep_reserved_name_when_switch_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pmcp.config.loader import resolve_startup_configs

    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    resolution = resolve_startup_configs([_resolved("pmcp")])
    names = [c.name for c in resolution.lazy_configs + resolution.eager_configs]
    assert names == ["pmcp"]


# --- MUST 3: no declaration on any unqualified route ---------------------------------

_ENVELOPE = {
    "io.modelcontextprotocol/protocolVersion": MODERN,
    "io.modelcontextprotocol/clientInfo": {"name": "skills-test", "version": "1"},
    "io.modelcontextprotocol/clientCapabilities": {},
}


async def _stream_modern(
    server: Any, calls: list[tuple[str, dict[str, Any]]]
) -> list[dict[str, Any]]:
    """The runner stdio uses, opened with 2026-07-28 envelopes and no
    initialize handshake: served in the modern era with no HTTP request."""
    if server._server is None:
        server._create_server()
    low = server._server
    replies: list[dict[str, Any]] = []
    async with create_client_server_memory_streams() as (client, server_streams):
        read, write = client
        async with anyio.create_task_group() as group:
            group.start_soon(
                low.run,
                server_streams[0],
                server_streams[1],
                low.create_initialization_options(),
            )
            for rid, (method, params) in enumerate(calls, start=1):
                message = jsonrpc_message_adapter.validate_python(
                    _rpc(method, {**params, "_meta": dict(_ENVELOPE)}, rid)
                )
                await write.send(SessionMessage(message))
                with anyio.fail_after(20):
                    while True:
                        received = await read.receive()
                        payload = received.message.model_dump(
                            by_alias=True, exclude_none=True
                        )
                        if payload.get("id") == rid:
                            replies.append(payload)
                            break
            group.cancel_scope.cancel()
    return replies


async def test_stdio_modern_envelope_has_no_skills_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    discover, listed, got, inventory, tool = await _stream_modern(
        gw.server,
        [
            ("server/discover", {}),
            ("skills/list", {}),
            ("skills/get", {"uri": HEALTH}),
            ("resources/list", {}),
            ("tools/call", {"name": "gateway.health", "arguments": {}}),
        ],
    )
    capabilities = _ok(discover)["capabilities"]
    assert EXTENSION not in (capabilities.get("extensions") or {})
    _refused(listed, "unqualified_route")
    _refused(got, "unqualified_route")
    uris = [r["uri"] for r in _ok(inventory)["resources"]]
    assert HEALTH not in uris and HEALTH_REF not in uris
    assert tool["result"].get("isError") is not True
    assert gw.calls == []


@pytest.mark.parametrize("form", CLAIMED_FORMS)
async def test_stdio_modern_envelope_claimed_reads_are_unqualified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, form: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    (reply,) = await _stream_modern(
        gw.server, [("resources/read", {"uri": _spelling(form)})]
    )
    _refused(reply, "unqualified_route")
    assert gw.calls == [] and gw.connects == []


async def test_declaration_is_decided_per_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    """One process: the qualified HTTP route declares, the modern stdio
    stream and the legacy session do not."""
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch)
    wire = Wire(gw.server)
    assert _ok(wire.modern("server/discover"))["capabilities"]["extensions"] == {
        EXTENSION: {}
    }
    (discover,) = await _stream_modern(gw.server, [("server/discover", {})])
    assert EXTENSION not in (_ok(discover)["capabilities"].get("extensions") or {})
    wire.legacy("tools/list")
    assert wire.legacy_init is not None
    assert "extensions" not in wire.legacy_init["capabilities"]


class _Ctx:
    def __init__(self, version: str | None, request: Any) -> None:
        self.protocol_version = version
        self.request = request


@pytest.mark.parametrize(
    ("version", "has_request", "qualified"),
    [
        pytest.param(MODERN, True, True, id="qualified_http"),
        pytest.param(MODERN, False, False, id="stdio_modern"),
        pytest.param("2025-11-25", True, False, id="legacy_http"),
        pytest.param("2025-11-25", False, False, id="stdio_legacy"),
        pytest.param("2026-12-31", True, False, id="other_modern_revision"),
        pytest.param(None, True, False, id="no_version"),
    ],
)
def test_is_qualified_route_needs_both_halves(
    version: str | None, has_request: bool, qualified: bool
) -> None:
    ctx = _Ctx(version, object() if has_request else None)
    assert upstream.is_qualified_route(ctx) is qualified


# --- MUST 4: one shared scan budget per list; whole-list refusal ----------------------


async def test_list_scan_limit_refuses_whole_list(tmp_path: Path, secrets: Any) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin, SkillsLimits(max_secret_forms=1))
    for index in range(4):
        secrets(f"registered-synthetic-hardening-{index:04d}")
    assert await _list(route) == "budget_exceeded"
    assert await _get(route, ONE) == "budget_exceeded"


async def test_list_scan_incomplete_refuses_whole_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, secrets: Any
) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    secrets(SECRET)
    calls: list[int] = []
    real = secret_registry.scan_registered_bytes

    def scan(payloads: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 2:
            return secret_registry.RegisteredByteScan(secret_registry.SCAN_INCOMPLETE)
        return real(payloads, **kwargs)

    monkeypatch.setattr(secret_registry, "scan_registered_bytes", scan)
    assert await _list(route) == "unavailable"


def _wire_bytes(route: upstream.FirstPartyRoute, uri: str) -> int:
    wire = route.held.entries[uri].wire()
    return len(json.dumps(wire, ensure_ascii=False, separators=(",", ":")).encode())


async def test_list_shares_one_scan_budget(tmp_path: Path, secrets: Any) -> None:
    """Each entry fits the budget alone; together they exceed it."""
    pin = _two(tmp_path)
    secrets(SECRET)
    patterns = sum(len(form.encode()) for form in secret_registry._values)
    probe = _route(tmp_path, pin)
    one, two = _wire_bytes(probe, ONE), _wire_bytes(probe, TWO)
    budget = patterns + max(one, two) + 8
    assert budget < 2 * patterns + one + two
    route = _route(tmp_path, pin, SkillsLimits(scan_work_bytes=budget))
    assert await _get(route, ONE) is None  # one entry alone fits
    assert await _list(route) == "budget_exceeded"


async def test_list_secret_match_stays_entry_isolated(
    tmp_path: Path, secrets: Any
) -> None:
    one = skill_entry(
        tmp_path,
        "one",
        {"SKILL.md": entry_text("one", SECRET)},
        frontmatter={"name": "one", "description": SECRET},
    )
    two = skill_entry(tmp_path, "two", {"SKILL.md": entry_text("two")})
    pin = write_manifest(tmp_path, [one, two])
    route = _route(tmp_path, pin)
    secrets(SECRET)
    assert await _list(route) == [TWO]


# --- MUST 5: a read screens its owning entry first -----------------------------------


async def test_read_refused_when_owning_entry_frontmatter_has_secret(
    tmp_path: Path, secrets: Any
) -> None:
    entry = skill_entry(
        tmp_path,
        "one",
        {"SKILL.md": entry_text("one", SECRET), "notes.md": b"clean\n"},
        frontmatter={"name": "one", "description": SECRET},
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin)
    secrets(SECRET)
    assert await _read(route, "skill://pmcp/one/notes.md") == "secret_match"


async def test_read_refused_when_owning_entry_over_entry_bound(
    tmp_path: Path,
) -> None:
    pin = _two(tmp_path)
    probe = _route(tmp_path, pin)
    bound = _wire_bytes(probe, ONE) - 1
    route = _route(tmp_path, pin, SkillsLimits(max_entry_json_bytes=bound))
    assert await _read(route, ONE) == "budget_exceeded"


async def test_read_refused_when_owning_entry_wire_too_deep(tmp_path: Path) -> None:
    """Frontmatter within the depth bound passes the manifest check; the wire
    entry nests the file rows one level deeper than the bound allows."""
    frontmatter = {"name": "one", "description": "d", "metadata": {"m": "x"}}
    entry = skill_entry(
        tmp_path,
        "one",
        {"SKILL.md": entry_text("one", "d"), "notes.md": b"clean\n"},
        frontmatter=frontmatter,
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin, SkillsLimits(max_depth=1))
    assert route.held.entries[ONE].withheld is None
    assert await _read(route, "skill://pmcp/one/notes.md") == "unsafe_metadata"


async def test_read_screens_result_metadata(tmp_path: Path, secrets: Any) -> None:
    mime = "text/x-registered-synthetic-mime-0003"
    entry = skill_entry(
        tmp_path,
        "one",
        {"SKILL.md": entry_text("one"), "notes.txt": b"clean\n"},
        rows={"notes.txt": {"mimeType": mime}},
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin)
    secrets(mime)
    assert await _read(route, "skill://pmcp/one/notes.txt") == "secret_match"


async def test_read_shares_its_scan_budget_with_the_entry_screen(
    tmp_path: Path, secrets: Any
) -> None:
    body = b"x" * 4096
    entry = skill_entry(
        tmp_path, "one", {"SKILL.md": entry_text("one"), "notes.md": body}
    )
    pin = write_manifest(tmp_path, [entry])
    secrets(SECRET)
    patterns = sum(len(form.encode()) for form in secret_registry._values)
    wire = _wire_bytes(_route(tmp_path, pin), ONE)
    # The file scan alone fits; with the entry screen charged first it does not.
    budget = patterns + len(body) + 256
    assert budget < 2 * patterns + wire + len(body)
    route = _route(tmp_path, pin, SkillsLimits(scan_work_bytes=budget))
    assert await _read(route, "skill://pmcp/one/notes.md") == "budget_exceeded"


# --- MUST 6: the latch does not depend on the winning reason --------------------------


async def test_drift_masked_by_secret_match_still_latches(
    tmp_path: Path, secrets: Any
) -> None:
    entry = skill_entry(
        tmp_path, "one", {"SKILL.md": entry_text("one"), "notes.md": b"clean\n"}
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin)
    target = tmp_path / "one" / "notes.md"
    target.write_bytes(SECRET.encode())
    secrets(SECRET)
    assert await _read(route, "skill://pmcp/one/notes.md") == "secret_match"
    secret_registry.reset_registered_secrets()
    target.write_bytes(b"clean\n")
    assert await _read(route, "skill://pmcp/one/notes.md") == "approval_changed"
    assert await _get(route, ONE) == "approval_changed"


@pytest.mark.parametrize(
    ("replacement", "reason"),
    [
        pytest.param(b"y" * 5000, "budget_exceeded", id="grown_past_file_bound"),
        pytest.param(b"\xff\xfe\n", "invalid_content", id="no_longer_utf8"),
    ],
)
async def test_drift_refused_before_verification_still_latches(
    tmp_path: Path, replacement: bytes, reason: str
) -> None:
    entry = skill_entry(
        tmp_path, "one", {"SKILL.md": entry_text("one"), "notes.md": b"clean\n"}
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin, SkillsLimits(max_file_bytes=4096))
    target = tmp_path / "one" / "notes.md"
    target.write_bytes(replacement)
    assert await _read(route, "skill://pmcp/one/notes.md") == reason
    target.write_bytes(b"clean\n")
    assert await _read(route, "skill://pmcp/one/notes.md") == "approval_changed"


# --- MUST 7: nothing stale is published after an invalidation ------------------------


def _latch_during_scan(
    monkeypatch: pytest.MonkeyPatch, route: upstream.FirstPartyRoute, uri: str
) -> None:
    """The first scan of the operation latches ``uri`` (a concurrent read
    detected drift) before it returns clean."""
    real = secret_registry.run_scan_job
    fired: list[bool] = []

    async def run(job: Any) -> Any:
        result = await real(job)
        if not fired:
            fired.append(True)
            route._latch(uri)
        return result

    monkeypatch.setattr(secret_registry, "run_scan_job", run)


async def test_list_started_before_a_latch_does_not_publish_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    _latch_during_scan(monkeypatch, route, ONE)
    assert await _list(route) == [TWO]


async def test_get_started_before_a_latch_is_approval_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    _latch_during_scan(monkeypatch, route, ONE)
    assert await _get(route, ONE) == "approval_changed"


async def test_read_started_before_a_latch_is_approval_changed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    _latch_during_scan(monkeypatch, route, ONE)
    assert await _read(route, ONE) == "approval_changed"


async def test_inventory_started_before_a_latch_omits_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    _latch_during_scan(monkeypatch, route, ONE)
    rows = await route.inventory(_QualifiedCtx())
    assert [row["uri"] for row in rows] == [TWO]


# --- MUST 8: malformed authorities ---------------------------------------------------

MALFORMED_AUTHORITIES = [
    pytest.param("skill://pm cp/x/SKILL.md", id="inner_space"),
    pytest.param("skill://pmcp\x0b/x/SKILL.md", id="vertical_tab"),
    pytest.param("skill://p\x01mcp/x/SKILL.md", id="c0"),
    pytest.param("skill://pmcp\x7f/x/SKILL.md", id="del"),
    pytest.param("skill://pm!cp/x/SKILL.md", id="sub_delim"),
    pytest.param("skill://pmcp /x/SKILL.md", id="nbsp"),
    pytest.param("skill://pmсp/x/SKILL.md", id="non_ascii_lookalike"),
    pytest.param("skill://Key/x/SKILL.md", id="kelvin_sign"),
    pytest.param("skill://[::1]/x/SKILL.md", id="ip_literal"),
]


@pytest.mark.parametrize("uri", MALFORMED_AUTHORITIES)
def test_malformed_authority_is_claimed(uri: str) -> None:
    for spelling in (uri, qualify_resource_uri("peer", uri)):
        claim = classify_skill_uri(spelling)
        assert claim is not None, spelling
        assert claim.malformed and not claim.canonical


@pytest.mark.parametrize("uri", MALFORMED_AUTHORITIES)
def test_malformed_authority_refused_and_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, uri: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": uri, "name": "x"}]})
    wire = Wire(gw.server)
    _refused(wire.modern("resources/read", uri=uri), "invalid_content")
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert uri not in listed
    assert not any(u.startswith("pmcp://resource/") for u in listed)
    assert gw.calls == []


@pytest.mark.parametrize(
    "uri", ["skill://other/x/SKILL.md", "skill://a.b-c_d~e/x/SKILL.md"]
)
def test_wellformed_foreign_authority_stays_unclaimed(uri: str) -> None:
    assert classify_skill_uri(uri) is None


# --- MUST 9: the outer wrapper's own canonicality ------------------------------------


def _wrapper_spellings() -> list[Any]:
    wrapped = qualify_resource_uri("peer", HEALTH)
    head, tail = wrapped[:9], wrapped[9:]
    return [
        pytest.param(
            wrapped.replace("pmcp://resource/", "PMCP://RESOURCE/"), id="case"
        ),
        pytest.param(wrapped.replace("pmcp://", "Pmcp://"), id="scheme_case"),
        pytest.param(" " + wrapped, id="edge_space"),
        pytest.param(wrapped + "\x00", id="edge_nul"),
        pytest.param(head + "\t" + tail, id="embedded_tab"),
        pytest.param(head + "\r" + tail, id="embedded_cr"),
        pytest.param(head + "\n" + tail, id="embedded_lf"),
    ]


@pytest.mark.parametrize("uri", _wrapper_spellings())
def test_noncanonical_wrapper_is_invalid_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, uri: str
) -> None:
    claim = classify_skill_uri(uri)
    assert claim is not None and claim.wrapped and not claim.canonical
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    wire = Wire(gw.server)
    _refused(wire.modern("resources/read", uri=uri), "invalid_content")
    _refused(wire.modern("skills/get", uri=uri), "invalid_content")
    assert gw.calls == []


def test_canonical_wrapper_keeps_its_alias_refusals(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    uri = qualify_resource_uri("peer", HEALTH)
    _refused(wire.modern("resources/read", uri=uri), "unlisted_file")
    _refused(wire.modern("skills/get", uri=uri), "not_a_skill")


# --- MUST 10: the refusal total order -----------------------------------------------

CONTRACT_ORDER = (
    "unqualified_route",
    "access_denied",
    "unavailable",
    "invalid_cursor",
    "invalid_content",
    "ambiguous_uri",
    "approval_changed",
    "not_a_skill",
    "unlisted_file",
    "budget_exceeded",
    "dynamic_entry",
    "unsafe_metadata",
    "secret_match",
    "size_mismatch",
    "digest_mismatch",
    "frontmatter_mismatch",
)


def test_reason_order_is_the_contract_order() -> None:
    assert upstream.REASON_ORDER == CONTRACT_ORDER


@pytest.mark.parametrize(
    ("winner", "loser"),
    [
        pytest.param(CONTRACT_ORDER[i], CONTRACT_ORDER[j], id=f"{i:02d}_over_{j:02d}")
        for i in range(len(CONTRACT_ORDER))
        for j in range(i + 1, len(CONTRACT_ORDER))
    ],
)
def test_reason_order_pairwise(winner: str, loser: str) -> None:
    assert first_reason({winner, loser}) == winner
    assert first_reason([loser, winner]) == winner


async def test_access_denied_outranks_unavailable_audit(tmp_path: Path) -> None:
    pin = _two(tmp_path)

    def down() -> None:
        raise RuntimeError("audit down")

    route = _route(tmp_path, pin, allowed=lambda _rid: False, audit=down)
    assert await _read(route, ONE) == "access_denied"
    assert await _get(route, ONE) == "access_denied"
    open_route = _route(tmp_path, pin, audit=down)
    assert await _read(open_route, ONE) == "unavailable"


async def test_duplicate_entries_are_ambiguous_for_members_of_either(
    tmp_path: Path,
) -> None:
    first = skill_entry(tmp_path, "one", {"SKILL.md": entry_text("one")})
    second = skill_entry(
        tmp_path, "one", {"SKILL.md": entry_text("one"), "extra.md": b"extra\n"}
    )
    pin = write_manifest(tmp_path, [first, second])
    route = _route(tmp_path, pin)
    assert await _read(route, ONE) == "ambiguous_uri"
    assert await _read(route, "skill://pmcp/one/extra.md") == "ambiguous_uri"
    assert await _get(route, ONE) == "ambiguous_uri"
    assert await _list(route) == []


async def test_ambiguity_outranks_an_earlier_withholding(tmp_path: Path) -> None:
    dynamic = {
        "uri": ONE,
        "frontmatter": {"name": "one", "description": "d"},
        "resources": "dynamic",
    }
    clean = skill_entry(
        tmp_path, "one", {"SKILL.md": entry_text("one"), "extra.md": b"extra\n"}
    )
    pin = write_manifest(tmp_path, [dynamic, clean])
    route = _route(tmp_path, pin)
    assert await _read(route, ONE) == "ambiguous_uri"
    assert await _read(route, "skill://pmcp/one/extra.md") == "ambiguous_uri"
    assert await _get(route, ONE) == "ambiguous_uri"


@pytest.mark.parametrize("case", ["pin", "version"])
async def test_approval_changed_outranks_wrapped_aliases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    pin = _two(tmp_path)
    if case == "pin":
        route = _route(tmp_path, "f" * 64)
    else:
        monkeypatch.setattr(upstream, "installed_version", lambda: "0.0.0-other")
        route = upstream.FirstPartyRoute(
            pin=pin,
            is_resource_allowed=lambda _rid: True,
            require_audit=lambda: None,
            root=tmp_path,
            limits=upstream.DEFAULT_LIMITS,
        )
    wrapped = qualify_resource_uri("peer", ONE)
    assert await _read(route, wrapped) == "approval_changed"
    assert await _get(route, wrapped) == "approval_changed"


async def test_latch_outranks_wrapped_alias(tmp_path: Path) -> None:
    pin = _two(tmp_path)
    route = _route(tmp_path, pin)
    route._latch(ONE)
    wrapped = qualify_resource_uri("peer", ONE)
    assert await _read(route, wrapped) == "approval_changed"
    assert await _get(route, wrapped) == "approval_changed"


async def test_early_withheld_entries_report_their_reason_on_read(
    tmp_path: Path,
) -> None:
    dynamic = {
        "uri": "skill://pmcp/dyn/SKILL.md",
        "frontmatter": {"name": "dyn", "description": "d"},
        "resources": "dynamic",
    }
    many = skill_entry(
        tmp_path,
        "many",
        {"SKILL.md": entry_text("many"), "a.md": b"a\n", "b.md": b"b\n"},
    )
    oversize = skill_entry(
        tmp_path,
        "big",
        {"SKILL.md": entry_text("big"), "a.md": b"a\n", "z.md": b"z\n"},
        rows={"a.md": {"size": 10**6}},
    )
    pin = write_manifest(tmp_path, [dynamic, many, oversize])
    limits = SkillsLimits(max_files_per_skill=2, max_file_bytes=4096)
    route = _route(tmp_path, pin, limits)
    expected = {
        "skill://pmcp/dyn/SKILL.md": "dynamic_entry",
        "skill://pmcp/dyn/notes.md": "dynamic_entry",
        "skill://pmcp/many/SKILL.md": "budget_exceeded",
        "skill://pmcp/many/b.md": "budget_exceeded",
        "skill://pmcp/big/SKILL.md": "budget_exceeded",
        "skill://pmcp/big/z.md": "budget_exceeded",
    }
    for uri, reason in expected.items():
        assert await _read(route, uri) == reason, uri
    assert await _read(route, "skill://pmcp/nobody/SKILL.md") == "unlisted_file"


# --- MUST 11: the YAML profile and ASCII-only folding -------------------------------


@pytest.mark.parametrize("char", ["\u0085", " ", " "])
@pytest.mark.parametrize("where", ["between_keys", "in_plain", "in_quoted"])
def test_yaml_11_line_breaks_are_refused(char: str, where: str) -> None:
    text = {
        "between_keys": f"name: demo\ndescription: a{char}license: MIT\n",
        "in_plain": f"name: demo\ndescription: a{char}b\n",
        "in_quoted": f'name: demo\ndescription: "a{char}b"\n',
    }[where]
    with pytest.raises(UnsafeYaml):
        load_yaml_core12(text)


@pytest.mark.parametrize("char", ["\u0085", " ", " "])
async def test_yaml_11_line_break_in_entry_frontmatter_is_unsafe(
    tmp_path: Path, char: str
) -> None:
    text = f"---\nname: one\ndescription: a{char}license: MIT\n---\n".encode()
    entry = skill_entry(
        tmp_path,
        "one",
        {"SKILL.md": text},
        frontmatter={"name": "one", "description": "a", "license": "MIT"},
    )
    pin = write_manifest(tmp_path, [entry])
    route = _route(tmp_path, pin)
    assert await _read(route, ONE) == "unsafe_metadata"


@pytest.mark.parametrize("text", ["", "\n", "# only a comment\n", "   \n"])
def test_yaml_zero_documents_is_unsafe(text: str) -> None:
    with pytest.raises(UnsafeYaml):
        load_yaml_core12(text)


@pytest.mark.parametrize(
    ("pattern", "value"),
    [
        ("_CORE_NULL", "null\n"),
        ("_CORE_BOOL", "true\n"),
        ("_CORE_INT", "12\n"),
        ("_CORE_FLOAT", "1.5\n"),
    ],
)
def test_core_schema_patterns_anchor_at_true_end(pattern: str, value: str) -> None:
    regex = getattr(upstream, pattern)
    assert regex.match(value.rstrip("\n")) is not None
    assert regex.match(value) is None


@pytest.mark.parametrize(
    "uri",
    [
        "sKill://pmcp/x/SKILL.md",  # KELVIN SIGN folds to `k` under str.lower
        "ſkill://pmcp/x/SKILL.md",  # LATIN SMALL LONG S casefolds to `s`
    ],
)
def test_scheme_folding_is_ascii_only(uri: str) -> None:
    assert classify_skill_uri(uri) is None
    assert classify_skill_uri(qualify_resource_uri("peer", uri)) is None


def test_wrapper_prefix_folding_is_ascii_only() -> None:
    from pmcp.resource_routing import decode_qualified_resource_uri

    wrapped = qualify_resource_uri("peer", HEALTH)
    assert decode_qualified_resource_uri(wrapped) is not None
    assert decode_qualified_resource_uri("PMCP" + wrapped[4:]) is not None
    lookalike = wrapped.replace("resource", "reſource", 1)
    assert decode_qualified_resource_uri(lookalike) is None


# --- MUST 12: status before installation --------------------------------------------


def test_status_before_install_is_not_installed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch)
    assert gw.server._server is None
    status = gw.server.skills_status()
    assert status is not None
    assert (status.status, status.manifest, status.missing_facility) == (
        "not_installed",
        "ready",
        None,
    )
    Wire(gw.server)  # installs
    status = gw.server.skills_status()
    assert status is not None and status.status == "published"
