"""`gateway.search_registry` sends the words of its query to the MCP Registry.

The registry here is a stand-in on the loopback address that searches as the
real one does: names only, one text of at least 3 characters, 30 to a page.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from pmcp.errors import GatewayException
from pmcp.manifest import registry
from pmcp.manifest.registry import registry_search_words
from pmcp.secret_registry import register_secret_value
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
        self.endpoint = ""
        #: The description of the servers whose name starts with `described`.
        self.description = self.described = ""
        #: What to answer instead, by search word.
        self.instead: dict[str, web.Response | web.HTTPException] = {}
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
        if (instead := self.instead.get(search)) is not None:
            if isinstance(instead, web.HTTPException):
                raise instead
            return instead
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
        text = self.description if name.startswith(self.described) else ""
        return {"server": {"name": name, "description": text, "packages": [package]}}


@pytest.fixture
async def mcp_registry(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Registry]:
    made = _Registry()
    app = web.Application()
    app.router.add_get("/v0/servers", made.answer)
    async with TestServer(app) as server:
        made.endpoint = endpoint = str(server.make_url("/v0/servers"))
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
    ("query", "words", "left_out"),
    [
        ("Weather", ("weather",), False),
        ("I need a tool for browser automation.", ("browser", "automation"), False),
        ("brave-search, 'web scraper'", ("brave-search", "web", "scraper"), False),
        (
            "browser,automation (context7)?",
            ("browser", "automation", "context7"),
            False,
        ),
        ("weather WEATHER what's 24 s3", ("weather",), True),
        ("météo weather", ("weather",), True),
        ("mcp server", (), False),
        ("one1 two2 four five six", ("one1", "two2", "four", "five", "six"), False),
        ("ab1 cd2 ef3 gh4 ij5 kl6", ("ab1", "cd2", "ef3", "gh4", "ij5"), True),
        # From the first thing that is no ordinary word, nothing is taken.
        ("KEY=aaa111,bbb222;ccc333", (), True),
        ("PASSWORD='correct horse battery'", (), True),
        ("mail TOKEN: abc123", ("mail",), True),
        ("mail TOKEN = abc123", ("mail", "token"), True),
        ("read /home/alice/My Secret Plans/tax.pdf", ("read",), True),
        ("read C:\\Users\\alice\\My Secret Plans", ("read",), True),
        ("read ~/plans secret", ("read",), True),
        ("read notes/secret plans", ("read",), True),
        ("ask jane@example.test today", ("ask",), True),
        ("ask https://example.test/a?b=c today", ("ask",), True),
        ("ask example.test today", ("ask",), True),
        ("ask 192.168.1.5 today", ("ask",), True),
        ("use --token abc", (), True),
        ("$HOME abc", (), True),
        ("mail ghp_abcdef abc", ("mail",), True),
        ("mail sk-abc123def456 abc", ("mail",), True),
        ("mail AKIA1234567890ABCDEF abc", ("mail",), True),
        ("mail 123e4567-e89b-12d3-a456-426614174000 abc", ("mail",), True),
        ("x" * 32, ("x" * 32,), False),
        ("x" * 33, (), True),
        ("--- ...", (), True),
    ],
)
def test_the_words_of_a_query(
    query: str, words: tuple[str, ...], left_out: bool
) -> None:
    assert registry_search_words(query) == (words, left_out)


@pytest.mark.parametrize("address", [None, "http://registry.test/v0", "registry.test"])
async def test_an_unusable_private_registry_is_not_replaced_by_the_public_one(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    fake_npm_registry: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    address: str | None,
) -> None:
    fake_npm_registry["weather-mcp"] = "1.0.0"
    monkeypatch.setenv(registry.REGISTRY_ALLOW_PRIVATE_ENV, "1")
    if address is None:
        monkeypatch.delenv(registry.REGISTRY_PRIVATE_ENDPOINT_ENV, raising=False)
    else:
        monkeypatch.setenv(registry.REGISTRY_PRIVATE_ENDPOINT_ENV, address)

    with pytest.raises(GatewayException, match="PMCP_REGISTRY_PRIVATE_ENDPOINT"):
        await gateway.search_registry({"query": "weather"})
    await gateway.catalog_search({"query": "weather"})
    out = await gateway.register_discovered_server(
        {"package": "weather-mcp", "server_name": "weather"}
    )

    assert out.ok is True
    assert "could not read the MCP Registry" in out.message
    assert mcp_registry.requests == []


async def test_a_usable_private_registry_is_searched(
    gateway: GatewayTools, mcp_registry: _Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(registry.REGISTRY_ALLOW_PRIVATE_ENV, "1")
    monkeypatch.setenv(registry.REGISTRY_PRIVATE_ENDPOINT_ENV, mcp_registry.endpoint)
    found = await gateway.search_registry({"query": "weather"})
    assert [result.name for result in found.results] == [FAR]


async def test_a_registered_secret_is_not_sent(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    register_secret_value("Orchard-Lantern")
    found = await gateway.search_registry({"query": "weather Orchard-Lantern map"})
    assert found.searched_words == mcp_registry.searches == ["weather"]


async def test_common_words_do_not_decide_the_order(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers = {f"x/automation-{n}": "npm" for n in range(8)}
    mcp_registry.servers["y/browser-automation"] = "npm"
    mcp_registry.description = "A tool for people who need it"
    mcp_registry.described = "x/"
    found = await gateway.search_registry(
        {"query": "I need a tool for browser automation"}
    )
    assert found.results[0].name == "y/browser-automation"


async def test_words_left_out_are_said(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.search_registry(
        {"query": "alpha bravo charlie delta echo weather"}
    )
    assert (found.results, found.truncated) == ([], True)
    assert "at most five plain words" in (found.note or "")
    found = await gateway.search_registry({"query": "weather /home/canary map"})
    assert (len(found.results), found.truncated) == (1, True)
    assert "Part of the query was left out" in (found.note or "")


async def test_a_redirect_is_not_followed_with_the_words(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    elsewhere = mcp_registry.endpoint + "?search=thing"
    mcp_registry.instead["weather"] = web.HTTPFound(elsewhere)
    found = await gateway.search_registry({"query": "weather"})
    assert mcp_registry.searches == ["weather"]
    assert "could not read the MCP Registry" in (found.note or "")


async def test_the_other_words_count_when_one_fails(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.instead["forecast"] = web.HTTPServiceUnavailable()
    found = await gateway.search_registry({"query": "weather forecast"})
    assert [result.name for result in found.results] == [FAR]
    assert "or not all of its answer" in (found.note or "")


@pytest.mark.parametrize(
    ("body", "status", "read"),
    [
        ('{"servers": []}', 200, True),
        ('{"servers": null}', 200, True),
        ('{"servers": []}', 500, False),
        ('{"servers": {}}', 200, False),
        ('{"title": "No"}', 200, False),
        ("[]", 200, False),
        ("null", 200, False),
    ],
)
async def test_a_malformed_answer_is_not_an_empty_one(
    gateway: GatewayTools, mcp_registry: _Registry, body: str, status: int, read: bool
) -> None:
    mcp_registry.instead["weather"] = web.Response(text=body, status=status)
    found = await gateway.search_registry({"query": "weather"})
    assert found.results == []
    assert (found.note is None) is read


async def test_request_capability_does_not_repeat_the_request(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.request_capability({"query": "zzqx frobnicate canary382"})
    assert found.status == "not_available"
    assert "gateway.search_registry" in (found.search_guidance or "")
    assert "key words" in (found.search_guidance or "")
    assert "canary382" not in (found.search_guidance or "")


async def test_words_share_the_pages_and_a_cut_is_said(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.search_registry({"query": "thing weather", "limit": 1})

    assert mcp_registry.searches == ["thing", "weather", "thing", "thing", "thing"]
    assert found.results[0].name == FAR
    assert found.truncated is True
    assert found.note is not None
    assert "a more specific word" in found.note
    assert "a higher limit" in found.note


async def test_a_page_too_large_is_said(
    gateway: GatewayTools, mcp_registry: _Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    read = registry._read_body_capped

    async def first_too_large(resp: Any, limit: int) -> bytes | None:
        return await read(resp, 1 if "thing" in str(resp.url) else limit)

    monkeypatch.setattr(registry, "_read_body_capped", first_too_large)
    found = await gateway.search_registry({"query": "thing weather"})
    assert [result.name for result in found.results] == [FAR]
    assert found.truncated is True
    assert "servers can be missing" in (found.note or "")


async def test_more_matches_than_the_limit_are_said(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    mcp_registry.servers = {f"a/weather-{n}": "npm" for n in range(3)}

    two = await gateway.search_registry({"query": "weather", "limit": 2})
    assert (len(two.results), two.truncated) == (2, True)
    assert "a higher limit" in (two.note or "")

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
    assert "Part of the query was left out" in (found.note or "")


@pytest.mark.parametrize(
    ("query", "words"),
    [
        ("Next.js docs", []),
        ("CI/CD pipelines", []),
        ("web3-ethereum", []),
        ("s3", []),
        ("погода", []),
        ("canary's issues", ["issues"]),
        ("météo forecast", ["forecast"]),
        ("s3 bucket", ["bucket"]),
    ],
)
@pytest.mark.parametrize("failing", [False, True])
async def test_the_note_says_that_a_word_was_left_out(
    gateway: GatewayTools,
    mcp_registry: _Registry,
    query: str,
    words: list[str],
    failing: bool,
) -> None:
    mcp_registry.failing = failing
    found = await gateway.search_registry({"query": query})
    note = found.note or ""
    assert (found.searched_words, found.truncated) == (words, True)
    assert "Part of the query was left out" in note
    assert "Search again with plain words of letters and digits" in note
    assert "only common words" not in note
    assert query.split()[0] not in note
    assert ("could not read the MCP Registry" in note) is failing


async def test_a_query_of_common_words_says_so(
    gateway: GatewayTools, mcp_registry: _Registry
) -> None:
    found = await gateway.search_registry({"query": "I need a tool"})
    assert found.searched_words == []
    assert "only common words" in (found.note or "")
    assert "left out" not in (found.note or "")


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


async def test_a_package_of_a_catalog_server_that_is_off(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_registry: _Registry,
    allow_servers: Callable[..., None],
) -> None:
    """Nobody is sent to register it without hearing that the user must allow it."""
    mcp_registry.servers = {"com.x/browser-two": "npm", "com.x/browser-one": "npm"}
    entry = mcp_registry.entry

    def with_package(name: str) -> dict[str, Any]:
        made = entry(name)
        if name.endswith("one"):
            made["server"]["packages"][0]["identifier"] = "@playwright/mcp"
        return made

    monkeypatch.setattr(mcp_registry, "entry", with_package)
    command = "pmcp trust approve-server playwright"

    def serving(body: str) -> GatewayTools:
        return _gateway(monkeypatch, _policy(tmp_path, body))[0]

    async def told(gateway: GatewayTools) -> tuple[str, dict[str, Any], str]:
        found = await gateway.search_registry({"query": "browser"})
        assert len(found.results) == 2
        asked = await gateway.request_capability({"query": "use Browser-One Zyxxy"})
        assert asked.status == "candidates"
        commands = {
            c.name: c.approve_command for c in asked.candidates if c.needs_user_approval
        }
        return found.next_step, commands, asked.recommendation or ""

    gateway = serving("servers: {}\n")
    step, commands, advice = await told(gateway)
    assert f"@playwright/mcp: `{command}`" in step and "browser-two" not in step
    assert "Do not register" in step and "Ask the user" in step
    assert commands == {"com.x/browser-one": command}
    assert "Do not register one with needs_user_approval" in advice

    # One that the policy refuses is not to be allowed.
    denied = [
        await told(serving(body))
        for body in (
            "servers:\n  denylist: [playwright]\n",
            'packages:\n  denylist: ["@playwright/mcp"]\n',
        )
    ]
    allow_servers("playwright")
    for step, commands, advice in (*denied, await told(gateway)):
        assert "approve-server" not in step and "Do not register" not in step
        assert commands == {} and "needs_user_approval" not in advice


@pytest.mark.parametrize(
    ("identifier", "named"),
    [
        ("@playwright/mcp@1.2.3", True),
        ("@playwright/mcp@1 and more words", True),
        ("@playwright/mcp@1\nand more words", False),
        ("@playwright/mcp@1`, and more words: `x", False),
    ],
)
async def test_the_next_step_repeats_only_the_name_of_a_package(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    mcp_registry: _Registry,
    identifier: str,
    named: bool,
) -> None:
    mcp_registry.servers = {"com.x/browser-one": "npm"}
    made = mcp_registry.entry("com.x/browser-one")
    made["server"]["packages"][0]["identifier"] = identifier
    monkeypatch.setattr(mcp_registry, "entry", lambda _name: made)
    gateway = _gateway(monkeypatch, _policy(tmp_path, "servers: {}\n"))[0]
    found = await gateway.search_registry({"query": "browser"})
    assert found.results[0].package == identifier
    assert "more words" not in found.next_step and "\n" not in found.next_step
    command = "@playwright/mcp: `pmcp trust approve-server playwright`"
    assert (command in found.next_step) is named
