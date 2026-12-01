# Phase roadmap v14 — MCP compatibility and correctness

## Context

Binding authority: `EXEC-RULINGS.md` and OQ10 in the pinned review packet `pmcp-mcp-spec-20261201`. `CONSENSUS.md` supplies existing scope; `NEWER-CONSENSUS.md` supplies the proposed extension amendment, pending review sign-off and OQ1 scheduling. Research inspected PMCP 3.1.0 at e5e1451, SDK 2.2.0 locked, `>=2.2.0,<3.0.0` admitted: observations, not future commit requirements. Runtime interoperability, SSE overflow/idle-404 recovery and host rendering remain unverified.

Adopt C1–C10 repairs now; OQ10 settled C6's default off on 2026-12-01. MODERN, SKILLS, ELICIT and TASKS are planned but not started: OQ1 asks whether to schedule them. REPAIR/PROVE/DESIGN are unaffected. No tests, builds, installations or external writes accompany roadmap creation.

## First Working Outcome

A healthy HTTP tool call survives the outer control timeout without losing bounded cancellation. Observe a response-started call outliving that timeout, completing exactly once while a concurrent request remains unaffected: **EC-REPAIR-1**. The #491 PR carries this regression itself; modern downstream support, Apps and broader conformance remain deliberately unfinished.

## Architecture North Star

Keep the gateway's two roles distinct: upstream SDK-owned protocol behavior and downstream PMCP-owned request plumbing. Preserve legacy peers while making result, identity, policy and origin boundaries explicit. Compare an incremental downstream seam with a bounded SDK-backed adapter before choosing either. A version advertisement is never evidence of end-to-end support.

## Assumptions

- Prepared environments exist; planners never install into shared environments to obtain evidence.
- Engineering repairs below require no owner product decision. Releases and new directions do.
- Every phase preserves 2025-11-25 and earlier supported peers, including legacy missing-discriminator results and existing gateway task tools.
- Source pointers inherited from consensus: `src/pmcp/transport/http.py:976` (lifetimes), `:703` (discovery), `:785` (identity); `src/pmcp/client/manager.py:4064` (SSE), `:1052` (hints), `:4482` (results); `src/pmcp/tools/handlers.py:662` (schema promise); `src/pmcp/server.py:775` (resources). Recheck during detailed planning.

## Non-Goals

No blanket SDK replacement, legacy removal, version-only migration, generalized validator, outer structured-content copy, default deduplication, authorization-server/DPoP implementation, blind capability union, generalized roots/sampling/logging relay or universal scopes retrofit. The four new feature implementations require OQ1 and detailed plans; release preparation/dispatch remain separately authorized.

## Cross-Cutting Principles

- Preserve secret redaction, truncation and audit guarantees, operator consent, package/provenance trust, narrowing-only project policy and per-request authorization. Neither server hints, session handles nor headers confer authority.
- Never forward inbound bearer tokens downstream or replay mutations after uncertain outcomes. Unsupported results fail explicitly before success/audit conversion.
- Each PR needs cross-vendor panel review before merge, with review evidence bound to its reviewed content and ECs. Resolve objections; no review by one vendor alone substitutes. This roadmap does not authorize GitHub writes or review agents now.
- Each implementation PR includes focused regressions, documentation and a `CHANGELOG.md` migration entry for behavior and default changes: C1 timeout, C2 limits, C4 `authorization_servers`/issuer agreement, C5 subject-less refusal, C6 strict opt-in, C7 version/result failures, C10 ambiguous reads/blobs. State adjustment settings. README/help, changelog and security edits acquire one serialized documentation slot.
- Each phase's closeout includes legacy compatibility and redaction/policy regressions. Unknown evidence stays unknown; SDK unit tests and an observational official harness do not certify PMCP.
- Every host-dependent claim is an acceptance gate: record exact endpoint/version, account/model/runtime, feature flags, organization settings and permission mode. Catalog/vendor names are not endpoint evidence. Advertise only implemented, authorized routes; downstream declarations reflect actual consumption, never blind upstream union. Local capabilities need no downstream advertisement.

## Top Interface-Freeze Gates

- IF-0-REPAIR-1 — C2 version-gated SSE setting, bounded failure and recovery contract.
- IF-0-REPAIR-2 — C7 identity, negotiation and result classification contract.
- IF-0-REPAIR-3 — C5 verified-principal binding and per-request authorization contract.
- IF-0-REPAIR-4 — C9 truthful schema scope and offline-reference boundary.
- IF-0-PROVE-1 — C3 two-role/two-era SDK evidence and C8 isolated-probe evidence contract.
- IF-0-DESIGN-1 — C11 reviewed adapter design; implementation remains gated.
- IF-0-MODERN-1 — Qualified modern adapter and legacy coexistence.
- IF-0-SKILLS-1 — Exact-byte Skills, origin and host-policy contract.
- IF-0-ELICIT-1 — Principal-bound opaque continuation contract.
- IF-0-TASKS-1 — Durable task ownership and versioned lifecycle.

## Phases

### Phase 1 — Independent correctness repairs (REPAIR)

**Objective**
Deliver C1, C2, C4–C7, C9 and C10 as independently reviewable repairs. Plan this phase first, starting with C1/#491. No lane waits for broad conformance, a new protocol adapter or a product decision.

**Exit criteria**
- [ ] EC-REPAIR-1 — C1: healthy response-started calls outlive the outer timeout; body/control, inactivity and absolute ceilings stay distinct; cancellation is request-isolated with eventual child cleanup; terminal errors require a usable writer. Keep `--request-timeout`/`PMCP_REQUEST_TIMEOUT`, default 60 seconds, for body/control; every response-started request except `subscriptions/listen` gets an HTTP-layer absolute cap, the larger of `PMCP_REQUEST_CEILING_MS` (default 600000 ms; helper at `client/manager.py:954`) and `PMCP_REQUEST_TIMEOUT`, so raising `--request-timeout` never shortens a request that completes today. README ("Downstream call tunables") and CHANGELOG state that the ceiling now also bounds gateway-local and other non-tool requests; the plan sets how the HTTP and manager ceilings, equal by default, order their terminal errors. Downstream tools also retain `options.timeout_ms` inactivity. Include a gateway-local long-tool fixture. No new required setting. README/help/release notes explain the changed hard-cap meaning. Preserve `subscriptions/listen`'s no-absolute-cap exemption, legacy calls and redaction.
- [ ] EC-REPAIR-2 — C2: document a named finite event limit, default 1048576 bytes, passed only behind an SDK signature gate. This matches the already-effective SDK 2.3 default (1 MiB); omission is not unlimited. SDK 2.2 streamable and legacy HTTP+SSE on either version report unsupported caller-settable enforcement, never claim to be bounded. Valid below-limit responses succeed with content preserved; overflow, including large blobs, fails typed without truncating into success. Recovery leaves no hanging calls and permits a subsequent successful call without replay. Never configure `None`/unlimited silently.
- [ ] EC-REPAIR-3 — C4: normal startup serves protected-resource metadata; a client follows challenge → metadata → issuer without hints. Publish the configured validating issuer identity in `authorization_servers`, not the metadata-document URL currently used at `transport/http.py:703`; preserve the deprecated configuration name with documented mapping. In resource-server mode advertised issuers match the configured validating issuer set (currently one); reject disagreement at startup, not multiple entries as such. Compare exact validated issuer strings, including trailing slash, without URL normalization; preserve a consistently configured slash form. Require separate validation configuration for each supported issuer, not an unrelated advertised issuer. Test configured scopes in 401/403 challenges, omit `offline_access`, and, in the downstream-client role (`auth.py:1575`), try path-scoped metadata before root. Extra metadata fields alone are not defects.
- [ ] EC-REPAIR-4 — C5: bridge verified principals to SDK `AuthenticatedUser`; deny cross-principal sessions indistinguishably from unknown sessions, allow same-principal rotation and reauthorize changed scopes each request. Default claim is `sub`; a startup-validated operator-selected claim replaces it for every token, never per-token fallback; refuse deployment-constant claims such as `iss` and `aud`. Missing, non-string, empty/whitespace-only values fail with value-free `AuthMessage` responses; never absent/shared ownership. Encode `(validated issuer, claim name, original value)` unambiguously, preserving significant characters; test delimiter/cross-claim collisions and two subject-less tokens. Use validated issuer in `AccessToken.claims`, fixed gateway client identity and no raw bearer in `AccessToken.token`. Shared-secret/unauthenticated behavior stays defined. Release notes distinguish session binding from tenant isolation (OQ6); exploitability remains unverified.
- [ ] EC-REPAIR-5 — C6: server, heuristic and operator provenance survives live inference, manifest persistence, search and describe. Label LOW inferred from annotations or prose as unverified. Preserve default filtering: `risk_hint` is discovery metadata, not an authorization boundary (`tools/handlers.py:1565`; no consumer in `policy/policy.py`). Ship one operator-only strict setting, default off, flooring untrusted LOW to MEDIUM in both inference paths, plus per-server operator trust restoring LOW under strict mode; destructive escalation remains. Neither setting may come from project policy/config, manifests or servers. Trust binds to the operator-sourced server definition, not its name: a server whose effective definition comes from project config, a manifest or provisioning never inherits it (`config/loader.py:1236` lets a project entry override a user entry); include that shadowing fixture. This supersedes the earlier safe-default sentence and consensus C6 acceptance on default filtering per `EXEC-RULINGS.md` ruling 1; OQ10 settled the default (off), completing C6's policy decision; implementation and verification remain required by EC-REPAIR-5. Test defaults, strict/trusted behavior and provenance spoofing.
- [ ] EC-REPAIR-6 — C7: send actual package identity; reject successful initialization selecting an unsupported version with a typed connection failure before initialized/ordinary calls. `client/manager.py:891` lists 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05, but `:5079` currently tolerates any string. Preserve fixtures for that declared set and missing-version fallback; characterize extra legacy selections, recording every new refusal in CHANGELOG rather than claiming no compatibility change. Use structured version errors: modern `-32022` and legacy `-32602`, with `data.supported`; retry only an intersection with the supported legacy set, never modern `-32022` or a modern-only list. A legacy version error without usable supported data retains today’s single 2024-11-05 fallback. Structured classification takes precedence over prose; reconcile `tests/test_client_manager.py:281` and `client/manager.py:1459` without leaking raw error data. Classify `tools/call`, `resources/read` and `prompts/get` in manager before success/audit conversion, including resource/prompt return boundaries at `:6009,6037`. Missing discriminator retains completion only for negotiated 2025-11-25 or earlier; DESIGN decides modern handling. Unknown, input-required, `upload_required`, state-only and unsupported task results fail typed without replay; retain legacy task tools. Fixtures prevent transfer targets/tokens and Files `_meta` reaching model output, audit or logs, including complete results; preserve unrelated metadata.
- [ ] EC-REPAIR-7 — C9: the invocation description accurately states required-key checking; network `$ref` causes no traffic, proved with a failing-on-network fixture. No general validator is introduced.
- [ ] EC-REPAIR-8 — C10: qualify duplicate URIs and stamp every returned item's origin from the serving connection; downstream URIs cannot impersonate another origin. Check policy against the resolved `resource_id`. Text follows redaction/truncation policy. Blobs have finite encoded/decoded size and scan-work limits, strict base64 decoding, and registered-secret scans over raw representation and decoded bytes using UTF-8 encodings of registered values/forms; do not claim arbitrary re-encoding detection. Detailed plans must name finite limits and defaults before implementation. Any match, malformed encoding, exceeded limit or incomplete policy-required scan withholds the whole blob with a typed refusal, never partial rewriting or byte slicing. Clean authorized fixtures within every limit remain byte-identical. Include decoded-secret, scan-exhaustion and oversized fixtures. Server-qualified, authorized unlisted resources route correctly; preserve size/MIME/security metadata without implying directory-method support. Host-only metadata stays outside model text. Unambiguous legacy reads work; ambiguous reads fail. Skills exact-byte text-or-refusal belongs to SKILLS; ordinary text keeps existing policy.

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

R1 reuses manager inactivity/ceiling helpers without editing R2's file. Distinguish caller cancellation (prompt propagation, eventual cleanup) from expiry; preserve control-timeout and no-double-send assertions in `tests/test_transport_http.py`, including a real SDK path. R2/P3 preserve same-task transport ownership and HTTP-client cleanup (`waits.py:35`, manager transport-owner helpers).

Current tool binary/image data is nested JSON text processed by `tools/handlers.py:1972` → `policy/policy.py:959` → `server.py:581`: string redaction/truncation, no decoded-byte scan. C10's new resource channel uses the stronger fail-closed rule above; it neither promises existing tool binary scanning nor changes that output contract. Record that limitation in the Deferred parity row; never apply text truncation/redaction to accepted resource base64. R8 admits size/work and refuses whole blobs before manager whole-result scanning (`client/manager.py:6035`, `secret_registry.py:108`); preserve unconditional registered-secret protection and text redaction. Real manager-to-server oversized/scan-exhausting fixtures with registered secrets must prove refusal precedes unrestricted scanning.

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
- IF-0-REPAIR-1
- IF-0-REPAIR-2
- IF-0-REPAIR-3
- IF-0-REPAIR-4

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `no_spec_delta`; target surfaces: implementation and behavior documentation above; evidence paths: `.dev-skills/evidence/v14/REPAIR/<lane>/`; `redaction_posture: metadata_only`. Missing/malformed execution evidence routes to non-human `blocker_class=contract_bug`; contract changes require a roadmap amendment before downstream reliance.

### Phase 2 — Wire qualification and isolated diagnostics (PROVE)

**Objective**
Deliver C3 and C8. Phase dependencies are completion gates: the locked-2.2 baseline starts immediately, concurrently with REPAIR; qualification waits for C2 and P1; P3's probe module follows C7, while CLI wiring also waits for R4 to release `cli.py`.

**Exit criteria**
- [ ] EC-PROVE-1 — C3 fixtures record both roles/eras: discovery, handshake/header mismatch, private/zero cache defaults, shortened legacy idle expiry/404 and reinitialization. Assert mismatch HTTP status/body, not diagnostics saying headers are accepted. Supported cases pass; unsupported downstream cases stay explicit, never modern-compliance claims.
- [ ] EC-PROVE-2 — Supported cases pass serially in prepared SDK 2.2/2.3 environments; assert imported version before collection. Characterize C2 overflow/recovery before lock promotion. `get_tool_input_schema` is 2.3-only: leave it unset for qualification, record modern `Mcp-Param` validation with real gateway schemas and `tools/list` fallback's audit/policy effects. Any later hook wiring requires a signature gate and declared serialized `server.py` ownership. Retain Python 3.10 resolution/runtime and SDK floor/range coverage. Before S0, qualify released SDK custom handlers, extension declarations and upstream discovery; no unreleased main, automatic floor increase or lock promotion. Official harness remains observational.
- [ ] EC-PROVE-3 — C8 doctor probes report observed versions and unknowns; dual-era claims require evidence for both. Probes use separate bounded connections/processes, close on timeout and leave live connections untouched; never run at startup. Diagnostics redact secrets; legacy stdio behavior stays intact.

**Scope notes**
Three PR-sized lanes: P1 owns new `tests/mcp2x/test_wire_baseline.py` and `tests/fixtures/mcp_wire/`; P2 owns new `tests/mcp2x/test_sdk_qualification.py`, `.github/workflows/test.yml` (one serial qualification job; serialize workflow edits), and `uv.lock` only after evidence, retaining the range. P3 owns `src/pmcp/cli.py` after R4, `src/pmcp/cli_commands/doctor.py`, new `src/pmcp/client/probe.py` and `tests/test_mcp_probe.py`; Probe/doctor modules and tests may land after R6; CLI wiring and command-entry reachability land after both R6 and R4. P2 consumes P1 and IF-0-REPAIR-1; P3 consumes IF-0-REPAIR-2 and never edits manager concurrently. Existing regression oracles remain required. Workflow changes require guard tests on an authorized validation host or CI.

**Non-goals**
Automatic lock promotion, universal conformance claims or startup probing.

**Key files**
- `tests/mcp2x/test_wire_baseline.py` (new)
- `tests/mcp2x/test_sdk_qualification.py` (new)
- `src/pmcp/cli_commands/doctor.py`
- `src/pmcp/client/probe.py` (new)
- `uv.lock`, `.github/workflows/test.yml`, `src/pmcp/cli.py`

**Depends on**
- REPAIR

**Produces**
- IF-0-PROVE-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `no_spec_delta`; target surfaces: qualification matrix and diagnostic behavior; evidence paths: `.dev-skills/evidence/v14/PROVE/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

### Phase 3 — Modern downstream design (DESIGN)

**Objective**
Complete C11 design now; do not build the adapter. Draft alongside earlier phases; ratify against their frozen evidence.

**Exit criteria**
- [ ] EC-DESIGN-1 — A reviewed decision compares incremental plumbing with a bounded SDK-backed seam against malformed-peer, timeout/cancellation and output-schema-violation fixtures; preserves tolerated legacy behavior and secrets/policy boundaries. Engineering chooses the smaller compatible seam.
- [ ] EC-DESIGN-2 — Design specifies one opted-in HTTP peer, complete request metadata, header annotation validation/mirroring, request-isolated cancellation and no replay. Schema ingestion honors dialect/default 2020-12, is offline and bounded. Modern/legacy coexistence is explicit; stdio waits for probe/cancellation coverage.
- [ ] EC-DESIGN-3 — Design requires bounded subscriptions before claiming catalog change propagation, stale refresh on access and no TTL polling; principal-bound state consumes C5. OQ1 owner scheduling approval gates MODERN; exact pilot endpoint evidence remains an acceptance gate, never inferred fleet support.
- [ ] EC-DESIGN-4 — Pin extension contracts/revisions and authorized route declarations; specify immutable origin mapping, opaque continuation ownership and Files threat/design controls. Transfer requires accepted pinned contract or separately approved experimental pilot, exact host/server support, executor-schema mapping and storage/egress policy; ELICIT only for the chosen continuation flow.

**Scope notes**
Interface-only phase. Single lane D1 owns new `specs/mcp-downstream-adapter.md` and extension-contract drafts, handed to their feature owners after ratification; fixture/evidence references replace implementation. C2/C3/C7/C8/C9 and C5 constrain ratification, not drafting. Structured output remains a separate scalar/null/redaction/truncation design.

**Non-goals**
Adapter code, release dispatch or any deferred capability implementation.

**Key files**
- `specs/mcp-downstream-adapter.md` (new)

**Depends on**
- REPAIR
- PROVE

**Produces**
- IF-0-DESIGN-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target surfaces: `specs/mcp-downstream-adapter.md`; evidence paths: `.dev-skills/evidence/v14/DESIGN/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`. Approval of this design grants no implementation or release authority.

### Phase 4 — Modern downstream implementation (MODERN)

**Objective**
Build C11 only after OQ1 schedules it and REPAIR/PROVE/DESIGN freeze. Qualify one opted-in HTTP endpoint.

**Exit criteria**
- [ ] EC-MODERN-1 — Discovery, full metadata, header validation/mirroring and bounded offline schemas honor dialect/default 2020-12; malformed peers fail safely.
- [ ] EC-MODERN-2 — Begin with an empty extension ledger; classify complete/error results, fail unsupported continuations typed without replay, isolate cancellation and capabilities per request/origin.
- [ ] EC-MODERN-3 — Exact endpoint/host controls prove modern behavior alongside 2025-11-25 and earlier peers; legacy tools, redaction, authorization and provenance guarantees persist. Unsupported paths remain explicit.

**Scope notes**
Three lanes own disjoint new modules/fixtures: M1 `client/modern_adapter.py`, `tests/test_mcp_modern_adapter.py`; M2 `config/modern.py`, `tests/test_mcp_modern_config.py`; M3 `tests/test_mcp_modern_probe.py`. M1 owns manager integration; M2 owns loader/env/CLI settings; M3 owns probe/doctor integration. Serialize shared files and documentation after prior owners; M3 consumes M1's frozen interface.

**Non-goals**
Subscriptions/change-propagation claims, stdio without qualification, extension forwarding or automatic fleet migration.

**Key files**
- `src/pmcp/client/modern_adapter.py`, `src/pmcp/client/manager.py`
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
Deliver C19. After OQ1 scheduling, S0 starts with R8, P2 and a ratified Skills contract, without downstream MODERN. S1/S2 require MODERN plus S0.

**Exit criteria**
- [ ] EC-SKILLS-1 — S0 first-party host control qualifies modern upstream declarations/handlers, discovery, approval-mode behavior and actual gateway-tool invocation. Version alone proves nothing; ordinary headless/Agent SDK availability remains unqualified.
- [ ] EC-SKILLS-2 — S1 one-origin static relay implements list/get, atomic complete manifests with lazy bytes, digests/sizes and unchanged frontmatter. Authorized unenumerated skills require get before reads; manifest-unlisted files fail; `directoryRead` stays false. Identity is server plus URI. Map entry/manifest/returned-resource addressing consistently to `skill://<origin-id>/<original-skill-path>/SKILL.md`: immutable operator-bound origin, injective mapping, preserved final segment/bytes, no traversal, impersonation or bare-origin fallback. Nested relative references remain beneath the root. Reject unsupported absolute embedded references or require qualified host mapping/separate endpoints; other schemes await qualification.
- [ ] EC-SKILLS-3 — Operator-only default-off definition-bound allowlist; dynamic skills refused. Finite manifest/file/scan budgets, strict base64 and registered-secret scans enforce byte-identical success or refusal for secrets, oversize, incomplete scans and digest/size/frontmatter mismatches; never redact/truncate protected bytes or recompute digests. Caller-scoped bounded caches/cursors, restrictive freshness and per-read authorization persist. Nested activation/`allowed-tools` grant nothing. Test content/identity changes without promising prompts; prove unchanged instructions reach intended tools, otherwise use gateway-aware content or separately approved native projection.
- [ ] EC-SKILLS-4 — Refuse/report ambiguous exposure; explicit policy exclusions may omit entries, never silently choose a winner. Multiplexing requires same-name/same-URI UI/cache/approval and cross-origin-read evidence, otherwise explicitly exclude it and use separate host-configured identities. Prefixes/display names do not restore host origins. Preserve legacy ordinary-resource behavior; any legacy Skills adapter requires separate scope/evidence.

**Scope notes**
S0 owns new `skills/upstream.py`, first-party `skills/builtin/` content and `tests/test_mcp_skills_upstream.py`, then serialized `server.py`. S1 owns `skills/relay.py`, `tests/test_mcp_skills_relay.py`, then manager/resource-routing integration. S2 owns `skills/policy.py`, `tests/test_mcp_skills_policy.py`, then loader/doctor integration and host evidence. New modules are disjoint; serialize server/manager/handlers/config/CLI and documentation across all phases.

**Non-goals**
Dynamic skills, directory discovery expanding approval, implicit tool grants or assumed multiplex safety.

**Key files**
- `src/pmcp/skills/upstream.py`, `src/pmcp/skills/relay.py`, `src/pmcp/skills/policy.py` (new)
- `src/pmcp/server.py`, `src/pmcp/client/manager.py`, `src/pmcp/resource_routing.py`
- `src/pmcp/config/loader.py`, `src/pmcp/cli_commands/doctor.py`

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
Deliver C14 (INTERACT alias in research). Start after OQ1, MODERN, R3/C5 and OQ4 interaction UX selection; qualify one form round first.

**Exit criteria**
- [ ] EC-ELICIT-1 — Exact host/server control completes form roundtrip with authorized upstream integration; preserve legacy calls and typed unsupported outcomes.
- [ ] EC-ELICIT-2 — Preserve downstream state byte-for-byte inside principal/origin/operation-bound records; expose opaque handles and new request IDs. Enforce expiry, replay/cross-user rejection and reauthorization; state and secrets stay outside model/audit/log text.
- [ ] EC-ELICIT-3 — Decline/cancel and interrupted exchanges have no duplicate effects or mutation replay; cancellation cleanup is evidenced.

**Scope notes**
E1 owns new `client/continuations.py`, `tests/test_mcp_continuations.py`; E2 owns new `interaction.py`, `tests/test_mcp_elicitation.py` and serialized upstream `server.py`/`tools/handlers.py` integration after S0. Manager integration follows M1/S1; documentation uses the shared slot.

**Non-goals**
URL mode, general server-request relay or approval bypass.

**Key files**
- `src/pmcp/client/continuations.py`, `src/pmcp/interaction.py` (new)
- `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/client/manager.py`

**Depends on**
- REPAIR
- MODERN

**Produces**
- IF-0-ELICIT-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-continuations.md`; evidence: `.dev-skills/evidence/v14/ELICIT/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

### Phase 7 — Durable modern Tasks (TASKS)

**Objective**
Deliver C15 after OQ1, MODERN, R3/C5 and OQ5 consumer/retention policy. Operationally follow ELICIT; noninteractive T1 has no ELICIT dependency. Interactive tasks require its gate.

**Exit criteria**
- [ ] EC-TASKS-1 — T1 brokers a noninteractive job with per-request opt-in, server-directed `resultType:"task"`, get/update/cancel and `ttlMs`/`pollIntervalMs`; get carries terminal result/error or input requests, update carries input responses. No modern list/result method or legacy `params.task` assumption.
- [ ] EC-TASKS-2 — Separate legacy adapter preserves existing gateway task tools and 2025-11-25/earlier semantics; version/ownership failures remain typed and redacted.
- [ ] EC-TASKS-3 — T2 proves durable principal/origin ownership, retention, restart/resume, terminal errors and native-host workflow on an eligible interactive control, not ordinary one-shot execution. Cancellation acknowledgement is not stopped work; prove downstream outcome/cleanup and no replay. Phase closes only after T2; interactive paths consume ELICIT.

**Scope notes**
T1 owns new `client/task_broker.py`, `tests/test_mcp_task_broker.py` and existing `client/task_registry.py`; T2 owns new `task_upstream.py`, `tests/test_mcp_task_resume.py`, then registry durability after T1 and serialized server/handlers integration. Manager edits follow M1/S1/E1; CLI/config/docs acquire shared slots. Preserve existing registry bounds/custody oracles; inventory additional shared edits before work.

**Non-goals**
Unsolicited tasks, conflating modern and legacy protocols or claiming stopped work from acknowledgement.

**Key files**
- `src/pmcp/client/task_broker.py`, `src/pmcp/task_upstream.py` (new), `src/pmcp/client/task_registry.py` (existing)
- `src/pmcp/client/manager.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`

**Depends on**
- REPAIR
- MODERN

**Produces**
- IF-0-TASKS-1

**Spec closeout policy**
schema: `spec_delta_closeout.v1`; decision: `canonical_spec_update`; target: `specs/mcp-tasks.md`; evidence: `.dev-skills/evidence/v14/TASKS/`; `redaction_posture: metadata_only`; missing/malformed evidence: non-human `blocker_class=contract_bug`.

## Phase Dependency DAG

Completion DAG: `REPAIR → PROVE → DESIGN → MODERN → SKILLS`; REPAIR also gates DESIGN/MODERN/ELICIT/TASKS, PROVE gates MODERN/SKILLS, DESIGN gates SKILLS; `MODERN → ELICIT` and `MODERN → TASKS`.
Execution: R1/P1 independent; R2 + P1 → P2; R6 → P3 modules; modules + R4 → CLI wiring; frozen evidence → DESIGN ratification. After OQ1: R8 + P2 + ratified Skills contract → S0; MODERN + S0 → S1/S2. ELICIT precedes TASKS operationally, gating only interactive jobs. Shared-file ordering is separate from semantic dependency; unstarted optional lanes never hold file locks or delay repairs.

## Deferred

Reviewed 2026-12-01. These gated entries are not phases; C14/C15/C19 now have planned phases, awaiting OQ1 scheduling. OQ references use the owner table.

| ID / status | Trigger and prerequisites | Acceptance retained at promotion | Owner question |
|---|---|---|---|
| C12 Apps / LATER, BLOCKED on OQ2 | C10, named host, approved native projection/artifact policy; independent of C11 for compatible peers; #316 control/design preparation allowed now | Direct-host/gateway control; explicit UI negotiation/rendering, app-only tools hidden, cross-server calls denied, redaction safe | OQ2 |
| C13 deduplication / LATER | Explicit presentation contract and measured caller benefit | Opt-in; exactly one equal JSON text block; faithful retrieval; default byte-identical; unequal/multiple blocks untouched | OQ3 only for default change |
| C16 OAuth / LATER | Actual service, C5, verified #487 storage, protected discovery/redirect/DNS egress | Issuer-pinned client credentials first; renewal/isolation/hostile-endpoint tests; no inbound-token forwarding; interactive consent separately gated | OQ6 |
| C17 baggage / LATER | No external gate; schedule after REPAIR or sooner on an operator report of remote baggage | Per-server stripping default, opt-in/migration notice, forwarding/audit-leakage checks; no demonstrated leak claimed | None |
| C18 Events / WATCH | MODERN plus named consumer | [Poll-only pilot](https://github.com/modelcontextprotocol/ext-events); unscheduled | OQ7 |
| C18 Server Cards / WATCH | Named source, SSRF controls, live reconciliation | [Bounded read-only import preview](https://github.com/modelcontextprotocol/ext-server-card); unscheduled | OQ7 |
| C18 Files / disabled | EC-DESIGN-4 transfer gates; existing R6/D1 owners, no new phase | [Transfer contract](https://github.com/modelcontextprotocol/experimental-ext-file-uploads), credential/egress/storage safety; host route support unverified, no universal directory restriction | OQ7 |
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
| C6 | REPAIR R5, EC-REPAIR-5; default off per exec ruling 1 and OQ10 |
| C7 | REPAIR R6, EC-REPAIR-6 |
| C8 | PROVE P3, EC-PROVE-3 |
| C9 | REPAIR R7, EC-REPAIR-7 |
| C10 | REPAIR R8, EC-REPAIR-8 |
| C11 | DESIGN EC-DESIGN-1…4; MODERN EC-MODERN-1…3, pending OQ1 |
| C14 | ELICIT EC-ELICIT-1…3, pending OQ1/OQ4 |
| C15 | TASKS EC-TASKS-1…3, pending OQ1/OQ5 |
| C19 Skills | SKILLS EC-SKILLS-1…4, pending OQ1/OQ11; C19 never denotes Events |
| C12/C13/C16/C17/C18 | Individually gated Deferred rows above |

Issues track work, not closure: #316 spans C10/C12 and needs host evidence; verify #487 storage before C16. Coordinate #503 replay-safe recovery's manager ownership. #368 naming/#294 package drift remain separate; retain #413/#414 compatibility, #290 redaction, #236 schema drift, #349/#354 task-list semantics and #302 diagnostics. New Skills/Tasks work does not close these automatically or invent modern task-list support. Credential lifecycle #496–#509 and #334/#350/#353 remain separate. New phase issue IDs are unassigned; create/link only when authorized.

## Owner questions

No answer blocks REPAIR, PROVE or DESIGN. OQ1 is unanswered: all four new phases remain planned but not started.

| ID | Decision needed only at its gate (answered where noted) |
|---|---|
| OQ1 | Should the MODERN build, and SKILLS/ELICIT/TASKS after it, be scheduled? Approval enables the stated S0 early lane; it does not waive acceptance gates. |
| OQ2 | Which Apps host, selected native tools and artifact policy are approved? |
| OQ3 | May deduplication ever change defaults, given measured caller compatibility? |
| OQ4 | Which exact interaction host/server and approval UX qualify ELICIT? |
| OQ5 | Which Tasks consumer, eligible host and durable-state retention policy qualify T1/T2? |
| OQ6 | Which service/issuer; single-principal or shared-service policy; what interactive consent? Review operation authorization before shared-service support. |
| OQ7 | Which named consumer justifies a watched direction? |
| OQ8 | When should release preparation/dispatch occur, and do C5/C7/C10 compatibility changes require a major version? Separate owner-approved phases. |
| OQ9 | May validation become strict, or the gateway emit structured output? Separate compatibility decisions. |
| OQ10 | Answered by the owner 2026-12-01: strict filtering ships opt-in and stays off by default; no authorization-policy change. Reopen only as a new owner decision. |
| OQ11 | Which exact pilot endpoints/versions, Skills origin/native-tool projection policy and eligible host configuration? |
| OQ12 | Should the Python floor change if released-SDK qualification requires it? No automatic increase. |

## Execution Notes

Next phase: **REPAIR — Independent correctness repairs**, R1 first. Next command: `codex-plan-phase specs/phase-plans-v14.md REPAIR`. P1 and design drafting may proceed concurrently as described; no agents are authorized by this document alone.

The prior principal-binding review objection is accepted in EC-REPAIR-4: `auth.py:1187` permits absent/non-string/empty subjects today. The pinned review packet's `panel-disposition.md` records source-reviewed findings. No runtime security certification is claimed.

Downstream plans reference EC IDs and provide machine-checkable commands plus an effective `automation.suite_command`. Store metadata-only run receipts, JUnit, logs, matrix and panel verdicts under `.dev-skills/evidence/v14/<ALIAS>/<run>/`, outside scratch. Operational host controls need an explicit evidence artifact and runner-stamped amendment; proxy evidence needs a roadmap amendment before becoming a gate verdict.

DESIGN D1 owns extension contract drafting; S0 may ratify its Skills contract after R8/P2 without waiting for downstream MODERN. OQ1 changes scheduling only when answered and recorded. All feature integration slots follow prior owners; no feature delays REPAIR. External working-group contact requires separate authorization.

## Verification

Planning closeout runs only `phase-loop validate-roadmap specs/phase-plans-v14.md`. The commands below are future implementation verification, not executed during roadmap creation. New test files must exist before selection; retain existing affected selectors/oracles in detailed plans.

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
"$PMCP_SDK22_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp").startswith("2.2."), m.version("mcp")'
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py -q -n 2
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_sdk_qualification.py -q -n 2
"$PMCP_SDK23_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp").startswith("2.3."), m.version("mcp")'
"$PMCP_SDK23_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py -q -n 2
```

`PMCP_SDK22_PYTHON` and `PMCP_SDK23_PYTHON` name prepared independent 2.2/2.3 interpreters; record effective versions. Keep the 2.2 floor check after lock promotion. Required heavy/full and workflow-guard suites run on an authorized validation host with host booking, capacity check and project-wide exclusive admission; hosted CI remains an alternative for required full/guard suites and serial SDK qualification, with capped workers and recorded evidence. No access assumed. Retain coverage/reporting gates. Track owner, command, PID/job, durable log and exit status; one heavy run per project/host. No installs here.

The scratch runner owns cleanup; never supply fixed `--basetemp`. Evidence destinations must be explicit; retained scratch requires advance `--keep-temp`, owner/purpose/deadline and later liveness checks. Interrupted evidence is unverified; investigate the cause, never loop/relaunch on shared development hosts or label assertions as infrastructure failures.
