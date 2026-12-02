---
phase_loop_plan_version: 1
phase: REPAIR
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ceeb33bb8a9dd8278188b97dd4594552469fecafd7a31a2aabec7171d8278e67
---
# REPAIR: Independent correctness repairs

## Context

Implement the eight PR-sized roadmap packets R1–R8 (C1, C2, C4–C7, C9, C10). R1/#491 is being implemented in [PR #515](https://github.com/Consiliency/pmcp/pull/515), in review round 3 at this revision. Consume its reviewed, merged change; do not start a competing implementation. Its ownership includes new `src/pmcp/transport/lifetimes.py` and includes `client/manager.py` connect bookkeeping, including `ClientManager.ensure_connected`; R2/R8/R5/R6 start only after R1 merges. This document is planning evidence, not runtime qualification. This revision runs only document validators; it authorizes committing and pushing the plan branch, with no PR creation, tests, builds, installations, provider calls or credential reads.

Authority: `specs/phase-plans-v14.md`, whose decisions are self-contained. OQ10 settles C6 strict filtering to **off** by default. OQ1a, OQ1b and OQ1c were approved on 2026-12-01, scheduling MODERN, SKILLS, ELICIT and TASKS in roadmap order behind their own gates; those feature gates do not block REPAIR. No product decision blocks this phase. PROVE owns SDK qualification and doctor work; DESIGN owns adapter design. Neither gates these focused repairs.

The planner's ownership validator rejects duplicate owned paths even across dependent lanes. Therefore the overlapping repair packets are collapsed into one machine-scheduled writer lane, SL-0, retaining eight separately reviewable PR boundaries and their detailed contracts below. SL-1 is its read-only closeout. This conservative schedule does not claim parallel execution permission. Each implementation PR must carry its own regressions, README/help changes and CHANGELOG entry before review; final synthesis cannot postpone them.

Source pointers rechecked against `origin/main` and fetched PR #515 during this revision (source identities recorded in the private review receipt) (observations, not future commit requirements):

| Boundary | Current source |
|---|---|
| HTTP lifetime and metadata | `src/pmcp/transport/http.py:976` (listen exemption), `:985` (bounded ordinary request), `:704` (issuer advertisement) |
| R1 manager overlap and SSE | `src/pmcp/client/manager.py:954` (ceiling), `:2303` (`ensure_connected`), `:4018` / `:4034` (transport constructors) |
| Identity and operator precedence | `src/pmcp/auth.py:1187` (optional subject), `src/pmcp/config/loader.py:1236` (project override) |
| Negotiation and result boundaries | `src/pmcp/client/manager.py:5062` / `:5079` (initialize/selection), `:5655` / `:6028` / `:6065` (tool/resource/prompt results) |
| Resource routing and metadata | `src/pmcp/server.py:688` / `:734` (handlers), `:775` (catalog-only lookup), `src/pmcp/client/manager.py:3228` (index), `:6009` (read), `src/pmcp/types.py:626` (no size field yet) |
| Schema promise and checks | `src/pmcp/tools/handlers.py:662` (description), `:1895` (required keys), `src/pmcp/tools/schema.py:84` (normalization) |

Refresh these pointers and shared-file ownership after R1 merges before implementation.

## Interface Freeze Gates

- [ ] IF-0-REPAIR-1 — R2 freezes `PMCP_MAX_SSE_EVENT_SIZE_BYTES=1048576`, signature-gated `max_sse_event_size`, typed overflow and connection recovery without replay; unsupported transport enforcement is explicit.
- [ ] IF-0-REPAIR-2 — R6 freezes actual package identity, the four supported legacy versions, structured retry selection and `require_complete_result` at the three manager result boundaries before audit/success conversion, plus Files-key removal on legacy task payloads without status reclassification, including typed upload/state refusal and removal of the entire Files metadata key from otherwise complete results.
- [ ] IF-0-REPAIR-3 — R3 freezes `PMCP_PRINCIPAL_CLAIM=sub`, validated issuer + claim-name + original-value identity, SDK `AuthenticatedUser`, value-free failures and every-request authorization.
- [ ] IF-0-REPAIR-4 — R7 freezes required-key-only downstream checking and zero network resolution of schemas, preserving gateway-owned argument validation.

Plan-local checks (not roadmap-produced gates; IF-0-VC-2 is the planner verification convention):

- [ ] IF-0-REPAIR-5 — **plan-local**: R8 freezes origin-qualified routing including authorized unlisted resources, size/MIME/security metadata fidelity, the finite constants and bounded scan API below, before any whole-result secret scan.
- [ ] IF-0-REPAIR-6 — **plan-local**: R5 freezes default-compatible discovery, operator-only strict/trust sourcing and persisted inference provenance without persisted authority.
- [ ] IF-0-VC-2 — **plan-local**: Every verification entry expands to the isolated, prepared-interpreter runner below; collection count is nonzero, oracles reach production constructors, and durable receipts contain selectors, exit status and assertion outcomes. No test execution is part of this planning run.

## Lane Index & Dependencies

SL-0 — Serialized repair implementation and per-PR documentation
  Depends on: (none)
  Blocks: SL-1
  Parallel-safe: no

SL-1 — Evidence and documentation closeout
  Depends on: SL-0
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-0 — Serialized repair implementation and per-PR documentation

- **Scope**: Deliver R1–R8 as separate reviewed changes through one writer, incorporating the already-active R1 implementation.
- **Owned files**: `src/pmcp/transport/http.py`, `src/pmcp/transport/lifetimes.py`, `src/pmcp/cli.py`, `src/pmcp/server.py`, `src/pmcp/client/manager.py`, `src/pmcp/env_store.py`, `src/pmcp/client/sse_limits.py`, `src/pmcp/transport/principal.py`, `src/pmcp/auth.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/manifest/refresher.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/tools/schema.py`, `src/pmcp/client/result_guard.py`, `src/pmcp/secret_registry.py`, `src/pmcp/resource_routing.py`, `tests/test_mcp_lifetimes.py`, `tests/test_lazy_start.py`, `tests/test_cancel_teardown.py`, `tests/test_task_units.py`, `tests/test_mcp_sse_limits.py`, `tests/test_mcp_principal.py`, `tests/test_mcp_discovery.py`, `tests/test_mcp_annotation_trust.py`, `tests/test_mcp_result_guards.py`, `tests/test_mcp_schema_scope.py`, `tests/test_mcp_resource_fidelity.py`, `tests/test_transport_http.py`, `tests/test_client_manager.py`, `tests/test_tools.py`, `tests/test_server.py`, `tests/test_cli.py`, `tests/test_auth.py`, `tests/test_env_store.py`, `tests/test_config_loader.py`, `tests/test_manifest_cache.py`, `tests/test_manifest.py`, `tests/test_refresher.py`, `tests/test_secret_refs_487.py`, `tests/test_gateway_tool_schemas.py`, `tests/fixtures/gateway_tool_schemas.json`, `README.md`, `CHANGELOG.md`, `SECURITY.md`
- **Interfaces provided**: `REPAIR implementations and per-PR documentation`, `SSE bound contract`, `principal bridge`, `result guard`, `resource admission`, `annotation provenance`
- **Interfaces consumed**: `roadmap v14 (pre-existing)`, `ClientManager transport ownership (pre-existing)`, `PolicyManager (pre-existing)`, `scripts/pytest_temp.py (pre-existing)`
- **Parallel-safe**: no
- test: For R2–R8, run each packet's V-command against its named new tests first; verify the intended failure reaches the production boundary. R1 consumes merged tests and receipts without rewriting them to this plan.
- impl: Apply the packet contracts below, one shared-file owner at a time.
- verify: Run its V-command and affected existing selectors, recording red/green outcomes without mutation testing.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | `tests/test_mcp_*.py` | R1–R8 named tests below | V1–V8, one packet at a time |
| SL-0.2 | impl | SL-0.1 | explicit owned paths above, packet allocations below | (none) | packet V-command |
| SL-0.3 | verify | SL-0.2 | packet tests and docs | R1–R8 plus named existing regressions | V1–V8 and V9 serial receipt |

#### R1 — C1 lifetimes (#491; consume PR #515 after merge)

The contract is the reviewed, merged PR #515, not a second implementation specified here. Currently, at the fetched review head recorded in the private receipt, its handler deadline is the cap plus `HTTP_CAP_MARGIN_S=5`, so the manager's E303 normally wins for promptly dispatched downstream calls. Its HTTP cap error is `MCPError(REQUEST_TIMEOUT (-32001), request_cap_message(...))`; “started” means handler begun or first response bytes, whichever comes first. These are observations of the in-review change, not frozen requirements for its eventual merge. Re-derive the integration contract and selectors after merge, record the merge SHA in the private receipt, and reconcile any changed semantics with EC-REPAIR-1 before downstream implementation.

Current packet ownership: `transport/http.py`, new `transport/lifetimes.py`, `cli.py`, `server.py` (including `_described_errors`), and `client/manager.py` connect bookkeeping including `ensure_connected`; `tests/test_mcp_lifetimes.py`, `tests/test_lazy_start.py`, `tests/test_cancel_teardown.py`, `tests/test_transport_http.py`; README/CHANGELOG/SECURITY. Inspect any additional affected manager and CLI/server wiring selectors after merge. No competing R1 writer or redefinition of its timer ordering, error message, retired GET route or cleanup guarantees starts here.

V1 consumes the actual tests in `tests/test_mcp_lifetimes.py` and preserves the affected regressions in `tests/test_lazy_start.py`, `tests/test_cancel_teardown.py` and `tests/test_transport_http.py`. Record which merged selectors prove EC-REPAIR-1, including the real SDK/gateway-local paths, manager/HTTP terminal ordering, request isolation and usable-writer controls. Reuse valid passing receipts or run narrowly through the isolated runner; do not invent replacement test names or add a legacy GET-stream test. Consume the merged README/help/CHANGELOG/SECURITY text, including units, changed started-request bounds and limitations, and rebase downstream packets before they acquire R1's shared paths.

#### R2 — C2 finite SSE event limit

Packet files: `client/sse_limits.py`, `client/manager.py:_connect_streamable_http/_connect_sse/_read_sse/_own_remote_transport/_close_remote_transport`, `env_store.py`, `tests/test_mcp_sse_limits.py`, affected manager tests, README/CHANGELOG.

Add `sse_limit_bytes()` and `streamable_limit_kwargs(factory)` in the new module. `PMCP_MAX_SSE_EVENT_SIZE_BYTES` defaults to 1048576 bytes; positive decimal integers only. Invalid, zero, negative or unlimited spellings fail with fixed setting-name-only diagnostics before opening a connection. Register it in `OPERATIONAL_ENV_VARS`; repository dotenv/config and downstream child env cannot configure gateway limits. The inspected callable's explicit `max_sse_event_size` keyword authorizes passing the integer. A generic `**kwargs` alone is not proof; never try-and-retry after a `TypeError` with an already-open transport. Never pass `None`.

Report effective enforcement once per connection, with transport, SDK version, configured integer and `supported`/`unsupported`, no URLs/headers. SDK 2.2 streamable and both SDKs' legacy `sse_client` paths are `unsupported`; omission is not a claim of unlimited SDK behavior. SDK 2.3 streamable's already-effective default is 1 MiB. Catch only identified overflow causes, including nested exception groups, as new `SseEventLimitExceeded`; other disconnects keep their existing classification. Handle overflow before `_read_sse`'s generic exception/finally path (currently `manager.py:4744–4760`): settle every pending future with `SseEventLimitExceeded`, clear the pending map/count, and mark the connection offline before the generic ONLINE branch can schedule `_schedule_reconnect` or replace the typed cause with `ConnectionError`. Tear down through the existing owner task, with same-task context exit and httpx close; never await the reader from itself. Suppress automatic reconnect for this overflow only. A subsequent explicit/new call may reconnect after teardown; do not replay the failed operation or leave futures hanging. Ordinary disconnects retain existing auto-reconnect behavior.

V2 tests: `test_signature_gate_22_and_23`, `test_invalid_limit_is_value_free`, `test_legacy_sse_reports_unsupported`, `test_below_limit_preserves_content`, `test_overflow_fails_pending_and_closes_owner`, `test_next_call_reconnects_without_replay`, `test_blob_event_overflow_is_not_truncated_success`, `test_nonoverflow_error_keeps_classification`, `test_overflow_suppresses_auto_reconnect_only`. Assert each pending future receives the typed cause, count/map are cleared, `_schedule_reconnect` is not called for overflow, ordinary disconnect still schedules it, and owner/client cleanup completes before the next explicit call reconnects. Signature doubles prove keyword compatibility; an actual prepared 2.3 transport fixture proves byte-limit behavior (PROVE owns the version matrix). Include exact boundary and UTF-8 multibyte counts, split SSE chunks and cancellation during teardown. Preserve existing remote context same-task entry/exit and client-close assertions.

Docs text: “PMCP_MAX_SSE_EVENT_SIZE_BYTES defaults to 1048576 bytes. Enforcement is caller-configurable only when the SDK streamable HTTP signature supports it; legacy HTTP+SSE and SDK 2.2 report unsupported enforcement. Oversized events fail, including blobs; increase this finite setting for larger valid events. Failed operations are not replayed.”

#### R7 — C9 truthful schema scope

Packet files: `tools/handlers.py:_GATEWAY_TOOL_SPECS/GatewayTools.invoke`, `tools/schema.py:input_schema_for/_normalize`, `tests/test_mcp_schema_scope.py`, `test_tools.py`, `test_gateway_tool_schemas.py` and its snapshot only if changed by the description; README/CHANGELOG.

Replace the invoke description with: “Invoke a downstream tool. PMCP checks required argument keys; it does not fully validate downstream argument or output schemas. Output is truncated when too large.” Preserve the separate full validation of gateway-owned argument models (`gate_error_for`, `validate_at_gate`); do not relax it or add a general downstream validator. `_normalize` rejects nonlocal `$ref`; downstream descriptions containing network refs remain data, never fetched.

V7 tests: `test_invoke_description_matches_required_key_check`, `test_missing_required_key_refused_before_call`, `test_downstream_type_mismatch_still_forwarded`, `test_network_ref_never_fetches`, `test_gateway_argument_schema_gate_preserved`. Enter `input_schema_for` with a model producing an external ref and enter real `GatewayTools.invoke/describe` with a cached schema; patch socket/HTTP request entry points to fail on any attempted network operation. Assert the expected local rejection and zero downstream call for missing keys; a valid local-ref control still normalizes. No new setting. Docs explicitly distinguish required-key checking from full schema validation.

#### R8 — C10 resource origin and blob fidelity

Packet files: `resource_routing.py` (new), `secret_registry.py` (new bounded scan helper only), `types.py:ResourceInfo`, `ClientManager._index_resources/read_resource`, `GatewayServer._handle_list_resources/_handle_read_resource`, `tests/test_mcp_resource_fidelity.py`, affected `test_server.py`, `test_client_manager.py`, `test_secret_refs_487.py`; README/CHANGELOG/SECURITY.

Add `qualify_resource_uri(server_name, downstream_uri)` and `resolve_resource_uri(uri, resources, *, known_server_names)`. Format: `pmcp://resource/<base64url-utf8-server-without-padding>/<base64url-utf8-uri-without-padding>`. Strict canonical round-trip decoding; segments remain separate so delimiters cannot collide. Qualify only colliding URIs in `resources/list`, determining collisions across the complete catalog before policy filtering (including the reserved local guidance URI); preserve unambiguous legacy URIs unchanged. Preserve title, optional nonnegative `size`, MIME, icons, annotations and safe security `_meta` after R8's own unconditional Files-key drop below. Add size to `ResourceInfo` and carry it through manager indexing and list serialization without inventing a value when absent. Reserve local guidance URI. Unqualified legacy reads work only with exactly one origin across the complete catalog, before policy filtering; ambiguity is a typed `ResourceReadRefused(reason="ambiguous_uri")`, never first-match selection. For a canonical server-qualified URI, resolve its explicit origin against the configured server registry even when the downstream URI is absent from `resources/list`; catalog membership is not authorization. Create an ephemeral resolved descriptor retaining separate server and URI fields and the established `server_name::uri` policy ID, without caching an unlisted entry or guessing its metadata. Pass that descriptor through the manager read boundary instead of requiring a `_resources` hit; validate the known origin and matching ID there. Never derive connection identity by splitting an attacker-controlled URI. Before any downstream read, require both `PolicyManager.is_server_allowed(origin)` and `is_resource_allowed(resolved.resource_id)`, then require that the resolved connection is already `ServerStatusEnum.ONLINE` with its usable transport. Unlisted qualified reads never call `ensure_connected`, lazy-start, provision or reconnect. Offline/lazy origins return typed `ResourceReadRefused(reason="not_connected")`; denied origins return a fixed policy refusal even if resource policy alone allows the ID. Recheck connection identity/liveness at manager dispatch. Unknown origins, malformed qualification and either policy denial fail before network dispatch. Legacy unqualified reads still require complete-catalog uniqueness; no probing servers to discover an origin. Every returned content URI is newly qualified with the actual serving connection and that item's downstream URI; an apparent gateway-qualified URI from the server is treated as opaque downstream data, never trusted as provenance.

New `ResourceReadRefused` has fixed reason codes: `ambiguous_uri`, `invalid_uri`, `not_connected`, `invalid_blob`, `blob_limit`, `scan_limit`, `secret_match`, `scan_incomplete`. No raw payload, URI, secret or principal in public error text. Unknown/blocked lookups retain policy guarantees. Mixed text/blob responses are atomic: one unsafe blob refuses the response, with no partial content delivered.

Freeze **nonconfigurable** constants in `resource_routing.py` for this repair: `MAX_RESOURCE_CONTENT_ITEMS=64`; `MAX_RESOURCE_BLOB_ENCODED_BYTES=8388608` (8 MiB); `MAX_RESOURCE_BLOB_DECODED_BYTES=6291456` (6 MiB); `MAX_RESOURCE_BLOB_SCAN_WORK_BYTES=67108864` (64 MiB); `MAX_RESOURCE_SECRET_FORMS=4096`; `MAX_RESOURCE_SECRET_FORM_BYTES=1048576` (1 MiB of UTF-8 patterns). Encoded/decoded budgets apply both per item and cumulatively per response. These are finite defaults and hard limits, not silent environment knobs. The separate transport SSE/stdout limits can refuse an otherwise admissible blob earlier.

In manager, immediately after `_send_request("resources/read")` and before `redact_registered_in(result)`, call new `admit_resource_contents`. Check container shape/item count and encoded lengths before allocation/encoding/decoding/serialization. Require an ASCII string with standard canonical padded base64: strict decoding (`validate=True`) plus re-encode equality; reject URL-safe alphabet, whitespace, malformed padding, noncanonical pad bits and mixed text/blob entries. Preflight decoded length and then confirm actual length. Empty canonical blob is valid. Never slice, truncate or redact accepted base64.

Add `scan_registered_bytes(payloads, *, work_limit, max_forms, max_form_bytes)` to `secret_registry.py`, returning a fixed `clean|match|incomplete` result. Under the registry lock, bound form count before copying, bound code-point lengths before UTF-8 encoding and aggregate UTF-8 pattern bytes; use the registered `_forms` representations already held in `_values`. Compile one bounded multi-pattern byte matcher (a linear-time trie/failure-link automaton with Boolean match output, not backtracking regex or a per-form rescan). Charge aggregate UTF-8 pattern bytes once at preparation, then each raw ASCII base64 and decoded representation once against the same response-wide work budget. Bound automaton storage by aggregate admitted pattern bytes; compilation or scanning inability returns incomplete. Effective capacity is `pattern_bytes + sum(encoded_bytes + decoded_bytes) <= 64 MiB`: the maximum 8 MiB encoded / 6 MiB decoded response plus 1 MiB of patterns costs 15 MiB, independent of how those patterns are split among up to 4096 forms. Instrument byte accounting and algorithm transitions to prove the bound; never claim one pass while executing one search per form. Lock/snapshot must cover the complete registry for this admission; inability to complete, encoding failure or exhaustion refuses, never “clean.” Test concurrent registration ordering. Do not change existing redaction functions or promise arbitrary encodings/compression detection.

Remove blobs from both manager and server whole-object redaction paths. Text and nonblob metadata retain unconditional registered-secret redaction; text additionally uses existing `PolicyManager.process_output` with policy redaction/truncation. Preserve clean size/MIME/security `_meta` structurally, never concatenate host-only metadata into model text; an unscannable or unsafe security field is withheld, not silently changed into a safe-looking capability. R8 itself unconditionally drops the entire exact `_meta["io.modelcontextprotocol/files"]` key on every list entry, result container and content item it newly forwards, before metadata storage/serialization, admission, redaction, audit or logs. Put this pure metadata sanitizer in `resource_routing.py` initially; never parse opaque text as JSON, and preserve unrelated metadata. Synthetic unregistered transfer URLs/tokens must not escape: registered-secret redaction is not the Files defense. R6 later moves this sanitizer into `client/result_guard.py` and reuses it from the list/index and result paths with unchanged resource behavior; R8 must be safe and independently mergeable before R6. Existing tool binary/image JSON-text handling remains unchanged and does not gain decoded scanning. This repair adds no directory methods or Skills exact-byte text contract; ordinary resource text retains existing redaction/truncation.

V8 tests: `test_duplicate_uri_qualified_and_legacy_ambiguous`, `test_2025_11_25_unambiguous_list_read_roundtrip`, `test_files_key_dropped_before_r6`, `test_origin_stamp_ignores_claimed_origin`, `test_policy_uses_resolved_resource_id`, `test_qualified_unlisted_resource_routes_to_known_origin`, `test_unlisted_unknown_or_denied_origin_never_dispatches`, `test_unlisted_server_deny_beats_resource_allow`, `test_unlisted_offline_never_starts_or_reconnects`, `test_size_mime_security_metadata_roundtrip`, `test_host_metadata_never_becomes_model_text`, `test_clean_blob_byte_identical_and_metadata_preserved`, `test_text_policy_redaction_and_truncation`, `test_decoded_secret_and_raw_form_refused`, `test_bad_base64_refused`, `test_scan_exhaustion_refused_before_whole_scan`, `test_oversize_refused_before_whole_scan`, `test_registry_bounds_and_concurrent_registration`, `test_maximum_blob_with_maximum_forms_fits_scan_budget`, `test_mixed_response_atomic_refusal`. Parameterize boundary-minus/exact/plus, Unicode secrets/forms, unknown origin, URI delimiter collisions, decoded/aggregate limits, incomplete scan and disabled optional redaction. Use real manager→server handlers with synthetic registered secrets; replace unrestricted whole-result scanner with a trap that fails if it sees a blob, and record admission-path entry. Clean success must compare original base64 and decoded bytes exactly. Enter actual list/index/read handlers with a server-qualified URI absent from the catalog and assert one authorized call to that origin, zero dispatch/start/provision/reconnect calls for denied/unknown/offline origins, and exact size/MIME/security metadata retention for safe listed and returned items. Include a server denied by project policy while resource policy allows it, and the default empty-policy behavior. Before R6 lands, assert the Files key and unregistered transfer sentinels are absent from listed entries, returned result/content metadata, output, audit and logs while unrelated metadata survives; rerun unchanged after the sanitizer move. A 2025-11-25 peer lists and reads an unambiguous legacy URI unchanged; duplicate fixtures alone require qualified list URIs, and returned origin stamps use the serving connection.

Docs text: “Resource lists qualify colliding URIs; unambiguous legacy list URIs remain unchanged. Ambiguous reads fail. Server-qualified unlisted reads require both server and resource policy permission and an already-online origin; they never start or reconnect a server. With default empty allow/deny lists, these policies allow any URI at a known online server, so catalog absence is no longer a read barrier. Configure resource/server restrictions to narrow this access. Clean authorized blobs retain exact bytes, size, MIME and security metadata within the documented finite limits. Secret matches, malformed encoding or incomplete scans refuse the whole response. Scans cover registered values/forms in raw base64 and UTF-8 decoded bytes, not arbitrary re-encodings. Directory methods and Skills exact-byte text behavior are not provided by this repair. Tool binary-output parity remains deferred.” Publish all six constants, the 15 MiB worst-case scan charge and transport-limit interaction; do not advertise an unavailable override. SECURITY and CHANGELOG must state the default-policy implication and unconditional Files-key omission.

#### R5 — C6 annotation provenance and opt-in strict filtering

Packet files: `client/manager.py:_infer_risk_hint/_parse_tool_entries/_index_tools`, `manifest/refresher.py:_infer_risk/refresh_server/load_descriptions_cache/save_descriptions_cache`, `types.py:ToolInfo/PrebuiltToolInfo/CapabilityCard/SchemaCard/LocalMcpServerConfig/RemoteMcpServerConfig/ResolvedServerConfig`, `config/loader.py:load_configs/build_resolved_config`, `env_store.py`, `GatewayTools._get_cached_tools_for_offline_servers/catalog_search/describe` and its cache-writing `PrebuiltToolInfo` construction; new `tests/test_mcp_annotation_trust.py`, affected manager/tools/config/env/manifest/cache tests and `tests/test_refresher.py`; README/CHANGELOG/SECURITY.

`PMCP_STRICT_TOOL_HINTS=0` is the sole strict setting, default off; accept `0`/`1` only. Honor only an operator-exported process value proven by `env_key_is_operator_supplied`; put it in `PROVENANCE_GATED_ENV_VARS`. PMCP-loaded stores/dotenv, project policy/config, manifest and server metadata cannot set it. Invalid trusted input fails with value-free setting error; untrusted values are ignored with fixed diagnostic. No project policy field.

Add per-entry `trust_tool_hints: bool=False` to operator user/custom server definitions. The loader derives `ResolvedServerConfig.trust_tool_hints` (excluded from serialization) from an actual operator-sourced effective definition and its explicit boolean; project, manifest and provisioned definitions always receive false. Never key a separate allowlist by server name; project-before-user shadowing cannot inherit trust. Manifest defaults cannot inject the field. Cache/server-supplied “operator” provenance never grants it.

Add the missing `SchemaCard.risk_hint` (a string matching `CapabilityCard.risk_hint`, with the same LOW/MEDIUM/HIGH values) and populate it in `GatewayTools.describe` from the same effective hint computation as catalog search. Record `risk_hint_source: server|heuristic|unknown`, `risk_hint_trusted: bool=False`, and `risk_hint_basis: server|heuristic|operator` in discovery output. Preserve inference source separately when operator trust makes the basis operator. Persist only factual inference source and raw inferred hint in `PrebuiltToolInfo`; derive effective trust and flooring again at ingestion/search/describe. Old caches without source load as unknown/untrusted. Forged persisted trusted/operator flags are ignored, never promoted. Both live annotation inference and refresher prose inference apply strict mode at consumption, so a stale cache cannot bypass or permanently bake in a floor.

Default off preserves existing LOW/MEDIUM/HIGH filter results and marks inferred LOW unverified. Strict mode floors untrusted LOW to MEDIUM in both paths; explicitly trusted operator definitions can retain LOW. Destructive annotations still win, including conflicting read-only hints. Do not change `PolicyManager` authorization: risk_hint is discovery metadata. Avoid unrelated heuristic rewrites; provenance must reflect the actual source used.

V5 tests: `test_default_filtering_preserved_low_unverified`, `test_strict_floors_live_and_cached_low`, `test_operator_trust_restores_low_only_for_effective_definition`, `test_project_shadow_cannot_inherit_operator_trust`, `test_manifest_and_provisioning_cannot_supply_trust`, `test_provenance_cache_roundtrip_and_old_cache`, `test_cached_operator_spoof_is_not_authority`, `test_destructive_wins`, `test_strict_env_rejects_nonoperator_sources`, `test_search_describe_agree`. Assert serialized search and describe both contain the effective `risk_hint` and all provenance fields for live/cached, default/strict/trusted cases; helper-only agreement is insufficient. Include unknown annotations, prose-only read claims, config reload removing trust, forged server metadata and scope-independent policy denial controls.

Docs text: “Risk hints describe discovery, not authorization. Inferred LOW is unverified by default. Export PMCP_STRICT_TOOL_HINTS=1 to floor untrusted LOW to MEDIUM. An operator may set trust_tool_hints=true on a user/custom server definition; project overrides do not inherit that trust. A manifest-only server can regain LOW under strict mode only through an operator definition. Strict mode defaults off.”

#### R3 — C5 principal-bound sessions

Packet files: `transport/principal.py` (new), `transport/http.py:create_http_app/handle_mcp`, `auth.py:AuthMessage/ResourceServerTokenClaims/validate_resource_server_token`, `GatewayServer.__init__/_run_http`, CLI parser/main, `env_store.py`; `tests/test_mcp_principal.py`, affected auth/HTTP/CLI/server/env tests; README/CHANGELOG/SECURITY.

Freeze `--principal-claim` / `PMCP_PRINCIPAL_CLAIM`, default `sub`. Explicit CLI wins, then trusted operator environment, then default; register in `PATH_AND_TRUST_ENV_VARS`, never project/manifest/server sourced. Validate once at startup: nonblank single top-level claim name, no control characters; reject deployment/token constants `iss`, `aud`, `azp`, `client_id`, `scope`, `scp`, `iat`, `nbf`, `exp`, `jti`, `typ`. The alternative replaces `sub` for every token, with no per-token fallback or dotted claim lookup. Operators must choose an identity-stable user claim; this is not proof of tenant isolation.

`principal_from_claims` accepts only `ResourceServerTokenClaims` after signature/issuer/audience/scopes validation. Require selected value be a string with non-whitespace content; preserve its original characters, including significant surrounding spaces and Unicode. Subject encoding is canonical JSON `[validated_issuer, claim_name, original_value]` with fixed separators and Unicode handling, not delimiter concatenation. Build SDK `AccessToken(token="pmcp-verified", client_id="pmcp-gateway", subject=encoded, claims={"iss": validated_issuer}, scopes=validated_scopes)` and `AuthenticatedUser`; attach `scope["user"]` and SDK auth credentials before `session_manager.handle_request`. Store no raw bearer or unrelated claims in the bridge. Keep `pmcp.auth` diagnostics value-safe. Ensure claims.issuer is the exact configured validated issuer, not normalized or unverified input.

Missing/non-string/empty/whitespace claims use new fixed `AuthMessage` members and `invalid_token` 401. Every request revalidates token and scopes; session existence never authorizes. Same identity with rotated token remains accepted; different identity must match unknown-session status/body exactly through SDK session ownership. Shared-secret mode retains one deployment identity domain with its existing constant-time token check, no fabricated issuer/subject; unauthenticated mode retains its explicitly unbound behavior.

V3 tests: `test_cross_principal_session_equals_unknown`, `test_rotation_same_principal_allowed`, `test_scopes_rechecked_on_existing_session`, `test_two_subjectless_tokens_refused`, `test_selected_claim_replaces_sub`, `test_principal_encoding_has_no_delimiter_or_cross_claim_collision`, `test_claim_startup_validation_and_operator_sourcing`, `test_no_bearer_in_sdk_user_or_downstream`, `test_shared_secret_and_none_preserved`. Use fake local signing/JWKS fixtures and real SDK initialization/session reuse; assert bridge shape and actual wire refusal, not just helper output. Include same subject across two issuer fixtures, whitespace-only vs significant whitespace, non-ASCII and malicious raw claim values absent from logs/errors.

Docs text: “Resource-server sessions are bound to the verified issuer and selected principal claim. Tokens without a usable selected claim are refused. --principal-claim (default sub) selects one claim for all tokens. Rotation preserving identity works; authorization is checked on every request. This is session binding, not tenant isolation or shared-service deployment policy.”

#### R4 — C4 authorization discovery

Packet files: `transport/http.py:create_http_app/handle_protected_resource_metadata/_auth_headers`, `auth.py:protected_resource_metadata_urls/check_auth_config`, CLI parser/main, `GatewayServer.__init__/_run_http`, `env_store.py`; `tests/test_mcp_discovery.py`, affected auth/HTTP/CLI/server/env tests; README/CHANGELOG.

Add `--protected-resource-metadata-url` / `PMCP_PROTECTED_RESOURCE_METADATA_URL`, default unset. In resource-server mode, an unset value with a URL audience derives `scheme://authority/.well-known/oauth-protected-resource<resource-path>` (root well-known path for an empty/root resource path), dropping query and fragment, from operator configuration only; never Host/Forwarded/request content. Validate the candidate through the existing `sanitize_public_auth_url` and `check_auth_config` public-URL rules before advertisement or routing. If a derived URL is non-public/otherwise rejected, retain today's startup behavior without metadata advertisement/route and emit one fixed value-free warning; do not weaken the public-URL rule for loopback/private audiences. An explicitly configured invalid URL always fails startup. Opaque non-URL audiences require an explicit valid metadata URL. Route the validated literal path, including path-scoped forms, and wire CLI → constructor → app.

Add app/constructor `authorization_server_issuers: list[str] | None`, CLI repeatable `--authorization-server-issuer`, environment `PMCP_AUTHORIZATION_SERVER_ISSUERS` as a JSON string array. Default is the existing validating `PMCP_OAUTH_ISSUER` / `--oauth-issuer` singleton; absent values remain absent outside resource-server mode. Register gateway env names in `PATH_AND_TRUST_ENV_VARS`. Validate URL syntax without replacing issuer strings. Advertise those exact issuer identities in `authorization_servers`, preserving consistently configured trailing slash. At startup require advertised set equals validating issuer set (currently one); reject disagreement, not list length. Future multiple issuers need separate validation configurations; this phase adds no multi-issuer validator.

Preserve existing `authorization_server_metadata_url` API parameter as a deprecated metadata-document hint; it no longer supplies `authorization_servers`. Do not guess issuer by stripping URL suffixes or fetch a document at startup. Resource-server callers obtain advertisement from their required validating issuer; outside that mode an explicit issuer list is needed for advertisement. Warn with fixed deprecation text and document this exact mapping. Keep `normalize_auth_metadata`'s unrelated downstream metadata compatibility; do not reinterpret its old field globally.

Both missing-token 401 and insufficient-scope 403 challenges include the configured resource metadata URL and configured requested scopes, excluding `offline_access`; metadata scope advertisement excludes it too. Preserve existing rejection of insufficient required scopes. In the downstream-client role, reverse `protected_resource_metadata_urls` to path-scoped first, root fallback second, deduplicating the no-path case.

V4 tests: `test_normal_startup_challenge_metadata_issuer_chain`, `test_issuer_exact_match_and_trailing_slash`, `test_startup_rejects_advertised_validator_disagreement`, `test_deprecated_metadata_parameter_mapping`, `test_401_403_scopes_exclude_offline_access`, `test_downstream_discovery_path_first`, `test_forged_host_cannot_change_metadata`, `test_cli_constructor_app_metadata_wiring`, `test_metadata_derivation_root_and_path`, `test_nonpublic_derived_url_warns_once_without_advertisement`, `test_explicit_invalid_metadata_url_fails`, `test_opaque_audience_requires_explicit_url`. Use actual constructed app and local fake issuer endpoint, no production provider; assert bodies/headers and request order. Preserve public-URL rejection and shared-secret/none behavior.

Docs text: “Normal resource-server startup publishes protected-resource metadata when explicitly configured or derivable under the public-URL rule. Non-public derived URLs keep startup behavior with one warning and no metadata advertisement; explicit invalid URLs fail startup. authorization_servers now contains the validating issuer identity, not its metadata-document URL. The deprecated authorization_server_metadata_url parameter remains a document hint. Advertisement and validation issuer sets must agree exactly at startup, including trailing slash.” Include all new option defaults, explicit URL requirement for opaque audiences and downstream path-first fallback.

#### R6 — C7 negotiation and result guards

Packet files: `client/result_guard.py` (new), `ClientManager._send_initialize/_is_protocol_version_initialize_error/call_tool_with_task/read_resource/get_prompt`, `ClientManager.get_task_result_with_task/_fetch_task/list_tasks/cancel_task`, `tools/handlers.py:GatewayTools.invoke/_audit` and new result-guard audit sink, `server.py:GatewayServer.__init__` callback wiring, `types.py:GatewayAuditEvent`, `resource_routing.py` (sanitizer import move); `tests/test_mcp_result_guards.py`, `tests/test_task_units.py`, existing manager/tools/server tests; README/CHANGELOG. Read package `pmcp.__version__` without editing version files.

Send `clientInfo={"name":"pmcp","version":pmcp.__version__}`. Freeze supported selections to `2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`. A successful unsupported string raises new typed `UnsupportedProtocolVersion` before `notifications/initialized`, discovery or ordinary calls; clean up the connection. Missing/non-string version retains current requested-version fallback, explicitly tested. Current code tolerates every string: characterize representative earlier (`2024-10-07`), malformed and future (`2026-07-28`) selections and document new refusal of **all** strings outside the declared set, not only those examples.

Replace prose-first retry with structured decisions over `DownstreamError.code/data`: `-32022` never retries; `-32602` with a usable `data.supported` string list selects the highest preferred supported intersection at most once. A usable list with no intersection, including modern-only, fails. A legacy version error without usable supported data retains the single `2024-11-05` fallback. Non-version structured errors never retry even if prose says “protocol version.” Only unstructured legacy exceptions use the existing narrow message heuristic. Malformed data/empty lists have an explicit no-usable-data branch; do not print raw error.data. Keep the old `test_send_initialize_retries_legacy_on_protocol_error` as the unstructured compatibility control and add structured precedence cases.

New `require_complete_result(result, *, method, protocol_version, task_requested=False, task_supported=False)` returns the sanitized result; each caller assigns it back before proceeding. It runs immediately after the three manager `_send_request` calls, before R8 admission, registered redaction, task recording or handler success audit. `resultType="complete"` passes only without contradictory interaction markers; absent discriminator passes only for the negotiated declared legacy versions and only absent interaction markers. `input_required`, `upload_required`, state-only `requestState` (even with a missing or misleading complete tag), unknown/non-string tags, unrequested task results and unsupported task dialects raise fixed typed `UnsupportedResult`; never retry a mutation. Refusal carries no transfer targets, upload URLs, tokens, request state or raw result in errors, audit or logs. Existing negotiated/requested legacy task handling continues via `effective_task_mode`, `task_answer_of`, `usable_task_response`, preserving gateway task tools. Do not globally reject task-shaped ordinary opaque application data without discriminator/interaction markers; retain existing legacy behavior for that case. DESIGN owns modern missing-tag policy.

Before any result passes, remove the entire exact `_meta["io.modelcontextprotocol/files"]` entry from protocol metadata, including result/content metadata in complete and supported legacy responses; do not redact individual transfer values and forward a residual key. Apply the same guard to metadata nested in result containers, without parsing opaque text as JSON. Preserve every unrelated safe metadata entry and legitimate content. The sanitizer returns only the sanitized value and a dropped-key count. Add a typed manager callback for fixed guard observations: method from a fixed enum, negotiated protocol version, `dropped_meta_key` restricted to the literal Files key, nonnegative `dropped_meta_count`, and a fixed optional `result_guard_reason`; never raw result/error data or transfer values. `ClientManager` currently has no audit facility: add a setter and wire it in `GatewayServer.__init__` after constructing `GatewayTools`, before any connection/discovery. The sink on `GatewayTools` extends `_audit` and `GatewayAuditEvent` with those fields and records an action `result_guard` before result conversion/success or refusal propagation. Resource/prompt and task paths reach this sink directly, without relying on `GatewayTools.invoke`. Standalone managers may use a no-op sink; sanitization/refusal is mandatory regardless of audit configuration. Sanitize before invoking any observer; refused forms emit only fixed reason/count observations, never discarded values. Dropping this disabled extension does not enable an upload, fetch or filesystem operation. R6 consolidates the sanitizer shipped in R8; later extension routes must be explicitly gated and preserve default refusal. Audit/log observers must receive only sanitized results or fixed refusal markers.

Apply **Files-key sanitization only**, without `require_complete_result` status/discriminator classification, immediately after `tasks/result` in `get_task_result_with_task`, `tasks/get` in `_fetch_task`, and `tasks/list`/`tasks/cancel` payload reads, before parsing, `_record_task`, fallback handling or return. Strip nested protocol metadata including stored task raw payloads; preserve valid pending/running/completed legacy task states, TTLs, fallback and connection pinning. The generic three-method classifier must never treat an ordinary legacy task status as an unsupported interactive result. Keep list/index resource sanitization from R8, including safe metadata preservation.

V6 tests: `test_package_identity_on_initialize`, `test_supported_and_missing_version_controls`, `test_unsupported_selection_stops_before_initialized`, `test_structured_version_error_precedence`, `test_legacy_intersection_and_single_fallback`, `test_three_method_result_guard_before_success`, `test_input_required_state_only_never_replayed`, `test_upload_required_and_state_only_refused_for_all_methods`, `test_files_meta_key_dropped_from_complete_and_legacy_results`, `test_files_transfer_values_absent_from_output_audit_and_logs`, `test_files_guard_preserves_unrelated_metadata`, `test_legacy_task_tools_preserved`, `test_task_result_get_list_cancel_files_key_dropped`, `test_result_guard_audit_callback_wired_for_every_boundary`, `test_guard_errors_redact_raw_data`. Parameterize every method/tag/version class; spy on audit success, task record, resource conversion and calls to prove unsafe results never reach them. Use synthetic transfer URL/token sentinels, explicit upload-required results, bare requestState results, misleading complete tags and nested Files metadata across all three classified methods and all four task payload methods. Enter real server→manager→GatewayTools audit wiring, inspect serialized `GatewayAuditEvent` fields, and verify exact drop counts for multi-item payloads, zero raw values, and guard observations preceding success conversion. Prove legacy task status and TTL controls survive unchanged. Capture model-facing output, audit events and logs: assert sentinels and the entire Files key are absent from returned output, only value-free dropped-key/count markers appear in audit, and no transfer or replay occurs. Assert valid complete/legacy controls actually reach the production manager and preserve content plus unrelated metadata.

Docs text: “PMCP now advertises its installed package identity, refuses successful initialization outside its documented four-version set, and fails unsupported interactive/upload/state-only result forms explicitly. Disabled Files metadata is removed as a whole key, including from complete results; unrelated metadata is preserved. Unstructured legacy fallback and supported legacy task tools remain available. Unsupported operations are not replayed.” List all four versions, previous permissive-string behavior and the new refusal category.

### SL-1 — Evidence and documentation closeout

- **Scope**: Reconcile all packet receipts, EC oracles and per-PR migration documentation without introducing implementation changes.
- **Owned files**: none
- **Interfaces provided**: `REPAIR acceptance receipt`
- **Interfaces consumed**: `REPAIR implementations and per-PR documentation`, `SSE bound contract`, `principal bridge`, `result guard`, `resource admission`, `annotation provenance`
- **Parallel-safe**: no
- test: Inspect V1–V8 nonzero collection and per-oracle results, including successful controls.
- impl: Reconcile existing evidence into the runner-owned closeout; send defects back to SL-0, never mutate its files concurrently.
- verify: V9 and documentation review against the exact settings/behavior above; reuse unchanged passing evidence when valid.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | (read-only receipts) | (none) | V1–V8 receipt checks |
| SL-1.2 | impl | SL-1.1 | (read-only documentation) | (none) | verify each packet's README/CHANGELOG text |
| SL-1.3 | verify | SL-1.2 | (read-only) | (none) | V9 |

## Verification

Commands below are **future implementation verification**, not permission to run now. Before each run inspect memory, swap, CPU/load, memory pressure and effective cgroup limits. Narrow tests run serially (`-n 0`), never auto workers. Heavy/multi-package/full or version-matrix work belongs only on the authorized designated test host or hosted CI, with host booking, capacity checks, project-wide exclusive admission and bounded workers; no such command is scheduled here. No mutation testing or workflow-guard tests on the shared development host. PROVE runs prepared SDK versions serially; no dependency installation or lock promotion here.

Resolve `repair_python` to this worktree's existing prepared `.venv/bin/python` **before** isolation and fail if absent; never select system Python or install an environment to run a test. Set `repair_evidence` to an owned durable directory outside pytest scratch. Use a fresh isolated process HOME/XDG before project import/collection; remove ambient PMCP/provider/credential variables via `env -i`, with synthetic values created only by fixtures. Do not inspect their values. Each command below uses this shell function in the same shell; it preserves the runner's status and logs the scratch receipt. An existing prepared interpreter replaces `uv run --locked python` as allowed by CONTRIBUTING.

```bash
repair_python="$(pwd -P)/.venv/bin/python"
[ -x "$repair_python" ] || { printf '%s\n' "Prepared worktree interpreter missing" >&2; exit 1; }
umask 077
repair_evidence_root="$(pwd -P)/.dev-skills/evidence/v14/REPAIR/SL-0"
mkdir -m 700 -p "$repair_evidence_root" || exit 1
repair_evidence="$(mktemp -d "$repair_evidence_root/run-XXXXXXXX")" || exit 1
chmod 700 "$repair_evidence" || exit 1
repair_test() (
  repair_label="$1"
  shift
  umask 077
  repair_isolation="$(mktemp -d)" || exit 1
  chmod 700 "$repair_isolation" || exit 1
  printf '%s\n' "$repair_isolation" >"$repair_evidence/$repair_label.isolation-path"
  mkdir -m 700 "$repair_isolation/home" "$repair_isolation/config" \
    "$repair_isolation/cache" "$repair_isolation/tmp" || exit 1
  if env -i PATH="$(dirname "$repair_python"):/usr/bin:/bin" \
    HOME="$repair_isolation/home" XDG_CONFIG_HOME="$repair_isolation/config" \
    XDG_CACHE_HOME="$repair_isolation/cache" TMPDIR="$repair_isolation/tmp" \
    PYTHONNOUSERSITE=1 PYTEST_ADDOPTS= \
    "$repair_python" scripts/pytest_temp.py -- "$@" -q -n 0 \
    --junitxml="$repair_evidence/$repair_label.xml" \
    >"$repair_evidence/$repair_label.log" 2>&1; then
    repair_status=0
  else
    repair_status=$?
  fi
  printf '%s\n' "$repair_status" >"$repair_evidence/$repair_label.exit-status"
  exit "$repair_status"
)
# V1
repair_test R1 tests/test_mcp_lifetimes.py
# V2
repair_test R2 tests/test_mcp_sse_limits.py
# V3
repair_test R3 tests/test_mcp_principal.py
# V4
repair_test R4 tests/test_mcp_discovery.py
# V5
repair_test R5 tests/test_mcp_annotation_trust.py
# V6
repair_test R6 tests/test_mcp_result_guards.py
# V7
repair_test R7 tests/test_mcp_schema_scope.py
# V8
repair_test R8 tests/test_mcp_resource_fidelity.py
```

Run only the selected packet command per iteration, not the whole block. Tests use repository `not live and not slow` selection. Record interpreter/SDK version without importing project modules outside isolation. Tests designated for a prepared 2.3 transport must fail clearly if that required environment is absent; no skip may count as overflow proof. Keep signature-double evidence separate from transport behavior evidence.

V9 (`automation.suite_command`) is the following affected-path regression command, using `repair_test` above on the admitted test host or hosted CI after all packets; it is not a full repository suite:

```bash
repair_test repair-regression tests/test_mcp_lifetimes.py tests/test_mcp_sse_limits.py tests/test_mcp_principal.py tests/test_mcp_discovery.py tests/test_mcp_annotation_trust.py tests/test_mcp_result_guards.py tests/test_mcp_schema_scope.py tests/test_mcp_resource_fidelity.py tests/test_transport_http.py tests/test_client_manager.py tests/test_tools.py tests/test_server.py tests/test_auth.py tests/test_config_loader.py tests/test_manifest_cache.py tests/test_env_overlay_provenance.py tests/test_cancel_teardown.py tests/mcp2x/test_client_transport.py tests/mcp2x/test_server_handlers.py tests/test_gateway_tool_schemas.py tests/test_nullable_schema_portability.py tests/test_task_units.py tests/test_lazy_start.py tests/test_cli.py tests/test_env_store.py tests/test_manifest.py tests/test_refresher.py tests/test_secret_refs_487.py tests/test_auth_operator_messages.py tests/test_auth_public_url_rule.py tests/test_store_reader_inventory.py tests/test_client_manager_reconnect.py tests/test_server_lifecycle.py
```

During implementation select existing tests narrowly from those files by node id/`-k` after inspecting changed paths, retaining their existing assertions; include auth operator-message/public-URL tests for R3/R4, task tracking for R6, secret-registry tests for R8 and CLI/env wiring selectors for every changed option. A test timeout/assertion is a failure; interruption is unverified. Never rerun after an external kill automatically. Preserve durable logs/JUnit and printed scratch path; runner cleanup is not HOME isolation. The run owner removes only the recorded isolation directory after confirming all children exited; record ownership and a 24-hour retention deadline in the private receipt, extending it if processes survive. No `--keep-temp` unless explicitly declared with owner/purpose/deadline.

## Execution Notes

PR packet sequence for this single writer: incorporate merged R1/PR #515, then R2, R7, R8, R5, R6, R3, R4. R7's source/tests are disjoint from R1 and may be prepared before #515 merges, with its README/CHANGELOG edits queued in the shared documentation slot; this is not permission for a second writer. R2/R8/R5/R6 cannot start before R1 merges because R1 edits manager connect bookkeeping, including `ensure_connected`. This explicitly overrides the roadmap’s earlier assumption that R1 never edits manager and R2 can start alongside it. R5 precedes R3 in the shared env slot, matching the final roadmap; R6 follows R5 immediately to close result/task metadata gaps sooner; its newly declared `server.py` audit wiring overlaps R3/R4, so these packets are serialized R6 → R3 → R4 with no semantic dependency on their auth behavior. Shared paths are serialized as follows:

| Surface | Packet order |
|---|---|
| `client/manager.py`, `test_client_manager.py` | R1 (including connect bookkeeping and `ensure_connected` edits) → R2 → R8 → R5 → R6 |
| `server.py`, `test_server.py` | R1 → R8 → R6 → R3 → R4 |
| `transport/http.py`, `test_transport_http.py`, `cli.py`, `test_cli.py` | R1 → R3 → R4 |
| `env_store.py`, `test_env_store.py` | R2 → R5 → R3 → R4 |
| `types.py` | R8 → R5 → R6 |
| `resource_routing.py` | R8 → R6 (move Files sanitizer; unchanged behavior) |
| `test_task_units.py` | R6 |
| `test_lazy_start.py`, `test_cancel_teardown.py` | R1 |
| `tools/handlers.py`, `test_tools.py` | R7 → R5 → R6 |
| `auth.py`, `test_auth.py` | R3 → R4 |
| README/CHANGELOG/SECURITY | one slot per packet, in packet order |

These are editing constraints, not claims that security repairs require unrelated semantics. Any future concurrent arrangement needs a new validated ownership plan; this document authorizes no fanout. #503 is a later manager editor: coordinate its file slot after the current owner releases it, rebase with semantic review and rerun affected manager regressions, never overwrite its changes. R1's active writer has the first HTTP/lifetimes/server/CLI and manager slots. Its round-3 review is pending evidence, not a passing merge verdict; record the actual merge and recheck ownership before continuing. No additional R1 writer starts here.

R6 additionally owns `resource_routing.py` for the sanitizer import move; shared resource fixtures remain in R8's test file and are rerun unchanged. New tests keep their fixtures inline; no shared conftest edit is planned. Existing `tests/test_server_lifecycle.py`, `tests/test_client_manager_reconnect.py`, `tests/test_auth_operator_messages.py`, `tests/test_auth_public_url_rule.py`, `tests/test_env_overlay_provenance.py`, `tests/test_nullable_schema_portability.py`, task/subscription regressions and `tests/mcp2x/*` are read-only verification inputs unless an oracle must change; declare any additional writer slot first. `pyproject.toml`, `uv.lock`, workflows, generated clients and shipped manifest/cache files stay untouched: no dependency/schema generator refresh is required. The schema snapshot is owned only for R7's public description changes. No external service, real credential or provider fixture is permitted.

SL-0 owns per-PR documentation; SL-1 reviews every producer. Preserve legacy peers, redaction, narrowing-only project policy, per-request authorization, same-task transport cleanup and no inbound bearer forwarding. No outer structured-content copy, adapter implementation, Apps rendering, tenant-isolation claim or authorization-server implementation. Keep the deferred parity note for tool binary data. Each implementation PR requires the roadmap's cross-vendor review before merge; this planning task starts no reviewers and opens no PR.

## Acceptance Criteria

The EC text remains solely in the roadmap. Each command uses the isolated runner function above; falsifiers are ordinary hostile fixtures and assertions, not mutation tests.

- [ ] EC-REPAIR-1 — proven by `repair_test R1 tests/test_mcp_lifetimes.py`, falsified by cancellation of the healthy started call, duplicate terminal sends, cross-request cancellation or failure of the merged cleanup oracles; path-entered controls construct `create_http_app` with the real SDK and gateway-local handler.
- [ ] EC-REPAIR-2 — proven by `repair_test R2 tests/test_mcp_sse_limits.py`, falsified by acceptance of an oversized supported-transport event, false boundedness reporting, a hanging pending call or replay; path-entered controls construct `_connect_streamable_http` and preserve a valid below-limit response.
- [ ] EC-REPAIR-3 — proven by `repair_test R4 tests/test_mcp_discovery.py`, falsified by an unreachable metadata route, mismatched issuer accepted at startup or challenge leaking unconfigured values; path-entered controls construct `GatewayServer._run_http` and follow the actual challenge/metadata chain.
- [ ] EC-REPAIR-4 — proven by `repair_test R3 tests/test_mcp_principal.py`, falsified by cross-principal session acceptance, missing-claim acceptance or authorization reuse after scope loss; path-entered controls construct the authenticated SDK session and prove same-principal rotation succeeds.
- [ ] EC-REPAIR-5 — proven by `repair_test R5 tests/test_mcp_annotation_trust.py`, falsified by default LOW filtering changing, strict mode accepting forged trust or project-shadow trust inheritance; path-entered controls run `load_configs`, live/cache ingestion and `GatewayTools.catalog_search/describe` with both trusted and untrusted definitions.
- [ ] EC-REPAIR-6 — proven by `repair_test R6 tests/test_mcp_result_guards.py`, falsified by unsupported initialize acceptance, forbidden retry, unsafe upload/state-only result success, Files metadata payload/transfer-value leakage to output/audit/logs, a Files key surviving in returned output, loss of unrelated safe metadata or loss of supported legacy tasks; path-entered controls enter `_send_initialize` and the three classified manager result boundaries plus task result/get/list/cancel sanitization and the real audit callback wiring.
- [ ] EC-REPAIR-7 — proven by `repair_test R7 tests/test_mcp_schema_scope.py`, falsified by any schema-triggered network attempt or missing-key acceptance; path-entered controls exercise `input_schema_for` and actual invoke/describe with a valid local-ref success control.
- [ ] EC-REPAIR-8 — proven by `repair_test R8 tests/test_mcp_resource_fidelity.py`, falsified by ambiguous/origin-spoofed routing, failure to route an authorized qualified unlisted resource, unauthorized unlisted dispatch, lost size/MIME/security metadata, host metadata in model text, a Files key/transfer sentinel surviving before R6, offline implicit connection attempts, unambiguous list URI changes, blob mutation, secret delivery or unrestricted pre-admission scan; path-entered controls traverse `GatewayServer._handle_read_resource` into `ClientManager.read_resource` with clean byte-identical and hostile fixtures.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `no_spec_delta`
- target surfaces: `src/pmcp/`, `tests/`, `README.md`, `CHANGELOG.md`, `SECURITY.md`
- evidence paths: `.dev-skills/evidence/v14/REPAIR/SL-0/`, `.dev-skills/evidence/v14/REPAIR/SL-1/`
- redaction posture: `metadata_only`
- downstream handling: `none`

Runner-owned receipts record selectors, counts, SDK versions, statuses and fixed reason codes, never raw credentials, principal values, private hosts or payloads. Missing/malformed evidence is non-human `contract_bug`; any scope/interface deviation requiring a different EC needs roadmap amendment before downstream reliance. The plan provides no passing runtime claim until these receipts exist.
