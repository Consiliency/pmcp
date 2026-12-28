"""Guidance configuration for code execution patterns.

This module handles loading and managing configuration for the code execution
guidance system that helps models use PMCP more effectively.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

import yaml

from pmcp.home_identity import home_path, optional_home_path
from pydantic import BaseModel, Field
from pmcp.argument_errors import exception_text
from pmcp.parsing import load_yaml

logger = logging.getLogger(__name__)


class GuidanceLayers(BaseModel):
    """The four guidance layers, as ``GuidanceConfig.level`` sets them.

    Derived, not a setting: the level preset overwrites all four after the
    file is read, so a value under ``layers:`` has no effect
    (Consiliency/pmcp#357).
    """

    mcp_instructions: bool = Field(
        default=True,
        description="L0: Workflow guidance in MCP server instructions (~120-350 tokens)",
    )
    code_hints: bool = Field(
        default=True,
        description="L1: Short code hints in capability cards (~8-12 tokens/card)",
    )
    code_snippets: bool = Field(
        default=False,
        description="L2: Minimal code examples in schema cards (~40-80 tokens/schema)",
    )
    methodology_resource: bool = Field(
        default=True, description="L3: Full methodology guide (lazy-loaded, 0 tokens)"
    )


class GuidanceConfig(BaseModel):
    """Configuration for code execution guidance system.

    This controls how much guidance PMCP provides to models about using
    code execution patterns. The default is "minimal" mode which provides
    basic guidance without bloating context.
    """

    level: Literal["off", "minimal", "standard"] = Field(
        default="minimal",
        description=(
            "Guidance level: "
            "'off' = none of L0-L3, 'minimal' = L0+L1, 'standard' = L0+L1+L2; "
            "both offer L3, which costs nothing until it is read"
        ),
    )
    layers: GuidanceLayers = Field(
        default_factory=GuidanceLayers,
        description=(
            "Set by 'level', which overwrites whatever is given here. "
            "To change a layer, change the level."
        ),
    )
    custom_instructions: str | None = Field(
        default=None,
        description="Custom L0 text replacing default workflow guidance. Capabilities list still auto-generated.",
    )
    max_hint_length: int = Field(
        default=8, description="Maximum characters for L1 code hints"
    )
    max_snippet_lines: int = Field(
        default=4, description="Maximum lines for L2 code snippets (if enabled)"
    )
    enable_telemetry: bool = Field(
        default=True,
        description=(
            "Enable PMCP feedback telemetry hints and submission workflow for failures"
        ),
    )
    enable_feedback_submission: bool = Field(
        default=False,
        description=(
            "Allow PMCP to POST feedback to GitHub on the operator's behalf. "
            "Off by default: telemetry turns the feedback workflow on, this turns "
            "the outbound act on, and an agent asking to submit is not authority "
            "to submit (Consiliency/pmcp#230)"
        ),
    )

    def __init__(self, **data):
        """Initialize guidance config and apply level presets."""
        super().__init__(**data)
        self._apply_level_preset()

    def _apply_level_preset(self):
        """Set every layer from ``level``, overwriting what the file gave."""
        if self.level == "off":
            self.layers.mcp_instructions = False
            self.layers.code_hints = False
            self.layers.code_snippets = False
            self.layers.methodology_resource = False
        elif self.level == "minimal":
            self.layers.mcp_instructions = True
            self.layers.code_hints = True
            self.layers.code_snippets = False
            self.layers.methodology_resource = True
        elif self.level == "standard":
            self.layers.mcp_instructions = True
            self.layers.code_hints = True
            self.layers.code_snippets = True
            self.layers.methodology_resource = True

    @property
    def include_mcp_instructions(self) -> bool:
        """Whether to include L0 workflow guidance in MCP server instructions."""
        return self.layers.mcp_instructions

    @property
    def include_code_hints(self) -> bool:
        """Whether to include L1 hints in capability cards."""
        return self.layers.code_hints

    @property
    def include_code_snippets(self) -> bool:
        """Whether to include L2 code examples in schema cards."""
        return self.layers.code_snippets

    @property
    def include_methodology_resource(self) -> bool:
        """Whether to register L3 methodology guide as a resource."""
        return self.layers.methodology_resource

    def estimated_token_cost(
        self, num_search_results: int = 15, num_describes: int = 1
    ) -> int:
        """Estimate total token overhead for guidance in a typical workflow.

        Args:
            num_search_results: Number of capability cards returned in search (default: 15)
            num_describes: Number of describe calls made (default: 1)

        Returns:
            Estimated total tokens consumed by guidance
        """
        total = 0

        if self.include_mcp_instructions:
            total += 80  # L0 workflow guidance; low, the text is ~120-350

        if self.include_code_hints:
            total += num_search_results * 10  # ~8-12 tokens per card

        if self.include_code_snippets:
            total += num_describes * 60  # ~40-80 tokens per schema

        # L3 resource is lazy-loaded, so 0 tokens unless explicitly requested

        return total


def load_guidance_config(config_path: Path | None = None) -> GuidanceConfig:
    """Load guidance configuration from YAML file.

    Args:
        config_path: Path to guidance config file. If None, looks for
                     ~/.claude/gateway-guidance.yaml

    Returns:
        GuidanceConfig instance with loaded or default settings
    """
    if config_path is None:
        # Only while the home directory is the operator's (Consiliency/pmcp#372
        # round 22); otherwise the defaults.
        found = optional_home_path(".claude", "gateway-guidance.yaml")
        if found is None:
            return GuidanceConfig()
        config_path = found

    if not config_path.exists():
        # Return default config (minimal mode)
        return GuidanceConfig()

    try:
        with open(config_path) as f:
            data = load_yaml(f, source="guidance config")

        if not data or "guidance" not in data:
            return GuidanceConfig()

        return GuidanceConfig(**data["guidance"])
    except Exception as e:
        # If config is invalid, log warning and use defaults
        # Never print: on the stdio transport, stdout is the protocol stream.
        logger.warning(
            f"Failed to load guidance config from {config_path}: {exception_text(e)}. "
            "Using default guidance config (minimal mode)"
        )
        return GuidanceConfig()


def create_default_guidance_config(output_path: Path | None = None) -> Path:
    """Create a default guidance configuration file.

    Args:
        output_path: Where to write the config. If None, writes to
                     ~/.claude/gateway-guidance.yaml

    Returns:
        Path where the config was written
    """
    if output_path is None:
        output_path = home_path(".claude", "gateway-guidance.yaml")

    output_path.parent.mkdir(parents=True, exist_ok=True)

    default_config = {
        "guidance": {
            "level": "minimal",
            "layers": {
                "mcp_instructions": True,
                "code_hints": True,
                "code_snippets": False,
                "methodology_resource": True,
            },
            "max_hint_length": 8,
            "max_snippet_lines": 4,
            "enable_telemetry": True,
            # Stated rather than left implicit: an operator reading their own
            # generated config can see the outbound switch exists and that it
            # is off, instead of having to know the model's default.
            "enable_feedback_submission": False,
        }
    }

    with open(output_path, "w") as f:
        yaml.dump(default_config, f, default_flow_style=False, sort_keys=False)

    return output_path


def set_telemetry_enabled(
    enabled: bool, config_path: Path | None = None
) -> tuple[GuidanceConfig, Path]:
    """Persist telemetry setting in guidance config and return updated config/path."""
    if config_path is None:
        config_path = home_path(".claude", "gateway-guidance.yaml")

    config_path.parent.mkdir(parents=True, exist_ok=True)

    data: dict[str, object] = {}
    if config_path.exists():
        try:
            loaded = load_yaml(config_path.read_text(), source="guidance config")
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    guidance_data = data.get("guidance")
    if not isinstance(guidance_data, dict):
        guidance_data = {}

    guidance_data["enable_telemetry"] = enabled
    data["guidance"] = guidance_data

    with open(config_path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)

    return (load_guidance_config(config_path), config_path)


def set_feedback_submission_enabled(
    enabled: bool, config_path: Path | None = None
) -> tuple[GuidanceConfig, Path]:
    """Persist the outbound-submission decision and return updated config/path.

    Mirrors :func:`set_telemetry_enabled` exactly, including its read-modify-write
    of the whole YAML document, so an operator's other settings survive a flip of
    this one switch. ``off`` writes an explicit ``False`` rather than removing the
    key: the file should record the decision, not the absence of one.

    The file is ``~/.claude/gateway-guidance.yaml`` -- user-scoped and outside any
    checkout, so a repository cannot ship its own consent (Consiliency/pmcp#230).
    """
    if config_path is None:
        config_path = home_path(".claude", "gateway-guidance.yaml")

    config_path.parent.mkdir(parents=True, exist_ok=True)

    data: dict[str, object] = {}
    if config_path.exists():
        try:
            loaded = load_yaml(config_path.read_text(), source="guidance config")
            if isinstance(loaded, dict):
                data = loaded
        except Exception:
            data = {}

    guidance_data = data.get("guidance")
    if not isinstance(guidance_data, dict):
        guidance_data = {}

    guidance_data["enable_feedback_submission"] = enabled
    data["guidance"] = guidance_data

    with open(config_path, "w") as f:
        yaml.dump(data, f, default_flow_style=False, sort_keys=False)

    return (load_guidance_config(config_path), config_path)
