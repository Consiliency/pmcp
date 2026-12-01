# Phase roadmap v14 — MCP compatibility and correctness

## Context

Binding revision authority: `EXEC-RULINGS.md` in the review directory overrides consensus C6 default filtering. Content authority: `CONSENSUS.md` in `/home/viperjuice/workspace/reviews/pmcp-mcp-spec-20261201/`; `astra-position.md`, `fable-position.md`, debate rounds and L-reports supply evidence, not competing scope. Research inspected PMCP 3.1.0 at e5e1451, with SDK 2.2.0 locked and `>=2.2.0,<3.0.0` admitted. These are observations, not future commit requirements. Runtime interoperability, SSE overflow recovery, legacy idle-404 recovery and direct-host Apps rendering remain unverified.

Adopt C1–C10 repairs now, with C6 default-policy completion reserved to OQ10; C11 is design only. C12–C18 are a deferred register, never scheduled implementation phases. No tests, builds, installations or external writes are part of creating this document.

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

No blanket SDK Client replacement, legacy removal, version-only migration, generalized argument/output validator, new outer structured-content copy, default deduplication, authorization-server/DPoP implementation, blind capability union, generalized roots/sampling/logging relay or universal scopes retrofit. Adapter implementation and release preparation/dispatch require later authorization and planning.

## Cross-Cutting Principles

- Preserve secret redaction, truncation and audit guarantees, operator consent, package/provenance trust, narrowing-only project policy and per-request authorization. Neither server hints, session handles nor headers confer authority.
- Never forward inbound bearer tokens downstream or replay mutations after uncertain outcomes. Unsupported results fail explicitly before success/audit conversion.
- Each PR needs cross-vendor panel review before merge, with review evidence bound to its reviewed content and ECs. Resolve objections; no review by one vendor alone substitutes. This roadmap does not authorize GitHub writes or review agents now.
- Each implementation PR includes focused regressions, behavior documentation and a `CHANGELOG.md` migration entry for changed defaults: C1 timeout meaning, C2 effective limit/value, C4 advertised `authorization_servers` value and startup issuer agreement, C5 subject-less refusal, C6 opt-in strict filtering, C7 unsupported-version/result failures, C10 ambiguous-read refusal/blob delivery. State adjustment settings where available. Each lane owns its README/help updates; shared README, changelog and security edits acquire one serialized documentation slot before editing.
- Each phase's closeout includes legacy compatibility and redaction/policy regressions. Unknown evidence stays unknown; SDK unit tests and an observational official harness do not certify PMCP.

## Top Interface-Freeze Gates

- IF-0-REPAIR-1 — C2 version-gated SSE setting, bounded failure and recovery contract.
- IF-0-REPAIR-2 — C7 identity, negotiation and result classification contract.
- IF-0-REPAIR-3 — C5 verified-principal binding and per-request authorization contract.
- IF-0-REPAIR-4 — C9 truthful schema scope and offline-reference boundary.
- IF-0-PROVE-1 — C3 two-role/two-era SDK evidence and C8 isolated-probe evidence contract.
- IF-0-DESIGN-1 — C11 reviewed adapter design; implementation remains gated.

## Phases

### Phase 1 — Independent correctness repairs (REPAIR)

**Objective**
Deliver C1, C2, C4–C7, C9 and C10 as independently reviewable repairs. Plan this phase first, starting with C1/#491. No lane waits for broad conformance, a new protocol adapter or a product decision.

**Exit criteria**
- [ ] EC-REPAIR-1 — C1: healthy response-started calls outlive the outer timeout; body/control, inactivity and absolute ceilings stay distinct; cancellation is request-isolated with eventual child cleanup; terminal errors require a usable writer. Keep `--request-timeout`/`PMCP_REQUEST_TIMEOUT`, default 60 seconds, for body/control; every response-started request except `subscriptions/listen` gets an HTTP-layer absolute cap, the larger of `PMCP_REQUEST_CEILING_MS` (default 600000 ms; helper at `client/manager.py:954`) and `PMCP_REQUEST_TIMEOUT`, so raising `--request-timeout` never shortens a request that completes today. README ("Downstream call tunables") and CHANGELOG state that the ceiling now also bounds gateway-local and other non-tool requests; the plan sets how the HTTP and manager ceilings, equal by default, order their terminal errors, and states the legacy GET-stream rule. Downstream tools also retain `options.timeout_ms` inactivity. Include a gateway-local long-tool fixture. No new required setting. README/help/release notes explain the changed hard-cap meaning. Preserve `subscriptions/listen`'s no-absolute-cap exemption, legacy calls and redaction.
- [ ] EC-REPAIR-2 — C2: document a named finite event limit, default 1048576 bytes, passed only behind an SDK signature gate. This matches the already-effective SDK 2.3 default (1 MiB); omission is not unlimited. SDK 2.2 streamable and legacy HTTP+SSE on either version report unsupported caller-settable enforcement, never claim to be bounded. Valid below-limit responses succeed with content preserved; overflow, including large blobs, fails typed without truncating into success. Recovery leaves no hanging calls and permits a subsequent successful call without replay. Never configure `None`/unlimited silently.
- [ ] EC-REPAIR-3 — C4: normal startup serves protected-resource metadata; a client follows challenge → metadata → issuer without hints. Publish the configured validating issuer identity in `authorization_servers`, not the metadata-document URL currently used at `transport/http.py:703`; preserve the deprecated configuration name with documented mapping. In resource-server mode advertised issuers match the configured validating issuer set (currently one); reject disagreement at startup, not multiple entries as such. Compare exact validated issuer strings, including trailing slash, without URL normalization; preserve a consistently configured slash form. Require separate validation configuration for each supported issuer, not an unrelated advertised issuer. Test configured scopes in 401/403 challenges, omit `offline_access`, and, in the downstream-client role (`auth.py:1575`), try path-scoped metadata before root. Extra metadata fields alone are not defects.
- [ ] EC-REPAIR-4 — C5: bridge verified principals to SDK `AuthenticatedUser`; deny cross-principal sessions indistinguishably from unknown sessions, allow same-principal rotation and reauthorize changed scopes each request. Default claim is `sub`; a startup-validated operator-selected claim replaces it for every token, never per-token fallback; refuse deployment-constant claims such as `iss` and `aud`. Missing, non-string, empty/whitespace-only values fail with value-free `AuthMessage` responses; never absent/shared ownership. Encode `(validated issuer, claim name, original value)` unambiguously, preserving significant characters; test delimiter/cross-claim collisions and two subject-less tokens. Use validated issuer in `AccessToken.claims`, fixed gateway client identity and no raw bearer in `AccessToken.token`. Shared-secret/unauthenticated behavior stays defined. Release notes distinguish session binding from tenant isolation (OQ6); exploitability remains unverified.
- [ ] EC-REPAIR-5 — C6: server, heuristic and operator provenance survives live inference, manifest persistence, search and describe. Label LOW inferred from annotations or prose as unverified. Preserve default filtering: `risk_hint` is discovery metadata, not an authorization boundary (`tools/handlers.py:1565`; no consumer in `policy/policy.py`). Ship one operator-only strict setting, default off, flooring untrusted LOW to MEDIUM in both inference paths, plus per-server operator trust restoring LOW under strict mode; destructive escalation remains. Neither setting may come from project policy/config, manifests or servers. Trust binds to the operator-sourced server definition, not its name: a server whose effective definition comes from project config, a manifest or provisioning never inherits it (`config/loader.py:1236` lets a project entry override a user entry); include that shadowing fixture. This supersedes the earlier safe-default sentence and consensus C6 acceptance on default filtering per `EXEC-RULINGS.md` ruling 1; C6 is not fully met until OQ10. Test defaults, strict/trusted behavior and provenance spoofing.
- [ ] EC-REPAIR-6 — C7: send actual package identity; reject successful initialization selecting an unsupported version with a typed connection failure before initialized/ordinary calls. `client/manager.py:891` lists 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05, but `:5079` currently tolerates any string. Preserve fixtures for that declared set and missing-version fallback; characterize extra legacy selections, recording every new refusal in CHANGELOG rather than claiming no compatibility change. Use structured version errors: modern `-32022` and legacy `-32602`, with `data.supported`; retry only an intersection with the supported legacy set, never modern `-32022` or a modern-only list. A legacy version error without usable supported data retains today’s single 2024-11-05 fallback. Structured classification takes precedence over prose; reconcile `tests/test_client_manager.py:281` and `client/manager.py:1459` without leaking raw error data. Classify `tools/call`, `resources/read` and `prompts/get` in manager before success/audit conversion, including resource/prompt return boundaries at `:6009,6037`. Missing discriminator retains completion only for negotiated 2025-11-25 or earlier; DESIGN decides modern handling. Unknown, input-required (including state-only) and unsupported task results fail explicitly without mutation replay; supported legacy task tools remain intact.
- [ ] EC-REPAIR-7 — C9: the invocation description accurately states required-key checking; network `$ref` causes no traffic, proved with a failing-on-network fixture. No general validator is introduced.
- [ ] EC-REPAIR-8 — C10: qualify duplicate URIs and stamp every returned item's origin from the serving connection; downstream URIs cannot impersonate another origin. Check policy against the resolved `resource_id`. Text follows redaction/truncation policy. Blobs have finite encoded/decoded size and scan-work limits, strict base64 decoding, and registered-secret scans over raw representation and decoded bytes using UTF-8 encodings of registered values/forms; do not claim arbitrary re-encoding detection. Detailed plans must name finite limits and defaults before implementation. Any match, malformed encoding, exceeded limit or incomplete policy-required scan withholds the whole blob with a typed refusal, never partial rewriting or byte slicing. Clean authorized fixtures within every limit remain byte-identical. Include decoded-secret, scan-exhaustion and oversized fixtures. Preserve MIME/security metadata; host-only metadata stays outside model text. Unambiguous legacy reads work; ambiguous reads fail.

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
- [ ] EC-PROVE-2 — Supported cases pass serially in prepared SDK 2.2/2.3 environments; assert imported version before collection. Characterize C2 overflow/recovery before lock promotion. `get_tool_input_schema` is 2.3-only: leave it unset for qualification, record modern `Mcp-Param` validation with real gateway schemas and `tools/list` fallback's audit/policy effects. Any later hook wiring requires a signature gate and declared serialized `server.py` ownership. Keep floor/range coverage; official harness remains observational.
- [ ] EC-PROVE-3 — C8 doctor probes report observed versions and unknowns; dual-era claims require evidence for both. Probes use separate bounded connections/processes, close on timeout and leave live connections untouched; never run at startup. Diagnostics redact secrets; legacy stdio behavior stays intact.

**Scope notes**
Three PR-sized lanes: P1 owns new `tests/mcp2x/test_wire_baseline.py` and `tests/fixtures/mcp_wire/`; P2 owns new `tests/mcp2x/test_sdk_qualification.py`, `.github/workflows/test.yml` (one serial qualification job; serialize workflow edits), and `uv.lock` only after evidence, retaining the range. P3 owns `src/pmcp/cli.py` after R4, `src/pmcp/cli_commands/doctor.py`, new `src/pmcp/client/probe.py` and `tests/test_mcp_probe.py`; Probe/doctor modules and tests may land after R6; CLI wiring and command-entry reachability land after both R6 and R4. P2 consumes P1 and IF-0-REPAIR-1; P3 consumes IF-0-REPAIR-2 and never edits manager concurrently. Existing regression oracles remain required. Workflow changes require guard tests off dev0.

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
- [ ] EC-DESIGN-3 — Design requires bounded subscriptions before claiming catalog change propagation, stale refresh on access and no TTL polling; principal-bound state consumes C5. Named needed server or owner strategic commitment gates implementation via a separately approved roadmap amendment, never automatic continuation.

**Scope notes**
Interface-only phase. Single lane is justified: one coherent design PR owns new `specs/mcp-downstream-adapter.md`, with fixture/evidence references rather than implementation. C2/C3/C7/C8/C9 and C5 constrain ratification, not early drafting. Structured gateway output remains a separate scalar/null/redaction/truncation design.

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

## Phase Dependency DAG

Completion DAG: `REPAIR → PROVE → DESIGN`, plus `REPAIR → DESIGN`.
Execution DAG: R1 independent; P1 independent; R2 → P2; P1 → P2; R6 → P3 modules; P3 modules + R4 → P3 CLI wiring; frozen repair/evidence contracts → design ratification. File-ownership ordering is the REPAIR table. No completion arrow blocks independent lane starts or merges.

## Deferred

These are gated register entries, not phases. OQ references point to the single owner-question table below.

| ID / status | Trigger and prerequisites | Acceptance retained at promotion | Owner question |
|---|---|---|---|
| C12 Apps / LATER, BLOCKED on OQ2 | C10, named host, approved native projection/artifact policy; independent of C11 for compatible peers; #316 control/design preparation allowed now | Direct-host/gateway control; explicit UI negotiation/rendering, app-only tools hidden, cross-server calls denied, redaction safe | OQ2 |
| C13 deduplication / LATER | Explicit presentation contract and measured caller benefit | Opt-in; exactly one equal JSON text block; faithful retrieval; default byte-identical; unequal/multiple blocks untouched | OQ3 only for default change |
| C14 MRTR / WATCH | Named server/modern host, C5 and implemented C11 | Origin/principal/operation binding, exact state, new IDs, expiry/replay/cross-user rejection, decline/cancel, no duplicate effects | OQ4 |
| C15 Tasks / LATER | Named consumer, C5/C11; C14 only for advertised interaction | Preserve old tools; versioned opt-in, durable registry listing/ownership, terminal errors, no unsolicited tasks; cancellation acknowledgement is not stopped work | OQ5 |
| C16 OAuth / LATER | Actual service, C5, verified #487 storage, protected discovery/redirect/DNS egress | Issuer-pinned client credentials first; renewal/isolation/hostile-endpoint tests; no inbound-token forwarding; interactive consent separately gated | OQ6 |
| C17 baggage / LATER | No external gate; schedule after REPAIR or sooner on an operator report of remote baggage | Per-server stripping default, opt-in/migration notice, forwarding/audit-leakage checks; no demonstrated leak claimed | None |
| C18 watch/exclusions | Pinned requirements plus named consumers before promotion | Evidence ledger for Skills, Events, files, Server Cards, CIMD, progressive discovery/draft; maintain Non-Goals | OQ7 |
| Tool-binary protection parity / LATER | Separate bounded design after R8; existing nested-JSON tool output stays unchanged | Decoded-byte secret protection and fidelity with explicit compatibility/limit evidence | Separate promotion decision |
| Structured gateway output / LATER | Named caller needing typed output; separate design | Scalar/null/redaction/truncation contract; no outer structured copy by default | OQ9 |

## Coverage and issue accounting

| Consensus | Carrier |
|---|---|
| C1 / #491 | REPAIR R1, EC-REPAIR-1; immediate independent fix |
| C2 | REPAIR R2, EC-REPAIR-2; PROVE P2 |
| C3 | PROVE P1/P2, EC-PROVE-1/2 |
| C4 | REPAIR R4, EC-REPAIR-3 |
| C5 | REPAIR R3, EC-REPAIR-4 |
| C6 | REPAIR R5, EC-REPAIR-5; default policy unresolved until OQ10 per exec ruling 1 |
| C7 | REPAIR R6, EC-REPAIR-6 |
| C8 | PROVE P3, EC-PROVE-3 |
| C9 | REPAIR R7, EC-REPAIR-7 |
| C10 | REPAIR R8, EC-REPAIR-8 |
| C11 | DESIGN, EC-DESIGN-1/2/3; design only |
| C12–C18 | Individually gated Deferred rows above |

Consiliency/pmcp issue references are tracking context, not closure promises: #316 spans C10/C12 and stays open until host evidence; #487 storage is a verified prerequisite for C16, not assumed complete. Related #503 replay-safe Firecrawl recovery is queued separately; coordinate its `client/manager.py` ownership. Evidence reports also identify #368 naming and #294 package/backend drift as separate work; retain #413/#414 compatibility review, #290 redaction guarantees, #236 schema-drift accounting and #349/#354 task-list semantics. Do not bundle credential lifecycle #496–#509 or #334/#350/#353 into adoption; retain #302 diagnostics context.

## Owner questions

No answer blocks REPAIR or PROVE.

| ID | Decision needed only at its gate |
|---|---|
| OQ1 | Which needed modern server, or strategic commitment, triggers C11 implementation? |
| OQ2 | Which Apps host, selected native tools and artifact policy are approved? |
| OQ3 | May deduplication ever change defaults, given measured caller compatibility? |
| OQ4 | Which interaction and approval UX justify MRTR promotion? |
| OQ5 | Which Tasks consumer and durable-state policy justify exposure? |
| OQ6 | Which service/issuer; single-principal or shared-service policy; what interactive consent? Review operation authorization before shared-service support. |
| OQ7 | Which named consumer justifies a watched direction? |
| OQ8 | When should release preparation/dispatch occur, and do C5/C7/C10 compatibility changes require a major version? Separate owner-approved phases. |
| OQ9 | May validation become strict, or the gateway emit structured output? Separate compatibility decisions. |
| OQ10 | Should C6 strict filtering become the default, and in which release? Default remains off until decided; no authorization-policy change. |

## Execution Notes

Next phase: **REPAIR — Independent correctness repairs**, R1 first. Next command: `codex-plan-phase specs/phase-plans-v14.md REPAIR`. P1 and design drafting may proceed concurrently as described; no agents are authorized by this document alone.

Fable's sign-off objection is accepted in EC-REPAIR-4: `auth.py:1187` permits absent/non-string/empty subjects today. All nine panel reports were reviewed against source; per-finding decisions are in the review directory's `panel-disposition.md`. No runtime security certification is claimed.

Downstream plans reference EC IDs and provide machine-checkable commands plus an effective `automation.suite_command`. Store metadata-only run receipts, JUnit, logs, matrix and panel verdicts under `.dev-skills/evidence/v14/<ALIAS>/<run>/`, outside scratch. Operational host controls need an explicit evidence artifact and runner-stamped amendment; proxy evidence needs a roadmap amendment before becoming a gate verdict.

## Verification

Planning closeout runs only `phase-loop validate-roadmap specs/phase-plans-v14.md`. The commands below are future implementation verification, not executed during roadmap creation. New test files must exist before selection; retain existing affected selectors/oracles in detailed plans.

Before every run check `free -h`, `/proc/loadavg`, `nproc`, `/proc/pressure/memory` and effective cgroup limits/usage. Defer on unavailable headroom, <6 GiB available, load at/above cores, mostly used swap or pressure. On dev0 run only known-small files serially, at most two workers for measured batches; never broad/full suites, workflow-guard/shell-parser tests, mutation tests or live-oracle batteries, even split into batches. The scratch runner does not isolate HOME: configuration-reading suites need a unique private process HOME/XDG directory created before imports/collection, passed with `env HOME="$PMCP_TEST_HOME" XDG_CONFIG_HOME="$PMCP_TEST_HOME/xdg"` before the prepared interpreter; never reassign shell HOME. Detailed plans own its cleanup after all children exit.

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

Wire/SDK qualification runs one prepared SDK version at a time in hosted CI; measure footprint before any dev0 use:

```bash
"$PMCP_SDK22_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp").startswith("2.2."), m.version("mcp")'
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py -q -n 2
"$PMCP_SDK22_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_sdk_qualification.py -q -n 2
"$PMCP_SDK23_PYTHON" -c 'import importlib.metadata as m; assert m.version("mcp").startswith("2.3."), m.version("mcp")'
"$PMCP_SDK23_PYTHON" scripts/pytest_temp.py -- tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py -q -n 2
```

`PMCP_SDK22_PYTHON` and `PMCP_SDK23_PYTHON` name prepared independent 2.2/2.3 interpreters; record effective versions. Keep the 2.2 floor check after lock promotion. Required heavy/full and workflow-guard suites run on authorized `ai` with AI-Stack booking, capacity check and project-wide exclusive admission; hosted CI remains an alternative for required full/guard suites and serial SDK qualification, with capped workers and recorded evidence. No access assumed. Retain coverage/reporting gates. Track owner, command, PID/job, durable log and exit status; one heavy run per project/host. No installs here.

The scratch runner owns cleanup; never supply fixed `--basetemp`. Evidence destinations must be explicit; retained scratch requires advance `--keep-temp`, owner/purpose/deadline and later liveness checks. Interrupted evidence is unverified; investigate the cause, never loop/relaunch on dev0 or label assertions as infrastructure failures.
