"""The two spellings of a gateway tool's name (Consiliency/pmcp#368).

``gateway.invoke`` is the name of a gateway tool everywhere inside pmcp: the
registry, policy, dispatch, audit records and logs. Some hosts accept only
``^[a-zA-Z0-9_-]{1,64}$``, so an operator can have the tools advertised as
``gateway_invoke`` (``PMCP_HOST_SAFE_TOOL_NAMES``).

This module is the one mapping between the two (`PolicyManager` alone also reads
a denial written in the second spelling, so that it does not fail open):

- a call's name is mapped to the dotted one on arrival, whatever is advertised
  (:func:`canonical_tool_name`);
- what a caller reads is written with dotted names and respelled as it leaves
  (:func:`host_safe_tool`, :func:`host_safe_text`,
  :func:`respell_result`), so no text is written twice.

Only the exact names in the registry have a second spelling. ``gateway_x``, a
downstream ``server::gateway_invoke`` and ``server::gateway.invoke`` are never
touched.
"""

from __future__ import annotations

import re
from typing import Any

from mcp.types import Tool
from pydantic import BaseModel

from pmcp.tools.handlers import GATEWAY_TOOL_INPUT_MODELS
from pmcp.types import AuthChallengeInfo, GatewayAuditEvent, UrlElicitationInfo


def host_safe_name(name: str) -> str:
    """The spelling of a gateway tool's name that has no dot."""
    return name.replace(".", "_")


_DOTTED_NAMES: dict[str, str] = {
    host_safe_name(name): name for name in GATEWAY_TOOL_INPUT_MODELS
}

#: A registered name standing alone. Not one inside a longer name, a path or a
#: tool id (``server::gateway.invoke`` is a downstream's tool), and not one after
#: a single quote: pmcp's texts quote server names that way
#: (``server_name='gateway.health'``), never its own tools.
_NAME_IN_TEXT = re.compile(
    r"(?<![\w.:/@'-])(?:"
    + "|".join(re.escape(name) for name in GATEWAY_TOOL_INPUT_MODELS)
    + r")(?![\w-])"
)

#: The output fields that hold pmcp's own words to the caller, where a tool is
#: named as the caller must call it. Everything else is data and is left alone:
#: results, tasks, schemas, tool cards, downstream descriptions, issue bodies.
#: ``error``, ``errors`` and ``message`` can also quote a downstream's error inside pmcp's
#: sentence; a bare gateway tool name in that quote is respelled with the rest.
_GUIDANCE_FIELDS = frozenset(
    {
        "auth_tool",
        "code_snippet",
        "env_instructions",
        "error",
        "errors",
        "feedback_hint",
        "invoke_as",
        "message",
        "next_step",
        "primary_next_action",
        "provision_tool",
        "recommendation",
        "request_capability_tool",
        "safety_notes",
        "search_guidance",
    }
)


def canonical_tool_name(name: str) -> str:
    """The dotted name of a gateway tool called by either spelling; any other
    name unchanged."""
    return _DOTTED_NAMES.get(name, name)


def host_safe_text(text: str) -> str:
    """``text`` with every gateway tool it names spelled without a dot."""
    return _NAME_IN_TEXT.sub(lambda match: host_safe_name(match[0]), text)


def _host_safe_strings(value: Any) -> Any:
    if isinstance(value, str):
        return host_safe_text(value)
    if isinstance(value, dict):
        return {key: _host_safe_strings(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_host_safe_strings(item) for item in value]
    return value


def host_safe_tool(tool: Tool) -> Tool:
    """A copy of a gateway tool's definition in the dot-free spelling.

    Rebuilt from its own dump, so the copy is validated like the original and
    every other field, set or unset, stays as it was.
    """
    fields = tool.model_dump(by_alias=True, exclude_unset=True)
    fields["name"] = host_safe_name(tool.name)
    for key in ("description", "inputSchema"):
        if key in fields:
            fields[key] = _host_safe_strings(fields[key])
    return Tool.model_validate(fields)


def respell_result(output: Any, dumped: Any) -> None:
    """Respell, in place, the guidance fields of ``dumped``, the serialized
    form of the gateway tool output ``output``.

    The model says which fields are pmcp's own, so a key of the same name
    inside a downstream's result is never mistaken for one. Audit events keep
    the dotted name, like every other audit record.
    """
    if not isinstance(output, BaseModel) or not isinstance(dumped, dict):
        return
    if isinstance(output, GatewayAuditEvent):
        return
    for field in type(output).model_fields:
        if field not in dumped:
            continue
        # The one `message` and the one `error` that are the downstream
        # server's own text.
        relayed = (field == "message" and isinstance(output, UrlElicitationInfo)) or (
            field == "error" and isinstance(output, AuthChallengeInfo)
        )
        if field in _GUIDANCE_FIELDS and not relayed:
            dumped[field] = _host_safe_strings(dumped[field])
            continue
        value, copy = getattr(output, field), dumped[field]
        if isinstance(value, BaseModel):
            respell_result(value, copy)
        elif isinstance(value, list) and isinstance(copy, list):
            for item, item_copy in zip(value, copy):
                respell_result(item, item_copy)
        elif isinstance(value, dict) and isinstance(copy, dict):
            for key, item in value.items():
                respell_result(item, copy.get(key))
