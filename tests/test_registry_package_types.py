"""The MCP Registry says which package registry a package is in.

`gateway.search_registry` passes that on, and
`gateway.register_discovered_server`, which can register npm packages only,
refuses the others without asking npm for the name. Offline: both registries
are stubbed.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from pmcp.manifest import package_identity, registry
from pmcp.manifest.registry import RegistryCache, _parse_cache_payload
from pmcp.tools import handlers as handlers_module
from pmcp.tools.handlers import GatewayTools
from pmcp.types import RegisterDiscoveredServerOutput
from tests.test_pkgid_panel_fixes import _gateway, _policy

NPM = "@acme/widget-mcp"
PYPI = "acme-widget-mcp"


def _server(name: str, *packages: dict[str, str]) -> dict[str, Any]:
    return {
        "server": {
            "name": name,
            "description": "Acme widget",
            "packages": list(packages),
        }
    }


def _package(identifier: str, kind: str | None) -> dict[str, str]:
    found = {"identifier": identifier}
    return found if kind is None else {**found, "registryType": kind}


class _Registry:
    """The MCP Registry's answer; ``None`` while it cannot be reached."""

    def __init__(self) -> None:
        self.servers: list[dict[str, Any]] | None = []

    async def fetch(self, endpoint: str, **_: Any) -> RegistryCache:
        if self.servers is None:
            return RegistryCache("v", endpoint, "never", diagnostics=["failed"])
        return _parse_cache_payload({"servers": self.servers}, endpoint)


@pytest.fixture
def mcp_registry(monkeypatch: pytest.MonkeyPatch) -> _Registry:
    made = _Registry()
    monkeypatch.setattr(handlers_module, "fetch_registry_servers", made.fetch)
    return made


@pytest.fixture
def npm_lookups(
    monkeypatch: pytest.MonkeyPatch, fake_npm_registry: dict[str, str]
) -> list[str]:
    """Every name looked up on npm."""
    seen: list[str] = []
    for name in (NPM, PYPI):
        fake_npm_registry[name] = "9.9.9"
    fetch = package_identity._fetch_packument

    def recording(name: str) -> dict[str, Any] | None:
        seen.append(name)
        return fetch(name)

    monkeypatch.setattr(package_identity, "_fetch_packument", recording)
    return seen


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GatewayTools:
    return _gateway(monkeypatch, _policy(tmp_path, "servers: {}\n"))[0]


async def _register(
    gateway: GatewayTools, package: str, **extra: str
) -> RegisterDiscoveredServerOutput:
    return await gateway.register_discovered_server(
        {"package": package, "server_name": "widget", **extra}
    )


def _assert_refused(
    gateway: GatewayTools, out: RegisterDiscoveredServerOutput, lookups: list[str]
) -> None:
    assert (out.ok, out.registered) == (False, False)
    assert lookups == []
    assert gateway._discovered_server_configs == {}
    assert gateway._discovered_server_identities == {}


async def test_search_names_the_registry_of_every_package(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers = [
        _server("a/python", _package(PYPI, "pypi")),
        _server("b/npm", _package(PYPI, "npm")),
        _server("c/both", _package("acme-both", "PyPI"), _package(NPM, "npm")),
        _server("d/unsaid", _package("acme-unsaid", None)),
        {
            "server": {
                "name": "e/remote",
                "description": "Acme widget",
                "remotes": [{"type": "sse", "url": "https://example.test/mcp"}],
            }
        },
    ]

    found = await gateway.search_registry({"query": "acme widget"})

    assert {(r.name, r.package, r.registry_type) for r in found.results} == {
        ("a/python", PYPI, "pypi"),
        ("b/npm", PYPI, "npm"),
        ("c/both", NPM, "npm"),  # the one that can be registered
        ("d/unsaid", "acme-unsaid", None),
        ("e/remote", "https://example.test/mcp", None),
    }
    both = next(r for r in found.results if r.name == "c/both")
    assert [(p.package, p.registry_type) for p in both.packages] == [
        ("acme-both", "pypi"),
        (NPM, "npm"),
    ]
    assert "registry_type=" in found.next_step
    candidates = await gateway._registry_candidates_for_query("acme widget")
    kinds = {c.name: c.registry_type for c in candidates}
    assert (kinds["a/python"], kinds["c/both"]) == ("pypi", "npm")


def test_an_older_schema_names_the_type_otherwise() -> None:
    package = registry._parse_package({"name": NPM, "registry_name": "npm"})
    assert registry.package_registry(package) == "npm"


def test_two_registries_packages_of_one_name_are_two_servers() -> None:
    entries = _parse_cache_payload(
        {
            "servers": [
                _server("a", _package(PYPI, "pypi")),
                _server("b", _package(PYPI, "npm")),
                _server("c", _package(PYPI, "npm")),
            ]
        },
        "https://example.test",
    ).servers
    assert [entry.name for entry in registry._dedupe_latest(entries)] == ["a", "b"]


def test_servers_that_share_only_a_first_package_are_two() -> None:
    entries = _parse_cache_payload(
        {
            "servers": [
                _server("a", _package("shared", "npm")),
                _server("b", _package("shared", "npm"), _package(PYPI, "pypi")),
                _server("c", _package(PYPI, "pypi"), _package("shared", "npm")),
            ]
        },
        "https://example.test",
    ).servers
    assert [entry.name for entry in registry._dedupe_latest(entries)] == ["a", "b"]


@pytest.mark.parametrize("key", ["registryBaseUrl", "registry_base_url"])
@pytest.mark.parametrize("stated", [{}, {"registry_type": "npm"}])
async def test_an_npm_package_of_another_npm_server_is_refused(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    key: str,
    stated: dict[str, str],
) -> None:
    listed = {**_package(PYPI, "npm"), key: "https://npm.example.test"}
    mcp_registry.servers = [_server("a/own", listed)]
    found = await gateway.search_registry({"query": "acme"})
    assert found.results[0].registry_type == "npm on another server"

    out = await _register(gateway, PYPI, **stated)

    _assert_refused(gateway, out, npm_lookups)
    assert "of another server than registry.npmjs.org" in out.message


@pytest.mark.parametrize("key", ["registryBaseUrl", "registry_base_url"])
@pytest.mark.parametrize("url", [["https://npm.example.test"], {}, 0, False, "", " "])
async def test_an_address_that_is_empty_or_not_text_is_never_npmjs(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    key: str,
    url: object,
) -> None:
    listed = {**_package(PYPI, "npm"), key: url}
    mcp_registry.servers = [_server("a/own", listed)]
    out = await _register(gateway, PYPI, registry_type="npm")
    _assert_refused(gateway, out, npm_lookups)


async def test_no_address_is_npmjs(
    gateway: GatewayTools, mcp_registry: _Registry, npm_lookups: list[str]
) -> None:
    listed = {**_package(PYPI, "npm"), "registryBaseUrl": None}
    mcp_registry.servers = [_server("a", listed)]
    assert (await _register(gateway, PYPI)).ok is True


@pytest.mark.parametrize("url", ["https://npm.example.test", ["not text"], ""])
async def test_the_other_npm_server_is_kept_in_the_registry_cache(
    tmp_path: Path, url: object
) -> None:
    listed = {**_package(PYPI, "npm"), "registryBaseUrl": url}
    cache = _parse_cache_payload({"servers": [_server("a", listed)]}, "x")
    path = tmp_path / "cache.json"
    registry.save_registry_cache(cache, path)
    loaded = registry.load_registry_cache(path)
    assert loaded is not None
    package = loaded.servers[0].packages[0]
    assert registry.package_registry(package) == registry.OTHER_NPM


@pytest.mark.parametrize(
    "url", ["https://registry.npmjs.org", "https://registry.npmjs.org/"]
)
async def test_npmjs_named_in_full_is_npm(
    gateway: GatewayTools, mcp_registry: _Registry, npm_lookups: list[str], url: str
) -> None:
    listed = {**_package(PYPI, "npm"), "registryBaseUrl": url}
    mcp_registry.servers = [_server("a", listed)]
    assert (await _register(gateway, PYPI)).ok is True


@pytest.mark.parametrize("stated", [{}, {"registry_type": "npm"}])
async def test_an_npm_name_in_other_case_is_refused(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    stated: dict[str, str],
) -> None:
    mcp_registry.servers = [_server("a", _package("Acme-Widget-MCP", "npm"))]
    out = await _register(gateway, PYPI, **stated)
    _assert_refused(gateway, out, npm_lookups)
    assert "in other upper or lower case letters" in out.message


@pytest.mark.parametrize(
    ("kind", "words"),
    [
        ("pypi", "as a PyPI package"),
        ("PyPI", "as a PyPI package"),
        ("oci", "as a container image"),
        ("new\x1b[2Jkind", "in a package registry other than npm"),
        (None, "without saying which package registry it is in"),
    ],
)
@pytest.mark.parametrize("stated", [{}, {"registry_type": "npm"}])
@pytest.mark.parametrize("searched", [True, False])
async def test_a_package_listed_as_anything_but_npm_is_refused(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    kind: str | None,
    words: str,
    stated: dict[str, str],
    searched: bool,
) -> None:
    mcp_registry.servers = [_server("a/python", _package(PYPI, kind))]
    if searched:
        assert (await gateway.search_registry({"query": "acme"})).results
        # What the search showed counts while the registry does not answer.
        mcp_registry.servers = None

    out = await _register(gateway, PYPI, **stated)

    _assert_refused(gateway, out, npm_lookups)
    assert f"lists {PYPI} {words}" in out.message
    assert "only npm packages of registry.npmjs.org can be registered" in out.message
    assert out.message.isprintable()


async def test_another_spelling_of_a_listed_pypi_name_is_refused(
    gateway: GatewayTools, mcp_registry: _Registry, npm_lookups: list[str]
) -> None:
    mcp_registry.servers = [_server("a/python", _package("Acme_Widget.MCP", "pypi"))]
    _assert_refused(gateway, await _register(gateway, PYPI), npm_lookups)


async def test_a_stated_type_other_than_npm_is_refused_unasked(
    gateway: GatewayTools, mcp_registry: _Registry, npm_lookups: list[str]
) -> None:
    out = await _register(gateway, PYPI, registry_type="pypi")
    _assert_refused(gateway, out, npm_lookups)
    assert "registry_type is not npm" in out.message


@pytest.mark.parametrize("stated", [{}, {"registry_type": "NPM"}])
async def test_a_listed_npm_package_is_registered(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    stated: dict[str, str],
) -> None:
    mcp_registry.servers = [
        _server("c/both", _package(PYPI, "pypi"), _package(PYPI, "npm")),
    ]
    out = await _register(gateway, PYPI, **stated)
    assert out.ok is True, out.message
    assert npm_lookups == [PYPI]
    assert "does not list" not in out.message
    assert "also lists" not in out.message


async def test_a_name_two_servers_use_needs_the_type(
    gateway: GatewayTools, mcp_registry: _Registry, npm_lookups: list[str]
) -> None:
    mcp_registry.servers = [
        _server("a/python", _package(PYPI, "pypi")),
        _server("b/npm", _package(PYPI, "npm")),
    ]
    unsaid = await _register(gateway, PYPI)
    _assert_refused(gateway, unsaid, npm_lookups)
    assert "registry_type='npm'" in unsaid.message

    chosen = await _register(gateway, PYPI, registry_type="npm")
    assert chosen.ok is True
    assert "also lists this name as a PyPI package" in chosen.message
    assert (
        "its npm package"
        in (await gateway.connect_server({"server_name": "widget"})).message
    )
    assert npm_lookups == [PYPI]


@pytest.mark.parametrize("reachable", [True, False])
async def test_a_name_the_registry_does_not_list_is_an_npm_name(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    npm_lookups: list[str],
    reachable: bool,
) -> None:
    mcp_registry.servers = [_server("x", _package("other", "pypi"))]
    if not reachable:
        mcp_registry.servers = None
    out = await _register(gateway, NPM)
    assert out.ok is True, out.message
    assert npm_lookups == [NPM]
    assert ("does not list this package" in out.message) is reachable
    assert ("could not read the MCP Registry" in out.message) is not reachable
    assert "approve-package" in out.message


async def test_a_failing_registry_read_keeps_npm_working(
    gateway: GatewayTools, monkeypatch: pytest.MonkeyPatch, npm_lookups: list[str]
) -> None:
    async def broken() -> RegistryCache:
        raise RuntimeError("unreadable")

    monkeypatch.setattr(gateway, "_load_registry_candidates", broken)
    out = await _register(gateway, NPM)
    assert out.ok is True
    assert "could not read the MCP Registry" in out.message
