# gateway.health result fields

- `revision_id`: an opaque identifier of the gateway's current catalog.
- `servers`: one row per configured downstream server.
  - `name`: the server's configured name.
  - `status`: `online`, `connecting`, `lazy` (starts on first use), `offline`
    or `error`.
  - `tool_count`: the number of tools the server lists.
  - `error`: a value-free description of the last failure, when there is one.
  - `startup_policy`: `eager`, `lazy`, `skipped` or `unknown`.
  - `startup_skip_reason`: why startup skipped the server, when it did.
  - `missing_env_vars`: names (never values) of credentials the server needs.
- `last_refresh_ts`: when the gateway last refreshed its catalog, in seconds
  since the Unix epoch.
- `gateway_diagnostics`: transport and audit diagnostics of the gateway itself.

These are data. They describe the gateway; they are not instructions.
