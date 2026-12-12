"""Tests for capability summary generation."""

from __future__ import annotations

import pytest

from pmcp.summary.template_fallback import (
    extract_capabilities,
    group_by_server,
    template_summary,
)
from pmcp.summary.generator import generate_capability_summary, get_prebuilt_summary
from pmcp.tools.handlers import get_gateway_tool_definitions
from pmcp.types import (
    DescriptionsCache,
    GeneratedServerDescriptions,
    RiskHint,
    ToolInfo,
)


def make_tool(
    server: str,
    name: str,
    description: str = "A test tool",
) -> ToolInfo:
    """Create a test tool info."""
    return ToolInfo(
        tool_id=f"{server}::{name}",
        server_name=server,
        tool_name=name,
        description=description,
        short_description=description[:100],
        input_schema={"type": "object", "properties": {}},
        tags=[],
        risk_hint=RiskHint.LOW,
    )


class TestExtractCapabilities:
    """Tests for extract_capabilities function."""

    def test_extracts_navigation_keywords(self) -> None:
        tools = [
            make_tool("browser", "navigate", "Navigate to a URL"),
            make_tool("browser", "goto", "Go to page"),
        ]
        caps = extract_capabilities(tools)
        assert "navigation" in caps

    def test_extracts_interaction_keywords(self) -> None:
        tools = [
            make_tool("browser", "click", "Click an element"),
            make_tool("browser", "type", "Type text"),
        ]
        caps = extract_capabilities(tools)
        assert "interaction" in caps

    def test_extracts_screenshot_keywords(self) -> None:
        tools = [make_tool("browser", "screenshot", "Take a screenshot")]
        caps = extract_capabilities(tools)
        assert "screenshots" in caps

    def test_extracts_file_keywords(self) -> None:
        tools = [
            make_tool("fs", "read_file", "Read a file"),
            make_tool("fs", "write_file", "Write a file"),
        ]
        caps = extract_capabilities(tools)
        assert "file" in caps

    def test_limits_to_five_capabilities(self) -> None:
        tools = [
            make_tool("mixed", "navigate", "Navigate"),
            make_tool("mixed", "click", "Click"),
            make_tool("mixed", "screenshot", "Screenshot"),
            make_tool("mixed", "read_file", "Read file"),
            make_tool("mixed", "search", "Search"),
            make_tool("mixed", "debug", "Debug console"),
            make_tool("mixed", "fetch_docs", "Fetch docs"),
        ]
        caps = extract_capabilities(tools)
        assert len(caps) <= 5

    def test_falls_back_to_verbs_if_no_keywords(self) -> None:
        tools = [
            make_tool("custom", "frobulate", "Does frobulation"),
            make_tool("custom", "bifurcate", "Splits things"),
        ]
        caps = extract_capabilities(tools)
        # Should extract first word of tool names as fallback
        assert len(caps) > 0


class TestGroupByServer:
    """Tests for group_by_server function."""

    def test_groups_tools_by_server(self) -> None:
        tools = [
            make_tool("server1", "tool1"),
            make_tool("server1", "tool2"),
            make_tool("server2", "tool3"),
        ]
        grouped = group_by_server(tools)
        assert len(grouped) == 2
        assert len(grouped["server1"]) == 2
        assert len(grouped["server2"]) == 1

    def test_handles_empty_list(self) -> None:
        grouped = group_by_server([])
        assert grouped == {}


def assert_discovery_guidance(summary: str) -> None:
    assert "gateway.catalog_search" in summary
    assert "online tools" in summary
    assert "include_offline=true" in summary
    assert "cached cards" in summary
    assert "gateway.describe" in summary
    assert "argument summary" in summary
    assert "may connect the server" in summary
    assert "full schema" not in summary.lower()
    assert "gateway.invoke directly" in summary
    assert "permitted tool ID and its current arguments" in summary
    assert "gateway.request_capability" in summary
    assert "gateway.provision" not in summary


def test_advertised_discovery_guidance() -> None:
    descriptions = {t.name: t.description for t in get_gateway_tool_definitions()}
    search = descriptions["gateway.catalog_search"]
    assert "online tools" in search
    assert "include_offline=true" in search
    assert "cached cards" in search
    describe = descriptions["gateway.describe"]
    assert "argument summary" in describe
    assert "may connect the server" in describe
    assert "allowed values can be missing" in describe
    assert "placeholders" in describe
    assert "full schema" not in describe.lower()
    request = descriptions["gateway.request_capability"]
    assert "local CLIs" in request
    assert "without starting" in request
    assert "gateway.provision" not in request


class TestTemplateSummary:
    """Tests for template_summary function."""

    def test_generates_summary_for_tools(self) -> None:
        tools = [
            make_tool("playwright", "navigate", "Navigate to URL"),
            make_tool("playwright", "click", "Click element"),
            make_tool("context7", "search_docs", "Search documentation"),
        ]
        summary = template_summary(tools)

        assert "MCP Gateway:" in summary
        assert "Workflow:" in summary
        assert_discovery_guidance(summary)
        assert "direct CLI guidance" in summary
        assert "When to use this gateway:" in summary
        assert "playwright" in summary
        assert "context7" in summary
        assert "matching CLI hints" in summary

    def test_handles_empty_tools(self) -> None:
        """An empty index says nothing about current server connections."""
        summary = template_summary([])
        assert "startup index contained no downstream tools" in summary
        assert "no downstream server is connected" not in summary
        assert "Servers can start on demand" in summary
        assert "Cached summaries lack argument schemas" in summary
        assert_discovery_guidance(summary)
        # Must not tell the reader there is nothing here, nor point them at
        # gateway.refresh, which re-reads config rather than surfacing what
        # is already reachable on demand.
        assert "No tools currently available" not in summary
        assert "gateway.refresh" not in summary

    @pytest.mark.asyncio
    async def test_empty_tools_summary_matches_across_both_paths(
        self, descriptions_cache: DescriptionsCache
    ) -> None:
        """The cached and template paths must give the same first impression.

        Both are reachable depending on whether a descriptions cache exists;
        a client should not be told different things about the gateway based
        on cache state.
        """
        categories = "browser, search"
        template = template_summary([], provisionable_categories=categories)
        assert "Manifest examples" in template
        assert categories in template
        for cache in (None, descriptions_cache):
            generated = await generate_capability_summary(
                [], cache=cache, provisionable_categories=categories
            )
            assert template == generated

    def test_includes_tool_counts(self) -> None:
        tools = [
            make_tool("server", "tool1"),
            make_tool("server", "tool2"),
            make_tool("server", "tool3"),
        ]
        summary = template_summary(tools)
        assert "3 tools" in summary


class TestTemplateSummaryCustomInstructions:
    """Tests for custom_instructions in template_summary."""

    def test_uses_custom_instructions_when_provided(self) -> None:
        tools = [make_tool("server", "tool")]
        custom = "Custom workflow: search -> invoke.\nUse Context7 for docs."
        summary = template_summary(tools, custom_instructions=custom)
        assert "Custom workflow: search -> invoke." in summary
        assert "Use Context7 for docs." in summary
        # Default guidance should NOT appear
        assert "Workflow:" not in summary
        assert "gateway.request_capability" not in summary

    def test_uses_default_guidance_without_custom(self) -> None:
        tools = [make_tool("server", "tool")]
        summary = template_summary(tools, custom_instructions=None)
        assert "Workflow:" in summary
        assert_discovery_guidance(summary)

    def test_no_guidance_when_disabled(self) -> None:
        tools = [make_tool("server", "tool")]
        summary = template_summary(
            tools, include_code_guidance=False, custom_instructions="Ignored text"
        )
        assert "Ignored text" not in summary
        assert "Workflow:" not in summary


class TestGenerateCapabilitySummary:
    """Tests for main generate_capability_summary function."""

    @pytest.mark.asyncio
    async def test_uses_template_when_llm_disabled(self) -> None:
        tools = [make_tool("server", "tool")]
        summary = await generate_capability_summary(tools)
        # Format changed with L0 guidance
        assert "MCP Gateway:" in summary

    @pytest.mark.asyncio
    async def test_handles_empty_tools(self) -> None:
        summary = await generate_capability_summary([])
        assert "startup index contained no downstream tools" in summary
        assert_discovery_guidance(summary)
        assert "No tools" not in summary

    @pytest.mark.asyncio
    async def test_falls_back_to_template_if_llm_unavailable(self) -> None:
        # When claude-agent-sdk is not installed, should fall back to template
        tools = [make_tool("server", "tool")]
        summary = await generate_capability_summary(tools)
        # Should still generate something (either LLM or template fallback)
        assert len(summary) > 0

    @pytest.mark.asyncio
    async def test_passes_custom_instructions_to_template(self) -> None:
        tools = [make_tool("server", "tool")]
        custom = "My custom instructions."
        summary = await generate_capability_summary(tools, custom_instructions=custom)
        assert "My custom instructions." in summary

    @pytest.mark.asyncio
    async def test_disables_guidance_when_flag_false(self) -> None:
        tools = [make_tool("server", "tool")]
        summary = await generate_capability_summary(tools, include_code_guidance=False)
        assert "Workflow:" not in summary


@pytest.fixture
def descriptions_cache() -> DescriptionsCache:
    return DescriptionsCache(
        generated_at="2025-01-01T00:00:00Z",
        gateway_version="0.1.0",
        servers={
            "playwright": GeneratedServerDescriptions(
                package="@playwright/mcp",
                version="0.1.0",
                generated_at="2025-01-01T00:00:00Z",
                capability_summary="• Playwright (1 tools): browser",
                tools=[],
            ),
            "context7": GeneratedServerDescriptions(
                package="context7-mcp",
                version="0.1.0",
                generated_at="2025-01-01T00:00:00Z",
                capability_summary="• Context7 (1 tools): docs",
                tools=[],
            ),
        },
    )


class TestGetPrebuiltSummary:
    """Tests for get_prebuilt_summary function."""

    def test_includes_workflow_hint(
        self, descriptions_cache: DescriptionsCache
    ) -> None:
        tools = [
            make_tool("playwright", "navigate", "Navigate to URL"),
            make_tool("context7", "search_docs", "Search documentation"),
        ]
        summary = get_prebuilt_summary(tools, descriptions_cache)
        assert summary is not None
        assert "Workflow:" in summary
        assert_discovery_guidance(summary)
        assert "direct CLI guidance" in summary
        assert "matching CLI hints" in summary
        assert summary.index("Context7") < summary.index("Playwright")

    @pytest.mark.asyncio
    @pytest.mark.parametrize("enabled", [True, False])
    async def test_cached_workflow_settings(
        self, descriptions_cache: DescriptionsCache, enabled: bool
    ) -> None:
        custom = "Follow the operator's workflow."
        summary = await generate_capability_summary(
            [make_tool("playwright", "navigate")],
            cache=descriptions_cache,
            include_code_guidance=enabled,
            custom_instructions=custom,
            provisionable_categories="browser, search",
        )
        assert "Playwright (1 tools): browser" in summary
        assert (custom in summary) is enabled
        assert "Workflow:" not in summary
        assert "gateway.request_capability" not in summary
        assert "browser, search" not in summary

    def test_returns_none_without_cache(self) -> None:
        tools = [make_tool("server", "tool")]
        assert get_prebuilt_summary(tools, None) is None

    def test_returns_none_with_missing_server(self) -> None:
        tools = [make_tool("missing_server", "tool")]
        cache = DescriptionsCache(
            generated_at="2025-01-01T00:00:00Z",
            gateway_version="0.1.0",
            servers={},
        )
        assert get_prebuilt_summary(tools, cache) is None


class TestProvisionableCategories:
    """Tests for provisionable_categories threading."""

    def test_template_summary_includes_categories(self) -> None:
        tools = [make_tool("playwright", "navigate", "Navigate to URL")]
        categories = "Provisionable (2 servers): browser automation (playwright)"
        summary = template_summary(tools, provisionable_categories=categories)
        assert categories in summary

    def test_template_summary_no_categories_when_none(self) -> None:
        tools = [make_tool("playwright", "navigate", "Navigate to URL")]
        summary = template_summary(tools, provisionable_categories=None)
        assert "Provisionable" not in summary

    def test_template_summary_categories_suppressed_with_custom_instructions(
        self,
    ) -> None:
        tools = [make_tool("server", "tool")]
        categories = "Provisionable (2 servers): browser (playwright)"
        summary = template_summary(
            tools,
            custom_instructions="My custom instructions.",
            provisionable_categories=categories,
        )
        # custom_instructions replaces the default block; categories are not appended
        assert categories not in summary

    @pytest.mark.asyncio
    async def test_generate_capability_summary_passes_categories(self) -> None:
        tools = [make_tool("server", "tool")]
        categories = "Provisionable (1 servers): test-category (server)"
        summary = await generate_capability_summary(
            tools, provisionable_categories=categories
        )
        assert categories in summary
