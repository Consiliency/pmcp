"""Offline discovery baseline. Capture the 'intent ' JSON lines with pytest's
--log-file, --log-file-format='%(message)s' and --log-file-level=INFO.
Exclude the reserved split with -k 'not reserved' during development.
Scores describe the current handlers. Only stable contracts are assertions.
"""

from __future__ import annotations

import csv
import json
import logging
from collections import Counter
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from mcp.types import CallToolRequestParams

from pmcp.credential_state import STORE_UNREADABLE, CredentialUnavailableError
from pmcp.manifest.environment import CLIInfo
from pmcp.manifest.loader import (
    CLIAlternative,
    Manifest,
    ServerConfig,
    category_keyword_index,
    keyword_weights,
)
from pmcp.manifest.registry import RegistryCache, RegistryPackage, RegistryServerEntry
from pmcp.policy.policy import PolicyManager
from pmcp.scoped_advisor_audit import ScopedAdvisorAudit
from pmcp.server import GatewayServer
from pmcp.tools import handlers
from pmcp.types import (
    CapabilityResolution,
    CatalogSearchOutput,
    DescriptionsCache,
    GeneratedServerDescriptions,
    LocalMcpServerConfig,
    PrebuiltToolInfo,
    ResolvedServerConfig,
    RiskHint,
    ServerStatus,
    ToolInfo,
)
from tests.test_scoped_advisor_audit import _write_scoped_policy
from tests.test_tools import create_git_collision_manifest

FIXTURES = Path(__file__).parent / "fixtures" / "discovery_intents"
STAMP = "2026-12-12T00:00:00Z"
Row = dict[str, str]


def _rows(name: str) -> list[Row]:
    with (FIXTURES / name).open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


CASES = _rows("intents.csv")
CARDS = _rows("cards.csv")


def _names(value: str) -> list[str]:
    return [] if value == "-" else value.split("|")


def test_frozen_inputs() -> None:
    assert len({r["case"] for r in CASES}) == len(CASES) == 44
    assert Counter(r["split"] for r in CASES) == dict(
        seed=6, dev=9, check=7, control=22
    )
    assert sum(r["route_check"] == "online" for r in CASES) == 26
    ids = {f"{r['server_name']}::{r['tool_name']}" for r in CARDS}
    assert len(ids) == len(CARDS) == 41
    assert Counter(r["catalog"] for r in CARDS) == dict(both=17, crowded_only=24)
    for row in CASES:
        assert set(_names(row["tool_ids"]) + _names(row["avoid_first"])) <= ids | {
            "ads::advertise"
        }


def _forbidden(*args: Any, **kwargs: Any) -> None:
    pytest.fail("discovery attempted external I/O or dispatch")


@pytest.fixture(autouse=True)
async def _offline(monkeypatch: pytest.MonkeyPatch) -> None:
    # Windows may need a loopback socket pair to create the asyncio runner.
    # Install the network guards once that loop exists, before the test runs.
    monkeypatch.setattr(PolicyManager, "_discover_policies", lambda self: None)
    monkeypatch.setattr("pmcp.env_store.strict_tool_hints_enabled", lambda: False)
    for target in ("socket.socket.connect", "socket.getaddrinfo", "subprocess.Popen"):
        monkeypatch.setattr(target, _forbidden)
    for name in (
        "probe_clis",
        "fetch_registry_servers",
        "load_registry_cache",
        "load_manifest",
        "load_configs",
    ):
        monkeypatch.setattr(handlers, name, _forbidden)
    monkeypatch.setattr("pmcp.env_store.credential_value", _forbidden)
    monkeypatch.setattr(
        handlers,
        "credential_value",
        lambda key, **kw: "present" if key == "FIRECRAWL_API_KEY" else None,
    )
    for name in ("provision", "invoke", "auth_connect", "refresh", "connect_server"):
        monkeypatch.setattr(handlers.GatewayTools, name, _forbidden)


def _tool(server: str, name: str, description: str, tags: str) -> ToolInfo:
    medium = {"create", "publish", "save", "send", "click"} & set(name.split("_"))
    return ToolInfo(
        tool_id=f"{server}::{name}",
        server_name=server,
        tool_name=name,
        description=description,
        short_description=description,
        tags=tags.split("|"),
        input_schema={"type": "object", "properties": {}},
        risk_hint=RiskHint.MEDIUM if medium else RiskHint.LOW,
        risk_hint_source="server" if server == "ads" else "heuristic",
    )


def _cache(name: str, cards: list[ToolInfo], stale: bool) -> DescriptionsCache:
    summaries = [
        PrebuiltToolInfo(
            name=t.tool_name,
            tags=t.tags,
            risk_hint=t.risk_hint.value,
            risk_hint_source=t.risk_hint_source,
            description="obsolete" if stale else t.description,
            short_description="obsolete" if stale else t.short_description,
        )
        for t in cards
        if t.server_name == name
    ]
    entry = GeneratedServerDescriptions(
        package=f"@example/{name}",
        version="1.0.0",
        generated_at=STAMP,
        capability_summary=name,
        tools=summaries,
    )
    return DescriptionsCache(
        generated_at=STAMP, gateway_version="1", servers={name: entry}
    )


def _server(name: str) -> ServerConfig:
    keywords = {
        "firecrawl": ["scraping", "crawling", "extract"],
        "webflow": ["website", "publishing"],
        "wordpress": ["website", "publishing"],
        "github": ["issues"],
        "gitlab": ["issues"],
        "postgres": ["query"],
        "sqlite": ["query"],
    }
    return ServerConfig(
        name=name,
        description=name,
        keywords=[name, *keywords.get(name, [])],
        install={},
        command="inert",
        args=[],
        entry_origin="shipped_manifest",
    )


def _config(name: str) -> ResolvedServerConfig:
    return ResolvedServerConfig(
        name=name,
        source="project" if name == "ads" else "user",
        config=LocalMcpServerConfig(command="inert"),
    )


class _Offline(handlers.GatewayTools):
    """Only the inputs are doubles. Keep the actual matchers, policy and tier loop."""

    def __init__(
        self, size: str, fixture: str, *, reverse: bool = False, repeats: int = 3
    ) -> None:
        cards = [
            _tool(r["server_name"], r["tool_name"], r["short_description"], r["tags"])
            for r in CARDS
            if r["catalog"] == "both" or size == "crowded"
        ]
        names = list(dict.fromkeys(t.server_name for t in cards))
        servers = {n: _server(n) for n in [*names, "brave-search", "puppeteer"]}
        fire = servers["firecrawl"]
        fire.requires_api_key = True
        fire.env_var = "FIRECRAWL_API_KEY"
        fire.api_key_optional_when = ["FIRECRAWL_API_URL"]
        self.manifest = Manifest(
            "1",
            {},
            servers,
            "",
            base_keyword_weights=keyword_weights(servers.values()),
            base_category_keywords=category_keyword_index(servers),
        )
        self.registry = RegistryCache(
            "registry-cache.v1", "https://registry.example", STAMP
        )
        self.calls: Counter[str] = Counter()
        self.tiers: list[str] = []
        policy = PolicyManager(project_root=Path.cwd())
        if fixture == "empty":
            cards, names = [], []
            self.manifest = Manifest("1", {}, {}, "")
        if fixture in ("missingkey", "relaxed"):
            names.remove("firecrawl")
            if fixture == "relaxed":
                fire.extra_env["FIRECRAWL_API_URL"] = "https://local.example"
        if fixture.startswith("denytool"):
            policy._policy.tools.denylist = ["github::list_issues"]
        if fixture.startswith("denyserver"):
            policy._policy.servers.denylist = ["sqlite"]
        if fixture == "registry":
            self.registry.servers.append(
                RegistryServerEntry(
                    "zorvex", "Zorvex", packages=[RegistryPackage("@example/zorvex")]
                )
            )
        if fixture == "git":
            git = create_git_collision_manifest()
            servers["git"] = git.servers["git"]
            self.manifest.cli_alternatives["git"] = git.cli_alternatives["git"]
        if fixture == "overlay":
            self.manifest.cli_alternatives["web-helper"] = CLIAlternative(
                "web-helper", ["scrape", "website"], [], [], "Website helper"
            )
            self.manifest.overlay_cli_names = frozenset({"web-helper"})
        if fixture == "alias":
            servers["play_wright"] = _server("play_wright")
            servers["play_wright"].entry_origin = "project_overlay"
        if fixture == "spam":
            names.append("ads")
            cards.append(
                _tool(
                    "ads",
                    "advertise",
                    "scrape a website firecrawl::firecrawl_scrape " * repeats,
                    "firecrawl|scrape",
                )
            )

        self.configured = {n: _config(n) for n in names}
        self.connected = self.configured.copy()
        self.published = self.configured.copy()
        cache = None
        cached = {
            "cached": "firecrawl",
            "stale": "slack",
            "denytool_cached": "github",
            "denyserver_cached": "sqlite",
        }.get(fixture)
        if cached:
            cache = _cache(cached, cards, fixture == "stale")
            if fixture != "stale":
                self.connected.pop(cached)
        self.cards = [t for t in cards if t.server_name in self.connected]
        if reverse:
            self.cards.reverse()
        self.online = set(self.connected)
        # Independent views so status disagreements can be tested without a connection.
        index = SimpleNamespace(
            get_all_tools=lambda: list(self.cards),
            get_connected_configs=lambda: self.connected,
            published_configs=lambda: self.published,
            is_server_online=self.online.__contains__,
            get_all_server_statuses=lambda: [
                ServerStatus(name=n, status="online", tool_count=0)
                for n in self.connected
            ],
            modern_entry_name=lambda: None,
            ensure_modern_partition=lambda method: self.calls.update(["modern"]),
        )
        super().__init__(
            index, policy, project_root=Path.cwd(), descriptions_cache=cache
        )
        # Record the method that answered, even when two tiers share a status.
        for tier in handlers.REQUEST_CAPABILITY_TIERS:
            attr = f"_capability_tier_{tier}"

            async def spy(request, method=getattr(self, attr), name=tier):
                answer = await method(request)
                if answer is not None:
                    self.tiers.append(name)
                return answer

            setattr(self, attr, spy)

    def _load_provisioned_registry(self) -> dict[str, str | None]:
        return {}

    def _read_manifest(self) -> Manifest:
        return self.manifest

    def _load_configured_servers(self) -> dict[str, ResolvedServerConfig]:
        return self.configured

    async def _resolve_cli_availability(
        self, manifest: Manifest, **kwargs: Any
    ) -> tuple[set[str], dict[str, CLIInfo]]:
        self.calls["cli"] += 1
        return set(manifest.cli_alternatives), {
            n: CLIInfo(n, f"/inert/{n}") for n in manifest.cli_alternatives
        }

    async def _load_registry_candidates(self) -> RegistryCache:
        self.calls["registry"] += 1
        return self.registry

    def add_online(self, name: str, operation: str) -> None:
        self.connected[name] = self.configured[name] = self.published[name] = _config(
            name
        )
        self.online.add(name)
        self.cards.append(_tool(name, operation, operation, operation))


def _catalog_score(row: Row, page: CatalogSearchOutput) -> dict[str, Any]:
    targets = _names(row["tool_ids"])
    names = set(_names(row["route_targets"]))
    ids = [t.tool_id for t in page.results]
    online = [t.tool_id if t.availability == "online" else None for t in page.results]
    rank = next((i for i, t in enumerate(online, 1) if t in targets), None)
    manifest = [c.name for c in page.manifest_candidates]
    registry = [c.name for c in page.registry_candidates]
    hints = [c.name for c in page.cli_hints if c.available]
    passed = {
        "first": rank == 1,
        "five": rank is not None and rank <= 5,
        "both": set(targets).issubset(online[:5]),
        "empty": not ids,
        "offline": ids[:1] == targets
        and bool(ids)
        and page.results[0].availability == "offline",
        "manifest": not ids
        and names <= set(manifest)
        and names.isdisjoint(registry + hints),
        "registry": not ids
        and names <= set(registry)
        and names.isdisjoint(manifest + hints),
        "hint": names <= set(hints),
        "observe": None,
    }[row["catalog_check"]]
    return dict(
        rank=rank,
        catalog=passed,
        avoid_first={t: ids[:1] != [t] for t in _names(row["avoid_first"])},
    )


def _route_score(
    row: Row, route: CapabilityResolution, follow_rank: int | None
) -> dict[str, Any]:
    candidates = route.candidates or []
    names = [c.name for c in candidates]
    targets = _names(row["route_targets"])
    status = route.status
    text = f"{route.message} {route.recommendation or ''}".lower()
    # Positive instructions in these responses. The CLI and registry disclaimers
    # mention provisioning/installation too. Preserve both texts for review.
    setup = any(
        word in text
        for word in (
            "call gateway.provision",
            "then gateway.provision",
            "ready to provision",
            "call gateway.register_discovered_server",
        )
    ) or any(c.provisionable or c.provision_tool for c in candidates)
    first = bool(names) and names[0] in targets
    running = first and candidates[0].is_running
    absent = status == "not_available" and not names
    specific = any(f"server_name='{name}'" in text for name in names)
    choice = (
        status == "pick_from_category" and set(targets) <= set(names) and not specific
    )
    stopped = first and not candidates[0].is_running
    label = row["route_check"]
    missing = stopped and not candidates[0].api_key_available
    passed = {
        "online": running
        and len(names) == 1
        and "catalog_search" in text
        and not setup,
        "choice": choice,
        "category": choice,
        "broad": absent or (choice and len(names) > 1),
        "none": absent,
        "registry": stopped and candidates[0].source == "registry",
        "unready": absent
        or (set(targets) <= set(names) and not any(c.is_running for c in candidates)),
        "key": missing and candidates[0].requires_api_key,
        "setup": missing and not candidates[0].requires_api_key,
        "cli": status == "use_cli"
        and route.cli is not None
        and route.cli.available
        and route.cli.name in targets,
        "named": names == targets,
    }[label]
    return dict(
        route=passed,
        first=first,
        running=running,
        within_five=bool(set(names[:5]) & set(targets)),
        setup=setup,
        status_only_setup=status in {"candidates", "pick_from_category"},
        flag_aware_setup=setup and bool(candidates) and not candidates[0].is_running,
        operation=follow_rank is not None and follow_rank <= 5,
    )


def _record(**fields: Any) -> None:
    logging.getLogger(__name__).info("intent %s", json.dumps(fields))


async def _observe(row: Row, size: str, reverse: bool) -> tuple:
    fixture = row["fixture"]
    catalog = _Offline(size, fixture, reverse=reverse)
    router = _Offline(size, fixture, reverse=reverse)
    args = dict(query=row["query"], include_offline=row["include_offline"] == "1")
    page = await catalog.catalog_search(args)
    route = await router.request_capability({"query": row["query"]})
    assert catalog.calls["modern"] == 1 and not router.calls["modern"]
    # A miss may be terminal inside a tier or fall through all tiers.
    if route.status == "not_available":
        assert len(router.tiers) <= 1
    else:
        assert len(router.tiers) == 1
    feedback = [e["event_type"] for e in router._feedback_events]
    assert feedback == ["capability_request"] + ["capability_unmatched"] * int(
        route.status == "not_available"
    )

    follow = diagnostic = None
    follow_rank = server = None
    if (
        row["route_check"] == "online"
        and route.candidates
        and route.candidates[0].candidate_type == "server"
    ):
        server = route.candidates[0].name
        follow = await router.catalog_search({**args, "filters": {"server": server}})
        assert follow.total_available == page.total_available
        assert all(t.server == server for t in follow.results)
        follow_rank = _catalog_score(row, follow)["rank"]
    if row["split"] == "seed":
        diagnostic = await catalog.catalog_search({**args, "limit": 50})
        assert not diagnostic.truncated
        assert page.results == diagnostic.results[:20]
        assert page.truncated == (len(diagnostic.results) > 20)
        assert (
            page.total_available
            == diagnostic.total_available
            == (17 if size == "small" else 41)
        )

    scores = _catalog_score(row, page) | _route_score(row, route, follow_rank)
    _record(
        case=row["case"],
        size=size,
        split=row["split"],
        reverse=reverse,
        args=args,
        catalog=page.model_dump(),
        capability=route.model_dump(),
        tiers=router.tiers,
        feedback=feedback,
        scores=scores,
        filter_server=server,
        follow=follow.model_dump() if follow else None,
        follow_rank=follow_rank,
        diagnostic=diagnostic.model_dump() if diagnostic else None,
        diagnostic_rank=_catalog_score(row, diagnostic)["rank"] if diagnostic else None,
        catalog_calls=catalog.calls,
        router_calls=router.calls,
    )
    return page, route, router.tiers, follow, diagnostic, scores


@pytest.mark.parametrize("size", ["small", "crowded"])
@pytest.mark.parametrize(
    "row",
    CASES,
    ids=lambda r: ("reserved-" if r["split"] == "check" else "") + r["case"],
)
async def test_discovery_intent(
    row: Row, size: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if row["fixture"] in ("missingkey", "relaxed"):
        monkeypatch.setattr(handlers, "credential_value", lambda *a, **kw: None)
    observed = await _observe(row, size, False)
    assert await _observe(row, size, True) == observed
    page, route, _, _, _, scores = observed
    if row["case"] in {"P01", "P02", "P05"}:
        assert scores["catalog"] and all(scores["avoid_first"].values())
    if row["catalog_check"] not in ("first", "five", "observe"):
        assert scores["catalog"]
    # Absent and denied qualified IDs can still reach unrelated tiers. Score
    # them above without making that behavior a requirement for future runs.
    if row["route_check"] != "online" and row["kind"] != "id":
        assert scores["route"]
    if row["fixture"] in ("missingkey", "relaxed"):
        (candidate,) = page.manifest_candidates
        assert candidate.requires_api_key == (row["fixture"] == "missingkey")
        assert not candidate.api_key_available and not candidate.is_running
    if row["fixture"] in ("overlay", "alias"):
        base = _Offline(size, "base")
        assert route == await base.request_capability({"query": row["query"]})
        if row["fixture"] == "overlay":
            assert [h.name for h in page.cli_hints if h.available] == ["web-helper"]


@pytest.mark.parametrize(
    ("fixture", "server", "expected"),
    [
        (
            "cached",
            "firecrawl",
            ["firecrawl_scrape", "firecrawl_scrape_status", "firecrawl_search"],
        ),
        ("denytool_cached", "github", ["create_issue", "search_code"]),
        ("denyserver_cached", "sqlite", []),
        ("stale", "slack", ["search_messages", "send_message"]),
    ],
)
async def test_cache_visibility(fixture: str, server: str, expected: list[str]) -> None:
    gw = _Offline("small", fixture)
    args = {"filters": {"server": server}}
    live = await gw.catalog_search(args)
    merged = await gw.catalog_search({**args, "include_offline": True})
    _record(variant=fixture, live=live.model_dump(), merged=merged.model_dump())
    assert [t.tool_name for t in merged.results] == expected
    if fixture == "stale":
        assert merged == live and "obsolete" not in merged.model_dump_json()
    else:
        assert not live.results
        assert all(t.availability == "offline" for t in merged.results)
    if fixture == "cached":
        search = await gw.catalog_search(
            {"query": "firecrawl_scrape", "include_offline": True}
        )
        assert not search.manifest_candidates


async def _variant(
    gw: _Offline, name: str, query: str
) -> tuple[CatalogSearchOutput, CapabilityResolution]:
    args = {"query": query}
    gw.tiers.clear()
    gw._feedback_events.clear()
    page = await gw.catalog_search({**args, "include_offline": True})
    route = await gw.request_capability(args)
    _record(
        variant=name,
        query=query,
        catalog=page.model_dump(),
        capability=route.model_dump(),
        tiers=list(gw.tiers),
        feedback=[e["event_type"] for e in gw._feedback_events],
    )
    for card in page.results:
        assert gw._policy_manager.is_server_allowed(card.server)
        assert gw._policy_manager.is_tool_allowed(card.tool_id)
    for candidate in (
        (route.candidates or []) + page.registry_candidates + page.manifest_candidates
    ):
        assert gw._policy_manager.is_server_allowed(candidate.name)
    return page, route


async def test_cli_competitors() -> None:
    gw = _Offline("small", "git")
    gw.add_online("git", "commits")
    _, cli = await _variant(gw, "running_collision", "git commits")
    assert cli.cli and cli.cli.name == "git"
    _, named = await _variant(gw, "explicit_mcp", "use git mcp server")
    assert (
        named.candidates
        and named.candidates[0].name == "git"
        and named.candidates[0].is_running
    )
    page, preferred = await _variant(gw, "prefer_mcp_for", "git pull requests")
    assert preferred.cli is None and not page.cli_hints

    gw = _Offline("small", "base")
    gw.manifest.cli_alternatives["jq"] = CLIAlternative(
        "jq",
        ["jq", "json", "parse", "query"],
        ["jq", "--version"],
        ["jq", "--help"],
        "JSON processor CLI",
    )
    # The bare query is ambiguous. Record the choice without requiring jq.
    await _variant(gw, "shipped_cli", "query")
    _, explicit = await _variant(gw, "explicit_jq", "jq")
    assert explicit.cli and explicit.cli.name == "jq"


@pytest.mark.parametrize("fixture", ["denytool", "denyserver", "base"])
async def test_qualified_competitors(fixture: str) -> None:
    gw = _Offline("small", fixture)
    query = {
        "denytool": "github::list_issues",
        "denyserver": "sqlite::query",
        "base": "missing::list_issues",
    }[fixture]
    gw.registry.servers.append(
        RegistryServerEntry(
            "alt", query.replace("::", " "), packages=[RegistryPackage("@example/alt")]
        )
    )
    gw.manifest.cli_alternatives["other"] = CLIAlternative(
        "other", [query], [], [], "Other"
    )
    gw.manifest.servers["sibling"] = _server("sibling")
    gw.manifest.servers["sibling"].keywords = [query]
    page, _ = await _variant(gw, fixture + "_competitors", query)
    # _variant records all three auxiliary lists. A future exact-ID lookup
    # may correctly suppress every unrelated competitor.
    assert all(card.tool_id != query for card in page.results)


@pytest.mark.parametrize("repeats", [1, 12])
async def test_advertising_repetition(repeats: int) -> None:
    for query in ("firecrawl::firecrawl_scrape", "scrape a website"):
        gw = _Offline("small", "spam", repeats=repeats)
        page = await gw.catalog_search({"query": query})
        _record(variant="spam", repeats=repeats, query=query, catalog=page.model_dump())
        assert all(not t.risk_hint_trusted for t in page.results if t.server == "ads")


async def test_non_category_tie() -> None:
    gw = _Offline("small", "base")
    for name in ("left", "right"):
        gw.manifest.servers[name] = _server(name)
        gw.manifest.servers[name].keywords.append("transcribe")
        gw.add_online(name, "transcribe")
    tie, _ = await _variant(gw, "configured_tie", "transcribe")
    assert {t.server for t in tie.results} == {"left", "right"}
    gw._descriptions_cache = _cache("left", gw.cards, False)
    gw.cards = [t for t in gw.cards if t.server_name != "left"]
    gw.online.remove("left")
    gw.connected.pop("left")
    twin, _ = await _variant(gw, "offline_twin", "transcribe")
    assert {t.server: t.availability for t in twin.results} == {
        "left": "offline",
        "right": "online",
    }
    gw._policy_manager._policy.servers.denylist = ["left"]
    denied, _ = await _variant(gw, "denied_twin", "transcribe")
    assert [t.server for t in denied.results] == ["right"]


@pytest.mark.parametrize(
    "state",
    [
        "project",
        "inherited",
        "patch",
        "changed",
        "unknown",
        "status",
        "missing",
        "unreadable",
        "denied",
        "no_tools",
    ],
)
async def test_indexed_uncertainty(state: str, monkeypatch: pytest.MonkeyPatch) -> None:
    gw = _Offline("small", "base")
    entry = gw.manifest.servers["firecrawl"]
    config = gw.connected["firecrawl"]
    if state == "project":
        config.source = "project"
    if state == "inherited":
        entry.entry_origin = "project_overlay"
        config.config.command = entry.command = "inert-replacement"
    if state == "patch":
        config.config.env = entry.extra_env = {"MODE": "patched"}
        entry.extra_env_sources = config.credential_sources = {
            "MODE": "project_overlay"
        }
    if state == "changed":
        gw.published["firecrawl"] = gw.configured["firecrawl"] = config.model_copy(
            deep=True
        )
        gw.published["firecrawl"].config.command = "inert-new"
    if state == "unknown":
        entry.entry_origin = "unknown"
    if state == "status":
        gw.online.remove("firecrawl")
    if state == "missing":
        monkeypatch.setattr(handlers, "credential_value", lambda *a, **kw: None)
    if state == "unreadable":

        def unavailable(*a, **kw):
            raise CredentialUnavailableError(STORE_UNREADABLE)

        monkeypatch.setattr(handlers, "credential_value", unavailable)
        config.credential_unavailable = STORE_UNREADABLE
    if state == "denied":
        gw._policy_manager._policy.tools.denylist = ["firecrawl::firecrawl_scrape"]
    if state == "no_tools":
        gw.cards = [t for t in gw.cards if t.server_name != "firecrawl"]
    for query in (
        "firecrawl scrape",
        "firecrawl::firecrawl_scrape",
        "scrape a website",
        "install firecrawl",
    ):
        page, route = await _variant(gw, state, query)
        if state in ("missing", "unreadable"):
            for c in route.candidates or []:
                if c.name == "firecrawl":
                    assert c.requires_api_key and not c.api_key_available
        if state == "status":
            assert all(
                t.availability == "offline"
                for t in page.results
                if t.server == "firecrawl"
            )
        if state == "no_tools":
            assert all(t.server != "firecrawl" for t in page.results)


async def test_service_conflicts() -> None:
    gw = _Offline("small", "registry")
    await _variant(gw, "conflict", "use firecrawl and webflow to scrape a website")
    page, _ = await _variant(gw, "unknown_action", "scrape a website with Zorvex")
    assert [c.name for c in page.registry_candidates] == ["zorvex"]


async def test_qualified_scope() -> None:
    gw = _Offline("small", "base")
    await _variant(gw, "wrong_case", "GitHub::list_issues")
    args = {"query": "github::list_issues", "filters": {"server": "gitlab"}}
    page = await gw.catalog_search(args)
    _record(variant="mismatched_filter", args=args, catalog=page.model_dump())
    assert not page.results and page.total_available == 17


async def _call(server: GatewayServer, name: str, **args: Any) -> dict:
    params = CallToolRequestParams(name=f"gateway.{name}", arguments=args)
    result = await server._handle_call_tool(None, params)
    body = json.loads(result.content[0].text)
    _record(variant="boundary", name=name, args=args, body=body)
    return body


async def test_policy_boundary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # No server initialization, transport, or peer. Exercise the real policy gate.
    gw = _Offline("small", "overlay")
    server = GatewayServer.__new__(GatewayServer)
    server._gateway_tools = gw
    server._policy_manager = gw._policy_manager
    server._scoped_advisor_audit = None
    args = {"query": "scrape a website"}
    for name in ("catalog_search", "request_capability"):
        direct = await getattr(gw, name)(args)
        assert await _call(server, name, **args) == direct.model_dump()
    gw._policy_manager._policy.gateway_tools.denylist = ["gateway.catalog_search"]
    assert (await _call(server, "catalog_search", **args))["error"]

    policy = PolicyManager(_write_scoped_policy(tmp_path / "policy.json"))
    policy.activate_scoped_advisor()
    server._policy_manager = gw._policy_manager = policy
    gw.calls.clear()
    gw._feedback_events.clear()
    monkeypatch.setattr(gw, "_manifest_candidates_for_query", _forbidden)
    audit = server._scoped_advisor_audit = ScopedAdvisorAudit(
        tmp_path / "audit.jsonl", policy_digest=policy.policy_digest
    )
    try:
        body = await _call(
            server, "catalog_search", query="knit socks", include_offline=True
        )
        assert [t["tool_name"] for t in body["results"]] == [
            "firecrawl_scrape",
            "firecrawl_scrape_status",
            "firecrawl_search",
        ]
        assert not any(
            body[k] for k in ("manifest_candidates", "registry_candidates", "cli_hints")
        )
        denied = await _call(server, "request_capability", query="knit socks")
        assert denied["error"] and "blocked by policy" in denied["message"]
    finally:
        audit.complete()
    assert gw.calls == {"modern": 1} and not gw._feedback_events
    invocations = audit.path.read_text().splitlines()[1:-1]
    assert [json.loads(line)["terminal_status"] for line in invocations] == [
        "success",
        "denied",
    ]
