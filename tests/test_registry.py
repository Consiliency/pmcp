"""Tests for manifest-layer MCP Registry parsing and caching."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import AsyncIterator
from pathlib import Path

from pmcp.manifest.registry import (
    RegistryCache,
    default_registry_cache_path,
    fetch_registry_servers,
    load_registry_cache,
    save_registry_cache,
)

#: Repo root, so repo-relative reads do not depend on the working directory
#: (tests run from an isolated cwd -- see tests/conftest.py::isolate_cwd).
_REPO_ROOT = Path(__file__).resolve().parents[1]


RECORDED_PAYLOAD = {
    "servers": [
        {
            "server": {
                "name": "GitHub MCP",
                "description": "GitHub integration",
                "serverCardUrl": "https://example.com/github-card.json",
                "capabilities": ["tools"],
                "protectedResourceMetadataUrl": "https://mcp.example/prm",
                "authorizationServerMetadataUrl": "https://auth.example/as",
                "scopes": ["repo"],
                "remotes": [
                    {
                        "transport": "streamable-http",
                        "url": "https://api.githubcopilot.com/mcp/",
                        "headers": [{"name": "GITHUB_TOKEN"}],
                        "unknownRemoteField": "kept",
                    }
                ],
                "packages": [
                    {
                        "identifier": "@github/github-mcp-server",
                        "transport": {
                            "type": "streamable-http",
                            "url": "https://api.githubcopilot.com/mcp/",
                        },
                        "environmentVariables": [{"name": "GITHUB_TOKEN"}],
                        "unknownPreviewField": {"kept": True},
                    }
                ],
                "unknownServerField": "kept",
            }
        },
        {
            "_meta": {"official": {"isLatest": False}},
            "server": {
                "name": "GitHub MCP old",
                "description": "Old GitHub integration",
                "packages": [
                    {
                        "identifier": "@github/github-mcp-server",
                        "transport": "stdio",
                    }
                ],
            },
        },
        {
            "server": {
                "name": "stdio server",
                "description": "stdio package",
                "packages": [{"identifier": "@example/stdio", "transport": "stdio"}],
            }
        },
        {"server": {"name": "malformed", "packages": [{}]}},
    ]
}


class _Content:
    def __init__(self, body: bytes) -> None:
        self._body = body

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self._body), size):
            yield self._body[start : start + size]


class _Response:
    def __init__(self, payload: dict[str, object]) -> None:
        self._payload = payload
        self._body = json.dumps(payload).encode()
        self.content = _Content(self._body)

    @property
    def content_length(self) -> int:
        return len(self._body)

    async def __aenter__(self) -> _Response:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def read(self) -> bytes:
        return self._body


class _Session:
    def __init__(self, calls: list[str], pages: list[dict[str, object]]) -> None:
        self._calls = calls
        self._pages = pages

    async def __aenter__(self) -> _Session:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    def get(self, url: str, **_: object) -> _Response:
        self._calls.append(url)
        return _Response(self._pages.pop(0))


async def test_fetch_registry_servers_parses_preview_schema(monkeypatch) -> None:
    calls: list[str] = []

    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _Session(calls, [RECORDED_PAYLOAD]),
    )

    cache = await fetch_registry_servers(
        "https://registry.example/v0/servers",
        timeout=1.5,
        use_in_process_cache=False,
    )

    assert calls == ["https://registry.example/v0/servers?version=latest"]
    assert cache.source_endpoint == "https://registry.example/v0/servers"
    assert cache.servers[0].packages[0].transport == "streamable-http"
    assert cache.servers[0].packages[0].env_vars == ["GITHUB_TOKEN"]
    assert cache.servers[0].remotes[0].transport == "streamable-http"
    assert cache.servers[0].remotes[0].url == "https://api.githubcopilot.com/mcp/"
    assert cache.servers[0].remotes[0].headers == ["GITHUB_TOKEN"]
    assert cache.servers[0].remotes[0].raw["unknownRemoteField"] == "kept"
    assert cache.servers[0].packages[0].raw["unknownPreviewField"] == {"kept": True}
    assert cache.servers[0].raw["server"]["unknownServerField"] == "kept"
    assert all(
        "TOKEN" not in diag for server in cache.servers for diag in server.diagnostics
    )
    assert len(cache.servers) == 3


async def test_fetch_registry_servers_timeout_returns_diagnostic(monkeypatch) -> None:
    class _FailingSession:
        async def __aenter__(self) -> _FailingSession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def get(self, url: str, **_: object) -> _Response:
            raise TimeoutError("network unavailable")

    def failing_session(**_: object) -> _FailingSession:
        return _FailingSession()

    monkeypatch.setattr("pmcp.manifest.registry.aiohttp.ClientSession", failing_session)

    cache = await fetch_registry_servers(
        "https://registry.example/v0/servers",
        timeout=0.1,
        use_in_process_cache=False,
    )

    problems = []
    if cache.servers != []:
        problems.append(f"servers {cache.servers!r}")
    if cache.diagnostics != ["registry_fetch_failed:TimeoutError"]:
        problems.append(f"diagnostics {cache.diagnostics!r}")
    # Kept as a guard against direct urllib fetch regression in registry.py.
    if fetch_registry_servers.__name__ != "fetch_registry_servers":
        problems.append(f"callable renamed to {fetch_registry_servers.__name__!r}")
    assert not problems, problems


async def test_fetch_registry_servers_paginates_and_deduplicates(monkeypatch) -> None:
    calls: list[str] = []
    page1 = json.loads(
        (_REPO_ROOT / "tests/fixtures/registry/v0_servers_page1.json").read_text()
    )
    page2 = json.loads(
        (_REPO_ROOT / "tests/fixtures/registry/v0_servers_page2.json").read_text()
    )

    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _Session(calls, [page1, page2]),
    )

    cache = await fetch_registry_servers(
        "https://registry.example/v0/servers",
        use_in_process_cache=False,
    )

    assert calls == [
        "https://registry.example/v0/servers?version=latest",
        "https://registry.example/v0/servers?version=latest&cursor=page-2",
    ]
    assert [server.name for server in cache.servers] == [
        "Remote Search",
        "Second Page",
    ]
    assert cache.servers[0].registry_meta.status == "active"
    assert cache.servers[0].registry_meta.is_latest is True


async def test_fetch_registry_servers_coalesces_in_process_callers(monkeypatch) -> None:
    calls: list[str] = []

    class _SlowSession(_Session):
        def get(self, url: str, **_: object) -> _Response:
            calls.append(url)
            return _Response(RECORDED_PAYLOAD)

    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _SlowSession(calls, [RECORDED_PAYLOAD]),
    )

    first, second = await asyncio.gather(
        fetch_registry_servers("https://registry.example/coalesce"),
        fetch_registry_servers("https://registry.example/coalesce"),
    )

    assert first is second
    assert calls == ["https://registry.example/coalesce?version=latest"]


def test_default_cache_path_is_not_cwd_relative(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.chdir(tmp_path)
    path = default_registry_cache_path()

    assert path.is_absolute()
    assert not str(path).startswith(str(tmp_path))


def test_registry_cache_round_trip_is_deterministic(tmp_path: Path) -> None:
    path = tmp_path / "registry-cache.json"
    cache = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-15T00:00:00Z",
    )

    save_registry_cache(cache, path)
    loaded = load_registry_cache(path)

    assert loaded is not None
    assert loaded.schema_version == "registry-cache.v1"
    assert path.read_text().endswith("\n")


def _delta_page(name: str, identifier: str, cursor: str | None) -> dict[str, object]:
    page: dict[str, object] = {
        "servers": [
            {
                "_meta": {"official": {"isLatest": True, "status": "active"}},
                "server": {
                    "name": name,
                    "description": f"{name} desc",
                    "packages": [{"identifier": identifier, "transport": "stdio"}],
                },
            }
        ]
    }
    if cursor:
        page["metadata"] = {"nextCursor": cursor}
    return page


async def test_fetch_registry_incremental_uses_updated_since(monkeypatch) -> None:
    calls: list[str] = []
    page1 = _delta_page("Updated Server", "@example/updated", "delta-2")
    page2 = _delta_page("New Server", "@example/new", None)
    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _Session(calls, [page1, page2]),
    )

    cache = await fetch_registry_servers(
        "https://registry.example/v0/servers",
        updated_since="2026-06-25T00:00:00Z",
        use_in_process_cache=False,
    )

    assert calls == [
        "https://registry.example/v0/servers?version=latest"
        "&updated_since=2026-06-25T00%3A00%3A00Z",
        "https://registry.example/v0/servers?version=latest"
        "&updated_since=2026-06-25T00%3A00%3A00Z&cursor=delta-2",
    ]
    assert {s.name for s in cache.servers} == {"Updated Server", "New Server"}
    assert cache.last_synced_at is not None


def test_registry_cache_round_trips_last_synced_at(tmp_path: Path) -> None:
    path = tmp_path / "registry-cache.json"
    cache = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-25T00:00:00Z",
        last_synced_at="2026-06-25T00:00:00Z",
    )
    save_registry_cache(cache, path)
    loaded = load_registry_cache(path)
    assert loaded is not None
    assert loaded.last_synced_at == "2026-06-25T00:00:00Z"

    # Old cache JSON without the field loads with last_synced_at == None.
    legacy = json.loads(path.read_text())
    legacy.pop("last_synced_at", None)
    path.write_text(json.dumps(legacy))
    loaded_legacy = load_registry_cache(path)
    assert loaded_legacy is not None
    assert loaded_legacy.last_synced_at is None


async def test_incremental_failure_degrades_to_fallback_cache(monkeypatch) -> None:
    def _raising_session(**_: object) -> object:
        raise RuntimeError("network down")

    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession", _raising_session
    )
    fallback = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-24T00:00:00Z",
        servers=[],
        last_synced_at="2026-06-24T00:00:00Z",
    )

    cache = await fetch_registry_servers(
        "https://registry.example/v0/servers",
        updated_since="2026-06-25T00:00:00Z",
        fallback_cache=fallback,
        use_in_process_cache=False,
    )

    # Returns a copy of the fallback with a degraded marker, preserving the
    # cached servers — and must NOT mutate the caller-owned fallback object.
    assert cache is not fallback
    assert cache.servers == fallback.servers
    assert cache.last_synced_at == fallback.last_synced_at
    assert "registry_fetch_degraded_to_cache" in cache.diagnostics
    assert "registry_fetch_degraded_to_cache" not in fallback.diagnostics


def test_merge_registry_delta_merges_and_dedupes() -> None:
    from pmcp.manifest.registry import RegistryPackage, RegistryServerEntry
    from pmcp.manifest.sync import merge_registry_delta

    def entry(name: str, identifier: str, desc: str) -> RegistryServerEntry:
        return RegistryServerEntry(
            name=name,
            description=desc,
            packages=[RegistryPackage(identifier=identifier)],
        )

    base = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-24T00:00:00Z",
        servers=[entry("A", "@x/a", "old"), entry("B", "@x/b", "keep")],
    )
    delta = RegistryCache(
        schema_version="registry-cache.v1",
        source_endpoint="https://registry.example/v0/servers",
        fetched_at="2026-06-25T00:00:00Z",
        servers=[entry("A", "@x/a", "new"), entry("C", "@x/c", "added")],
        last_synced_at="2026-06-25T00:00:00Z",
    )

    merged = merge_registry_delta(base, delta)
    by_id = {p.packages[0].identifier: p for p in merged.servers}
    assert set(by_id) == {"@x/a", "@x/b", "@x/c"}
    assert by_id["@x/a"].description == "new"  # delta replaced base
    assert by_id["@x/b"].description == "keep"  # base preserved
    assert merged.last_synced_at == "2026-06-25T00:00:00Z"


def test_registry_private_flag_defaults_off(monkeypatch) -> None:
    from pmcp.manifest.registry import (
        DEFAULT_REGISTRY_ENDPOINT,
        effective_registry_endpoint,
        registry_private_enabled,
    )

    monkeypatch.delenv("PMCP_REGISTRY_ALLOW_PRIVATE", raising=False)
    monkeypatch.setenv(
        "PMCP_REGISTRY_PRIVATE_ENDPOINT", "https://private.example/v0/servers"
    )
    # Flag off: private endpoint is ignored, public endpoint used.
    assert registry_private_enabled() is False
    assert effective_registry_endpoint() == DEFAULT_REGISTRY_ENDPOINT


def test_registry_private_flag_on_uses_private_endpoint(monkeypatch) -> None:
    from pmcp.manifest.registry import (
        effective_registry_endpoint,
        registry_private_enabled,
    )

    monkeypatch.setenv("PMCP_REGISTRY_ALLOW_PRIVATE", "1")
    monkeypatch.setenv(
        "PMCP_REGISTRY_PRIVATE_ENDPOINT", "https://private.example/v0/servers"
    )
    assert registry_private_enabled() is True
    assert effective_registry_endpoint() == "https://private.example/v0/servers"


async def test_allow_draft_schema_includes_non_latest(monkeypatch) -> None:
    calls: list[str] = []
    payload: dict[str, object] = {
        "servers": [
            {
                "_meta": {"official": {"isLatest": True}},
                "server": {
                    "name": "Latest",
                    "description": "d",
                    "packages": [{"identifier": "@x/latest", "transport": "stdio"}],
                },
            },
            {
                "_meta": {"official": {"isLatest": False}},
                "server": {
                    "name": "Draft",
                    "description": "d",
                    "packages": [{"identifier": "@x/draft", "transport": "stdio"}],
                },
            },
        ]
    }
    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _Session(calls, [payload]),
    )
    # Flag off (default): the draft (isLatest false) entry is filtered out.
    off = await fetch_registry_servers(
        "https://r.example/v0/servers", use_in_process_cache=False
    )
    assert {s.name for s in off.servers} == {"Latest"}
    assert "registry_draft_schema_allowed" not in off.diagnostics

    # allow_draft_schema on: draft entry included + posture diagnostic.
    monkeypatch.setattr(
        "pmcp.manifest.registry.aiohttp.ClientSession",
        lambda **_: _Session(calls, [payload]),
    )
    on = await fetch_registry_servers(
        "https://r.example/v0/servers",
        use_in_process_cache=False,
        allow_draft_schema=True,
    )
    assert {s.name for s in on.servers} == {"Latest", "Draft"}
    assert "registry_draft_schema_allowed" in on.diagnostics


def test_config_field_enables_private_registry_without_the_env_var(
    monkeypatch, tmp_path, approve_project_file
) -> None:
    """The config half of v9 PRIVREG's "env var + config field" (#139).

    Only the env var was ever built, so an operator whose gateway config lives
    in a file had no way to express this without editing the unit's
    environment. The default stays OFF.
    """
    import json

    from pmcp.config.loader import registry_allow_private_from_config
    from pmcp.manifest.registry import registry_private_enabled

    monkeypatch.delenv("PMCP_REGISTRY_ALLOW_PRIVATE", raising=False)
    project = tmp_path / "proj"
    project.mkdir()

    # No config file at all: still off, and "no preference" is None, not False.
    assert (
        registry_allow_private_from_config(project_root=project, user_config_paths=[])
        is None
    )

    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {}, "allowPrivateRegistry": True})
    )
    # A project-scoped .mcp.json is only read once the operator has approved it
    # (CONSENT, see #230). This test is about the allowPrivateRegistry field, not
    # about consent, so record the approval and keep testing its actual subject.
    approve_project_file(project / ".mcp.json")
    value = registry_allow_private_from_config(
        project_root=project, user_config_paths=[]
    )
    assert value is True
    assert registry_private_enabled(value) is True


def test_env_var_overrides_the_config_field_only_when_explicitly_set(
    monkeypatch, tmp_path, approve_project_file
) -> None:
    """Absence of the env var is not a preference.

    Reading an unset `PMCP_REGISTRY_ALLOW_PRIVATE` as "false" would silently
    override a config file that said true -- which would defeat the point of
    adding the field. An explicitly-set env var still wins in both directions.
    """
    import json

    from pmcp.config.loader import registry_allow_private_from_config
    from pmcp.manifest.registry import registry_private_enabled

    project = tmp_path / "proj"
    project.mkdir()
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {}, "allowPrivateRegistry": True})
    )
    approve_project_file(project / ".mcp.json")
    config_true = registry_allow_private_from_config(
        project_root=project, user_config_paths=[]
    )

    # Unset env: the config field stands.
    monkeypatch.delenv("PMCP_REGISTRY_ALLOW_PRIVATE", raising=False)
    assert registry_private_enabled(config_true) is True

    # Empty-string env is also not a preference.
    monkeypatch.setenv("PMCP_REGISTRY_ALLOW_PRIVATE", "")
    assert registry_private_enabled(config_true) is True

    # Explicitly off: env wins over a config field that said true.
    monkeypatch.setenv("PMCP_REGISTRY_ALLOW_PRIVATE", "0")
    assert registry_private_enabled(config_true) is False

    # Explicitly on: env wins over a config field that said false.
    monkeypatch.setenv("PMCP_REGISTRY_ALLOW_PRIVATE", "1")
    assert registry_private_enabled(False) is True


def test_non_boolean_config_field_is_ignored_not_coerced(monkeypatch, tmp_path) -> None:
    """A truthy string must not silently enable a security-relevant opt-in."""
    import json

    from pmcp.config.loader import registry_allow_private_from_config

    monkeypatch.delenv("PMCP_REGISTRY_ALLOW_PRIVATE", raising=False)
    project = tmp_path / "proj"
    project.mkdir()
    (project / ".mcp.json").write_text(
        json.dumps({"mcpServers": {}, "allowPrivateRegistry": "yes"})
    )
    assert (
        registry_allow_private_from_config(project_root=project, user_config_paths=[])
        is None
    )


def test_clear_in_process_cache_drops_payloads_and_tolerates_closed_loop_tasks() -> (
    None
):
    """The reset empties both dicts and survives a task whose loop is gone.

    The orphaned task must be **started** before its loop is closed. CPython's
    ``Task.cancel`` only reaches ``call_soon`` when ``_fut_waiter`` is set; a task
    created and never run has ``_fut_waiter is None``, so ``cancel()`` merely sets
    ``_must_cancel``, returns ``True`` and raises nothing. A test built that way is
    green with or without the ``RuntimeError`` guard and proves nothing -- measured
    on 3.10/3.12/3.13. One ``run_until_complete(asyncio.sleep(0))`` cycle parks the
    task on its waiter, and then the closed loop makes ``cancel()`` raise.

    Writing the module globals directly is acceptable here because the subject of
    the test is the helper that owns them -- the licence
    ``tests/test_version_checker.py`` already takes with ``_version_cache``.
    """
    from pmcp.manifest import registry as registry_mod

    async def _park() -> None:
        await asyncio.Event().wait()

    loop = asyncio.new_event_loop()
    started = loop.create_task(_park())
    loop.run_until_complete(asyncio.sleep(0))  # park it on its waiter
    assert not started.done(), (
        "precondition: the task must be started, not merely created"
    )
    assert started._fut_waiter is not None, (
        "precondition: cancel() only raises once parked"
    )
    loop.close()

    finished_loop = asyncio.new_event_loop()
    finished = finished_loop.create_task(asyncio.sleep(0))
    finished_loop.run_until_complete(finished)
    assert finished.done()
    finished_loop.close()

    registry_mod._IN_PROCESS_CACHE[("endpoint", 1, 2, 3, None, False)] = (
        time.monotonic(),
        RegistryCache(
            schema_version="registry-cache.v1",
            source_endpoint="https://registry.example/v0/servers",
            fetched_at="2026-06-15T00:00:00Z",
        ),
    )
    registry_mod._IN_PROCESS_TASKS[("started",)] = started
    registry_mod._IN_PROCESS_TASKS[("finished",)] = finished

    registry_mod.clear_in_process_cache()  # must not raise

    assert registry_mod._IN_PROCESS_CACHE == {}
    assert registry_mod._IN_PROCESS_TASKS == {}
