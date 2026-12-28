"""S0b: the first-party Skills route on the upstream gateway.

``specs/mcp-skills.md`` and ``plans/phase-plan-v14-SKILLS.md`` (S0b). Every
behavioral case enters a real ``GatewayServer``: its registered SDK handlers
over modern streamable HTTP at ``2026-07-28`` (the qualified route), a legacy
HTTP session, and a duplex stream driven by the same runner stdio uses. The
downstream boundary is the real manager's ``_send_request``, replaced by the
R8 fidelity suite's recorder, so an ordinary-read dispatch is counted.

Host qualification (H0) is owner-run and is not claimed here.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

import anyio
import pytest
from mcp.server.lowlevel.server import Server
from mcp.shared.inbound import encode_header_value
from mcp.shared.memory import create_client_server_memory_streams
from mcp.shared.message import SessionMessage
from mcp_types.jsonrpc import jsonrpc_message_adapter
from starlette.testclient import TestClient

from pmcp import env_store
from pmcp import secret_registry
from pmcp.config.loader import load_configs
from pmcp.server import GatewayServer
from pmcp.skills import upstream
from pmcp.transport.http import create_http_app
from tests.test_mcp_resource_fidelity import Gateway
from tests.test_mcp_skills_package import (
    ENTRY_FM,
    ENTRY_TEXT,
    entry_text,
    skill_entry,
    write_manifest,
)

MODERN = "2026-07-28"
LEGACY = "2025-11-25"
ACCEPT = {"Accept": "application/json, text/event-stream"}
EXTENSION = "io.modelcontextprotocol/skills"

HEALTH = "skill://pmcp/gateway-health/SKILL.md"
HEALTH_REF = "skill://pmcp/gateway-health/references/health-fields.md"

#: Synthetic only.
SECRET = "registered-synthetic-skills-0002"


# --- wire helpers ---------------------------------------------------------------


def _rpc(method: str, params: dict[str, Any], request_id: int = 1) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}


def _message(response: Any) -> dict[str, Any]:
    if response.headers["content-type"].startswith("text/event-stream"):
        (message,) = [
            json.loads(line[5:])
            for line in response.iter_lines()
            if line.startswith("data:") and line[5:].strip()
        ]
        return message
    return response.json()


def _modern(method: str, **params: Any) -> tuple[dict[str, str], dict[str, Any]]:
    headers = {**ACCEPT, "MCP-Protocol-Version": MODERN, "Mcp-Method": method}
    if "name" in params:
        headers["Mcp-Name"] = params["name"]
    if method == "resources/read" and isinstance(params.get("uri"), str):
        # The modern wire mirrors the URI in a header, base64-sentinel encoded
        # when it is not header-safe (tab, LF, CR, NUL...).
        headers["Mcp-Name"] = encode_header_value(params["uri"])
    params["_meta"] = {
        "io.modelcontextprotocol/protocolVersion": MODERN,
        "io.modelcontextprotocol/clientInfo": {"name": "skills-test", "version": "1"},
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    return headers, _rpc(method, params)


_OPEN_WIRES: list[TestClient] = []


@pytest.fixture(autouse=True)
def _close_wires() -> Iterator[None]:
    yield
    while _OPEN_WIRES:
        _OPEN_WIRES.pop().__exit__(None, None, None)


class Wire:
    """One gateway behind the real HTTP app: modern and legacy requests.
    The app's lifespan runs until the test ends."""

    def __init__(self, server: GatewayServer) -> None:
        if server._server is None:
            server._create_server()
        assert server._server is not None
        self.client = TestClient(
            create_http_app(server._server), base_url="http://127.0.0.1"
        )
        self.client.__enter__()
        _OPEN_WIRES.append(self.client)
        self._legacy: dict[str, str] | None = None
        self.legacy_init: dict[str, Any] | None = None
        self._next = 10

    def modern(self, method: str, **params: Any) -> dict[str, Any]:
        headers, body = _modern(method, **params)
        return _message(self.client.post("/mcp", headers=headers, json=body))

    def legacy(self, method: str, **params: Any) -> dict[str, Any]:
        if self._legacy is None:
            headers = {**ACCEPT, "MCP-Protocol-Version": LEGACY}
            init = {
                "protocolVersion": LEGACY,
                "capabilities": {},
                "clientInfo": {"name": "skills-test", "version": "1"},
            }
            response = self.client.post(
                "/mcp", headers=headers, json=_rpc("initialize", init)
            )
            self.legacy_init = _message(response)["result"]
            headers["Mcp-Session-Id"] = response.headers["Mcp-Session-Id"]
            initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            assert (
                self.client.post("/mcp", headers=headers, json=initialized).status_code
                == 202
            )
            self._legacy = headers
        self._next += 1
        response = self.client.post(
            "/mcp", headers=self._legacy, json=_rpc(method, params, self._next)
        )
        return _message(response)


@asynccontextmanager
async def duplex(server: GatewayServer) -> AsyncIterator[Any]:
    """The runner stdio uses, over in-memory streams: no HTTP request, so no
    route can be qualified."""
    if server._server is None:
        server._create_server()
    low = server._server
    assert low is not None
    async with create_client_server_memory_streams() as (client, server_streams):
        read, write = client

        async def request(
            method: str, params: dict[str, Any], rid: int
        ) -> dict[str, Any]:
            message = jsonrpc_message_adapter.validate_python(_rpc(method, params, rid))
            await write.send(SessionMessage(message))
            while True:
                received = await read.receive()
                payload = received.message.model_dump(by_alias=True, exclude_none=True)
                if payload.get("id") == rid:
                    return payload

        async def notify(method: str) -> None:
            message = jsonrpc_message_adapter.validate_python(
                {"jsonrpc": "2.0", "method": method}
            )
            await write.send(SessionMessage(message))

        async with anyio.create_task_group() as group:
            group.start_soon(
                low.run,
                server_streams[0],
                server_streams[1],
                low.create_initialization_options(),
            )
            init = await request(
                "initialize",
                {
                    "protocolVersion": LEGACY,
                    "capabilities": {},
                    "clientInfo": {"name": "skills-test", "version": "1"},
                },
                1,
            )
            await notify("notifications/initialized")
            request.init = init  # type: ignore[attr-defined]
            yield request
            group.cancel_scope.cancel()


def _ok(message: dict[str, Any]) -> dict[str, Any]:
    assert "result" in message, message
    return message["result"]


def _error(message: dict[str, Any]) -> tuple[int, str, Any]:
    assert "result" not in message, message
    error = message["error"]
    return error["code"], error["message"], error.get("data")


def _refused(message: dict[str, Any], reason: str) -> None:
    code, text, data = _error(message)
    params = reason in ("not_a_skill", "unlisted_file", "invalid_cursor")
    assert (code, text) == (
        (-32602, "Invalid params") if params else (-31001, "Skills request refused")
    ), message
    assert data == {"reason": reason}, message


def _method_not_found(message: dict[str, Any]) -> None:
    assert _error(message)[0] == -32601, message


# --- environment ----------------------------------------------------------------


def _enable(monkeypatch: pytest.MonkeyPatch, pin: str) -> None:
    monkeypatch.setattr(env_store, "_SKILLS_IGNORED_WARNED", set())
    monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "1")
    monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY_SHA256", pin)


@pytest.fixture
def real_pin() -> str:
    return upstream.packaged_manifest_sha256()


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A copy of the distributed package, served in its place."""
    root = tmp_path / "package"
    shutil.copytree(upstream.packaged_root(), root)  # type: ignore[arg-type]
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    return root


def _gateway(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    listings: dict[str, list[dict[str, Any]]] | None = None,
    **kwargs: Any,
) -> Gateway:
    project = tmp_path / "project"
    project.mkdir(parents=True, exist_ok=True)
    return Gateway(project, monkeypatch, listings or {}, **kwargs)


def _health_result(wire: Wire) -> dict[str, Any]:
    reply = wire.modern("tools/call", name="gateway.health", arguments={})
    assert "result" in reply, reply
    assert reply["result"].get("isError") is not True, reply
    return reply


# --- EC-SKILLS-1 path-entered control -------------------------------------------


def test_registered_first_party_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    """Discovery, list/get, verified entry and supporting reads, first-party
    inventory and an ordinary authorized `gateway.health` call, all through
    the handlers the SDK routes on the qualified modern HTTP route."""
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch)
    status = gw.server.skills_status()
    assert status is not None and status.manifest == "ready"
    wire = Wire(gw.server)
    assert gw.server.skills_status().status == "published"  # type: ignore[union-attr]

    discovered = _ok(wire.modern("server/discover"))
    assert "resources" in discovered["capabilities"]
    assert discovered["capabilities"]["extensions"] == {EXTENSION: {}}

    listed = _ok(wire.modern("skills/list"))
    assert listed["resultType"] == "complete"
    assert (listed["ttlMs"], listed["cacheScope"]) == (0, "private")
    assert "nextCursor" not in listed
    (skill,) = listed["skills"]
    root = upstream.packaged_root()
    manifest = json.loads(upstream._child(root, "manifest.json").read_bytes())
    approved = manifest["skills"][0]
    assert skill == {
        "uri": HEALTH,
        "frontmatter": approved["frontmatter"],
        "resources": [
            {"uri": row["uri"], "digest": row["digest"], "size": row["size"]}
            for row in approved["resources"]
        ],
    }

    got = _ok(wire.modern("skills/get", uri=HEALTH))
    assert got["skill"] == skill and got["resultType"] == "complete"
    assert (got["ttlMs"], got["cacheScope"]) == (0, "private")

    for row in approved["resources"]:
        read = _ok(wire.modern("resources/read", uri=row["uri"]))
        (item,) = read["contents"]
        raw = upstream._child(
            root, *row["uri"][len("skill://pmcp/") :].split("/")
        ).read_bytes()
        assert item["uri"] == row["uri"]
        assert item["mimeType"] == "text/markdown"
        assert item["text"].encode("utf-8") == raw
        assert "_meta" not in item
        assert (read["ttlMs"], read["cacheScope"]) == (0, "private")

    inventory = {r["uri"]: r for r in _ok(wire.modern("resources/list"))["resources"]}
    assert inventory[HEALTH]["name"] == "gateway-health"
    assert inventory[HEALTH]["description"] == approved["frontmatter"]["description"]
    assert inventory[HEALTH_REF]["name"] == "health-fields.md"
    assert inventory[HEALTH_REF]["mimeType"] == "text/markdown"

    # The skill names gateway.health; the tool is the gateway's own, called
    # under its usual authorization, and nothing above dispatched downstream.
    _health_result(wire)
    assert gw.calls == [] and gw.connects == []


def test_directory_read_and_unknown_skills_methods_are_method_not_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    _method_not_found(
        wire.modern("resources/directory/read", uri="skill://pmcp/gateway-health")
    )
    _method_not_found(wire.modern("skills/unknown"))


@pytest.mark.parametrize("cursor", ["", "abc", None, 0])
def test_any_list_cursor_is_invalid(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, cursor: Any
) -> None:
    _enable(monkeypatch, real_pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    _refused(wire.modern("skills/list", cursor=cursor), "invalid_cursor")


# --- default off ------------------------------------------------------------------


def _assert_nothing_published(gw: Gateway, tmp_path: Path) -> None:
    assert gw.server.skills_status() is None
    wire = Wire(gw.server)
    assert gw.server._server is not None
    assert gw.server._server.get_request_handler("skills/list") is None
    assert gw.server._server.get_request_handler("skills/get") is None
    assert gw.server._server.extensions == {}
    discovered = _ok(wire.modern("server/discover"))
    assert "extensions" not in discovered["capabilities"]
    _method_not_found(wire.modern("skills/list"))
    _method_not_found(wire.modern("skills/get", uri=HEALTH))
    # No reservation: a downstream canonical skill:// row is ordinary R8.
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert HEALTH in listed
    read = _ok(wire.modern("resources/read", uri=HEALTH))
    assert read["contents"][0]["text"] == "text served by peer"
    assert gw.calls == [("peer", "resources/read", HEALTH)]
    # No stored state anywhere the gateway could write.
    assert not any(
        "skill" in p.name.lower() for p in tmp_path.rglob("*") if p.is_file()
    )


@pytest.mark.parametrize(
    "setting",
    [
        pytest.param("unset", id="operator_and_project_unset"),
        pytest.param("zero", id="operator_switch_zero"),
        pytest.param("project_switch_only", id="project_scope_switch"),
        pytest.param("project_switch_and_pin", id="project_scope_switch_and_pin"),
        pytest.param("user_store_switch", id="user_store_switch"),
    ],
)
def test_default_off_adds_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, setting: str
) -> None:
    monkeypatch.setattr(env_store, "_SKILLS_IGNORED_WARNED", set())
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY_SHA256", raising=False)
    if setting == "zero":
        monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "0")
    if setting.startswith("project"):
        names = {"PMCP_SKILLS_FIRST_PARTY"}
        monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "1")
        if setting == "project_switch_and_pin":
            names.add("PMCP_SKILLS_FIRST_PARTY_SHA256")
            monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY_SHA256", real_pin)
        # A project `.env` / `.env.pmcp` load records the keys it introduced.
        env_store.record_dotenv_keys(names)
        env_store.record_pmcp_introduced_keys(names)
    if setting == "user_store_switch":
        monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "1")
        monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY_SHA256", real_pin)
        env_store.record_env_origin("PMCP_SKILLS_FIRST_PARTY", "user_store")
        env_store.record_env_origin("PMCP_SKILLS_FIRST_PARTY_SHA256", "user_store")
    try:
        gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
        _assert_nothing_published(gw, tmp_path)
        # A peer named pmcp is not reserved while the switch is off.
        assert not env_store.first_party_skills_switch_on()
    finally:
        env_store._ENV_ORIGINS.pop("PMCP_SKILLS_FIRST_PARTY", None)
        env_store._ENV_ORIGINS.pop("PMCP_SKILLS_FIRST_PARTY_SHA256", None)


@pytest.mark.parametrize("value", ["true", "2", " 1", "yes"])
def test_invalid_switch_fails_closed_value_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", value)
    with pytest.raises(ValueError) as caught:
        env_store.first_party_skills_setting()
    assert value.strip() not in str(caught.value).replace("0 or 1", "")


@pytest.mark.parametrize("pin", [None, "", "A" * 64, "0" * 63, "g" * 64])
def test_enabled_switch_needs_a_wellformed_pin(
    monkeypatch: pytest.MonkeyPatch, pin: str | None
) -> None:
    monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY", "1")
    if pin is None:
        monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY_SHA256", raising=False)
    else:
        monkeypatch.setenv("PMCP_SKILLS_FIRST_PARTY_SHA256", pin)
    with pytest.raises(ValueError):
        env_store.first_party_skills_setting()


# --- unqualified routes -----------------------------------------------------------

CLAIMED_FORMS = [
    pytest.param(HEALTH, id="published_entry"),
    pytest.param(HEALTH_REF, id="published_supporting"),
    pytest.param("skill://pmcp/gateway-health/unlisted.md", id="unlisted_member"),
    pytest.param("skill://PMCP/gateway-health/SKILL.md", id="mixed_case"),
    pytest.param("skill://u@pmcp/gateway-health/SKILL.md", id="userinfo"),
    pytest.param("skill://pmcp:1/gateway-health/SKILL.md", id="port"),
    pytest.param("skill://pm%63p/gateway-health/SKILL.md", id="percent"),
    pytest.param("skill://pmcp\\gateway-health/SKILL.md", id="backslash"),
    pytest.param("skill:///pmcp/x", id="empty_authority"),
    pytest.param("\tskill://pmcp/gateway-health/SKILL.md", id="ignored_tab"),
    pytest.param("skill://pm\ncp/gateway-health/SKILL.md", id="ignored_lf"),
    pytest.param("skill://pmcp/gateway-health/SKILL.md\r", id="ignored_cr"),
    pytest.param("\x00 skill://pmcp/gateway-health/SKILL.md\x20", id="edge_controls"),
    pytest.param("wrapped", id="wrapped_member"),
    pytest.param("wrapped_mixed_case", id="wrapped_mixed_case"),
]


def _spelling(form: str) -> str:
    from pmcp.resource_routing import qualify_resource_uri

    if form.startswith("wrapped:"):
        return qualify_resource_uri("peer", form[len("wrapped:") :])
    if form == "wrapped":
        return qualify_resource_uri("peer", HEALTH)
    if form == "wrapped_mixed_case":
        return qualify_resource_uri("peer", "SKILL://Pmcp/gateway-health/SKILL.md")
    return form


@pytest.mark.parametrize("form", CLAIMED_FORMS)
def test_legacy_http_claimed_reads_are_unqualified_before_lookup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, form: str
) -> None:
    _enable(monkeypatch, real_pin)
    uri = _spelling(form)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    wire = Wire(gw.server)
    _refused(wire.legacy("resources/read", uri=uri), "unqualified_route")
    assert gw.calls == [] and gw.connects == []


def test_legacy_http_session_has_no_skills_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    wire = Wire(gw.server)
    _refused(wire.legacy("skills/list"), "unqualified_route")
    _refused(wire.legacy("skills/list", cursor="x"), "unqualified_route")
    _refused(wire.legacy("skills/get", uri=HEALTH), "unqualified_route")
    _refused(
        wire.legacy("skills/get", uri="skill://other/x/SKILL.md"), "unqualified_route"
    )
    assert wire.legacy_init is not None
    capabilities = wire.legacy_init["capabilities"]
    assert "extensions" not in capabilities
    assert not capabilities.get("experimental")
    listed = [r["uri"] for r in _ok(wire.legacy("resources/list"))["resources"]]
    assert HEALTH not in listed and HEALTH_REF not in listed
    assert gw.calls == []
    # Ordinary gateway calls still work on the unqualified route.
    reply = wire.legacy("tools/call", name="gateway.health", arguments={})
    assert reply["result"].get("isError") is not True


@pytest.mark.parametrize("form", CLAIMED_FORMS)
async def test_stdio_runner_claimed_reads_are_unqualified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, form: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    async with duplex(gw.server) as request:
        _refused(
            await request("resources/read", {"uri": _spelling(form)}, 2),
            "unqualified_route",
        )
    assert gw.calls == [] and gw.connects == []


async def test_stdio_runner_has_no_skills_surface(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    async with duplex(gw.server) as request:
        capabilities = request.init["result"]["capabilities"]
        assert "extensions" not in capabilities
        assert not capabilities.get("experimental")
        _refused(await request("skills/list", {}, 2), "unqualified_route")
        _refused(await request("skills/get", {"uri": HEALTH}, 3), "unqualified_route")
        listed = await request("resources/list", {}, 4)
        uris = [r["uri"] for r in _ok(listed)["resources"]]
        assert HEALTH not in uris and HEALTH_REF not in uris
        tool = await request(
            "tools/call", {"name": "gateway.health", "arguments": {}}, 5
        )
        assert tool["result"].get("isError") is not True
    assert gw.calls == []


# --- the reservation on the qualified route ---------------------------------------

QUALIFIED_READ_REFUSALS = [
    pytest.param(
        "skill://pmcp/gateway-health/unlisted.md", "unlisted_file", id="nonmember"
    ),
    pytest.param("skill://pmcp/other/SKILL.md", "unlisted_file", id="unknown_entry"),
    pytest.param("wrapped", "unlisted_file", id="wrapped_member"),
    pytest.param("wrapped_mixed_case", "invalid_content", id="wrapped_mixed_case"),
    pytest.param(
        "skill://PMCP/gateway-health/SKILL.md", "invalid_content", id="mixed_case_host"
    ),
    pytest.param(
        "SKILL://pmcp/gateway-health/SKILL.md",
        "invalid_content",
        id="mixed_case_scheme",
    ),
    pytest.param(
        "skill://u@pmcp/gateway-health/SKILL.md", "invalid_content", id="userinfo"
    ),
    pytest.param(
        "skill://pmcp:1/gateway-health/SKILL.md", "invalid_content", id="port"
    ),
    pytest.param(
        "skill://pm%63p/gateway-health/SKILL.md", "invalid_content", id="percent_host"
    ),
    pytest.param(
        "skill://pmcp/gateway-health/%53KILL.md", "invalid_content", id="percent_path"
    ),
    pytest.param(
        "skill://pmcp\\gateway-health/SKILL.md", "invalid_content", id="backslash"
    ),
    pytest.param("skill:///pmcp/x", "invalid_content", id="empty_authority"),
    pytest.param(
        "\tskill://pmcp/gateway-health/SKILL.md", "invalid_content", id="ignored_tab"
    ),
    pytest.param(
        "skill://pm\ncp/gateway-health/SKILL.md", "invalid_content", id="ignored_lf"
    ),
    pytest.param(
        "skill://pmcp/gateway-health/SKILL.md\r", "invalid_content", id="ignored_cr"
    ),
    pytest.param(
        "\x00skill://pmcp/gateway-health/SKILL.md ",
        "invalid_content",
        id="edge_controls",
    ),
    pytest.param(
        "skill://pmcp/gateway-health/SKILL.md?x", "invalid_content", id="query"
    ),
    pytest.param(
        "skill://pmcp/gateway-health/SKILL.md#x", "invalid_content", id="fragment"
    ),
    pytest.param(
        "skill://pmcp/gateway-health/./SKILL.md", "invalid_content", id="dot_segment"
    ),
    pytest.param(
        "skill://pmcp/gateway-health//SKILL.md", "invalid_content", id="empty_segment"
    ),
    pytest.param(
        "wrapped:skill://u@pmcp/x/SKILL.md", "invalid_content", id="wrapped_userinfo"
    ),
    pytest.param(
        "wrapped:skill://pmcp:1/x/SKILL.md", "invalid_content", id="wrapped_port"
    ),
    pytest.param(
        "wrapped:skill://pm%63p/x/SKILL.md", "invalid_content", id="wrapped_percent"
    ),
    pytest.param(
        "wrapped:skill://pmcp\\x/SKILL.md", "invalid_content", id="wrapped_backslash"
    ),
    pytest.param(
        "wrapped:skill:///pmcp/x", "invalid_content", id="wrapped_empty_authority"
    ),
    pytest.param(f"wrapped:\t{HEALTH}", "invalid_content", id="wrapped_ignored_tab"),
    pytest.param(
        "wrapped:skill://pm\ncp/x/SKILL.md", "invalid_content", id="wrapped_ignored_lf"
    ),
    pytest.param(f"wrapped:{HEALTH}\r", "invalid_content", id="wrapped_ignored_cr"),
    pytest.param(
        f"wrapped:\x00{HEALTH} ", "invalid_content", id="wrapped_edge_controls"
    ),
    pytest.param(f"wrapped:{HEALTH_REF}", "unlisted_file", id="wrapped_supporting"),
]


@pytest.mark.parametrize(("form", "reason"), QUALIFIED_READ_REFUSALS)
def test_qualified_claimed_read_refusals_never_reach_r8(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_pin: str,
    form: str,
    reason: str,
) -> None:
    _enable(monkeypatch, real_pin)
    # The peer lists the exact spelling: a reservation the peer cannot claim.
    uri = _spelling(form)
    gw = _gateway(
        tmp_path,
        monkeypatch,
        {"peer": [{"uri": HEALTH, "name": "x"}, {"uri": uri, "name": "y"}]},
    )
    wire = Wire(gw.server)
    _refused(wire.modern("resources/read", uri=uri), reason)
    assert gw.calls == [] and gw.connects == []


@pytest.mark.parametrize(
    ("uri", "reason"),
    [
        pytest.param(HEALTH_REF, "not_a_skill", id="supporting_file"),
        pytest.param("skill://pmcp/other/SKILL.md", "not_a_skill", id="unknown_entry"),
        pytest.param("skill://other/x/SKILL.md", "not_a_skill", id="foreign_authority"),
        pytest.param("file:///x", "not_a_skill", id="other_scheme"),
        pytest.param("wrapped", "not_a_skill", id="wrapped_entry"),
        pytest.param(
            "skill://PMCP/gateway-health/SKILL.md", "invalid_content", id="mixed_case"
        ),
        pytest.param("skill:///pmcp/x", "invalid_content", id="empty_authority"),
        pytest.param(None, "invalid_content", id="missing_uri"),
        pytest.param(7, "invalid_content", id="non_string_uri"),
    ],
)
def test_get_refusals(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_pin: str,
    uri: Any,
    reason: str,
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    wire = Wire(gw.server)
    params = (
        {} if uri is None else {"uri": _spelling(uri) if isinstance(uri, str) else uri}
    )
    _refused(wire.modern("skills/get", **params), reason)
    assert gw.calls == []


IMITATIONS = [
    HEALTH,
    HEALTH_REF,
    "skill://pmcp/forged/SKILL.md",
    "skill://PMCP/gateway-health/SKILL.md",
    "skill://u@pmcp/x/SKILL.md",
    "skill://pmcp:1/x/SKILL.md",
    "skill://pm%63p/x/SKILL.md",
    "skill://pmcp\\x/SKILL.md",
    "skill:///pmcp/x",
    "\tskill://pmcp/x/SKILL.md",
    "skill://pm\ncp/x/SKILL.md",
]
ORDINARY = ["skill:/pmcp/x", "skill:pmcp/x", "skill://other/x/SKILL.md"]


@pytest.mark.parametrize("route", ["modern", "legacy"])
def test_downstream_imitations_are_absent_bare_and_wrapped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, route: str
) -> None:
    from pmcp.resource_routing import qualify_resource_uri

    _enable(monkeypatch, real_pin)
    # Two peers list each imitation, so R8 would give the wrapped form.
    rows = [{"uri": uri, "name": "x"} for uri in IMITATIONS + ORDINARY]
    gw = _gateway(tmp_path, monkeypatch, {"peer": rows, "twin": rows})
    wire = Wire(gw.server)
    reply = getattr(wire, route)("resources/list")
    listed = [r["uri"] for r in reply["result"]["resources"]]
    for uri in IMITATIONS:
        for server in ("peer", "twin"):
            assert qualify_resource_uri(server, uri) not in listed
    downstream = [u for u in listed if u.startswith("pmcp://resource/")]
    # Only the ordinary controls survive (each listed by both peers, so wrapped).
    assert sorted(downstream) == sorted(
        qualify_resource_uri(s, u) for u in ORDINARY for s in ("peer", "twin")
    )
    first_party = [u for u in listed if u.startswith("skill://pmcp/")]
    assert first_party == ([HEALTH, HEALTH_REF] if route == "modern" else [])


@pytest.mark.parametrize("enabled", [True, False])
@pytest.mark.parametrize("uri", ORDINARY)
def test_ordinary_skill_spellings_stay_r8(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    real_pin: str,
    enabled: bool,
    uri: str,
) -> None:
    if enabled:
        _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": uri, "name": "x"}]})
    wire = Wire(gw.server)
    assert uri in [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    read = _ok(wire.modern("resources/read", uri=uri))
    assert read["contents"][0]["text"] == "text served by peer"
    assert gw.calls == [("peer", "resources/read", uri)]


def test_both_off_canonical_skill_uri_is_ordinary_r8(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Disabling the route withdraws the reservation: ordinary R8 resumes."""
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    _assert_nothing_published(gw, tmp_path)


# --- authorization, availability and audit ---------------------------------------


def test_policy_denial_is_access_denied_before_entry_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(
        tmp_path,
        monkeypatch,
        policy={"resources": {"denylist": ["pmcp::skill://pmcp/*"]}},
    )
    wire = Wire(gw.server)
    for uri in (HEALTH, HEALTH_REF, "skill://pmcp/gateway-health/unlisted.md"):
        _refused(wire.modern("resources/read", uri=uri), "access_denied")
    _refused(wire.modern("skills/get", uri=HEALTH), "access_denied")
    assert _ok(wire.modern("skills/list"))["skills"] == []
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert HEALTH not in listed


def test_supporting_file_denied_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(
        tmp_path,
        monkeypatch,
        policy={"resources": {"denylist": [f"pmcp::{HEALTH_REF}"]}},
    )
    wire = Wire(gw.server)
    _refused(wire.modern("resources/read", uri=HEALTH_REF), "access_denied")
    assert _ok(wire.modern("resources/read", uri=HEALTH))["contents"]
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert HEALTH in listed and HEALTH_REF not in listed


def test_unavailable_audit_is_unavailable_and_reveals_no_entry_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch)
    wire = Wire(gw.server)

    def gone() -> None:
        raise RuntimeError("audit sink unavailable")

    monkeypatch.setattr(gw.server, "_require_scoped_audit", gone)
    assert gw.server._skills is not None
    monkeypatch.setattr(gw.server._skills, "_require_audit", gone)
    _refused(wire.modern("skills/list"), "unavailable")
    _refused(wire.modern("skills/list", cursor="x"), "unavailable")
    _refused(wire.modern("skills/get", uri=HEALTH), "unavailable")
    _refused(wire.modern("skills/get", uri="skill://pmcp/nope/SKILL.md"), "unavailable")
    _refused(wire.modern("resources/read", uri=HEALTH_REF), "unavailable")
    _refused(wire.modern("resources/read", uri="skill://pmcp/x/nope.md"), "unavailable")


def test_audit_records_are_metadata_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Allowed and refused decisions write operation, trusted scope, outcome
    and fixed reason only. Seeded frontmatter, body, argument, peer-metadata
    and secret markers never reach the record."""
    from pmcp.scoped_advisor_audit import ScopedAdvisorAudit

    root = tmp_path / "pkg"
    markers = {
        "frontmatter": "FRONTMATTER-MARKER-7f1",
        "body": "BODY-MARKER-7f2",
        "argument": "ARGUMENT-MARKER-7f3",
        "peer": "PEER-META-MARKER-7f4",
        "secret": SECRET,
    }
    entry = skill_entry(
        root,
        "demo",
        {
            "SKILL.md": (
                f"---\nname: demo\ndescription: {markers['frontmatter']}\n---\n"
                f"{markers['body']}\n"
            ).encode(),
            "notes/a.md": f"{markers['secret']}\n".encode(),
        },
        frontmatter={"name": "demo", "description": markers["frontmatter"]},
    )
    pin = write_manifest(root, [entry])
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, pin)
    gw = _gateway(
        tmp_path,
        monkeypatch,
        {"peer": [{"uri": "file:///p", "name": "p", "_meta": {"k": markers["peer"]}}]},
    )
    audit = ScopedAdvisorAudit(tmp_path / "audit.jsonl", policy_digest="0" * 64)
    gw.server._scoped_advisor_audit = audit
    secret_registry.register_secret_value(SECRET)
    try:
        wire = Wire(gw.server)
        assert _ok(wire.modern("skills/list"))["skills"]
        assert _ok(wire.modern("skills/get", uri="skill://pmcp/demo/SKILL.md"))
        assert _ok(wire.modern("resources/read", uri="skill://pmcp/demo/SKILL.md"))
        _refused(
            wire.modern("resources/read", uri="skill://pmcp/demo/notes/a.md"),
            "secret_match",
        )
        _refused(
            wire.modern(
                "skills/get", uri=f"skill://pmcp/{markers['argument']}/SKILL.md"
            ),
            "not_a_skill",
        )
        _refused(
            wire.modern("skills/list", cursor=markers["argument"]), "invalid_cursor"
        )
    finally:
        secret_registry.reset_registered_secrets()
    text = (tmp_path / "audit.jsonl").read_text()
    for marker in markers.values():
        assert marker not in text
    records = [json.loads(line) for line in text.splitlines()]
    decisions = [r for r in records if r["event"] == "audit.skills_decision"]
    assert [(r["operation"], r["outcome"], r["reason"]) for r in decisions] == [
        ("skills/list", "allowed", None),
        ("skills/get", "allowed", None),
        ("resources/read", "allowed", None),
        ("resources/read", "refused", "secret_match"),
        ("skills/get", "refused", "not_a_skill"),
        ("skills/list", "refused", "invalid_cursor"),
    ]
    common = {
        "event",
        "schema",
        "audit_session_id",
        "timestamp",
        "policy_digest",
        "sequence",
    }
    for record in decisions:
        assert set(record) - common == {"operation", "scope", "outcome", "reason"}
        assert record["scope"] == "first_party"


# --- reserved downstream server name -----------------------------------------------


def _write_config(directory: Path, name: str) -> Path:
    """An operator config (``-c``): loaded without project consent."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "operator.json"
    path.write_text(
        json.dumps({"mcpServers": {name: {"command": "echo", "args": ["x"]}}})
    )
    return path


@pytest.mark.parametrize("name", ["pmcp", "PMCP", "Pmcp", "pMcP"])
@pytest.mark.parametrize("facility", [None, "extensions"])
async def test_reserved_peer_name_refused_on_config_and_connect(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    facility: str | None,
) -> None:
    """Keyed on the operator switch even when the SDK disables the route: a
    configured peer is dropped at load and a connection attempt is refused
    before any secret resolution, publication or connection."""
    from pmcp.client import manager as manager_module
    from pmcp.client.manager import RESERVED_NAME_REFUSAL
    from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

    _enable(monkeypatch, "0" * 64)  # the switch alone reserves the name
    if facility is not None:
        _remove_facility(monkeypatch, facility)
    project = tmp_path / "project"
    project.mkdir()
    config_path = _write_config(tmp_path / "operator", name)
    monkeypatch.chdir(project)
    loaded = load_configs(project_root=project, custom_config_path=config_path)
    assert [c.name for c in loaded] == []

    gw = _gateway(tmp_path, monkeypatch)
    manager = gw.server._client_manager
    touched: list[str] = []

    async def prepare(config: Any) -> Any:
        touched.append("prepare_spawn")
        raise AssertionError("resolved a reserved peer")

    monkeypatch.setattr(manager, "prepare_spawn", prepare)
    monkeypatch.setattr(manager, "publish_config", lambda c: touched.append("publish"))
    config = ResolvedServerConfig(
        name=name,
        source="project",
        config=LocalMcpServerConfig(command="echo", args=["x"]),
    )
    errors = await manager_module.ClientManager.connect_server(manager, config)
    assert errors == [RESERVED_NAME_REFUSAL]
    manager.register_lazy_configs([config])
    assert name not in manager._lazy_configs
    assert touched == [] and gw.connects == []
    with pytest.raises(ValueError):
        await manager_module.ClientManager._connect_server(manager, config)


async def test_reserved_name_admitted_when_switch_off(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    project = tmp_path / "project"
    project.mkdir()
    config_path = _write_config(tmp_path / "operator", "pmcp")
    monkeypatch.chdir(project)
    loaded = load_configs(project_root=project, custom_config_path=config_path)
    assert [c.name for c in loaded] == ["pmcp"]


# --- SDK facilities ------------------------------------------------------------------


def _remove_facility(monkeypatch: pytest.MonkeyPatch, facility: str) -> Any:
    """Remove one SDK facility for servers built from now on; the returned
    callable puts the class back (an instance built meanwhile keeps the
    loss) so the rest of the SDK can serve."""
    if facility == "add_request_handler":
        original = Server.add_request_handler
        monkeypatch.delattr(Server, "add_request_handler")
        return lambda: setattr(Server, "add_request_handler", original)
    real_init = Server.__init__

    def init(self: Any, *args: Any, **kwargs: Any) -> None:
        real_init(self, *args, **kwargs)
        if facility == "extensions":
            del self.extensions
        else:
            self._request_handlers.pop("server/discover", None)

    monkeypatch.setattr(Server, "__init__", init)
    return lambda: setattr(Server, "__init__", real_init)


@pytest.mark.parametrize("facility", list(upstream.REQUIRED_SDK_FACILITIES))
def test_missing_sdk_facility_disables_the_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, facility: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    restore = _remove_facility(monkeypatch, facility)
    gw.server._create_server()
    restore()
    status = gw.server.skills_status()
    assert status is not None
    assert (status.status, status.missing_facility) == ("disabled_sdk", facility)
    low = gw.server._server
    assert low is not None
    assert low._request_handlers.get("skills/list") is None
    assert low._request_handlers.get("skills/get") is None
    assert upstream.SKILLS_EXTENSION not in (getattr(low, "extensions", None) or {})
    if facility == "extensions":
        # The rest of this SDK reads the attribute; an SDK without the
        # facility would not. Serve with an empty map: still no declaration.
        low.extensions = {}
    wire = Wire(gw.server)
    if facility != "server/discover":
        discovered = _ok(wire.modern("server/discover"))
        assert "extensions" not in discovered["capabilities"]
    _method_not_found(wire.modern("skills/list"))
    _method_not_found(wire.modern("skills/get", uri=HEALTH))
    # No reservation: the downstream row is listed and read through R8.
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert HEALTH in listed
    assert _ok(wire.modern("resources/read", uri=HEALTH))["contents"]
    assert gw.calls == [("peer", "resources/read", HEALTH)]
    _health_result(wire)


# --- pin / version mismatch ----------------------------------------------------------


@pytest.mark.parametrize("case", ["pin", "version"])
def test_pin_or_version_mismatch_keeps_route_and_refuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, case: str
) -> None:
    if case == "pin":
        _enable(monkeypatch, "f" * 64)
    else:
        _enable(monkeypatch, real_pin)
        monkeypatch.setattr(upstream, "installed_version", lambda: "0.0.0-other")
    gw = _gateway(tmp_path, monkeypatch, {"peer": [{"uri": HEALTH, "name": "x"}]})
    wire = Wire(gw.server)
    status = gw.server.skills_status()
    assert status is not None
    assert status.manifest == ("pin_mismatch" if case == "pin" else "version_mismatch")
    discovered = _ok(wire.modern("server/discover"))
    assert discovered["capabilities"]["extensions"] == {EXTENSION: {}}
    assert _ok(wire.modern("skills/list"))["skills"] == []
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert not any(u.startswith("skill://") or "c2tpbGw6" in u for u in listed)
    _refused(wire.modern("skills/get", uri=HEALTH), "approval_changed")
    for uri in (HEALTH, HEALTH_REF):
        _refused(wire.modern("resources/read", uri=uri), "approval_changed")
    assert gw.calls == []


# --- exact bytes: change, invalidation, restart ---------------------------------------


def test_changed_bytes_refuse_whole_file_then_invalidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: Path
) -> None:
    pin = upstream.packaged_manifest_sha256(package)
    _enable(monkeypatch, pin)
    gw = _gateway(tmp_path, monkeypatch)
    wire = Wire(gw.server)
    original = _ok(wire.modern("resources/read", uri=HEALTH_REF))["contents"][0]
    target = package / "gateway-health" / "references" / "health-fields.md"
    data = target.read_bytes()
    target.write_bytes(data[:-2] + bytes([data[-2] ^ 1]) + data[-1:])  # one byte
    _refused(wire.modern("resources/read", uri=HEALTH_REF), "digest_mismatch")
    # First detection invalidates the entry: approval_changed from now on,
    # for every member and for get, even after the bytes are restored.
    target.write_bytes(data)
    _refused(wire.modern("resources/read", uri=HEALTH_REF), "approval_changed")
    _refused(wire.modern("resources/read", uri=HEALTH), "approval_changed")
    _refused(wire.modern("skills/get", uri=HEALTH), "approval_changed")
    assert _ok(wire.modern("skills/list"))["skills"] == []
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert HEALTH not in listed
    # A restart against the persisted approval serves the original again.
    restarted = Wire(_gateway(tmp_path / "again", monkeypatch).server)
    again = _ok(restarted.modern("resources/read", uri=HEALTH_REF))["contents"][0]
    assert again == original


def test_secret_and_digest_mismatch_yield_secret_match(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, package: Path
) -> None:
    pin = upstream.packaged_manifest_sha256(package)
    _enable(monkeypatch, pin)
    gw = _gateway(tmp_path, monkeypatch)
    wire = Wire(gw.server)
    target = package / "gateway-health" / "references" / "health-fields.md"
    target.write_bytes(SECRET.encode())
    secret_registry.register_secret_value(SECRET)
    try:
        _refused(wire.modern("resources/read", uri=HEALTH_REF), "secret_match")
    finally:
        secret_registry.reset_registered_secrets()


def test_unknown_frontmatter_key_withholds_whole_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "pkg"
    entry = skill_entry(
        root,
        "demo",
        {"SKILL.md": ENTRY_TEXT.encode(), "notes/a.md": b"n\n"},
        frontmatter={**ENTRY_FM, "allowed-tools": "Bash"},
    )
    pin = write_manifest(root, [entry])
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    assert _ok(wire.modern("skills/list"))["skills"] == []
    _refused(
        wire.modern("skills/get", uri="skill://pmcp/demo/SKILL.md"), "unsafe_metadata"
    )
    for uri in ("skill://pmcp/demo/SKILL.md", "skill://pmcp/demo/notes/a.md"):
        _refused(wire.modern("resources/read", uri=uri), "unsafe_metadata")
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert not [u for u in listed if u.startswith("skill://")]


def test_undiscoverable_entry_direct_read_before_get_and_after_restart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approved skill intentionally absent from discovery: no list entry
    or inventory row, but its supporting file is served by its published URI
    on a cold read, before any get and after a restart, reauthorized each time
    against `pmcp::<published URI>`."""
    root = tmp_path / "pkg"
    listed_entry = skill_entry(root, "shown", {"SKILL.md": entry_text("shown")})
    hidden = skill_entry(
        root,
        "hidden",
        {"SKILL.md": entry_text("hidden"), "notes/a.md": b"hidden supporting\n"},
        discoverable=False,
    )
    pin = write_manifest(root, [listed_entry, hidden])
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, pin)
    member = "skill://pmcp/hidden/notes/a.md"
    for run in ("first", "restart"):
        gw = _gateway(tmp_path / run, monkeypatch)
        checked: list[str] = []
        real = gw.server._policy_manager.is_resource_allowed

        def spy(
            resource_id: str, real: Any = real, checked: list[str] = checked
        ) -> bool:
            checked.append(resource_id)
            return real(resource_id)

        monkeypatch.setattr(gw.server._policy_manager, "is_resource_allowed", spy)
        if gw.server._skills is not None:
            monkeypatch.setattr(gw.server._skills, "_is_resource_allowed", spy)
        wire = Wire(gw.server)
        read = _ok(wire.modern("resources/read", uri=member))
        assert read["contents"][0]["text"] == "hidden supporting\n"
        assert checked == [f"pmcp::{member}"]
    assert [s["uri"] for s in _ok(wire.modern("skills/list"))["skills"]] == [
        "skill://pmcp/shown/SKILL.md"
    ]
    listed = [r["uri"] for r in _ok(wire.modern("resources/list"))["resources"]]
    assert member not in listed and "skill://pmcp/hidden/SKILL.md" not in listed
    got = _ok(wire.modern("skills/get", uri="skill://pmcp/hidden/SKILL.md"))
    assert got["skill"]["uri"] == "skill://pmcp/hidden/SKILL.md"


def test_entry_json_and_page_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str
) -> None:
    """At injected lower bounds: an over-budget entry is excluded whole from
    the list; a page that cannot fit refuses the whole list."""
    _enable(monkeypatch, real_pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    (skill,) = _ok(wire.modern("skills/list"))["skills"]
    size = len(json.dumps(skill, ensure_ascii=False, separators=(",", ":")).encode())

    for bound, expected in ((size, 1), (size - 1, 0)):
        monkeypatch.setattr(
            upstream,
            "DEFAULT_LIMITS",
            upstream.SkillsLimits(max_entry_json_bytes=bound),
        )
        wire = Wire(_gateway(tmp_path / f"e{bound}", monkeypatch).server)
        assert len(_ok(wire.modern("skills/list"))["skills"]) == expected
        if not expected:
            _refused(wire.modern("skills/get", uri=HEALTH), "budget_exceeded")

    page = {
        "resultType": "complete",
        "skills": [skill],
        "ttlMs": 0,
        "cacheScope": "private",
    }
    page_size = len(
        json.dumps(page, ensure_ascii=False, separators=(",", ":")).encode()
    )
    for bound, ok in ((page_size, True), (page_size - 1, False)):
        monkeypatch.setattr(
            upstream, "DEFAULT_LIMITS", upstream.SkillsLimits(max_page_bytes=bound)
        )
        wire = Wire(_gateway(tmp_path / f"p{bound}", monkeypatch).server)
        reply = wire.modern("skills/list")
        if ok:
            assert reply["result"]["skills"] == [skill]
        else:
            _refused(reply, "budget_exceeded")


def test_secret_in_frontmatter_withholds_entry_from_list_and_get(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "pkg"
    entry = skill_entry(
        root,
        "demo",
        {"SKILL.md": f"---\nname: demo\ndescription: {SECRET}\n---\n".encode()},
        frontmatter={"name": "demo", "description": SECRET},
    )
    other = skill_entry(root, "other", {"SKILL.md": entry_text("other")})
    pin = write_manifest(root, [entry, other])
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    secret_registry.register_secret_value(SECRET)
    try:
        skills = _ok(wire.modern("skills/list"))["skills"]
        assert [s["uri"] for s in skills] == ["skill://pmcp/other/SKILL.md"]
        _refused(
            wire.modern("skills/get", uri="skill://pmcp/demo/SKILL.md"), "secret_match"
        )
    finally:
        secret_registry.reset_registered_secrets()


@contextmanager
def _no_skills_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY", raising=False)
    monkeypatch.delenv("PMCP_SKILLS_FIRST_PARTY_SHA256", raising=False)
    yield


# --- ownership and internal faults ---------------------------------------------------


def test_competing_owners_are_ambiguous_never_first(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Prefix-nested approved roots: both entries are withheld and a read of a
    file either could own is `ambiguous_uri`, never the first listed."""
    root = tmp_path / "pkg"
    outer = skill_entry(
        root, "demo", {"SKILL.md": entry_text("demo"), "inner/notes.md": b"n\n"}
    )
    inner = skill_entry(
        root, "demo/inner", {"SKILL.md": entry_text("inner"), "notes.md": b"n\n"}
    )
    pin = write_manifest(root, [outer, inner])
    monkeypatch.setattr(upstream, "packaged_root", lambda: root)
    _enable(monkeypatch, pin)
    wire = Wire(_gateway(tmp_path, monkeypatch).server)
    for uri in ("skill://pmcp/demo/inner/notes.md", "skill://pmcp/demo/SKILL.md"):
        _refused(wire.modern("resources/read", uri=uri), "ambiguous_uri")
    for uri in ("skill://pmcp/demo/SKILL.md", "skill://pmcp/demo/inner/SKILL.md"):
        _refused(wire.modern("skills/get", uri=uri), "ambiguous_uri")
    assert _ok(wire.modern("skills/list"))["skills"] == []


@pytest.mark.parametrize("method", ["skills/list", "skills/get", "resources/read"])
def test_internal_fault_keeps_base_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, real_pin: str, method: str
) -> None:
    _enable(monkeypatch, real_pin)
    gw = _gateway(tmp_path, monkeypatch)
    wire = Wire(gw.server)

    async def broken(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("INTERNAL-MARKER " + HEALTH)

    assert gw.server._skills is not None
    monkeypatch.setattr(gw.server._skills, "_screen_entry", broken)
    monkeypatch.setattr(upstream, "verify_file", broken)
    params = {} if method == "skills/list" else {"uri": HEALTH}
    reply = wire.modern(method, **params)
    assert reply["error"] == {"code": -32603, "message": "Internal error"}, reply
    assert "INTERNAL-MARKER" not in json.dumps(reply)
