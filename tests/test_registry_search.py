"""`gateway.search_registry` sends the words of its query to the MCP Registry.

The registry here is a stand-in on the loopback address that searches as the
real one does: names only, one text of at least 3 characters, 30 to a page.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pmcp.manifest import registry
from pmcp.manifest.registry import registry_search_words
from pmcp.tools import handlers as handlers_module
from pmcp.tools.handlers import GatewayTools
from tests.test_pkgid_panel_fixes import _gateway, _policy

PAGE = 30
FAR = "org.zeta/weather-mcp"


class _Registry:
    def __init__(self) -> None:
        #: Name of the server -> its package's registry; more than 5 pages.
        self.servers = {f"io.github.a{n:03}/thing-{n}": "npm" for n in range(200)}
        self.servers[FAR] = "pypi"
        self.failing = False
        self.requests: list[tuple[dict[str, str], dict[str, str]]] = []

    @property
    def searches(self) -> list[str | None]:
        return [query.get("search") for query, _ in self.requests]

    async def answer(self, request: web.Request) -> web.Response:
        query = dict(request.query)
        self.requests.append((query, dict(request.headers)))
        search = query.get("search", "").lower()
        if self.failing or 0 < len(search.strip()) < 3:
            return web.json_response({"status": 422, "title": "No"}, status=422)
        names = [name for name in sorted(self.servers) if search in name.lower()]
        start = int(query.get("cursor", "0"))
        metadata: dict[str, Any] = {}
        if start + PAGE < len(names):
            metadata["nextCursor"] = str(start + PAGE)
        page = names[start : start + PAGE]
        return web.json_response(
            {"servers": [self.entry(name) for name in page], "metadata": metadata}
        )

    def entry(self, name: str) -> dict[str, Any]:
        package = {
            "identifier": name.rpartition("/")[2],
            "registryType": self.servers[name],
        }
        return {"server": {"name": name, "description": "", "packages": [package]}}


@pytest.fixture
async def mcp_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Registry]:
    made = _Registry()
    app = web.Application()
    app.router.add_get("/v0/servers", made.answer)
    async with TestServer(app) as server:
        endpoint = str(server.make_url("/v0/servers"))
        monkeypatch.setattr(handlers_module, "DEFAULT_REGISTRY_ENDPOINT", endpoint)
        monkeypatch.setattr(
            handlers_module, "effective_registry_endpoint", lambda **_: endpoint
        )
        monkeypatch.setattr(
            handlers_module, "fetch_registry_servers", registry.fetch_registry_servers
        )
        yield made


@pytest.fixture
def gateway(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> GatewayTools:
    return _gateway(monkeypatch, _policy(tmp_path, "servers: {}\n"))[0]


async def test_a_server_beyond_the_first_pages_is_found(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.search_registry({"query": "weather forecast"})

    assert [result.name for result in found.results] == [FAR]
    assert mcp_registry.searches == ["weather", "forecast"]
    assert found.searched_words == ["weather", "forecast"]
    assert (found.truncated, found.note) == (False, None)


async def test_only_the_words_of_the_query_are_sent(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home = tmp_path / "home-of-canary"
    home.mkdir()
    (home / ".netrc").write_text("default login canary password canary\n")
    (home / ".netrc").chmod(0o600)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NETRC", str(home / ".netrc"))
    monkeypatch.setenv("USER", "canary")
    monkeypatch.setenv("CANARY_TOKEN", "canary-value")
    mcp_registry.servers.update({f"a/weather-{n}": "npm" for n in range(40)})

    await gateway.search_registry(
        {
            "query": "weather /home/canary C:\\Users\\canary ~/canary "
            "CANARY_TOKEN=canary canary@example.test https://canary.test/a/b"
        }
    )

    assert [query for query, _ in mcp_registry.requests] == [
        {"version": "latest", "search": "weather"},
        {"version": "latest", "search": "weather", "cursor": "30"},
    ]
    for _, headers in mcp_registry.requests:
        assert set(headers) == {"Host", "Accept", "Accept-Encoding", "User-Agent"}
        assert headers["User-Agent"].startswith("Python/")
        assert "canary" not in str(headers)


@pytest.mark.parametrize(
    ("query", "words"),
    [
        ("Weather", ("weather",)),
        ("I need a tool for browser automation.", ("browser", "automation")),
        ("brave-search, 'acme/widget'", ("brave-search", "acme/widget")),
        ("weather WEATHER", ("weather",)),
        ("mcp server", ("mcp", "server")),
        ("one1 two2 three four five six", ("one1", "two2", "three", "four", "five")),
        ("s3 ai", ()),
        ("météo", ()),
        ("--- ...", ()),
        ("x" * 201, ()),
    ],
)
def test_the_words_of_a_query(query: str, words: tuple[str, ...]) -> None:
    assert registry_search_words(query) == words


async def test_words_share_the_pages_and_a_cut_is_said(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.search_registry({"query": "thing weather", "limit": 1})

    assert mcp_registry.searches == ["thing", "weather", "thing", "thing", "thing"]
    assert found.results[0].name == FAR
    assert found.truncated is True
    assert found.note is not None
    assert "a more specific word" in found.note
    assert "raise limit" in found.note


async def test_a_page_too_large_is_said(
    gateway: GatewayTools, mcp_registry: _Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def too_large(*_: Any) -> None:
        return None

    monkeypatch.setattr(registry, "_read_body_capped", too_large)
    found = await gateway.search_registry({"query": "weather"})
    assert found.truncated is True
    assert "servers can be missing" in (found.note or "")


async def test_more_matches_than_the_limit_are_said(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers = {f"a/weather-{n}": "npm" for n in range(3)}

    two = await gateway.search_registry({"query": "weather", "limit": 2})
    assert (len(two.results), two.truncated) == (2, True)
    assert "raise limit" in (two.note or "")

    three = await gateway.search_registry({"query": "weather", "limit": 3})
    assert (len(three.results), three.truncated, three.note) == (3, False, None)


async def test_a_word_inside_a_longer_one_counts(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers["a/openweathermap"] = "npm"
    mcp_registry.servers["io.weather/other"] = "npm"
    found = await gateway.search_registry({"query": "weather forecast"})
    names = [result.name for result in found.results]
    # A match in the server's own name comes before one in its publisher's.
    assert set(names[:2]) == {FAR, "a/openweathermap"}
    assert names[2:] == ["io.weather/other"]


async def test_an_error_is_not_an_empty_answer(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.failing = True
    failed = await gateway.search_registry({"query": "weather"})
    assert failed.results == []
    assert "could not read the MCP Registry" in (failed.note or "")

    mcp_registry.failing = False
    assert (await gateway.search_registry({"query": "weather"})).results


async def test_a_query_without_a_word_to_send_reads_the_first_pages(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers["a/s3"] = "npm"
    found = await gateway.search_registry({"query": "s3"})
    assert [result.name for result in found.results] == ["a/s3"]
    assert mcp_registry.searches == [None] * 5
    assert (found.searched_words, found.truncated) == ([], True)
    assert "none was sent" in (found.note or "")


@pytest.mark.parametrize("searched", [True, False])
async def test_registration_sends_no_name_and_knows_what_a_search_showed(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    fake_npm_registry: dict[str, str],
    searched: bool,
) -> None:
    fake_npm_registry["weather-mcp"] = "1.0.0"
    if searched:
        await gateway.search_registry({"query": "weather"})
        mcp_registry.requests.clear()

    out = await gateway.register_discovered_server(
        {"package": "weather-mcp", "server_name": "weather"}
    )

    # The list itself is read, whatever was searched for before.
    assert mcp_registry.searches == [None] * 5
    assert "weather" not in str(mcp_registry.requests)
    assert out.ok is not searched
    if searched:
        assert "lists weather-mcp as a PyPI package" in out.message


async def test_the_other_discovery_tools_do_not_send_the_query(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    await gateway.catalog_search({"query": "canary382"})
    await gateway._registry_candidates_for_query("canary382")
    assert mcp_registry.searches == [None] * 5  # read once, then from memory
    assert "canary382" not in str(mcp_registry.requests)
