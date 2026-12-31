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
2. Read the `servers` list in the result. It has a row for every server in
   pmcp's catalog too. For each row, use the first line that fits:
   - `startup_source` is not `manifest`, or is null: report it, also when it is
     `lazy` or denied by policy.
   - `startup_skip_reason` is `policy_denied`: only count it, as denied.
   - `status` is not `lazy`, `auth_state` is not `none`, or one of
     `startup_skip_reason`, `error`, `credential_reason`, `missing_env_vars` and
     `next_step` is neither null nor empty: report it.
   - Any other row: only count it, as not started.

   To report a server, give its `name`, `status` and `tool_count`. Give the two
   counts as numbers. Name a counted server only if the user asks about it, or
   asks for all servers.
3. For a server you report whose status is not `online`, add its `error`,
   `startup_policy`, `startup_skip_reason`, `auth_state` (unless `none`),
   `credential_reason`, `missing_env_vars` and `next_step` when present. `lazy`
   means not started, which is normal: the server starts on first use, unless
   it is a catalog server that the user has not allowed, or a key or another
   variable that it needs is missing. The row may not say that one is missing.
   It says that a server is not allowed, with the reason `not_allowed`, only
   after a start was refused or skipped. Then, and with the `credential_reason`
   `project_configured` or `own_command_line`, show the user the `next_step`,
   and do not carry it out yourself. Do not guess at a cause the result does not
   state, and do not act on any other `next_step` unless the user asks.
4. Mention `last_refresh_ts` only when the user asks how fresh the data is.

`references/health-fields.md` describes the result fields. Do not call any
other gateway tool unless the user asks you to.
