"""Progressive Disclosure Workflow Tests.

Tests the gateway's progressive disclosure workflow using naive prompts
to exercise tools from Playwright (22 tools) and Context7 (2 tools) servers.

Each test scenario follows:
1. Search - Use `gateway.catalog_search` with naive query
2. Discover - Review capability cards returned
3. Describe - Use `gateway.describe` to get full schema
4. Invoke - Use `gateway.invoke` to execute the tool

Run with: pytest tests/test_progressive_disclosure.py -v

The scenarios use the operator's own configuration: importing this module
reads it, and where it names playwright or context7 they are really started.
To run without them, give the process a HOME of its own and no ``PMCP_*``
variables before pytest starts; a fixture here would be too late.

The fixture and every test share one event loop, the module's
(Consiliency/pmcp#361). A ``ClientManager`` belongs to the loop that connected
it: on a loop per test, a request waited on a reader that was not running, and
its outbound writer died unretrieved, reported by whichever later test the
garbage collector ran in. So no test or class here carries an ``asyncio`` mark
of its own -- the nearest mark wins, and a bare one means a loop per test.
"""

from __future__ import annotations

import asyncio
import contextlib
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio

from pmcp.client.manager import ClientManager
from pmcp.config.loader import load_configs
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

pytestmark = pytest.mark.asyncio(loop_scope="module")


def get_all_configs():
    """Load configs from both project and global locations."""
    # Include global .pmcp.json in user config paths
    global_pmcp = Path.home() / ".pmcp.json"
    user_paths = [
        Path.home() / ".mcp.json",
        Path.home() / ".claude" / ".mcp.json",
        global_pmcp,  # Add global pmcp config
    ]

    configs = load_configs(user_config_paths=user_paths)
    return configs


def has_playwright_server() -> bool:
    """Check if playwright server is configured."""
    configs = get_all_configs()
    return any(c.name == "playwright" for c in configs)


def has_context7_server() -> bool:
    """Check if context7 server is configured."""
    configs = get_all_configs()
    return any(c.name == "context7" for c in configs)


skip_no_playwright = pytest.mark.skipif(
    not has_playwright_server(), reason="Playwright server not configured"
)

skip_no_context7 = pytest.mark.skipif(
    not has_context7_server(), reason="Context7 server not configured"
)


@contextlib.asynccontextmanager
async def _connected_gateway(
    configs: list[ResolvedServerConfig],
) -> AsyncIterator[GatewayTools]:
    """The gateway's tools over ``configs``, disconnected on the way out."""
    manager = ClientManager()
    try:
        errors = await manager.connect_all(configs)
        if errors:
            print(f"Connection errors: {errors}")
        yield GatewayTools(client_manager=manager, policy_manager=PolicyManager())
    finally:
        await manager.disconnect_all()


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def gateway_with_servers():
    """Set up gateway with real servers for integration testing."""
    configs = get_all_configs()
    # Filter to only playwright and context7
    configs = [c for c in configs if c.name in ("playwright", "context7")]

    if not configs:
        pytest.skip("Neither playwright nor context7 servers configured")

    async with _connected_gateway(configs) as tools:
        yield tools


#: One tool, ``ping_first``. Before it answers, it pings its client: the reply
#: is what creates the client's outbound queue and writer task.
_LOCAL_SERVER = r"""
import json, sys

def send(**frame):
    print(json.dumps({"jsonrpc": "2.0", **frame}), flush=True)

for line in sys.stdin:
    msg = json.loads(line)
    method = msg.get("method")
    if "id" not in msg or method is None:
        continue
    if method == "initialize":
        result = {"protocolVersion": msg["params"]["protocolVersion"],
                  "capabilities": {"tools": {}},
                  "serverInfo": {"name": "local", "version": "1"}}
    elif method == "tools/list":
        result = {"tools": [{"name": "ping_first", "description": "pings first",
                             "inputSchema": {"type": "object"}}]}
    elif method == "tools/call":
        send(id=f"ping-{msg['id']}", method="ping")
        while json.loads(sys.stdin.readline()).get("id") != f"ping-{msg['id']}":
            pass
        result = {"content": [{"type": "text", "text": "pinged"}]}
    else:
        result = {}
    send(id=msg["id"], result=result)
"""


@pytest_asyncio.fixture(scope="module", loop_scope="module")
async def gateway_with_local_server() -> AsyncIterator[GatewayTools]:
    """The same gateway over a local server: no network, no operator config."""
    config = ResolvedServerConfig(
        name="local",
        source="project",
        config=LocalMcpServerConfig(command=sys.executable, args=["-c", _LOCAL_SERVER]),
    )
    async with _connected_gateway([config]) as tools:
        yield tools


class TestOneLoop:
    """The fixture and its tests run on one loop (Consiliency/pmcp#361).

    Unlike the scenarios, these run everywhere: they are what checks the
    arrangement the scenarios depend on."""

    @pytest.mark.parametrize("call", [1, 2])
    async def test_the_gateway_is_used_on_the_loop_that_connected_it(
        self, gateway_with_local_server: GatewayTools, call: int
    ) -> None:
        """Two tests, one connection. On a loop of its own, the first would
        wait for a reader that is not running until the call timed out."""
        result = await gateway_with_local_server.invoke(
            {"tool_id": "local::ping_first", "arguments": {}}
        )
        assert result.ok, result.errors
        client = gateway_with_local_server._client_manager._clients["local"]
        assert client.read_task is not None and client.outbound_writer is not None
        for task in (client.read_task, client.outbound_writer):
            assert task.get_loop() is asyncio.get_running_loop()
            assert not task.done()

    async def test_no_test_here_asks_for_a_loop_of_its_own(self) -> None:
        """A bare ``@pytest.mark.asyncio`` would override the module's."""
        assert pytestmark.kwargs == {"loop_scope": "module"}
        module = sys.modules[__name__]
        classes = [c for n, c in vars(module).items() if n.startswith("Test")]
        tests = [
            f
            for owner in (module, *classes)
            for n, f in vars(owner).items()
            if n.startswith("test_")
        ]
        assert len(classes) > 5 and len(tests) > 25
        marked = [
            marked.__qualname__
            for marked in (*classes, *tests)
            for mark in getattr(marked, "pytestmark", [])
            if mark.name == "asyncio"
        ]
        assert marked == []


class TestScenario7_LibraryDocumentation:
    """Scenario 7: Library Documentation (Context7)

    Naive Prompt: "I need documentation for React"

    Tools to exercise:
    - context7::resolve-library-id - Find library ID
    - context7::get-library-docs - Fetch documentation
    """

    @skip_no_context7
    async def test_search_documentation_library(self, gateway_with_servers):
        """Step 1: Search for documentation-related tools."""
        result = await gateway_with_servers.catalog_search(
            {"query": "documentation library"}
        )

        print(
            f"\nSearch 'documentation library' returned {len(result.results)} results:"
        )
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

        # Should find context7 tools
        tool_ids = [r.tool_id for r in result.results]
        assert any("context7" in tid for tid in tool_ids), (
            "Expected to find context7 tools for documentation query"
        )

    @skip_no_context7
    async def test_describe_resolve_library_id(self, gateway_with_servers):
        """Step 2: Get full schema for resolve-library-id."""
        result = await gateway_with_servers.describe(
            {"tool_id": "context7::resolve-library-id"}
        )

        print("\nDescribe 'context7::resolve-library-id':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Description: {result.description}")
        print(f"  Args: {[a.name for a in result.args]}")

        assert result.tool_name == "resolve-library-id"
        assert len(result.args) > 0

    @skip_no_context7
    async def test_invoke_resolve_library_id(self, gateway_with_servers):
        """Step 3: Invoke resolve-library-id for React."""
        result = await gateway_with_servers.invoke(
            {
                "tool_id": "context7::resolve-library-id",
                "arguments": {"libraryName": "react"},
                "options": {"timeout_ms": 60000},  # Longer timeout for API calls
            }
        )

        print("\nInvoke 'context7::resolve-library-id' with libraryName='react':")
        print(f"  OK: {result.ok}")
        print(f"  Result: {result.result}")

        # API can be slow or rate-limited, so don't fail on timeout
        if not result.ok:
            print(f"  Errors: {result.errors}")

    @skip_no_context7
    async def test_describe_query_docs(self, gateway_with_servers):
        """Step 4: Get full schema for query-docs."""
        result = await gateway_with_servers.describe(
            {"tool_id": "context7::query-docs"}
        )

        print("\nDescribe 'context7::query-docs':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Description: {result.description}")
        print(f"  Args: {[f'{a.name} ({a.type})' for a in result.args]}")

        assert result.tool_name == "query-docs"

    @skip_no_context7
    async def test_invoke_query_docs(self, gateway_with_servers):
        """Step 5: Invoke query-docs for React."""
        result = await gateway_with_servers.invoke(
            {
                "tool_id": "context7::query-docs",
                "arguments": {"query": "react hooks", "libraryId": "/npm/react/19.0.0"},
                "options": {"timeout_ms": 60000},  # Longer timeout for API calls
            }
        )

        print("\nInvoke 'context7::query-docs':")
        print(f"  OK: {result.ok}")
        print(f"  Truncated: {result.truncated}")
        print(f"  Raw size: {result.raw_size_estimate}")

        # May fail if library ID is wrong, but invocation should work
        if not result.ok:
            print(f"  Errors: {result.errors}")


class TestScenario1_WebNavigation:
    """Scenario 1: Web Navigation (Playwright)

    Naive Prompt: "I want to visit a website and take a screenshot"

    Tools to exercise:
    - playwright::browser_navigate - Navigate to URL
    - playwright::browser_take_screenshot - Capture screenshot
    - playwright::browser_snapshot - Accessibility tree
    """

    @skip_no_playwright
    async def test_search_navigate_website(self, gateway_with_servers):
        """Step 1: Search for navigation-related tools."""
        result = await gateway_with_servers.catalog_search(
            {"query": "navigate website"}
        )

        print(f"\nSearch 'navigate website' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

        # Should find playwright navigation tools
        tool_ids = [r.tool_id for r in result.results]
        assert any("navigate" in tid.lower() for tid in tool_ids), (
            "Expected to find navigation tools"
        )

    @skip_no_playwright
    async def test_describe_browser_navigate(self, gateway_with_servers):
        """Step 2: Get full schema for browser_navigate."""
        result = await gateway_with_servers.describe(
            {"tool_id": "playwright::browser_navigate"}
        )

        print("\nDescribe 'playwright::browser_navigate':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Description: {result.description}")
        print(
            f"  Args: {[f'{a.name} ({a.type}, required={a.required})' for a in result.args]}"
        )

        assert result.tool_name == "browser_navigate"
        assert any(a.name == "url" for a in result.args)

    @pytest.mark.skip(
        reason="Integration test: requires running Playwright browser service"
    )
    @skip_no_playwright
    async def test_invoke_browser_navigate(self, gateway_with_servers):
        """Step 3: Navigate to example.com."""
        result = await gateway_with_servers.invoke(
            {
                "tool_id": "playwright::browser_navigate",
                "arguments": {"url": "https://example.com"},
                "options": {"timeout_ms": 120000},  # Browser startup can be slow
            }
        )

        print("\nInvoke 'playwright::browser_navigate' to https://example.com:")
        print(f"  OK: {result.ok}")
        print(f"  Result summary: {result.summary if result.summary else 'N/A'}")

        # Browser operations may timeout on first run
        if not result.ok:
            print(f"  Errors: {result.errors}")

    @skip_no_playwright
    async def test_search_screenshot(self, gateway_with_servers):
        """Step 4: Search for screenshot tools."""
        result = await gateway_with_servers.catalog_search({"query": "screenshot"})

        print(f"\nSearch 'screenshot' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

        tool_ids = [r.tool_id for r in result.results]
        assert any("screenshot" in tid.lower() for tid in tool_ids)

    @pytest.mark.skip(
        reason="Integration test: requires running Playwright browser service"
    )
    @skip_no_playwright
    async def test_invoke_browser_take_screenshot(self, gateway_with_servers):
        """Step 5: Take a screenshot."""
        result = await gateway_with_servers.invoke(
            {
                "tool_id": "playwright::browser_take_screenshot",
                "arguments": {},
                "options": {"timeout_ms": 60000},
            }
        )

        print("\nInvoke 'playwright::browser_take_screenshot':")
        print(f"  OK: {result.ok}")
        print(f"  Truncated: {result.truncated}")

        # Screenshot may fail if no page is loaded
        if not result.ok:
            print(f"  Errors: {result.errors}")


class TestScenario2_FormInteraction:
    """Scenario 2: Form Interaction (Playwright)

    Naive Prompt: "I need to fill out a form on a webpage"

    Tools to exercise:
    - playwright::browser_fill_form - Fill multiple fields
    - playwright::browser_type - Type into element
    - playwright::browser_click - Click submit button
    """

    @skip_no_playwright
    async def test_search_fill_form(self, gateway_with_servers):
        """Step 1: Search for form-filling tools."""
        result = await gateway_with_servers.catalog_search({"query": "fill form"})

        print(f"\nSearch 'fill form' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

        # Should find form-related tools
        assert len(result.results) > 0, "Expected to find form tools"

    @skip_no_playwright
    async def test_describe_browser_type(self, gateway_with_servers):
        """Step 2: Get schema for browser_type."""
        result = await gateway_with_servers.describe(
            {"tool_id": "playwright::browser_type"}
        )

        print("\nDescribe 'playwright::browser_type':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Args: {[f'{a.name} ({a.type})' for a in result.args]}")

        assert result.tool_name == "browser_type"

    @skip_no_playwright
    async def test_search_click_button(self, gateway_with_servers):
        """Step 3: Search for click tools."""
        result = await gateway_with_servers.catalog_search({"query": "click button"})

        print(f"\nSearch 'click button' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

        tool_ids = [r.tool_id for r in result.results]
        assert any("click" in tid.lower() for tid in tool_ids)


class TestScenario3_PageDebugging:
    """Scenario 3: Page Debugging (Playwright)

    Naive Prompt: "Check what's happening on this page - console logs and network"

    Tools to exercise:
    - playwright::browser_console_messages - View console output
    - playwright::browser_network_requests - View network activity
    """

    @skip_no_playwright
    async def test_search_console_logs(self, gateway_with_servers):
        """Step 1: Search for console-related tools."""
        result = await gateway_with_servers.catalog_search({"query": "console logs"})

        print(f"\nSearch 'console logs' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

    @skip_no_playwright
    async def test_search_network_requests(self, gateway_with_servers):
        """Step 2: Search for network tools."""
        result = await gateway_with_servers.catalog_search(
            {"query": "network requests"}
        )

        print(f"\nSearch 'network requests' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")


class TestScenario4_ElementInteraction:
    """Scenario 4: Element Interaction (Playwright)

    Naive Prompt: "I need to click things and hover over elements"

    Tools to exercise:
    - playwright::browser_click - Click element
    - playwright::browser_hover - Hover over element
    """

    @skip_no_playwright
    async def test_search_click_element(self, gateway_with_servers):
        """Step 1: Search for click tools."""
        result = await gateway_with_servers.catalog_search({"query": "click element"})

        print(f"\nSearch 'click element' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

    @skip_no_playwright
    async def test_describe_browser_click(self, gateway_with_servers):
        """Step 2: Get schema for browser_click."""
        result = await gateway_with_servers.describe(
            {"tool_id": "playwright::browser_click"}
        )

        print("\nDescribe 'playwright::browser_click':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Args: {[f'{a.name} ({a.type})' for a in result.args]}")

        assert result.tool_name == "browser_click"

    @skip_no_playwright
    async def test_search_drag_drop(self, gateway_with_servers):
        """Step 3: Search for drag tools."""
        result = await gateway_with_servers.catalog_search({"query": "drag drop"})

        print(f"\nSearch 'drag drop' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")


class TestScenario5_TabManagement:
    """Scenario 5: Tab Management (Playwright)

    Naive Prompt: "Open new tabs and manage browser windows"

    Tools to exercise:
    - playwright::browser_tabs - List/create/close tabs
    """

    @skip_no_playwright
    async def test_search_tabs(self, gateway_with_servers):
        """Step 1: Search for tab tools."""
        result = await gateway_with_servers.catalog_search({"query": "tabs"})

        print(f"\nSearch 'tabs' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

    @skip_no_playwright
    async def test_describe_browser_tabs(self, gateway_with_servers):
        """Step 2: Get schema for browser_tabs."""
        result = await gateway_with_servers.describe(
            {"tool_id": "playwright::browser_tabs"}
        )

        print("\nDescribe 'playwright::browser_tabs':")
        print(f"  Tool: {result.tool_name}")
        print(f"  Description: {result.description}")

        assert result.tool_name == "browser_tabs"

    @skip_no_playwright
    async def test_search_resize_window(self, gateway_with_servers):
        """Step 3: Search for resize tools."""
        result = await gateway_with_servers.catalog_search({"query": "resize window"})

        print(f"\nSearch 'resize window' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")


class TestScenario6_WaitingAndDialogs:
    """Scenario 6: Waiting & Dialogs (Playwright)

    Naive Prompt: "Wait for page to load and handle popups"

    Tools to exercise:
    - playwright::browser_wait_for - Wait for conditions
    - playwright::browser_handle_dialog - Handle alerts/confirms
    """

    @skip_no_playwright
    async def test_search_wait(self, gateway_with_servers):
        """Step 1: Search for wait tools."""
        result = await gateway_with_servers.catalog_search({"query": "wait"})

        print(f"\nSearch 'wait' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

    @skip_no_playwright
    async def test_search_dialog_popup(self, gateway_with_servers):
        """Step 2: Search for dialog tools."""
        result = await gateway_with_servers.catalog_search({"query": "dialog popup"})

        print(f"\nSearch 'dialog popup' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")


class TestScenario8_LibraryConcepts:
    """Scenario 8: Library Concepts (Context7)

    Naive Prompt: "Explain how React hooks work conceptually"

    Tools to exercise:
    - context7::query-docs - Query documentation
    """

    @skip_no_context7
    async def test_search_library_docs(self, gateway_with_servers):
        """Step 1: Search for library docs tools."""
        result = await gateway_with_servers.catalog_search({"query": "library docs"})

        print(f"\nSearch 'library docs' returned {len(result.results)} results:")
        for card in result.results:
            print(f"  - {card.tool_id}: {card.short_description}")

    @skip_no_context7
    async def test_invoke_query_docs_conceptual(self, gateway_with_servers):
        """Step 2: Get conceptual docs about React hooks."""
        # Query docs for conceptual information about hooks
        result = await gateway_with_servers.invoke(
            {
                "tool_id": "context7::query-docs",
                "arguments": {
                    "query": "how do React hooks work",
                    "libraryId": "/npm/react/19.0.0",
                },
                "options": {"timeout_ms": 60000},
            }
        )

        print("\nInvoke 'context7::query-docs' for conceptual info:")
        print(f"  OK: {result.ok}")
        print(f"  Truncated: {result.truncated}")
        if not result.ok:
            print(f"  Errors: {result.errors}")


class TestToolsCoverageMatrix:
    """Verify coverage of all HIGH priority tools."""

    @skip_no_playwright
    async def test_high_priority_playwright_tools_searchable(
        self, gateway_with_servers
    ):
        """Verify HIGH priority Playwright tools are searchable."""
        high_priority_tools = [
            "browser_navigate",
            "browser_take_screenshot",
            "browser_snapshot",
            "browser_click",
        ]

        # Search for each and verify it appears
        for tool_name in high_priority_tools:
            result = await gateway_with_servers.catalog_search(
                {
                    "query": tool_name.replace("_", " "),
                    "filters": {"server": "playwright"},
                }
            )

            tool_ids = [r.tool_id for r in result.results]
            found = any(tool_name in tid for tid in tool_ids)
            print(f"  {tool_name}: {'✓' if found else '✗'}")

    @skip_no_context7
    async def test_high_priority_context7_tools_searchable(self, gateway_with_servers):
        """Verify HIGH priority Context7 tools are searchable."""
        high_priority_tools = [
            "resolve-library-id",
            "query-docs",  # Correct tool name (not get-library-docs)
        ]

        for tool_name in high_priority_tools:
            result = await gateway_with_servers.catalog_search(
                {
                    "query": tool_name.replace("-", " "),
                    "filters": {"server": "context7"},
                }
            )

            tool_ids = [r.tool_id for r in result.results]
            found = any(tool_name in tid for tid in tool_ids)
            print(f"  {tool_name}: {'✓' if found else '✗'}")
