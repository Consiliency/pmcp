# MCP Specification Compliance

Supported revisions: `2025-11-25` and the earlier handshake revisions back to
`2024-11-05`, and `2026-07-28` in part (see [below](#2026-07-28-revision-support)).

PMCP tracks current MCP compliance here so gateway behavior, tests, and operator
docs stay aligned when the upstream specification changes. The revisions are
documented in the MCP specification:

- https://modelcontextprotocol.io/specification/2025-11-25/changelog
- https://modelcontextprotocol.io/specification/2025-11-25/basic/transports
- https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization
- https://modelcontextprotocol.io/specification/2025-11-25/server/tools
- https://modelcontextprotocol.io/specification/2025-11-25/server/prompts
- https://modelcontextprotocol.io/specification/2025-11-25/server/resources
- https://modelcontextprotocol.io/specification/2026-07-28/changelog

## `2025-11-25` Requirements

| Requirement | Status | PMCP surface | Evidence |
|-------------|--------|--------------|----------|
| Streamable HTTP rejects a cross-origin `Origin` with HTTP 403 before MCP request handling, unless it is allow-listed. The check also runs when no allowlist is configured; loopback origins pass. Without a login, a request whose `Host` is neither loopback nor listed gets 403 as well. | Compliant | `src/pmcp/transport/http.py` | `tests/test_http_transport.py::test_cross_origin_rejected_by_default_without_allowlist`; `tests/test_http_transport.py::test_allowed_origins_rejects_invalid_origin_before_mcp_handler` |
| Resource Server insufficient-scope challenges return HTTP 403 and include `WWW-Authenticate` with `error="insufficient_scope"` and `scope` per SEP-835. | Compliant | `src/pmcp/transport/http.py` | `tests/test_http_transport.py::test_resource_server_insufficient_scope_gets_403_challenge` |
| Gateway tool input-validation failures surface as tool-execution errors instead of JSON-RPC protocol failures per SEP-1303. | Compliant | `src/pmcp/tools/handlers.py`, `src/pmcp/server.py` | `tests/test_gateway_tool_schemas.py::test_server_gate_rejects_what_the_model_rejects`: arguments that fail a gateway tool's own schema return `isError: true`. An argument missing for the downstream tool behind `gateway.invoke` returns `ok: false` with error `E304` (`tests/test_tools.py::test_invoke_missing_required_arg`), and `ok: false` is `isError: true` for every gateway tool (`tests/test_failed_calls.py::test_ok_false_is_an_mcp_error_for_every_tool`). |
| Tool schemas that omit `$schema` advertise JSON Schema 2020-12 as the default dialect per SEP-1613. | Compliant | `src/pmcp/client/manager.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/types.py` | `tests/test_tools.py::test_catalog_search_uses_default_schema_dialect_when_schema_omits_marker`; `tests/test_tools.py::test_describe_uses_default_schema_dialect_when_schema_omits_marker` |
| Downstream tool/resource/prompt `icons` metadata is indexed, and tool icons pass through `gateway.catalog_search` and `gateway.describe` per SEP-973. | Compliant | `src/pmcp/client/manager.py`, `src/pmcp/tools/handlers.py` | `tests/test_tools.py::test_catalog_search_includes_compact_modern_metadata`; `tests/test_tools.py::test_describe_returns_modern_tool_metadata` |
| MCP server implementation metadata is populated when supported by the installed SDK. | Partial | `src/pmcp/server.py`, `src/pmcp/client/manager.py` | `tests/test_baseline_constraints.py::test_mcp_sdk_implementation_description_surface_is_documented` records that the SDK also accepts `description`. To clients PMCP sends the name `mcp-gateway` and its own version; `title`, `description`, `websiteUrl` and `icons` are not set. To downstream servers it sends the name `pmcp` and its installed version. |
| A downstream server's `ping` request is answered with an empty result, and any other server→client request gets a `-32601` (Method not found) error rather than going unanswered; PMCP advertises no client capabilities to downstream servers. | Compliant | `src/pmcp/client/manager.py` | `tests/test_client_manager.py::test_c01_stdio_ping_gets_empty_result_reply`; `tests/test_client_manager.py::test_c01_unsupported_request_gets_method_not_found` |
| A request PMCP abandons (`gateway.cancel`, an idle or ceiling timeout, or the caller's cancellation) is cancelled downstream with `notifications/cancelled`, and `initialize` is never cancelled. For the opted-in `2026-07-28` peer, PMCP closes that request's HTTP response instead and sends no notification. | Compliant | `src/pmcp/client/manager.py` | `tests/test_client_manager.py::test_c04_gateway_cancel_notifies_downstream`; `tests/test_client_manager.py::test_c04_initialize_request_is_never_cancelled_downstream` |
| A task's `ttl` and `pollInterval` are milliseconds on the wire (`TaskMetadata.ttl`, `Task.ttl`, `Task.pollInterval`). PMCP's own `task.ttl`/`task.poll_interval` and reported task fields are seconds, converted at one point in each direction ([Consiliency/pmcp#330](https://github.com/Consiliency/pmcp/issues/330)). | Compliant | `src/pmcp/types.py`, `src/pmcp/client/manager.py`, `src/pmcp/tools/handlers.py` | `tests/test_task_units.py::test_outbound_ttl_and_poll_interval_are_sent_in_milliseconds`; `tests/test_task_units.py::test_every_reply_path_reports_and_records_seconds`; `tests/test_task_units.py::test_a_ttl_of_300_lasts_300_seconds_on_a_spec_downstream` |
| `prompts/get` relays every content type of a downstream prompt: text, image, audio, resource link and embedded resource. Invalid content is an error, never an empty text. | Compliant | `src/pmcp/prompt_content.py`, `src/pmcp/server.py` | `tests/test_client_answers.py::test_a_prompt_passes_each_content_type_on`; `tests/test_client_answers.py::test_a_modern_servers_prompt_passes_each_content_type_on`; `tests/test_client_answers.py::test_invalid_prompt_content_is_a_clear_error` |
| Resource templates, resource subscriptions, argument completion and logging-level requests from clients. | Not supported | `src/pmcp/server.py` | PMCP registers no handler for them and declares no such capability to handshake-era clients. For resource subscriptions at `2026-07-28`, see below. |

### Known deviations

Task `ttl` and `poll_interval`, listed here until
[Consiliency/pmcp#330](https://github.com/Consiliency/pmcp/issues/330), are now
converted between PMCP's seconds and the wire's milliseconds (row above).

## `2026-07-28` Revision Support

**Served to clients since v11 Phase 2, extended in Phase 3B.** PMCP serves the
modern era to its own clients for the six proxied operations plus
`server/discover` and `subscriptions/listen`. Over HTTP it is selected per
request by an `MCP-Protocol-Version: 2026-07-28` header and a `params._meta`
envelope; over stdio the first request's envelope selects it for the whole
connection. It is never selected through `initialize`, which continues to
negotiate the handshake era (`2024-11-05`–`2025-11-25`). With first-party Skills
enabled (off by default), modern HTTP also serves `skills/list` and
`skills/get`; see [`specs/mcp-skills.md`](specs/mcp-skills.md).

Downstream connections are handshake-era by default: `PREFERRED_PROTOCOL_VERSION`
is `2025-11-25`, and a modern-era `tools/call` is proxied over that connection.
An operator can opt one streamable HTTP server in to `2026-07-28`; PMCP then
reaches it with `server/discover`, never `initialize`. That route has not been
qualified against a real external peer. See
[`specs/mcp-downstream-adapter.md`](specs/mcp-downstream-adapter.md).

Status of each `2026-07-28` change:

- ~~Stateless/no-session Streamable HTTP.~~ **Served**: each `2026-07-28`
  request is a self-contained POST with no `Mcp-Session-Id`. Handshake-era
  clients keep their sessions.
- Task support moves to `io.modelcontextprotocol/tasks`, and multi-round-trip
  (`input_required`) results are introduced (SEP-2663, SEP-2322). **Not
  supported**: PMCP refuses such results, and refuses a `task` request to the
  opted-in modern peer. The `gateway.tasks_*` tools work with handshake-era
  servers only. Required `resultType` is handled in both directions. Designs:
  [`specs/mcp-tasks.md`](specs/mcp-tasks.md),
  [`specs/mcp-continuations.md`](specs/mcp-continuations.md).
- ~~`server/discover` becomes the up-front discovery RPC for supported protocol
  versions, capabilities, and identity.~~ **Shipped (SEP-2575).** The SDK
  registers it unconditionally on every `Server`, and its default handler
  returns `supported_versions` and capabilities derived at call time, so PMCP
  adds no aggregated inventory of its own: `DiscoverResult` carries
  `supported_versions`, `capabilities` and `instructions`, plus the standard
  result and cache fields. With first-party Skills enabled, PMCP adds that
  extension to `capabilities.extensions` over HTTP. Covered by
  `tests/runtime/test_wire_modern_era.py`.
- ~~`subscriptions/listen` becomes the modern-era mechanism for delivering
  `notifications/tools|resources|prompts/list_changed` to clients, replacing
  any standing GET/SSE channel.~~ **Shipped (SEP-2575), v11 Phase 3B.**
  `GET /mcp` is retired — it now returns `405 Method Not Allowed` with
  `Allow: POST, DELETE` instead of accepting a standing connection —
  and `subscriptions/listen` is the sole server-initiated channel, reachable
  only at protocol version `2026-07-28`. The SDK supplies the listener
  (`ListenHandler`, `SubscriptionBus`) in full; PMCP's own work is the wiring:
  `ClientManager`'s catalog mutations (`connect_server`, `disconnect_server`,
  `refresh`, and the other catalog-mutating entry points) publish the
  corresponding event through `pmcp.subscriptions.BusCatalogEventSink`, which
  self-schedules its own drain rather than relying on enumerated call sites.
  `GET /health` and `GET /metrics` are unaffected. No existing client loses
  delivered data — PMCP never published anything on the retired GET stream.
  Only the three `list_changed` notifications are published. The SDK also
  declares `resources.subscribe` in `server/discover` and accepts
  `resourceSubscriptions`, but PMCP never sends `notifications/resources/updated`.
  Covered by `tests/mcp2x/test_listen_registration.py`,
  `tests/mcp2x/test_catalog_publishers.py`, `tests/mcp2x/test_get_retirement.py`,
  `tests/mcp2x/test_listen_over_http.py`, `tests/runtime/test_get_retired.py`,
  `tests/runtime/test_subscriptions_e2e.py`, and
  `tests/runtime/test_publisher_coverage.py` (the AST guard that keeps the
  publisher wiring honest after this phase).
- `CacheableResult` (SEP-2549): PMCP's modern-era list, read and discover
  results carry `ttlMs: 0` and `cacheScope: "private"`. The opted-in modern
  peer's catalog is kept per caller and not used past that peer's `ttlMs`.
- Dynamic Client Registration changes toward Client ID Metadata Documents.
  Revisit auth setup and deployment docs.
- SSE resumability is removed. PMCP's endpoint never offered it (no event store
  is configured), and the modern downstream adapter never resumes a stream.

## `2026-07-28` Tracking Checklist

- [x] Re-check `src/pmcp/transport/http.py` against stable stateless transport
  and SSE resumability changes.
- [ ] Re-check `src/pmcp/tools/handlers.py` for task result, polling, metadata,
  and `CacheableResult` changes.
- [ ] Re-check `src/pmcp/client/manager.py` for icons, schema dialect, and
  discovery metadata changes.
- [ ] Re-check task APIs for `io.modelcontextprotocol/tasks`, `tasks/get`,
  `tasks/update`, MRTR, unsolicited handles, and required `resultType`.
- [x] Re-check release notes for any stable `server/discover` — shipped in v11
  Phase 2; see the `2026-07-28` Revision Support entry above.
- [x] Re-check release notes for any stable `subscriptions/listen` — shipped
  in v11 Phase 3B; see the `2026-07-28` Revision Support entry above.
- [ ] Re-check release notes for authorization and migration guidance
  operators must follow.
