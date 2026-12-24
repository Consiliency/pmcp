# Phase roadmap v14 — MCP compatibility and correctness

## Context

Decisions are stated here in full; review packet `pmcp-mcp-spec-20261201` is archived evidence, not required authority. C1–C10 repairs and OQ10 are active; new features are scheduled by the owner's OQ1 answer of 2026-12-01, each behind its own gates. Research inspected PMCP 3.1.0 at e5e1451, SDK 2.2.0 locked, `>=2.2.0,<3.0.0` admitted: observations, not future commit requirements. Runtime interoperability, SSE overflow/idle-404 recovery and host rendering remain unverified.

Adopt C1–C10 repairs now; OQ10 settled C6's default off on 2026-12-01. On 2026-12-01 the owner answered OQ1: MODERN, SKILLS, ELICIT and TASKS are scheduled in roadmap order (OQ1a, OQ1b and OQ1c all yes). Each still starts only when its listed gates are met, including direct pilot qualification. On 2026-12-03 the owner selected authenticated HTTP form elicitation (OQ4), researcher collection/cancellation via T1 and native T2 with a 24-hour terminal retention cap when persistence is enabled (OQ5), and digest-pinned gateway-aware content invoking existing tools with no native projection (OQ11). Feature qualification does not block REPAIR/PROVE/DESIGN. No tests, builds, installations or external writes accompany roadmap creation.

## First Working Outcome

A healthy HTTP tool call survives the outer control timeout without losing bounded cancellation. Observe a response-started call outliving that timeout, completing exactly once while a concurrent request remains unaffected: **EC-REPAIR-1**. The #491 PR carries this regression itself; modern downstream support, Apps and broader conformance remain deliberately unfinished.

## Architecture North Star

Keep the gateway's two roles distinct: upstream SDK-owned protocol behavior and downstream PMCP-owned request plumbing. Preserve legacy peers while making result, identity, policy and origin boundaries explicit. Compare an incremental downstream seam with a bounded SDK-backed adapter before choosing either. A version advertisement is never evidence of end-to-end support.

## Assumptions

- Prepared environments exist; planners never install into shared environments to obtain evidence.
- Engineering repairs below require no owner product decision. Releases and new directions do.
- Every phase preserves 2025-11-25 and earlier supported peers, including legacy missing-discriminator results and existing gateway task tools.
- Source anchors under `src/pmcp/` are `transport/http.py:723` (`create_http_app.handle_mcp`, request lifetime and identity), `transport/http.py:704` (`handle_protected_resource_metadata`), `client/manager.py:4292` (`_connect_streamable_http`), `client/manager.py:1063` (`_infer_risk_hint`), `client/manager.py:4674` (`_route_downstream_frame`), `tools/handlers.py:643` (`_GATEWAY_TOOL_SPECS`, invocation schema promise) and `server.py:739` (`_handle_read_resource`). Follow symbols when lines move.

## Non-Goals

No blanket SDK replacement, legacy removal, version-only migration, generalized validator, outer structured-content copy, default deduplication, authorization-server/DPoP implementation, blind capability union, generalized roots/sampling/logging relay or universal scopes retrofit. The four new feature implementations are scheduled by OQ1 (answered 2026-12-01) and still require detailed plans; release preparation/dispatch remain separately authorized.

## Cross-Cutting Principles

- Preserve secret redaction, truncation and audit guarantees, operator consent, package/provenance trust, narrowing-only project policy and per-request authorization. Neither server hints, session handles nor headers confer authority.
- Never forward inbound bearer tokens downstream or replay mutations after uncertain outcomes. Unsupported results fail explicitly before success/audit conversion.
- Each PR needs cross-vendor panel review before merge, with review evidence bound to its reviewed content and ECs. Resolve objections; no review by one vendor alone substitutes. This roadmap does not authorize GitHub writes or review agents now.
- Each implementation PR includes focused regressions, documentation and a `CHANGELOG.md` migration entry for behavior and default changes: C1 timeout, C2 limits, C4 `authorization_servers`/issuer agreement, C5 subject-less refusal, C6 strict opt-in, C7 version/result failures, C10 ambiguous reads/blobs. New phases document capability changes, enabling settings, finite defaults and disable/rollback behavior. README/help, changelog and security edits acquire one serialized documentation slot.
- Every new surface (modern endpoints, first-party/relayed Skills, elicitation, Tasks and durable state) is off by default and operator-sourced only, never project/manifest/server-controlled. Each phase proves unchanged configuration advertises no new upstream extension, declares no new downstream capability and writes no new state. Definition-bound settings use R5 provenance and its project-shadowing fixture.
- Each phase's closeout includes legacy compatibility and redaction/policy regressions. Unknown evidence stays unknown; SDK unit tests and an observational official harness do not certify PMCP.
- Every host-dependent claim is an acceptance gate: record exact endpoint/version, account eligibility and model (in private evidence only), runtime and host build, feature flags, organization settings and permission mode. Catalog/vendor names are not endpoint evidence. Advertise only implemented, authorized routes; downstream declarations reflect actual consumption, never blind upstream union. Local capabilities need no downstream advertisement.

## Top Interface-Freeze Gates

- [x] IF-0-REPAIR-1 — C2 version-gated SSE setting, bounded failure and recovery contract.
- [x] IF-0-REPAIR-2 — C7 identity, negotiation and result classification contract.
- [x] IF-0-REPAIR-3 — C5 verified-principal binding and per-request authorization contract.
- [x] IF-0-REPAIR-4 — C9 truthful schema scope and offline-reference boundary.
- [x] IF-0-PROVE-1 — C3 two-role/two-era SDK evidence and C8 isolated-probe evidence contract.
- [x] IF-0-DESIGN-1 — C11 adapter design and applicable extension-contract baselines; implementation remains gated.
- IF-0-MODERN-1 — Qualified modern adapter and legacy coexistence.
- IF-0-SKILLS-1 — Exact-byte Skills, origin and host-policy contract.
- IF-0-ELICIT-1 — Principal-bound opaque continuation contract.
- IF-0-TASKS-1 — Durable task ownership and versioned lifecycle.

## Phases

### Phase 1 — Independent correctness repairs (REPAIR)

**Objective**
Deliver C1, C2, C4–C7, C9 and C10 as independently reviewable repairs. Plan this phase first, starting with C1/#491. No lane waits for broad conformance, a new protocol adapter or a product decision.

**Exit criteria**
- [x] EC-REPAIR-1 — C1: healthy response-started calls outlive the outer timeout; body/control, inactivity and absolute ceilings stay distinct; cancellation is request-isolated with eventual child cleanup; terminal errors require a usable writer. Keep `--request-timeout`/`PMCP_REQUEST_TIMEOUT`, default 60 seconds, for body/control; every response-started request except `subscriptions/listen` gets an HTTP-layer absolute cap, the larger of `PMCP_REQUEST_CEILING_MS` (default 600000 ms; `_request_ceiling_ms` at `client/manager.py:965`) and `PMCP_REQUEST_TIMEOUT`, so raising `--request-timeout` never shortens a request that completes today. README ("Downstream call tunables") and CHANGELOG state that the ceiling now also bounds gateway-local and other non-tool requests; the plan sets how the HTTP and manager ceilings, equal by default, order their terminal errors. Downstream tools also retain `options.timeout_ms` inactivity. Include a gateway-local long-tool fixture. No new required setting. README/help/release notes explain the changed hard-cap meaning. Preserve `subscriptions/listen`'s no-absolute-cap exemption, legacy calls and redaction.
- [x] EC-REPAIR-2 — C2: document a named finite event limit, default 1048576 bytes, passed only behind an SDK signature gate. This matches the already-effective SDK 2.3 default (1 MiB); omission is not unlimited. SDK 2.2 streamable and legacy HTTP+SSE on either version report unsupported caller-settable enforcement, never claim to be bounded. Valid below-limit responses succeed with content preserved; overflow, including large blobs, fails typed without truncating into success. Recovery leaves no hanging calls and permits a subsequent successful call without replay. Never configure `None`/unlimited silently.
- [x] EC-REPAIR-3 — C4: normal startup serves protected-resource metadata; a client follows challenge → metadata → issuer without hints. Publish the configured validating issuer identity in `authorization_servers`, not the metadata-document URL currently used at `handle_protected_resource_metadata`, `transport/http.py:704`; preserve the deprecated configuration name with documented mapping. In resource-server mode advertised issuers match the configured validating issuer set (currently one); reject disagreement at startup, not multiple entries as such. Compare exact validated issuer strings, including trailing slash, without URL normalization; preserve a consistently configured slash form. Require separate validation configuration for each supported issuer, not an unrelated advertised issuer. Test configured scopes in 401/403 challenges, omit `offline_access`, and, in the downstream-client role (`protected_resource_metadata_urls`, `auth.py:1575`), try path-scoped metadata before root. Extra metadata fields alone are not defects.
- [x] EC-REPAIR-4 — C5: bridge verified principals to SDK `AuthenticatedUser`; deny cross-principal sessions indistinguishably from unknown sessions, allow same-principal rotation and reauthorize changed scopes each request. Default claim is `sub`; a startup-validated operator-selected claim replaces it for every token, never per-token fallback; refuse deployment-constant claims such as `iss` and `aud`. Missing, non-string, empty/whitespace-only values fail with value-free `AuthMessage` responses; never absent/shared ownership. Encode `(validated issuer, claim name, original value)` unambiguously, preserving significant characters; test delimiter/cross-claim collisions and two subject-less tokens. Use validated issuer in `AccessToken.claims`, fixed gateway client identity and no raw bearer in `AccessToken.token`. Shared-secret/unauthenticated behavior stays defined. Release notes distinguish session binding from tenant isolation (OQ6); exploitability remains unverified.
- [x] EC-REPAIR-5 — C6: server, heuristic and operator provenance survives live inference, manifest persistence, search and describe. Label LOW inferred from annotations or prose as unverified. Preserve default filtering: `risk_hint` is discovery metadata, not an authorization boundary (`GatewayTools.catalog_search`, `tools/handlers.py:1503`; no consumer in `policy/policy.py`). Ship one operator-only strict setting, default off, flooring untrusted LOW to MEDIUM in both inference paths, plus per-server operator trust restoring LOW under strict mode; destructive escalation remains. Neither setting may come from project policy/config, manifests or servers. Trust binds to the operator-sourced server definition, not its name: a server whose effective definition comes from project config, a manifest or provisioning never inherits it (`load_configs` at `config/loader.py:1228` lets a project entry override a user entry); include that shadowing fixture. The owner settled the default off in OQ10, superseding the earlier C6 safe-default proposal; implementation remains required. Test defaults, strict/trusted behavior and provenance spoofing.
- [x] EC-REPAIR-6 — C7: send actual package identity; reject successful initialization selecting an unsupported version with a typed connection failure before initialized/ordinary calls. `SUPPORTED_PROTOCOL_VERSIONS` at `client/manager.py:897` lists 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05, but `_send_initialize` at `client/manager.py:5320` currently tolerates any string. Preserve fixtures for that declared set and missing-version fallback; characterize extra legacy selections, recording every new refusal in CHANGELOG rather than claiming no compatibility change. Use structured version errors: modern `-32022` and legacy `-32602`, with `data.supported`; retry only an intersection with the supported legacy set, never modern `-32022` or a modern-only list. A legacy version error without usable supported data retains today’s single 2024-11-05 fallback. Structured classification takes precedence over prose; reconcile `test_send_initialize_retries_legacy_on_protocol_error` at `tests/test_client_manager.py:280` and `_is_protocol_version_initialize_error` at `client/manager.py:1475` without leaking raw error data. Classify `tools/call`, `resources/read` and `prompts/get` in manager before success/audit conversion, including resource/prompt return boundaries at `ClientManager.read_resource` (`client/manager.py:6294`) and `get_prompt` (`client/manager.py:6322`). Missing discriminator retains completion only for negotiated 2025-11-25 or earlier; DESIGN decides modern handling. Unknown, input-required, `upload_required`, state-only and unsupported task results fail typed without replay; retain legacy task tools. Fixtures prevent transfer targets/tokens and the entire `_meta["io.modelcontextprotocol/files"]` key reaching model output, audit or logs, including complete results; preserve unrelated metadata and value-free dropped-key/count audit markers.
- [x] EC-REPAIR-7 — C9: the invocation description accurately states required-key checking; network `$ref` causes no traffic, proved with a failing-on-network fixture. No general validator is introduced.
- [x] EC-REPAIR-8 — C10: qualify duplicate URIs and stamp every returned item's origin from the serving connection; downstream URIs cannot impersonate another origin. Check policy against the resolved `resource_id`. Text follows redaction/truncation policy. Blobs have finite encoded/decoded size and scan-work limits, strict base64 decoding, and registered-secret scans over raw representation and decoded bytes using UTF-8 encodings of registered values/forms; do not claim arbitrary re-encoding detection. Detailed plans must name finite limits and defaults before implementation. Any match, malformed encoding, exceeded limit or incomplete policy-required scan withholds the whole blob with a typed refusal, never partial rewriting or byte slicing. Clean authorized fixtures within every limit remain byte-identical. Include decoded-secret, scan-exhaustion and oversized fixtures. Server-qualified, authorized unlisted resources route correctly; preserve size/MIME/security metadata without implying directory-method support. Host-only metadata stays outside model text. Unambiguous legacy reads work; ambiguous reads fail. Skills exact-byte text-or-refusal belongs to SKILLS; ordinary text keeps existing policy.

**Scope notes**
Eight PR-sized lanes. Implementation paths are relative to `src/pmcp/`; each owns new `tests/test_mcp_<suffix>.py` plus its serialized documentation edits. Existing test edits join ownership: `tests/test_transport_http.py` follows the HTTP chain; `tests/test_client_manager.py` and `tests/test_tools.py` follow their manager/handler owners. Declare changed oracles, preserving their underlying guarantees.

| Lane | Owned implementation files | Test suffix | Serialization |
|---|---|---|---|
| R1 C1 lifetimes | `transport/http.py`, `cli.py`, `server.py` constructor/app wiring | `lifetimes` | Ready immediately; first HTTP/CLI/server owner |
| R2 C2 SSE bound | `client/manager.py`, `env_store.py`, new `client/sse_limits.py` | `sse_limits` | First manager/env owner; parallel R1/R7 |
| R3 C5 principal | `transport/http.py`, `server.py`, `cli.py`, `env_store.py`, `auth.py`, new `transport/principal.py` | `principal` | After R1, R2, R8 and R5 release shared files |
| R4 C4 discovery | `transport/http.py`, `server.py`, `auth.py`, `cli.py`, `env_store.py` | `discovery` | After R3 |
| R5 C6 annotations | `client/manager.py`, `types.py` (cache and per-server trust models), `config/loader.py` (operator-only trust provenance), `env_store.py` (operator-only strict setting), `manifest/refresher.py` (cache read/write), `tools/handlers.py` | `annotation_trust` | After R2, R7 and R8 |
| R6 C7 guards | `client/manager.py`, `tools/handlers.py`, new `client/result_guard.py` | `result_guards` | After R5 |
| R7 C9 schema scope | `tools/handlers.py`, `tools/schema.py` | `schema_scope` | Ready with R1/R2 |
| R8 C10 fidelity | `server.py`, `types.py`, `client/manager.py` resource-read boundary, `secret_registry.py` (new byte-scan helper; existing functions unchanged), new `resource_routing.py` | `resource_fidelity` | After R1 releases server and R2 releases manager; parallel R7 |

R1/R2/R7 start concurrently; R8 follows R1 and R2; R5 follows R8/R7, then R3 acquires shared env settings; R3 waits on R5 only for `env_store.py`, so detailed planning may declare an earlier slot for that edit. R6 follows R5 independently of R3/R4. These are editing constraints, not semantic dependencies. Each config PR owns CLI → constructor → app wiring, gateway-owned env names and README flags; R3 then R4 serialize these files. Declare and serialize any additional shared edit before starting. C7 uses focused fixtures, never waits for C3.

R1 reuses manager inactivity/ceiling helpers without editing R2's file. Distinguish caller cancellation (prompt propagation, eventual cleanup) from expiry; preserve control-timeout and no-double-send assertions in `tests/test_transport_http.py`, including a real SDK path. R2/P3 preserve same-task transport ownership and HTTP-client cleanup (`bounded_wait`, `waits.py:35`, manager transport-owner helpers).

Current tool binary/image data is nested JSON text processed by `GatewayTools.invoke` (`tools/handlers.py:1988`) → `PolicyManager.process_output` (`policy/policy.py:959`) → `GatewayServer._handle_call_tool` (`server.py:586`): string redaction/truncation, no decoded-byte scan. C10's new resource channel uses the stronger fail-closed rule above; it neither promises existing tool binary scanning nor changes that output contract. Record that limitation in the Deferred parity row; never apply text truncation/redaction to accepted resource base64. R8 admits size/work and refuses whole blobs before manager whole-result scanning (`ClientManager.read_resource`, `client/manager.py:6294`, and `redact_registered_in`, `secret_registry.py:108`); preserve unconditional registered-secret protection and text redaction. Real manager-to-server oversized/scan-exhausting fixtures with registered secrets must prove refusal precedes unrestricted scanning.

**Non-goals**
New deployment policy, strict schema enforcement, modern adapter implementation or Apps projection.

**Key files**
- `src/pmcp/transport/http.py`
- `src/pmcp/client/manager.py`
- `src/pmcp/server.py`
- `src/pmcp/tools/handlers.py`
- `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/secret_registry.py`
- `src/pmcp/cli.py`, `src/pmcp/env_store.py`, `src/pmcp/auth.py`, `src/pmcp/manifest/refresher.py`
- `tests/test_mcp_*.py` (new, exact files enumerated above)

**Depends on**
- (none)

**Produces**
- [x] IF-0-REPAIR-1
- [x] IF-0-REPAIR-2
- [x] IF-0-REPAIR-3
- [x] IF-0-REPAIR-4

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `no_spec_delta`; target surfaces: implementation and behavior documentation above; evidence paths: `.dev-skills/evidence/v14/REPAIR/<lane>/`; `redaction_posture: metadata_only`. Missing/malformed execution evidence routes to non-human `blocker_class=contract_bug`; contract changes require a roadmap amendment before downstream reliance.

The [REPAIR closeout receipt](../plans/phase-plan-v14-REPAIR.md#closeout-evidence-sl-1-recorded-2026-12-03) in #532 records V1–V9 and the separate R8 slow controls for the eight exit criteria and four roadmap interfaces.

### Phase 2 — Wire qualification and isolated diagnostics (PROVE)

**Objective**
Deliver C3 and C8. Phase dependencies are completion gates: the locked-2.2 baseline starts immediately, concurrently with REPAIR; qualification waits for C2 and P1; P3's probe module follows C7, while CLI wiring also waits for R4 to release `cli.py`.

**Exit criteria**
- [x] EC-PROVE-1 — C3 fixtures record both roles/eras: discovery, handshake/header mismatch, private/zero cache defaults, shortened legacy idle expiry/404 and reinitialization. Assert mismatch HTTP status/body, not diagnostics saying headers are accepted. Supported cases pass; unsupported downstream cases stay explicit, never modern-compliance claims.
- [x] EC-PROVE-2 — Supported cases pass serially in prepared SDK 2.2/2.3 environments; assert imported version before collection. Characterize C2 overflow/recovery before lock promotion. `get_tool_input_schema` is 2.3-only: leave it unset for qualification, record modern `Mcp-Param` validation with real gateway schemas and `tools/list` fallback's audit/policy effects. Any later hook wiring requires a signature gate and declared serialized `server.py` ownership. Retain Python 3.10 resolution/runtime and SDK floor/range coverage. Because OQ1b scheduled S0 (2026-12-01), P2 qualifies custom handlers, extension declarations and upstream discovery across released supported SDKs, at least the locked 2.2.0 floor and exact 2.3.0 candidate. Missing APIs disable S0 at startup with typed status while existing handlers start unchanged, proven by an S0-owned floor-environment fixture. This gates S0, not PROVE closeout. E2/T2 reuse this qualification pattern for their upstream APIs. No unreleased main, automatic floor increase or lock promotion. Official harness remains observational.
- [x] EC-PROVE-3 — C8 doctor probes report observed versions and unknowns; dual-era claims require evidence for both. Probes use separate bounded connections/processes, close on timeout and leave live connections untouched; never run at startup. Diagnostics redact secrets; legacy stdio behavior stays intact.

**Scope notes**
P1 owns new `tests/mcp2x/test_wire_baseline.py` and `tests/fixtures/mcp_wire/`; P2 owns new `tests/mcp2x/test_sdk_qualification.py` and the standalone `.github/workflows/sdk-qualification.yml` outside `ci-required`. A separate evidence-backed PR may promote the lock. P3 owns `src/pmcp/cli.py` after R4, `src/pmcp/cli_commands/doctor.py`, new `src/pmcp/client/probe.py` and `tests/test_mcp_probe.py`. The probe module and module tests (P3a) may land after R6; CLI wiring and command-entry reachability land after both R6 and R4. P2 consumes P1 and IF-0-REPAIR-1; P3 consumes IF-0-REPAIR-2 and never edits manager concurrently. Existing regression oracles remain required. Workflow changes require guard tests on an authorized validation host or CI.

**Non-goals**
Automatic lock promotion, universal conformance claims or startup probing.

**Key files**
- `tests/mcp2x/test_wire_baseline.py` (new)
- `tests/mcp2x/test_sdk_qualification.py` (new)
- `src/pmcp/cli_commands/doctor.py`
- `src/pmcp/client/probe.py` (new)
- `.github/workflows/sdk-qualification.yml`, `src/pmcp/cli.py`, `docs/qualification/v14-wire-matrix.json`

**Depends on**
- REPAIR

**Produces**
- [x] IF-0-PROVE-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `no_spec_delta`; target surfaces: qualification matrix and diagnostic behavior; evidence paths: `.dev-skills/evidence/v14/PROVE/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

The [PROVE publication receipt](../plans/phase-plan-v14-PROVE.md#sl-3-publication-receipt) in #533 records the four successful V4 runs and the published matrix for the three exit criteria and frozen interface.

### Phase 3 — Modern downstream design (DESIGN)

**Objective**
Complete C11 design now; do not build the adapter. Draft alongside earlier phases; ratify against their frozen evidence.

**Exit criteria**
- [x] EC-DESIGN-1 — A reviewed decision compares incremental plumbing with a bounded SDK-backed seam against malformed-peer, timeout/cancellation and output-schema-violation fixtures; preserves tolerated legacy behavior and secrets/policy boundaries. Engineering chooses the smaller compatible seam.
- [x] EC-DESIGN-2 — Design specifies one opted-in HTTP peer, complete request metadata, header annotation validation/mirroring, request-isolated cancellation and no replay. Schema ingestion honors dialect/default 2020-12, is offline and bounded. Modern/legacy coexistence is explicit; stdio waits for probe/cancellation coverage.
- [x] EC-DESIGN-3 — Design requires bounded subscriptions before claiming catalog change propagation, stale refresh on access and no TTL polling; principal-bound state consumes C5. OQ1a (approved 2026-12-01) scheduled MODERN; exact pilot endpoint evidence remains an acceptance gate, never inferred fleet support.
- [x] EC-DESIGN-4 — Pin extension revisions and route declarations; unknown revisions stay disabled. The extension ledger and Files threat note are unconditional. Skills, continuation and Tasks contracts are all required: OQ1a, OQ1b and OQ1c were approved on 2026-12-01. Files transfer needs an accepted pinned contract or separately owner-approved experimental pilot, exact host/server support, executor-schema mapping and storage/egress policy; ELICIT only for the selected continuation flow.

**Scope notes**
D1 owns `specs/mcp-downstream-adapter.md` and, as scheduled by OQ1, `specs/mcp-skills.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md`. The Skills contract has an independent panel-reviewed ratification after R8/P2 freeze, then passes to S0. Remaining contracts pass to their feature owners at DESIGN closeout; the Skills contract must be drafted and panel-ratified before S0/S1 implementation, the continuation contract before E1 implementation, and the Tasks contract before T1 implementation. PR A consumes only R8 and P2. PR B consumes PR A and completed REPAIR/PROVE, and records the answered pilot profile with its review evidence. C2/C3/C7/C8/C9 and C5 constrain full ratification, not the early Skills gate or drafting. Structured output remains a separate scalar/null/redaction/truncation design.

**Non-goals**
Adapter code, release dispatch or any deferred capability implementation.

**Key files**
- `specs/mcp-downstream-adapter.md`, `specs/mcp-skills.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md` (new)

**Depends on**
- REPAIR
- PROVE

**Produces**
- [x] IF-0-DESIGN-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target surfaces: the four D1 contracts above; evidence paths: `.dev-skills/evidence/v14/DESIGN/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`. Approval of this design grants no implementation or release authority.

See the [DESIGN closeout evidence](../plans/phase-plan-v14-DESIGN.md#closeout-evidence) for the accepted PR A snapshot and private PR B verdict and V_B receipt. D1 handed the accepted adapter contract to MODERN, continuations to E1, Tasks to T1 and the private pilot profile to the feature owners. The owner may reject the unverified host candidate and still owes a public HTTPS OIDC issuer, public HTTPS JWKS and matching token source before ELICIT or TASKS starts.

### Phase 4 — Modern downstream implementation (MODERN)

**Objective**
Build C11 (scheduled by OQ1a, 2026-12-01) after REPAIR/PROVE/DESIGN freeze; qualify the OQ11 HTTP endpoint.

**Exit criteria**
- [ ] EC-MODERN-1 — Discovery, full metadata, header validation/mirroring and bounded offline schemas honor dialect/default 2020-12; malformed peers fail safely.
- [ ] EC-MODERN-2 — Begin with an empty extension ledger; classify complete/error results, fail unsupported continuations typed without replay, isolate cancellation and capabilities per request/origin.
- [ ] EC-MODERN-3 — Exact endpoint/host controls prove modern behavior alongside 2025-11-25 and earlier peers; legacy tools, redaction, authorization and provenance guarantees persist. Unsupported paths remain explicit.

**Scope notes**
Three lanes own disjoint new modules/fixtures: M1 `client/modern_adapter.py`, `tests/test_mcp_modern_adapter.py`; M2 `config/modern.py`, `tests/test_mcp_modern_config.py`; M3 `tests/test_mcp_modern_probe.py`. M2 owns types/loader/env/CLI settings after R5/R8; M1 consumes its frozen interface and owns manager/result_guard integration; M3 owns probe/doctor integration after M1. File slots follow the DAG rules.

**Non-goals**
Subscriptions/change-propagation claims, stdio without qualification, extension forwarding or automatic fleet migration.

**Key files**
- `src/pmcp/client/modern_adapter.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`, `src/pmcp/types.py`
- `src/pmcp/config/modern.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`
- `src/pmcp/client/probe.py`, `src/pmcp/cli_commands/doctor.py`

**Depends on**
- REPAIR
- PROVE
- DESIGN

**Produces**
- IF-0-MODERN-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-downstream-adapter.md`; evidence: `.dev-skills/evidence/v14/MODERN/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

### Phase 5 — Qualified Skills delivery (SKILLS)

**Objective**
Deliver C19. Under OQ1b (approved 2026-12-01), S0 starts with R8, P2 and a ratified Skills contract, without downstream MODERN. S1/S2 (OQ1c, approved 2026-12-01) require MODERN and S0; relay exposure also requires S2 policy. Completing S0 alone leaves SKILLS open on EC-SKILLS-2…4.

**Exit criteria**
- [ ] EC-SKILLS-1 — S0 host control qualifies upstream declarations/handlers, discovery, approval modes and actual gateway-tool invocation. Its enabling setting is independent of S2. Version alone proves nothing; headless/Agent SDK availability remains unqualified. Applicable EC-SKILLS-2/3 integrity controls gate S0 exposure too.
- [ ] EC-SKILLS-2 — S1 static relay implements list/get with atomic complete manifests, lazy bytes, digests/sizes and unchanged frontmatter. A URI needs no prior caller get: PMCP resolves the manifest itself or refuses, including after restart; unlisted files fail and `directoryRead` stays false. Map entries and supporting files to `skill://<origin-id>/<original-skill-path>/<file-path>` (entry file `SKILL.md`). Immutable operator-bound origin IDs match `[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?`, are unique after case folding, never percent-encoded, and disjoint from reserved first-party IDs. Mapping is injective after RFC 3986 normalization; refuse noncanonical authority, traversal, impersonation and bare-origin fallback. Reserve only the namespaces of enabled origins and of enabled first-party IDs against ordinary resources, so existing `skill://` reads keep EC-REPAIR-8 policy while Skills is off. Preserve final skill-name segment and bytes; nested relative references stay below root. Unsupported absolute embedded references require refusal or qualified host mapping/separate identities; other schemes await qualification.
- [ ] EC-SKILLS-3 — Allowlist entries bind operator-sourced definition, mapped URI and approved resource URI/digest set; changed sets refuse until re-approved, never follow updates automatically. Dynamic skills refuse. Every skill-namespace read takes an exact-byte path before manager/server redaction, regardless of entry route; unresolved manifests refuse. Finite manifest/file/scan budgets, strict base64 and registered-secret scans yield byte-identical success or whole-file refusal on secrets, oversize, incomplete scans or digest/size/frontmatter mismatch; never rewrite bytes/digests. Check manifest budgets at list/get, accounting for 512 resources/16 MiB protocol baseline and explicit policy exclusions. Caller-scoped bounded caches/cursors and per-read authorization persist. Required `ttlMs`/`cacheScope` never widen downstream freshness/scope; policy-dependent output is private. Mismatch invalidates cache; upstream get refreshes downstream manifests, including host-observed mismatches. Nested activation/`allowed-tools` grant nothing. Prove content-change refusal and intended tool invocation without assuming prompts; use approved static gateway-aware content that calls existing gateway tools. OQ11 excludes native projection.
- [ ] EC-SKILLS-4 — Refuse/report ambiguity; explicit exclusions may omit entries, never silently select winners. The host sees one PMCP origin: even one relayed skill could drive reads of another downstream. S1 therefore uses a single-origin gateway identity exposing only that origin plus first-party content; no other downstream resources or tools are reachable. Any broader exposure needs a later explicit owner acknowledgement and amended contract. The single-origin identity is its own gateway endpoint (process or distinctly configured server entry at the host). Negative controls, with the skill active, attempt another origin’s resource or prompt read, a tool call on another origin, and connecting, refreshing, provisioning or registering another server; each is refused. README and `gateway.health` state the limitation. Multiplexing additionally requires same-name/same-URI UI/cache/approval evidence. Prefixes do not restore host origins; preserve ordinary legacy resources outside the reserved namespace.

**Scope notes**
S0 owns `skills/upstream.py`, `skills/builtin/`, `tests/test_mcp_skills_upstream.py`, its env_store setting, server integration and `pyproject.toml` artifact inclusion/install-smoke coverage. S1 owns `skills/relay.py`, `tests/test_mcp_skills_relay.py`, manager/resource-routing/server integration and the `tools/handlers.py` single-origin gating of invoke, connect, refresh, provision and register plus the `gateway.health` limitation text. S2 owns `skills/policy.py`, `tests/test_mcp_skills_policy.py`, types/loader origin-ID and allowlist fields, doctor integration and host evidence. S2 policy must land before S1 exposure; S1 scaffolding may precede it. Each lane inherits the Skills contract when editing it; slots follow the DAG rules.

**Non-goals**
Dynamic skills, directory discovery expanding approval, implicit tool grants or assumed multiplex safety.

**Key files**
- `src/pmcp/skills/upstream.py`, `src/pmcp/skills/relay.py`, `src/pmcp/skills/policy.py` (new)
- `src/pmcp/server.py`, `src/pmcp/client/manager.py`, `src/pmcp/resource_routing.py`, `src/pmcp/tools/handlers.py`
- `src/pmcp/config/loader.py`, `src/pmcp/cli_commands/doctor.py`, `src/pmcp/types.py`, `src/pmcp/env_store.py`, `pyproject.toml`

**Depends on**
- REPAIR
- PROVE
- DESIGN
- MODERN

**Produces**
- IF-0-SKILLS-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-skills.md` (S0 contract ratified before implementation); evidence: `.dev-skills/evidence/v14/SKILLS/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

### Phase 6 — Bound interaction continuations (ELICIT)

**Objective**
Deliver C14 (INTERACT alias in research; scheduled by OQ1c, 2026-12-01). Start after MODERN, R3/C5 and the public OIDC prerequisite below. Qualify one Everything form round over authenticated HTTP under the answered OQ4.

**Exit criteria**
- [ ] EC-ELICIT-1 — One qualified [non-credential form](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation) roundtrip identifies verified downstream origin in gateway-authored, non-spoofable text, supports review/edit, decline/cancel and preserves legacy calls. Per-origin operator opt-in is required. Refuse password/API-key/token/payment-credential collection and URL workflows; fixture credential requests and origin spoofing without claiming semantic detection of disguised requests. Answers never enter model text, audit or logs.
- [ ] EC-ELICIT-2 — Gateway handles are independent CSPRNG values of at least 128 bits, single-use, never downstream IDs or state; downstream state is a bearer secret kept out of upstream output, audit and logs; without a verified principal ELICIT stays off except for explicitly single-owner local stdio, where a record binds to that gateway process’s local owner and dies with it. These rules hold independently of TASKS; EC-TASKS-3 states the same for task handles. Keep downstream state byte-identical in principal/origin/method/arguments-bound records with finite count/byte limits, expiry and cleanup. New request IDs, single-use handles and current authorization distinguish an authorized [MRTR continuation](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr) from uncertain mutation replay. Declare downstream form support only if that upstream request declares it; return actual upstream `InputRequiredResult`, never JSON-text wrapping. The upstream `InputRequiredResult` always carries the gateway handle as its `requestState`, never downstream state. The record keeps whether downstream sent `requestState`; the downstream retry omits it when none was sent, distinct from empty. Negative controls: another principal’s handle, a reused handle and an expired handle are refused. First slice refuses a second round, non-form/undeclared sampling/roots requests, and input requests outside tools/call, resources/read or prompts/get.
- [ ] EC-ELICIT-3 — Decline/cancel and interrupted exchanges have no duplicate effects or mutation replay; cancellation cleanup is evidenced.

**Scope notes**
E1 owns `client/continuations.py`, `tests/test_mcp_continuations.py`, manager/result_guard integration and types/loader/env/CLI opt-in settings. E2 owns `interaction.py`, `tests/test_mcp_elicitation.py`, server/handlers integration and its floor/lock API qualification. Slots follow the DAG rules; unstarted Skills never gates ELICIT.

**Non-goals**
URL mode, general server-request relay or approval bypass.

**Key files**
- `src/pmcp/client/continuations.py`, `src/pmcp/interaction.py` (new)
- `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`
- `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`

**Depends on**
- REPAIR
- MODERN

**Produces**
- IF-0-ELICIT-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-continuations.md`; evidence: `.dev-skills/evidence/v14/ELICIT/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

### Phase 7 — Durable modern Tasks (TASKS)

**Objective**
Deliver C15 (scheduled by OQ1c, 2026-12-01) after MODERN, R3/C5 and the public OIDC prerequisite below, using the answered OQ5 consumer and retention policy. Noninteractive T1 has no ELICIT dependency. Interactive tasks require its gate.

**Exit criteria**
- [ ] EC-TASKS-1 — T1 brokers noninteractive jobs with per-request opt-in; `resultType:"task"` creation is valid only for tools/call. Modern get/update/cancel use `ttlMs`/`pollIntervalMs`, terminal result/error on get, and input responses on update; no modern list/result or legacy `params.task`. HTTP `Mcp-Name` equals taskId. Completed `isError:true` stays a tool result; failed carries a JSON-RPC error. Cancel sends only taskId, never force or notifications/cancelled. Apply C7/Files guards and redaction to result/error/statusMessage. Bound polling even for null TTL; input_required ends T1 typed with one downstream cancel. Before any cancellable await after creation, bind record/handle to verified principal, immutable definition/origin and operation, never caller requestor_context. Reauthorize get/update/cancel/delivery; prove cross-user/origin refusal, rotation, scope changes and invisibility through legacy list/get. Return a gateway handle promptly; do not hold the original HTTP call open beyond R1’s ceiling. The owner polls, cancels and collects only by that handle, through a handle-keyed route that reauthorizes principal, origin and operation (the detailed plan names the tools that carry it). Broker records never appear in, and are never addressable through, the legacy `server_name`/downstream-task-ID list, get, result or cancel paths, for any caller including the owner. Cancellation in the creation window retains downstream cleanup custody.
- [ ] EC-TASKS-2 — Separate legacy adapter preserves existing gateway task tools and 2025-11-25/earlier semantics; version/ownership failures remain typed and redacted.
- [ ] EC-TASKS-3 — Gateway handles for Tasks and ELICIT are independent CSPRNG values with at least 128 bits, never downstream IDs/state or derivatives. Those downstream values are bearer secrets, excluded from upstream output, audit and logs. Without verified principals features stay off, except explicitly single-owner local stdio, where a record binds to that gateway process’s local owner and dies with it; never shared ownership. T2 adds HTTP-downstream restart/resume, retention, terminal outcomes and qualified native-host workflow; interactive paths require ELICIT. Durable state is separately operator-enabled, default off: owner-only store, one owning process holding flock, atomic writes; other processes refuse typed. Detail location/permissions, persisted fields, protection of state/post-policy results/requestor_context, OQ5 retention and downgrade/unreadable-store behavior: disable resume with typed status, keep ordinary startup working, never discard/replay uncertain work. In-memory caps never evict durable records. Cancellation acknowledgement does not prove stopped work; record downstream outcome/cleanup. Phase closes only after T2; CHANGELOG names the new disk persistence.

**Scope notes**
T1 owns `client/task_broker.py`, `tests/test_mcp_task_broker.py`, manager/result_guard and types/loader/env/CLI integration, and the `tools/handlers.py`/`server.py` task-tool routing that propagates the verified principal and issues and resolves gateway handles; legacy task_registry changes only through a declared hook. T2 owns `client/task_store.py`, `task_upstream.py`, `tests/test_mcp_task_resume.py`, durability settings and native upstream server/handlers integration after T1, with floor/lock API qualification. Preserve legacy connection-local custody/bounds; modern durable ownership uses authenticated origins. Slots follow the DAG rules; noninteractive T1 never waits for unstarted S1/E1.

**Non-goals**
Unsolicited tasks, conflating modern and legacy protocols or claiming stopped work from acknowledgement.

**Key files**
- `src/pmcp/client/task_broker.py`, `src/pmcp/client/task_store.py`, `src/pmcp/task_upstream.py` (new), `src/pmcp/client/task_registry.py` (existing)
- `src/pmcp/client/manager.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/client/result_guard.py`
- `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`

**Depends on**
- REPAIR
- MODERN

**Produces**
- IF-0-TASKS-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-tasks.md`; evidence: `.dev-skills/evidence/v14/TASKS/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

## Phase Dependency DAG

Completion DAG: `REPAIR → PROVE → DESIGN → MODERN → SKILLS`; REPAIR also gates DESIGN/MODERN/ELICIT/TASKS, PROVE gates MODERN/SKILLS, DESIGN gates SKILLS; `MODERN → ELICIT` and `MODERN → TASKS`.
Execution: R1/R2/R7/P1 independent; R1 + R2 → R8; R8 + R7 → R5; R5 → R3 → R4 and R5 → R6; R2 + P1 → P2; R6 → P3 modules; modules + R4 → P3 CLI. Full frozen evidence → D1 ratification. OQ1b: R8 + P2 → early Skills contract → S0. OQ1a: DESIGN → M2 → M1 → M3. OQ1c: MODERN + S0 → S2 → S1 exposure; MODERN → E1 → E2 and MODERN → T1 → T2. ELICIT gates only interactive Tasks.

Shared-file admission serializes actual scheduled owners, never creates optional product prerequisites. Repairs have priority. S0 may take server/env slots after R8/P2 and any active R5 env owner only if it finishes before R3 claims them; otherwise it waits through R4, never delaying repairs. Thereafter preferred order is M2/M1 → S2/S1 → E1/E2 → T1/T2 for overlapping manager, server, types, loader, env, CLI, handlers and doctor edits; skip unstarted gated lanes and append later arrivals after the current owner. `result_guard.py` follows R6 → M1 → E1 → T1 with the same gated-lane rule; each changes only its route-gated result class and declares changed `tests/test_mcp_result_guards.py` oracles, preserving default refusal. Documentation uses one shared slot. Record the selected acyclic order before integration.

## Deferred

Reviewed 2026-12-01. These gated entries are not phases; C14/C15/C19 now have phases, scheduled by the owner's OQ1 answer of 2026-12-01. OQ references use the owner table.

| ID / status | Trigger and prerequisites | Acceptance retained at promotion | Owner question |
|---|---|---|---|
| C12 Apps / LATER, BLOCKED on OQ2 | C10, named host, approved native projection/artifact policy; independent of C11 for compatible peers; #316 control/design preparation allowed now | Direct-host/gateway control; explicit UI negotiation/rendering, app-only tools hidden, cross-server calls denied, redaction safe | OQ2 |
| C13 deduplication / LATER | Explicit presentation contract and measured caller benefit | Opt-in; exactly one equal JSON text block; faithful retrieval; default byte-identical; unequal/multiple blocks untouched | OQ3 only for default change |
| C16 OAuth / LATER | Actual service, C5, verified #487 storage, protected discovery/redirect/DNS egress | Issuer-pinned client credentials first; renewal/isolation/hostile-endpoint tests; no inbound-token forwarding; interactive consent separately gated | OQ6 |
| C17 baggage / LATER | No external gate; schedule after REPAIR or sooner on an operator report of remote baggage | Per-server stripping default, opt-in/migration notice, forwarding/audit-leakage checks; no demonstrated leak claimed | None |
| C18 Events / WATCH | MODERN plus named consumer | [Poll-only pilot](https://github.com/modelcontextprotocol/ext-events); unscheduled | OQ7 |
| C18 Server Cards / WATCH | Named source, SSRF controls, live reconciliation | [Bounded read-only import preview](https://github.com/modelcontextprotocol/ext-server-card); unscheduled | OQ7 |
| C18 Files / disabled | EC-DESIGN-4 gates plus explicit owner pilot approval if experimental; R6/D1 owners, no new phase | [Transfer contract](https://github.com/modelcontextprotocol/experimental-ext-file-uploads), credential/egress/storage safety; host route support unverified, no universal directory restriction | OQ7 |
| C18 other / WATCH | Accepted interoperable contract and named consumer | [Filesystem writes](https://github.com/modelcontextprotocol/experimental-ext-filesystems) separately watched; [Primitive Grouping](https://github.com/modelcontextprotocol/progressive-disclosure-wg), CIMD/drafts remain unscheduled | OQ7 |
| Tool-binary protection parity / LATER | Separate bounded design after R8; existing nested-JSON tool output stays unchanged | Decoded-byte secret protection and fidelity with explicit compatibility/limit evidence | Separate promotion decision |
| Structured gateway output / LATER | Named caller needing typed output; separate design | Scalar/null/redaction/truncation contract; no outer structured copy by default | OQ9 |

C12 includes Apps v2's host/native-projection gate. Track [2027-03-30 release checkpoints](https://blog.modelcontextprotocol.io/posts/mcp-release-cycle/); verify exact freeze dates without delaying repairs. Extension inputs to pin during DESIGN: [Skills beta](https://github.com/modelcontextprotocol/ext-skills/blob/main/specification/beta/skills.mdx), [Tasks 2026-07-28](https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/2026-07-28/tasks.md), and host [Skills](https://code.claude.com/docs/en/mcp#use-skills-from-mcp-servers)/[Tasks eligibility](https://code.claude.com/docs/en/mcp#requirements-for-mcp-tasks). These are research inputs, not installed-host certification.

## Coverage and issue accounting

| Consensus | Carrier |
|---|---|
| C1 / #491 | REPAIR R1, EC-REPAIR-1; immediate independent fix |
| C2 | REPAIR R2, EC-REPAIR-2; PROVE P2 |
| C3 | PROVE P1/P2, EC-PROVE-1/2 |
| C4 | REPAIR R4, EC-REPAIR-3 |
| C5 | REPAIR R3, EC-REPAIR-4 |
| C6 | REPAIR R5, EC-REPAIR-5; default off per OQ10 |
| C7 | REPAIR R6, EC-REPAIR-6 |
| C8 | PROVE P3, EC-PROVE-3 |
| C9 | REPAIR R7, EC-REPAIR-7 |
| C10 | REPAIR R8, EC-REPAIR-8 |
| C11 | DESIGN EC-DESIGN-1…4; MODERN EC-MODERN-1…3, scheduled (OQ1a); OQ11 answered 2026-12-03, pinned Everything HTTP candidate requires direct qualification |
| C14 | ELICIT EC-ELICIT-1…3, scheduled (OQ1c); OQ4 answered 2026-12-03, verified-principal HTTP form with origin, edit/submit/decline/cancel and receipt only |
| C15 | TASKS EC-TASKS-1…3, scheduled (OQ1c); OQ5 answered 2026-12-03, researcher uses T1 handle then T2 native UI, post-policy terminal result retention ≤24 hours from completion with persistence enabled |
| C19 Skills | SKILLS EC-SKILLS-1…4, scheduled (OQ1b S0, OQ1c relay); OQ11 answered 2026-12-03, approved static digest-pinned gateway-aware content invokes existing tools, no native projection; C19 never denotes Events |
| C12/C13/C16/C17/C18 | Individually gated Deferred rows above |

Issues track work, not closure: #316 spans C10/C12 and needs host evidence; verify #487 storage before C16. Coordinate #503 replay-safe recovery's manager ownership. #368 naming/#294 package drift remain separate; retain #413/#414 compatibility, #290 redaction, #236 schema drift, #349/#354 task-list semantics and #302 diagnostics. New Skills/Tasks work does not close these automatically or invent modern task-list support. Credential lifecycle #496–#509 and #334/#350/#353 remain separate. New phase issue IDs are unassigned; create/link only when authorized.

## Owner questions

No answer blocks REPAIR, PROVE or DESIGN. OQ1 was answered on 2026-12-01: all four new phases are scheduled in order, each behind its own gates.

| ID | Decision needed only at its gate (answered where noted) |
|---|---|
| OQ1 | Separate recorded decisions: **a** schedule MODERN; **b** schedule S0 after R8/P2/Skills contract without MODERN; **c** schedule S1/S2, ELICIT and TASKS after MODERN (approve each separately; S1/S2 presuppose **b**). Each enables only named lanes, waiving no gate. Answered by the owner 2026-12-01: **a**, **b** and **c** all yes, in roadmap order. |
| OQ2 | Which Apps host, selected native tools and artifact policy are approved? |
| OQ3 | May deduplication ever change defaults, given measured caller compatibility? |
| OQ4 | Answered 2026-12-03. Use verified-principal HTTP to PMCP (pilot downstream: the pinned Everything form tool, selected by panel ruling, not part of the owner answer). Show verified downstream origin, allow review/edit/submit/decline/cancel and return only a receipt. |
| OQ5 | Answered 2026-12-03. An interactive researcher collects or cancels using the T1 gateway handle, then uses the T2 native host task UI. Separately enabled persistence retains post-policy terminal results up to 24 hours from completion. |
| OQ6 | Which service/issuer; single-principal or shared-service policy; what interactive consent? Review operation authorization before shared-service support. |
| OQ7 | Which named consumer justifies a watched direction, and is any experimental Files pilot explicitly approved? |
| OQ8 | When should release preparation/dispatch occur, and do C5/C7/C10 compatibility or new upstream capability advertisements require a major version? Separate owner-approved phases. |
| OQ9 | May validation become strict, or the gateway emit structured output? Separate compatibility decisions. |
| OQ10 | Answered by the owner 2026-12-01: strict filtering ships opt-in and stays off by default; no authorization-policy change. Reopen only as a new owner decision. |
| OQ11 | Answered 2026-12-03. Use approved static digest-pinned gateway-aware Skills invoking existing gateway tools, with no native tool projection. Pin pilot servers by exact version and commit or package digest. Everything must be at least 2.4.0. Host qualification remains open. |
| OQ12 | Should the Python floor change if released-SDK qualification requires it? No automatic increase. |

**Pinned external relay input (OQ11).** Use `skills-over-mcp-demo@0.1.0` from commit `3c3a1f67c9f1f7324b28c0967cd79473ee67ab55`. [Pinned package](https://github.com/olaservo/skills-over-mcp-demo/blob/3c3a1f67c9f1f7324b28c0967cd79473ee67ab55/package.json)

## Execution Notes

Next phase: **REPAIR — Independent correctness repairs**, R1 first. Prepare the detailed REPAIR plan; optional harness command: `codex-plan-phase specs/phase-plans-v14.md REPAIR`. P1 and design drafting may proceed concurrently as described; no agents are authorized by this document alone.

The prior principal-binding review objection is accepted in EC-REPAIR-4: `validate_resource_server_token` (`auth.py:1124`) permits absent/non-string/empty subjects today. No runtime security certification is claimed.

Downstream plans reference EC IDs and provide machine-checkable commands plus an effective `automation.suite_command`. Store metadata-only run receipts, JUnit, logs, matrix and panel verdicts under `.dev-skills/evidence/v14/<ALIAS>/<run>/`, outside scratch. Operational host controls need an explicit evidence artifact and runner-stamped amendment; proxy evidence needs a roadmap amendment before becoming a gate verdict.

Use the DAG’s early contract gate and file-admission rules. Apply the 2026-12-03 OQ4 HTTP form/receipt, OQ5 researcher handle/native UI and 24-hour post-completion cap, and OQ11 content-only gateway-aware Skills decisions. Use exact server version and commit/package digest pins on a dedicated single-user machine, with explicit 127.0.0.1 binds, isolated ephemeral ports and downstream authentication where supported. DESIGN records the single unverified host candidate in its pilot profile. The owner may reject it.

**Public OIDC prerequisite for ELICIT and TASKS.** Before either pilot starts, the owner supplies a public HTTPS OIDC issuer, publicly reachable HTTPS JWKS and a matching token source for `--auth-mode resource-server`. `sanitize_public_auth_url` (`src/pmcp/auth.py:758`) rejects loopback/private/plain-HTTP JWKS. This external identity infrastructure is separate from the loopback pilot listeners. External working-group contact requires separate authorization.

## Verification

Planning closeout checks structure, acyclic lane order and `git diff --check`; when available the optional harness runs `phase-loop validate-roadmap specs/phase-plans-v14.md`. The commands below are future implementation verification, not executed during roadmap creation. New test files must exist before selection; retain existing affected selectors/oracles in detailed plans.

Before every run check `free -h`, `/proc/loadavg`, `nproc`, `/proc/pressure/memory` and effective cgroup limits/usage. Defer on unavailable headroom, <6 GiB available, load at/above cores, mostly used swap or pressure. On shared development hosts run only known-small files serially, at most two workers for measured batches; never broad/full suites, workflow-guard/shell-parser tests, mutation tests or live-oracle batteries, even split into batches. The scratch runner does not isolate HOME: configuration-reading suites need a unique private process HOME/XDG directory created before imports/collection, passed with `env HOME="$PMCP_TEST_HOME" XDG_CONFIG_HOME="$PMCP_TEST_HOME/xdg"` before the prepared interpreter; never reassign shell HOME. Detailed plans own its cleanup after all children exit.

```bash
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_lifetimes.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_sse_limits.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_principal.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_discovery.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_annotation_trust.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_result_guards.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_schema_scope.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_resource_fidelity.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_probe.py -q
```

New-phase detailed plans select their lane-owned tests above using the same runner, one bounded invocation per lane, for example:

```bash
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_modern_adapter.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_skills_relay.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_continuations.py -q
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_task_resume.py -q
```

Each new phase retains legacy/redaction regressions and negative authorization controls. Host receipts record exact configuration, direct-host versus gateway controls, real tool invocation, collision/cache/approval results and explicit unknowns; Tasks additionally records restart/resume and downstream cancellation outcomes. Store under the phase evidence path as `host-acceptance.md`; runner-stamped amendments bind observations to ECs. Python 3.10 resolution/runtime remains a serial prepared-environment gate alongside SDK floor/range coverage.

Wire/SDK qualification runs one prepared SDK version at a time in hosted CI; measure footprint before shared-host use:

```bash
"$PMCP_SDK22_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp") == "2.2.0", m.version("mcp")'
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py -q -n 2
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_sdk_qualification.py -q -n 2
"$PMCP_SDK23_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp") == "2.3.0", m.version("mcp")'
"$PMCP_SDK23_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py -q -n 2
```

`PMCP_SDK22_PYTHON` and `PMCP_SDK23_PYTHON` name prepared independent 2.2/2.3 interpreters; record effective versions. Keep the 2.2 floor check after lock promotion. Required heavy/full and workflow-guard suites run on an authorized validation host with host booking, capacity check and project-wide exclusive admission; hosted CI remains an alternative for required full/guard suites and serial SDK qualification, with capped workers and recorded evidence. No access assumed. Retain coverage/reporting gates. Track owner, command, PID/job, durable log and exit status; one heavy run per project/host. No installs here.

The scratch runner owns cleanup; never supply fixed `--basetemp`. Evidence destinations must be explicit; retained scratch requires advance `--keep-temp`, owner/purpose/deadline and later liveness checks. Interrupted evidence is unverified; investigate the cause, never loop/relaunch on shared development hosts or label assertions as infrastructure failures.
