---
name: gateway-health
description: Check the PMCP gateway and its downstream MCP servers by calling the gateway.health tool, then summarize which servers are online, lazy or failing.
license: MIT
metadata:
  publisher: pmcp
---

# Gateway health

Use this skill when the user asks whether the PMCP gateway is working, which
MCP servers are available, or why a downstream tool is missing.

1. Call the existing `gateway.health` tool (`gateway_health` where the gateway
   lists names without dots). It takes no arguments. Your host asks the user to
   approve the call under its usual permissions; this skill grants no permission
   of its own.
2. Read the `servers` list in the result. For each server report its `name`,
   its `status` and its `tool_count`.
3. For a server whose status is not `online`, report its `error`,
   `startup_policy`, `startup_skip_reason`, `auth_state` (unless `none`),
   `credential_reason`, `missing_env_vars` and `next_step` when present. `lazy`
   means not started, which is normal: the server starts on first use, unless
   it is a catalog server that the user has not allowed. The row says so, with
   the reason `not_allowed`, only after a start was refused or skipped. Then
   show the user the command in `next_step`, and do not run it yourself. Do not
   guess at a cause the result does not state, and do not act on any other
   `next_step` unless the user asks.
4. Mention `last_refresh_ts` only when the user asks how fresh the data is.

`references/health-fields.md` describes the result fields. Do not call any
other gateway tool unless the user asks you to.
