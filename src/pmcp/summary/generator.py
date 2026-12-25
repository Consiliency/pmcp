"""Main entry point for capability summary generation.

Tries the pre-built cache first, then falls back to template-based summaries.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from pmcp.summary.template_fallback import _render_summary, template_summary

if TYPE_CHECKING:
    from collections.abc import Callable

    from pmcp.types import DescriptionsCache, ToolInfo

logger = logging.getLogger(__name__)


def get_prebuilt_summary(
    tools: list[ToolInfo],
    cache: DescriptionsCache | None = None,
    include_code_guidance: bool = True,
    custom_instructions: str | None = None,
    provisionable_categories: str | None = None,
    *,
    is_gateway_tool_allowed: Callable[[str], bool] | None = None,
    spell_gateway_tools: Callable[[str], str] | None = None,
) -> str | None:
    """Try to build summary from pre-built cache.

    Args:
        tools: List of tools (to get server names)
        cache: Pre-built descriptions cache
        include_code_guidance: Whether to include L0 workflow guidance
        custom_instructions: Custom L0 text replacing default workflow guidance
        provisionable_categories: Manifest examples for capability requests
        is_gateway_tool_allowed: Policy check for default control hints
        spell_gateway_tools: Names gateway tools in the default hints as advertised

    Returns:
        Summary string if all servers found in cache, None otherwise
    """
    if not cache:
        return None

    # Get unique servers from tools
    server_names = set(t.server_name for t in tools)

    # Check if all servers have cached summaries
    missing = [s for s in server_names if s not in cache.servers]
    if missing:
        logger.debug(f"Missing cached summaries for: {missing}")
        return None

    # Build summary from cached capability_summary fields
    lines = []
    for name in sorted(server_names):
        desc = cache.servers[name]
        # Add each line from capability_summary
        for line in desc.capability_summary.strip().split("\n"):
            if line.strip():
                lines.append(line.strip())

    return _render_summary(
        lines if tools else None,
        cached=True,
        include_code_guidance=include_code_guidance,
        custom_instructions=custom_instructions,
        provisionable_categories=provisionable_categories,
        is_gateway_tool_allowed=is_gateway_tool_allowed,
        spell_gateway_tools=spell_gateway_tools,
    )


async def generate_capability_summary(
    tools: list[ToolInfo],
    cache: DescriptionsCache | None = None,
    include_code_guidance: bool = True,
    custom_instructions: str | None = None,
    provisionable_categories: str | None = None,
    *,
    is_gateway_tool_allowed: Callable[[str], bool] | None = None,
    spell_gateway_tools: Callable[[str], str] | None = None,
) -> str:
    """Generate a capability summary for MCP tools.

    Priority:
    1. Pre-built cache (if available for all servers)
    2. Template-based fallback

    Args:
        tools: List of tools to summarize
        cache: Pre-built descriptions cache
        include_code_guidance: Whether to include L0 workflow guidance
        custom_instructions: Custom L0 text replacing default workflow guidance
        provisionable_categories: Manifest examples for capability requests
        is_gateway_tool_allowed: Policy check for default control hints
        spell_gateway_tools: Names gateway tools in the default hints as advertised

    Returns:
        Human-readable capability summary for MCP instructions
    """
    if tools and cache:
        prebuilt = get_prebuilt_summary(
            tools,
            cache,
            include_code_guidance=include_code_guidance,
            custom_instructions=custom_instructions,
            provisionable_categories=provisionable_categories,
            is_gateway_tool_allowed=is_gateway_tool_allowed,
            spell_gateway_tools=spell_gateway_tools,
        )
        if prebuilt:
            logger.info("Using pre-built capability summary from cache")
            return prebuilt

    logger.info("Generating template-based capability summary")
    return template_summary(
        tools,
        include_code_guidance=include_code_guidance,
        custom_instructions=custom_instructions,
        provisionable_categories=provisionable_categories,
        is_gateway_tool_allowed=is_gateway_tool_allowed,
        spell_gateway_tools=spell_gateway_tools,
    )
