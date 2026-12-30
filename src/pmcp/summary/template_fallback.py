"""Template-based capability summary generation.

Used when a complete set of cached server descriptions is unavailable.
"""

from __future__ import annotations

import re
from collections import defaultdict
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

    from pmcp.types import ToolInfo


# Common capability keywords to extract from tool names/descriptions
CAPABILITY_KEYWORDS = {
    "navigation": [
        "navigate",
        "goto",
        "visit",
        "url",
        "page",
        "back",
        "forward",
        "reload",
    ],
    "interaction": [
        "click",
        "type",
        "input",
        "fill",
        "select",
        "submit",
        "press",
        "scroll",
    ],
    "screenshots": ["screenshot", "capture", "snapshot", "image", "visual"],
    "debugging": ["console", "network", "debug", "inspect", "devtools", "log"],
    "content": ["read", "get", "fetch", "extract", "text", "content", "html"],
    "file": ["file", "read", "write", "create", "delete", "directory", "path"],
    "search": ["search", "find", "query", "lookup", "grep"],
    "documentation": ["docs", "documentation", "api", "reference", "library"],
}


def extract_capabilities(tools: list[ToolInfo]) -> list[str]:
    """Extract capability keywords from tool names and descriptions."""
    text = " ".join(f"{t.tool_name} {t.short_description}".lower() for t in tools)

    found_capabilities = []
    for capability, keywords in CAPABILITY_KEYWORDS.items():
        if any(kw in text for kw in keywords):
            found_capabilities.append(capability)

    # If no known capabilities found, extract unique verbs from tool names
    if not found_capabilities:
        verbs = set()
        for tool in tools:
            # Extract first word (usually a verb) from tool name
            parts = re.split(r"[_\-\s]", tool.tool_name.lower())
            if parts:
                verbs.add(parts[0])
        found_capabilities = list(verbs)[:5]

    return found_capabilities[:5]  # Limit to 5 capabilities


def group_by_server(tools: list[ToolInfo]) -> dict[str, list[ToolInfo]]:
    """Group tools by their server name."""
    by_server: dict[str, list[ToolInfo]] = defaultdict(list)
    for tool in tools:
        by_server[tool.server_name].append(tool)
    return dict(by_server)


_INVOKE_HINT = (
    "Use gateway.invoke directly if you know the permitted tool ID "
    "and its current arguments."
)
_OFFLINE_HINT = "Set include_offline=true to include cached cards when available."


def _default_guidance(
    *,
    empty: bool,
    is_gateway_tool_allowed: Callable[[str], bool] | None,
    spell_gateway_tools: Callable[[str], str] | None,
    provisionable_categories: str | None,
) -> tuple[str, str | None]:
    """Build the workflow and footer using only permitted gateway controls."""

    def allowed(name: str) -> bool:
        return is_gateway_tool_allowed is None or is_gateway_tool_allowed(name)

    search = allowed("gateway.catalog_search")
    describe = allowed("gateway.describe")
    invoke = allowed("gateway.invoke")
    request = allowed("gateway.request_capability")
    if not (search or describe or invoke or request):
        return "", None

    lines: list[str] = []
    footer = None

    if empty:
        lines.append(
            "Servers can start on demand. Use the controls your policy permits."
        )
        if search:
            lines.append(
                f"  - gateway.catalog_search finds online tools. {_OFFLINE_HINT}"
            )
        if describe:
            lines.append(
                "  - gateway.describe gives an argument summary and may connect "
                "the server. Cached summaries lack argument schemas."
            )
        if invoke:
            lines.append(f"  - {_INVOKE_HINT}")
        if request:
            lines.append(
                "  - gateway.request_capability can suggest a local CLI or server "
                "without starting the server."
            )
    else:
        workflow = []
        if invoke:
            workflow.append(_INVOKE_HINT)
        if search:
            workflow.append("Find unfamiliar tools with gateway.catalog_search.")
            footer = (
                "gateway.catalog_search lists online tools and may return matching CLI "
                f"hints. {_OFFLINE_HINT}"
            )
        if describe:
            workflow.append(
                "For an argument summary, use gateway.describe, which may connect "
                "the server. Check the downstream contract for missing constraints."
            )
        if workflow:
            lines.append("Workflow: " + " ".join(workflow))
        if request:
            if workflow:
                lines.append("")
            lines.append("When to use this gateway:")
            lines.append("• Web scraping, search, or data extraction")
            lines.append("• Browser automation or testing")
            lines.append("• External APIs (GitHub, Slack, Linear, Notion, etc.)")
            lines.append("• Database queries (Postgres, SQLite, Qdrant)")
            lines.append("• Library documentation lookup")
            lines.append("• Other operations supported by your integrations")
            lines.append("")
            lines.append(
                "For direct CLI guidance or server suggestions, describe your "
                "task to gateway.request_capability. Check permissions and "
                "existing connections before considering setup."
            )

    # Only pmcp's own words: not the manifest's names below, nor the operator's
    # or a downstream's text, which `_render_summary` adds as they are.
    if spell_gateway_tools is not None:
        lines = [spell_gateway_tools(line) for line in lines]
        footer = spell_gateway_tools(footer) if footer is not None else None

    if request and provisionable_categories:
        if empty:
            lines.append("")
        lines.append(f"Manifest examples — {provisionable_categories}")
    return "\n".join(lines), footer


def _render_summary(
    capabilities: list[str] | None,
    *,
    cached: bool,
    include_code_guidance: bool,
    custom_instructions: str | None,
    provisionable_categories: str | None,
    is_gateway_tool_allowed: Callable[[str], bool] | None,
    spell_gateway_tools: Callable[[str], str] | None,
) -> str:
    """Render a startup snapshot with optional guidance.

    Cached descriptions can be blank even for indexed tools, so only None
    indicates an empty index.
    """
    # Even an empty override replaces all defaults. Keep operator text verbatim.
    guidance = custom_instructions if include_code_guidance else None
    footer = None
    if include_code_guidance and custom_instructions is None:
        guidance, footer = _default_guidance(
            empty=capabilities is None,
            is_gateway_tool_allowed=is_gateway_tool_allowed,
            spell_gateway_tools=spell_gateway_tools,
            provisionable_categories=provisionable_categories,
        )

    if capabilities is None:
        lines = ["MCP Gateway: the startup index contained no downstream tools."]
    elif cached:
        lines = ["MCP Gateway: cached summaries for servers indexed at startup."]
        lines.extend(capabilities)
    else:
        lines = ["MCP Gateway: Progressive tool discovery"]

    if guidance:
        lines.extend(["", guidance])
    if capabilities is not None and not cached:
        lines.extend(["", "Capabilities indexed at startup:", *capabilities])
    if footer:
        lines.extend(["", footer])
    return "\n".join(lines)


def template_summary(
    tools: list[ToolInfo],
    include_code_guidance: bool = True,
    custom_instructions: str | None = None,
    provisionable_categories: str | None = None,
    *,
    is_gateway_tool_allowed: Callable[[str], bool] | None = None,
    spell_gateway_tools: Callable[[str], str] | None = None,
) -> str:
    """Summarize indexed capabilities with optional, policy-aware workflow hints."""
    lines = []
    for server_name, server_tools in sorted(group_by_server(tools).items()):
        capabilities = extract_capabilities(server_tools)
        cap_str = ", ".join(capabilities) if capabilities else "various tools"
        lines.append(f"• {server_name} ({len(server_tools)} tools): {cap_str}")

    return _render_summary(
        lines if tools else None,
        cached=False,
        include_code_guidance=include_code_guidance,
        custom_instructions=custom_instructions,
        provisionable_categories=provisionable_categories,
        is_gateway_tool_allowed=is_gateway_tool_allowed,
        spell_gateway_tools=spell_gateway_tools,
    )
