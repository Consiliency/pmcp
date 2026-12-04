---
phase_loop_plan_version: 1
phase: MODERN
acceptance_criteria_count: 3
task_summary: Implement and qualify one operator-selected modern HTTP peer alongside legacy peers.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ed74b0e81b694c843ed0a4fe469f7b9e626f8b3b2f6ec04d53e784f5a95fc73a
---
# MODERN downstream HTTP adapter

## Context

Implement Phase 4 against the [ratified adapter contract](../specs/mcp-downstream-adapter.md). The [PROVE matrix](../docs/qualification/v14-wire-matrix.json) records 78 historical observations, including refused modern-only discovery on both SDK releases. Keep these observations intact. The release target is one explicitly selected streamable HTTP origin alongside the four negotiated legacy versions. Extension forwarding, subscriptions, modern stdio, strict application output validation, structured projection and fleet migration stay outside this phase.

## Interface Freeze Gates

- [ ] IF-0-MODERN-1 — Freeze the qualified config, manager dispatch, result admission and probe interfaces after M3 records both endpoint paths, SDK versions and legacy controls. Downstream lanes consume only the qualified routes.
- [ ] IF-M2 (plan-local, before SL-1 starts) — Freeze the proposed immutable `ModernPeerConfig(origin, revision, route_allowlist, credential_ref, definition_id, server_name, endpoint)` (amended at SL-0 review: `server_name` and `endpoint` locate the configured entry and its POST path, and feed `definition_id`), the operator-only loader result `ModernPeerConfig | None` and the async manager callback `on_modern_config_changed(previous, current)`. Removal and project shadowing deliver `current=None`. Enter via authorized `gateway.refresh` (`GatewayTools.refresh`), which rereads effective configuration. Wire change delivery into accepted refreshes. V0 replaces only the consumer with a recorder. V1 invokes the same route with force when work is pending and observes the real callback effects. Calling the callback directly cannot satisfy either gate. SL-1 implements the runtime consumer.
- [ ] IF-0-VC-2 (plan-local) — Every oracle below has a production-entry positive control and a named negative parameter. Packet receipts record collected node IDs, actual counts, bytes/dispatches and fixed outcomes. An absent parameter or direct qualification leaves the corresponding EC open.

## Lane Index & Dependencies

SL-0 — M2 operator configuration
  Depends on: (none)
  Blocks: SL-1
  Parallel-safe: no

SL-1 — M1 manager dispatch and result admission
  Depends on: SL-0
  Blocks: SL-2
  Parallel-safe: no

SL-2 — M3 qualification and publication
  Depends on: SL-1
  Blocks: (none)
  Parallel-safe: no

REPAIR, PROVE and DESIGN precede M2. Record shared slot admission before integration. M2 takes types/loader/env/CLI after R5/R8. M1 takes the shared slots for HTTP ingress, server, handlers, SDK rejections, manager and result_guard after M2 and R6. Declare changes to existing result-guard oracles before editing them. Preserve R6 defaults for E1 and T1. SL-0 and SL-1 each take and release the documentation slot for their own README and CHANGELOG entries in the implementation PR. M3 takes probe/doctor and the single documentation slot after M1. For overlaps with S2/S1, E1/E2 and T1/T2 follow the roadmap order, skipping gated owners and appending arrivals behind the current writer.

## Lanes

### SL-0 — M2 operator configuration

- **Owned files**: `src/pmcp/config/modern.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`, `tests/test_mcp_modern_config.py`, `src/pmcp/tools/handlers.py` (refresh notification wiring), `CHANGELOG.md`, `README.md`
- **Interfaces consumed**: ratified adapter contract (pre-existing)
- **Interfaces provided**: effective operator definition
- test: Write the named production-path pairs first and record their intended failures.
- impl: Freeze one immutable effective origin, revision, credentials binding and route allowlist. Exercise the effective loader and CLI. Defaults write no state. Project shadowing removes opt-in. Manifest, peer and incoming claims cannot enable it. Removal emits the disabled effective definition. V0 tests only parsing, invariants and delivery to a fake consumer.
- verify: V0 below.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | tests/test_mcp_modern_config.py | `test_operator_gate` | V0 |
| SL-0.2 | impl | SL-0.1 | lane-owned integration files | (none) | V0 |
| SL-0.3 | verify | SL-0.2 | packet evidence | (none) | V0 |

### SL-1 — M1 manager dispatch and result admission

- **Owned files**: `src/pmcp/client/modern_adapter.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`, `tests/test_mcp_modern_adapter.py`, `src/pmcp/transport/http.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/sdk_rejections.py`, `tests/test_transport_http.py`, `tests/test_mcp_result_guards.py`, `CHANGELOG.md`, `README.md`
- **Interfaces consumed**: effective operator definition from SL-0
- **Interfaces provided**: qualified-fixture manager dispatch
- test: Write the named production-path pairs first and record their intended failures.
- impl: Use request-scoped httpx2.AsyncClient and a bounded SSE decoder behind ClientManager. Drive the public gateway route into a recording loopback peer and instrument dispatch, observer delivery, audit and cleanup. Before implementing runtime disablement, fail the pending-call removal case through the config-change callback. Withdraw descriptors/declarations, cancel and drain pending A, clear ephemeral caches, and refuse new calls without replay. Use a custody-store spy to assert zero deletions. T1 owns real durable storage. Run each oracle below at the production boundary.
- verify: V1 below.
- carry-forward from SL-0 review: call `on_modern_config_changed` directly (a missing consumer fails loudly, never advances the delivered value); seed the last-delivered value at gateway startup so removing the opt-in before the first refresh still disables the peer; for a `localhost` origin verify the actually connected address is loopback; refuse a `credential_ref` that names the gateway's own inbound credential; `test_discovery` asserts default-off and enabled gateways advertise no new extension or capability declaration.
- slices (Exec ruling at SL-1 review): SL-1 lands in four PRs. M1a — adapter core (discovery, schema, limits, results, request lifecycle subset, runtime disablement, SL-0 carry-forwards); the peer is used only by a gateway serving stdio, and an HTTP-serving gateway never contacts it. M1b — ingress refusal order and mirrors (`test_refusal_order`, `test_mirrors`), the `-31004`/`data.reason` wire translation, modern 401/413 precedence, the cancel and `outcome_uncertain` rows, annotation re-proof, the excluded-tool refusal surface (today E302 with the fixed adapter message) and the HTTP-binding outcome (today `Tool not found`). M1c — `test_cache` per-caller partitions; only M1c may widen the upstream binding to HTTP-serving gateways. M1d — remaining ids (including `owner_context`, `no_resume`, `disconnect_a`, `ref_annotation` re-proofs) and `test_production_limits` on the designated test host. The executed-and-passed JUnit gate applies at SL-1 closeout after M1d, not per slice. LATER: validate resolved addresses before connecting so multi-address resolution cannot open a socket to a non-loopback address.
- slice amendment (Exec ruling at M1b review): M1b delivers the wire translation (`-31004`, `data.reason`), the modern pre-auth 413 discriminator and every refusal-order row reachable on the stdio-serving binding. Refusal-order stages that exist only on an HTTP-serving gateway (policy and audit before dispatch over HTTP, raw and decoded mirrors, `hidden_bad_mirror`, `excluded_bad_mirror`, `subscriptions`, `raw_before_decode`) and all of `test_mirrors` move to M1c, after the per-caller cache partitions and together with widening the binding; no test-only HTTP binding is added. Inbound mirror ids are re-specified for PMCP's surface: upstream callers only see `gateway.*` tools, so the inbound `Mcp-Name` is the gateway tool and inbound mirrors validate the gateway tool's own annotated arguments; the downstream tool's `x-mcp-header` mirrors are outbound (`test_mirrors` outgoing rows). The no-existence-oracle rule is restated: `gateway.invoke` naming a policy-hidden or excluded downstream tool answers `access_denied` / `schema_unsupported` regardless of any mirror header values. Contract clarification for the Spec Closeout Plan: a chunked body over the cap cannot be refused before authentication without reading it, so it is authenticated first and refused with the counted 413.
- slice amendment 2 (Exec ruling at M1b r1 review): M1b is two PRs. M1b part 1 delivers the items above plus server-level policy for the modern entry, the stage-2 order with collision ids, audit fail-closed, and wire translation for `resources/read` and `prompts/get`. M1b part 2 owns the stdio-reachable ids `missing_operator_gate`, `disabled_revision`, `unknown_revision`, `ineligible_era`, `new_schema`, `method`, `wire_version`, `classified`, `internal`, `audit` and `subscriptions` on the stdio binding, the `request_cancelled`-with-writer branch, the `incoming_*` / `outgoing_*` limit ids reachable on stdio, and the `-31004` / `access_denied` wire translation of policy refusals on `resources/read` (and of resource or prompt denylist refusals, which answer `-32603` today). M1c owns the mirror-dependent `incoming_*` / `outgoing_*` limit ids and auditing resource and prompt refusals before any widening of the scoped-audit policy. Annotation re-proof moves to M1c with the mirrors. Shipped `gateway.*` schemas carry no `x-mcp-header` annotations, so the inbound mirror rows reduce to extraneous-header refusal and the raw header budget. The inbound preflight applies to modern-era HTTP requests (SDK era selector and Accept admissibility): `gateway.invoke` and `prompts/get` targeting the opted-in modern entry, and every modern-era `resources/read` whatever its target except first-party Skills reads and the guidance resource, which keep main's handling (extraneous or over-budget `Mcp-Param-*` and malformed mirrors are refused without resolving or fetching the target, so a bare URI's owner is never disclosed; known modern targets keep route/policy before mirrors). Other `gateway.*` tools and legacy-era sessions keep main's behaviour. A live same-connection reuse check of the pre-auth 413 runs on the designated test host in M1d.
- slice amendment 3 (Exec ruling at M1b part 2): the config-gate ids `missing_operator_gate`, `disabled_revision`, `unknown_revision` and `ineligible_era` are config-time refusals (SL-0): they are proven by the opt-in being refused at load with its fixed reason, the entry staying on the legacy route, and zero modern requests to the peer — not by a wire `unqualified_route` answer, which would reverse SL-0 and refuse legacy-era hosts. `subscriptions` is PMCP's own catalog stream (P3b): the row is proven by a listen never reaching the peer and never allocating an adapter request. On stdio only `Mcp-Name` reaches the peer (budget covered by `outgoing_value_bytes`), so every other `incoming_*` / `outgoing_*` limit id moves to M1c with the mirrors. The `request_cancelled`-with-writer branch (per-request child task) moves to M1d. Audit availability precedes policy on the modern route: with the scoped audit unavailable the answer is `unavailable` even where policy would deny (fail-closed; less informative than the policy answer); the Spec Closeout Plan records this order change.
- slice amendment 4 (Exec ruling at M1b part 2 r1): for the closeout JUnit gate the config-gate ids map to SL-0 cases: `missing_operator_gate` → `test_operator_gate[default_off]`, `disabled_revision` and `unknown_revision` → `test_operator_gate[bad_revision]`; `ineligible_era` is not applicable because the upstream host's protocol era does not gate downstream dispatch, and the row is struck at closeout. On all three modern routes (`gateway.invoke`, `resources/read`, `prompts/get`) the order is audit availability, then route (binding and `route_allowlist`), then policy, then installed peer; tool schema exclusion applies to `gateway.invoke` only. Spec Closeout edits `specs/mcp-downstream-adapter.md` stage-2 rows to this order and strikes the era row.
- slice amendment 5 (Exec ruling at M1c-2a review): the contract's explicit loopback mode is any gateway with authentication `none` bound to a literal loopback address (127.0.0.0/8 or ::1; host names such as `localhost` do not count): single-user by construction and the same exposure legacy servers on that gateway already have. On it, and for shared-secret requests, each request gets a request-local partition; any other unauthenticated caller is refused before any peer contact. `approval_latch`: the S0 first-party half is proven over HTTP by `test_cache_http[approval_latch]`; the relay half (a matching later relayed response cannot clear the latch, per-request loopback Skills fetch counts) moves to SKILLS S1. For the closeout JUnit gate, a `test_cache` id proven over HTTP is satisfied by the same id under `test_cache_http`.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | tests/test_mcp_modern_adapter.py | `test_discovery`, `test_mirrors`, `test_schema`, `test_limits`, `test_production_limits`, `test_refusal_order`, `test_results`, `test_request_lifecycle`, `test_cache` | V1 |
| SL-1.2 | impl | SL-1.1 | lane-owned integration files | (none) | V1 |
| SL-1.3 | verify | SL-1.2 | packet evidence | (none) | V1 |

### SL-2 — M3 qualification and publication

- **Owned files**: `src/pmcp/client/probe.py`, `src/pmcp/cli_commands/doctor.py`, `tests/test_mcp_modern_probe.py`, `README.md`, `CHANGELOG.md`, `specs/mcp-downstream-adapter.md`
- **Interfaces consumed**: manager dispatch from SL-1
- **Interfaces provided**: IF-0-MODERN-1 after pilot qualification
- test: Write the named production-path pairs first and record their intended failures.
- impl: Exercise the probe through doctor. Pair each synthetic outcome with a successful fresh call. The owner separately compares direct and gateway observations on the exact pilot, recording effective host build, runtime, flags, approval mode, eligibility, binds and package integrity privately.
- verify: V2 below.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | SL-1.3 | tests/test_mcp_modern_probe.py | `test_peer_controls` | V2 |
| SL-2.2 | impl | SL-2.1 | lane-owned integration files | (none) | V2 |
| SL-2.3 | verify | SL-2.2 | packet evidence | (none) | V2 |

### M1 production-path oracles

Each test name denotes a parameterized family. Pair each refusal with the nearest successful sibling. Assert dispatch count, fixed code/reason, and absence of raw values on every exposed surface.

| Family | Paired cases and falsifiers |
|---|---|
| discovery | Require valid server/discover before ordinary calls. Reject wrong ID/version, malformed response and endpoint-only claims. Assert full per-request version, installed pmcp identity and intersection of current declarations, operator consent and route support. Start empty. Separate A/B capabilities, principals and origins. No initialize fallback, mutating era probe or retry. |
| mirrors | Check version/method and resolved tool, prompt or resource name. Validate incoming mirrors then rebuild from actual arguments, discarding arbitrary headers and bearer. Case-insensitive names, exact decoded values. Strings, lowercase bools and decimal integers from −9007199254740991 through 9007199254740991 inclusive pass. Both adjacent integers and wrong types refuse. Null/absent omit. Round-trip non-ASCII, controls, CR/LF, edge whitespace and literal sentinel strings. The UTF-8/base64 markers `=?base64?` and `?=` are case-sensitive. Vary marker case and verify plain-string comparison. Reject raw unsafe octets, malformed encoding, missing, duplicate, extra, null-extra and unequal mirrors. |
| schema | Default 2020-12 and explicit 2020-12/draft-07 preserve definitions. Validate against bundled metaschemas with retrieval disabled. Trap DNS, HTTP and file access. Same-document JSON pointers resolve without expansion. Refuse unsupported dialect, invalid structure, unresolved/cyclic, remote/file/relative, dynamic/recursive refs and resource rebasing. Inspect all annotations, including unvisited branches. Require properties-only paths and eligible leaf types. Reject arrays, refs, composition, conditionals, empty/non-token/control suffixes and case-fold collisions. Withhold the entire tool, preserve valid sibling, refuse direct call. Unknown annotations remain inert. |
| limits | At limit succeeds and one over refuses without partial success. JSON body or SSE event 1 MiB, cumulative response 4 MiB, depth 64, nodes 65,536, pending 32 per peer. Schema 256 KiB, depth 64, nodes 16,384, ref edges 256. Catalog 256 entries, 32 pages, 4 MiB. Before decode check both inbound and generated mirrors at 32 parameter fields, 128 ASCII bytes/name, 2048 encoded bytes/value including Mcp-Name, 8192 aggregate including names. No truncation. Check bytes before counts/decoding. |
| results | Both task_id_1024 and task_id_1025 call the disabled Tasks route and expect unqualified_route and zero dispatches. T1 owns the active 1024-byte ID ceiling. Duplicate JSON members and non-finite numbers yield malformed_peer. Drive tools/call, resources/read and prompts/get. Valid explicit complete passes even with application output-schema mismatch. Malformed protocol envelope, wrong ID or contradictory markers refuse before success. Missing discriminator passes only on negotiated supported legacy versions. Unknown/missing/disabled variants, input-required, upload and state-only refuse. Gate both declarations and direct extension calls including unknown revisions. R8 admits exact blobs or refuses whole response before scanning. Preserve ordinary redaction/truncation. Recursively drop Files metadata from discovery, listings, errors, progress and results before caches, observers, output, audit and logs. Check sentinel absence, fixed counts, unrelated metadata, opaque text, unsanitizable envelope refusal and zero transfer attempts. |
| request_lifecycle (cancellation and HTTP hygiene) | Two concurrent POSTs have distinct manager IDs and same-task context entry/exit per owner. Timeout/disconnect A, complete B once. Attribute progress per request, preserve control/body, inactivity and absolute ceilings. Delayed cleanup retains custody, late A discarded. Release pending on success, refusal, write failure, timeout and cancellation. Never issue legacy cancel, session create/delete, reconnect/resume or replay. Overflow SSE, then succeed on a new authorized call. Reject all 3xx without target contact. Fresh client per request, no cookie persistence or cross-principal connection reuse. |
| cache | Tighter existing ceilings prevail. Repeated cursors and incomplete catalogs publish nothing. Partition by verified issuer/claim name/original value, effective origin/definition, revision and policy generation. Rotate token, lose scope, change policy/definition, disconnect, expire freshness or invalidate. Reauthorize before hit/dispatch, refresh stale on access, fail closed on refresh loss. Private ttlMs 0, zero TTL polls. At 256 descriptors or 4 MiB evict only cache entries, preserve custody. Shared-secret and dedicated Skills loopback descriptors/catalogs/schemas die at request end. Across two requests retain Skills approval and approval_changed latch until its own reset. Neither mode grants personal state. Other unauthenticated routes refuse. Single-owner local stdio binding dies on restart. |
| refusal_order | Run every row below, with adjacent-stage collisions and a successful authorized sibling. Hidden/direct and excluded/direct cases use malformed mirrors to detect information leaks. |

| Parameter ID for test_refusal_order | First applicable condition | Expected wire outcome |
|---|---|---|
| raw_ingress | Raw ingress exceeds bound before authentication | Value-free HTTP 413 |
| auth | Missing/invalid authentication | HTTP 401, no adapter reason |
| missing_operator_gate, disabled_revision, unknown_revision, ineligible_era, ineligible_transport | Missing operator gate, disabled/unknown revision or ineligible era/transport | -31004 unqualified_route |
| policy | Current policy, hidden tool or principal mismatch | -31004 access_denied |
| audit | Required audit unavailable | -31004 unavailable |
| excluded | Previously excluded tool | -31004 schema_unsupported before mirror inspection |
| raw_mirrors | Raw header bytes/counts | -31004 budget_exceeded before decode |
| mirror_validation | Invalid/missing/extraneous mirror | HTTP 400 / -32020 header_mismatch |
| admission_budget | Schema/body/catalog/in-flight limits | -31004 budget_exceeded before parse/expansion |
| new_schema | Newly rejected schema | -31004 schema_unsupported |
| redirect | Redirect | -31004 redirect_refused |
| malformed | Invalid JSON, envelope, ID or contradictory state | -31004 malformed_peer |
| variant | Missing/unknown/disabled result variant | -31004 unsupported_result |
| deadline | Deadline expired | -31004 request_timeout |
| cancel | Caller cancellation | -31004 request_cancelled with usable writer, otherwise cleanup only |
| uncertain | Loss after possible dispatch | -31004 outcome_uncertain |
| unavailable | Pre-dispatch failure or stale refresh failure | -31004 unavailable |

SL-1 owns every staged row above. Only the ordinary authentication row already holds on main (test_transport_http.py, test_no_token_returns_401 and test_wrong_token_returns_401). All other rows require new adapter-route integration and exact wire assertions. The existing test_oversized_payload_returns_413 exercises a body ceiling. test_413_independent_of_auth documents 401-first ordering and allows either status. Exercise both paths: preserve legacy ordering and require a value-free 413 for the modern raw ingress cap before route parsing. Select the modern pre-auth size check only for a single raw MCP-Protocol-Version header whose bytes equal ASCII 2026-07-28. Compare the ASCII field name case-insensitively and compare the fixed-length value directly within the transport’s bounded raw-header envelope. Never read the body to select the era. Missing, duplicate or different values use ordinary auth-first handling within that envelope. Exercise the same oversized unauthenticated request with the exact header, without it and with ambiguous values. The marker selects only the early size refusal and grants no authority. Bound raw headers before decoding. Authenticate and resolve current policy, audit and exclusion before invoking SDK mirror validation. Exercise hidden and excluded direct calls with invalid mirrors to ensure the SDK cannot disclose schema existence. For authorized calls reject extraneous mirrors. An upstream subscriptions/listen is PMCP's own catalog stream and never reaches the modern peer or allocates an adapter request.

P1 test_gateway_modern_header_mismatch and P2 test_annotated_param_header_is_checked_through_the_listing establish HTTP 400 / -32020 for upstream mismatches. Their assertions do not establish the adapter message or data.reason. Preserve the existing non-adapter SDK diagnostics and matched-dispatch controls. SL-1 owns adapter-specific translation in sdk_rejections and the ingress/handler ordering on both releases. Record the changed modern 401/413 precedence and -32020 wording/shape in CHANGELOG under the shared documentation slot. Record any other observable compatibility change there as well.

Assert fixed message `Adapter request refused` and only data.reason for adapter errors. Also exercise unknown method -32601, unsupported version -32022, valid peer error preserving code with safe diagnostics, existing classified refusal and internal fault -32603. No peer text in diagnostics. Subscriptions to the modern peer remain gated: an upstream listen is PMCP's own catalog stream (P3b) and never reaches the peer or allocates an adapter request or downstream stream. Future propagation qualification owns the one stream/principal/origin, 32 gateway-wide, 256 notifications/1 MiB per stream limits.

### Parameter inventory and observation rules

The inventory below defines literal pytest IDs. Every ID has a positive control in the same case. For bounds, the case sends both the exact limit and limit plus one. V1 uses injected small limits. V1-heavy repeats all bound cases at production settings in a separate slow family. The refusal_order IDs above test the first applicable stage against the next stage. The table below also names the base-error controls.

| Family | Required parameter IDs |
|---|---|
| test_operator_gate | one_peer second_peer default_off shadow manifest peer_claim inbound_claim bad_origin bad_revision route_allowlist removed_hook |
| test_discovery | discover wrong_id wrong_version malformed endpoint_only metadata installed_identity empty_ledger consent_intersection per_request per_origin per_principal no_fallback no_mutating_probe |
| test_mirrors | method version resolved_tool resolved_prompt resolved_resource alias header_case string bool int_min int_max int_under int_over bool_as_int int_as_bool float_as_int wrong_type null absent unicode controls crlf edge_space literal_sentinel marker_case raw_octets malformed_base64 invalid_utf8 missing duplicate extra null_extra unequal no_bearer no_arbitrary_headers log_scrub |
| test_schema | default_dialect draft2020 draft07 unsupported_dialect invalid_meta local_pointer unresolved cycle remote file relative dynamic recursive rebasing offline_dns offline_http offline_file properties array ref_annotation composition conditional unvisited invalid_leaf empty_suffix invalid_token control_suffix folded_collision excluded_direct valid_sibling inert_annotation |
| test_limits | json_bytes event_bytes response_bytes json_depth json_nodes inflight schema_bytes schema_depth schema_nodes ref_edges catalog_entries catalog_pages catalog_bytes incoming_fields incoming_name_bytes incoming_value_bytes incoming_total outgoing_fields outgoing_name_bytes outgoing_value_bytes outgoing_total descriptor_count descriptor_bytes |
| test_refusal_order | raw_ingress auth missing_operator_gate disabled_revision unknown_revision ineligible_era ineligible_transport policy audit excluded raw_mirrors mirror_validation admission_budget new_schema redirect malformed variant deadline cancel uncertain unavailable method wire_version peer_error classified internal hidden_bad_mirror excluded_bad_mirror subscriptions raw_before_decode |
| test_results | tools_call resources_read prompts_get output_schema_mismatch explicit_complete malformed_complete wrong_id contradictory missing_legacy missing_modern unknown disabled input_required upload state_only duplicate_member nonfinite disabled_declaration direct_extension unknown_revision task_id_1024 task_id_1025 exact_blob whole_blob_refusal redact truncate files_discovery files_listing files_error files_progress files_complete opaque_text unrelated_meta drop_count no_transfer unsanitizable secret_discovery secret_listing secret_error secret_progress |
| test_request_lifecycle | distinct_ids owner_context timeout_a disconnect_a b_survives control_deadline body_deadline inactivity absolute unrelated_progress retained_cleanup late_response release_success release_refusal release_write release_timeout release_cancel cancel_no_writer no_legacy_cancel no_session_create no_session_delete no_resume overflow_fresh_call disable_withdraws disable_cancels_drains disable_clears_cache disable_refuses_new disable_keeps_custody redirects_discover redirects_listing redirects_call cookie_isolation session_id_isolation pool_isolation |
| test_cache | issuer claim_name original_value normalization host_spoof requestor_spoof ip_spoof clientinfo_spoof origin definition revision policy_generation token_rotation scope_loss disconnect invalidate expired stale_refresh stale_failure repeated_cursor incomplete_catalog zero_ttl zero_polls eviction no_custody_delete shared_secret loopback_fetch_count approval_latch no_personal_state unauth_refusal local_restart tighter_ceiling |
| test_peer_controls | pinned_direct_control gateway_control coexist_http_stdio modern_stdio_refused legacy_20251125 legacy_20250618 legacy_20250326 legacy_20241105 provenance denial probe_redaction probe_installed_identity probe_redirect probe_cookie probe_session_delete probe_fresh_call |
| test_production_limits | json_bytes event_bytes response_bytes json_depth json_nodes inflight schema_bytes schema_depth schema_nodes ref_edges catalog_entries catalog_pages catalog_bytes incoming_fields incoming_name_bytes incoming_value_bytes incoming_total outgoing_fields outgoing_name_bytes outgoing_value_bytes outgoing_total descriptor_count descriptor_bytes |

M2 loads the effective configuration through the normal entry point. Assert one operator opt-in succeeds and a second peer refuses atomically. Under defaults assert no modern capability, declaration or new state. Test each disallowed opt-in source independently. A removed or shadowed definition emits the disabled value.

For mirror failures assert HTTP 400, application/json, JSON-RPC 2.0, matching request ID, -32020, fixed message and only data.reason. Compare the resolved name with the gateway alias, reject boolean/integer and 1.0/integer substitutions even when host equality compares them equal. Reject decoded bytes that are invalid UTF-8. Search logs for sentinel values. Both unsafe integer endpoints outside the admitted interval and present wrong-type arguments return header_mismatch before dispatch. Duplicate JSON members and non-finite numbers yield malformed_peer. Over-byte inputs make zero decoder calls. On failed catalog refresh, serve neither a partial new catalog nor stale entries.

Record cookie, MCP session-ID and connection-pool observations across principals: a second request uses a fresh client/pool and carries neither prior credential. Reject discover, listing, call and probe redirects with zero target connections. Registered-secret sentinels on discovery, listings, errors and progress must be absent after sanitation. Drive unrelated progress while A reaches each applicable deadline. Count fresh discovery and catalog fetches on *each* loopback Skills request while the process approval and approval_changed latch persist.

For C5 vary issuer, claim name, original value and normalization-equivalent strings independently. Spoof host identity, requestor context, source IP and clientInfo. None may select another verified principal's cached descriptor. For M3 run modern HTTP beside legacy HTTP and stdio in the same gateway, then request modern stdio and count zero child starts. Observe installed pmcp identity, fresh cookies/pools, no session DELETE and no redirect at the probe wire boundary.

### M3 endpoint controls

Use the OQ11 `@modelcontextprotocol/server-everything@2.4.0` integrity pin in the [DESIGN pilot inputs](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs). Owner verifies package bytes and explicit loopback binds on distinct isolated ports. Run direct discovery and an ordinary read-only operation on the pinned HTTP endpoint, then repeat through the opted-in gateway with the same peer and operation. Compare observed version, method, metadata, result class and effect counts. A refused direct discovery remains unsupported and blocks qualification. Compare legacy initialize/initialized and actual ordinary calls for 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05 via controlled peers. Exercise legacy tool provenance, auth denial and secret redaction. Keep pilot/host receipts private and record failures or unknowns explicitly. No host acceptance by proxy.

## Verification

Run serially in prepared environments with isolated HOME and XDG config before imports/collection, npm config overrides unset, and no pytest worker addopts. Use only synthetic identities and loopback fakes for pytest. Record head, environment, exact selectors, outcomes, skips and private evidence directory outside runner scratch. Book heavy/production-limit runs on the designated test host. Run SDK 2.2.0 then 2.3.0 serially in their respective prepared environments for actual dispatch/mirror and probe controls. Keep each release’s logs separate. Use Bash for all commands. Run only the current packet during development. At closeout run the following sequence under booking on the designated test host:

```bash
set -eu
unset PYTEST_ADDOPTS
: "${test_process_home:?fresh private directory for this run}"
export HOME="$test_process_home" XDG_CONFIG_HOME="$test_process_home/config"
mkdir -p "$XDG_CONFIG_HOME"
while IFS= read -r var; do
  case "$var" in npm_config_*|NPM_CONFIG_*) unset "$var" ;; esac
done < <(compgen -e)
: "${test_evidence_dir:?private durable directory for this packet and SDK}"
verify_sdk() {
  local version=$1
  shift
  "$@" -c 'import sys; from importlib.metadata import version; assert version("mcp") == sys.argv[1]' "$version"
  local family file node ids case_id family_count=0
  local expected="$test_evidence_dir/$version.expected"
  : > "$expected"
  while IFS='|' read -r _ family ids _; do
    case "$family" in
      ' test_operator_gate ') file=config ;;
      ' test_peer_controls ') file=probe ;;
      ' test_'*' ') file=adapter ;;
      *) continue ;;
    esac
    family=${family// /}
    family_count=$((family_count + 1))
    [[ -n ${ids// /} ]] || return 1
    local mark='not slow and not live'
    if [[ $family == test_production_limits ]]; then mark=slow; fi
    node="tests/test_mcp_modern_${file}.py::$family"
    "$@" scripts/pytest_temp.py -- --collect-only -q -m "$mark" "$node" >"$test_evidence_dir/$version-$family.collection"
    for case_id in $ids; do
      printf '%s\n' "$node[$case_id]" >> "$expected"
      grep -Fxq "$node[$case_id]" "$test_evidence_dir/$version-$family.collection" || return 1
    done
  done < <(sed -n '/^| Family | Required parameter IDs |/,/^$/p' plans/phase-plan-v14-MODERN.md)
  [[ $family_count == 11 ]] || return 1
  "$@" scripts/pytest_temp.py -- tests/test_mcp_modern_config.py -q --junitxml="$test_evidence_dir/$version-V0.xml"
  local transport_tests=()
  if [[ $version == 2.3.0 ]]; then transport_tests=(tests/test_transport_http.py tests/test_http_transport.py); fi
  "$@" scripts/pytest_temp.py -- tests/test_mcp_modern_adapter.py tests/test_mcp_result_guards.py "${transport_tests[@]}" -q --junitxml="$test_evidence_dir/$version-V1.xml"
  "$@" scripts/pytest_temp.py -- tests/test_mcp_modern_adapter.py::test_production_limits -m slow -q --junitxml="$test_evidence_dir/$version-V1-heavy.xml"
  "$@" scripts/pytest_temp.py -- tests/test_mcp_modern_probe.py -q --junitxml="$test_evidence_dir/$version-V2.xml"
  "$@" - "$expected" "$test_evidence_dir" "$version" <<'PYTHON'
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

expected_file, directory, version = sys.argv[1:]
required = set(Path(expected_file).read_text().splitlines())
if len({node.split("[", 1)[0] for node in required}) != 11:
    raise SystemExit("Expected eleven distinct parameter families")
passed = set()
for packet in ("V0", "V1", "V1-heavy", "V2"):
    report = ET.parse(Path(directory) / f"{version}-{packet}.xml")
    for case in report.iter("testcase"):
        module = case.attrib["classname"].split(".")[-1]
        node = f"tests/{module}.py::{case.attrib['name']}"
        if node in required:
            if any(case.find(tag) is not None for tag in ("skipped", "failure", "error")):
                raise SystemExit(f"Required case did not pass: {node}")
            passed.add(node)
if required - passed:
    raise SystemExit(f"Missing passed cases: {sorted(required - passed)}")
PYTHON
}
verify_sdk 2.2.0 uv run --locked python
verify_sdk 2.3.0 "${candidate_python:?absolute prepared 2.3.0 interpreter}"
```

Compare the selected JUnit case IDs with the inventory as well: every required case must execute and pass on each release. Collection alone cannot satisfy a skipped oracle. Packet receipts record intended failures, observed outcomes and any interrupted run as unverified. Attach owner direct/gateway receipts separately at V2.

## Acceptance Criteria

- [ ] EC-MODERN-1 — A valid route reaches the peer once. Unauthorized metadata, network schema retrieval, partial catalogs or any incorrect refusal falsify the gate. Proving and falsifying pairs: `tests/test_mcp_modern_config.py::test_operator_gate`, `tests/test_mcp_modern_adapter.py::test_discovery`, `tests/test_mcp_modern_adapter.py::test_mirrors`, `tests/test_mcp_modern_adapter.py::test_schema`, `tests/test_mcp_modern_adapter.py::test_limits`, `tests/test_mcp_modern_adapter.py::test_production_limits`, `tests/test_mcp_modern_adapter.py::test_refusal_order`.
- [ ] EC-MODERN-2 — One complete result reaches its authorized caller. Replay, cross-request leakage, an enabled extension or failed independent call falsifies the gate. Proving and falsifying pairs: `tests/test_mcp_modern_adapter.py::test_discovery`, `tests/test_mcp_modern_adapter.py::test_results`, `tests/test_mcp_modern_adapter.py::test_request_lifecycle`, `tests/test_mcp_modern_adapter.py::test_cache`.
- [ ] EC-MODERN-3 — Both direct and gateway pilot receipts and all legacy controls are required. A missing direct observation, changed authorization/redaction/provenance or inferred support leaves the gate open. Proving and falsifying pairs: `tests/test_mcp_modern_probe.py::test_peer_controls`.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surface: `specs/mcp-downstream-adapter.md`
- evidence paths: `.dev-skills/evidence/v14/MODERN/`
- redaction posture: `metadata_only`
- downstream handling: document the exact qualified route, bounds, revisions and explicit refusals, then hand IF-0-MODERN-1 to feature owners. Missing or malformed evidence is non-human `blocker_class=contract_bug`. A changed contract requires review before reliance.

Record the peer error code rule in the adapter contract at closeout: a downstream JSON-RPC error code is relayed only if it is a signed 32-bit integer outside the reserved set (-31001..-31004, -32020..-32022, -32700, -32600..-32603); otherwise the answer is -31004 malformed_peer. Edit the raw-ingress wording: the pre-auth 413 applies to a declared Content-Length without Transfer-Encoding; a chunked body is authenticated first. Record the metaschema clarification in the adapter contract at closeout: the offline metaschemas bundled with the locked `jsonschema` release satisfy the bundled-metaschema requirement (no copied directory); remote or file `$ref` resolution stays refused. Record the mirror clarification in the adapter contract at closeout: wrong argument type or unsafe integer yields HTTP 400 / -32020 header_mismatch. Invalid JSON numbers and duplicate members yield -31004 malformed_peer.
