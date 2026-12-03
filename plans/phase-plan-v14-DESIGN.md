---
phase_loop_plan_version: 1
phase: DESIGN
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ceeb33bb8a9dd8278188b97dd4594552469fecafd7a31a2aabec7171d8278e67
---
# DESIGN: Modern downstream design

## Context

D1 delivers four canonical contracts and an owner decision brief. Draft all four alongside REPAIR and PROVE. Use one writer and two PR boundaries because Skills has an independent ratification point. PR A can unlock S0 after R8 and P2. PR B closes DESIGN against frozen REPAIR/PROVE evidence and carries the remaining decisions. OQ1a/b/c schedule the feature phases. The owner can answer OQ4, OQ5 and OQ11 at their feature gates. An open answer does not delay either design PR.

## Interface Freeze Gates

- [ ] IF-0-DESIGN-1 — Freeze the selected downstream seam, metadata/header/schema/result/cancellation boundaries and route-by-route extension ledger in `specs/mcp-downstream-adapter.md`. Freeze exact-byte resource and origin policy, opaque continuations and the modern task lifecycle in their three contracts.
- [ ] IF-0-VC-2 — Bind cross-vendor verdicts to the reviewed contract bytes, ECs and fixture observations. A design verdict qualifies the contract. Runtime and host acceptance require their own later evidence.

## Lane Index & Dependencies

SL-0 — D1 contract drafting, documentation and ratification
  Depends on: (none)
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-0 — D1 contract drafting, documentation and ratification

- **Scope**: Choose the smaller compatible adapter seam, ratify the four contracts at their respective gates, and deliver owner-selectable pilot options.
- **Owned files**: `specs/mcp-skills.md`, `specs/mcp-downstream-adapter.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md`
- **Interfaces provided**: `early Skills contract`, `IF-0-DESIGN-1`, `OQ4/OQ5/OQ11 decision brief`
- **Interfaces consumed**: `v14 roadmap (pre-existing)`, `R8 resource fidelity (pre-existing)`, `IF-0-REPAIR-1 (pre-existing)`, `IF-0-REPAIR-2 (pre-existing)`, `IF-0-REPAIR-3 (pre-existing)`, `IF-0-REPAIR-4 (pre-existing)`, `IF-0-PROVE-1 (pre-existing)`
- **Parallel-safe**: no
- test: Trace the same malformed peer, timed-out/cancelled operation and output-schema violation through each proposed seam using REPAIR/PROVE fixtures and receipts. Record the expected outcome, actual evidence and remaining unknowns for each. Review the legacy success, authorization and redaction controls alongside each refusal.
- impl: Draft the two packets below. Review PR A at the early gate. Review PR B at the full gate. Editing the remaining drafts can begin before either gate.
- verify: Reconcile frozen producer evidence, contract text and cross-vendor verdicts. V-A checks the early handoff. V-B checks the final ratification and delivery of all three owner choices.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | roadmap, existing fixtures and producer receipts | (none) | compare each proposal against the fixture outcomes below |
| SL-0.2 | impl | SL-0.1 | four owned contract files | (none) | V-A for PR A, V-B for PR B |
| SL-0.3 | verify | SL-0.2 | contracts and review verdicts | (none) | V-B |

#### PR A — Skills contract and early handoff

Write `specs/mcp-skills.md`. Pin the [SEP-2640 Skills binding](https://github.com/modelcontextprotocol/ext-skills/blob/main/specification/beta/skills.mdx) to the exact reviewed revision and reconcile it with P2's released-SDK handler, declaration and discovery matrix. Separate first-party S0's upstream-only, operator-enabled route from S2 policy and S1 relay. Default configuration advertises nothing new. R8 supplies origin-qualified resource routing and byte/metadata fidelity.

Specify static `skills/list`, `skills/get` and exact-byte `resources/read` with `directoryRead` false. Bind approval to the operator definition, canonical origin, URI and resource digests. Include direct reads before get/after restart, reserved namespace only when enabled, canonical mapping, unchanged frontmatter, finite budgets and whole-file refusal on changed, unsafe or unscannable bytes. Bind caches to caller and upstream freshness. Record how unchanged files reach the intended gateway tool with ordinary authorization. Document explicit exclusions and ambiguity refusal. S1's host identity exposes only one immutable downstream origin plus first-party content. Reject cross-origin reads, prompts, calls and management operations even while a skill is active.

After **R8 + P2** freeze, obtain independent cross-vendor ratification of these bytes and hand them to S0. Record absent floor APIs and S0's typed disablement fixture as an implementation gate. No dependency on P3, full DESIGN or MODERN for this handoff. S1/S2 still require MODERN and S0, with S2 policy before S1 exposure.

#### PR B — Adapter, continuations, Tasks and final owner brief

Full ratification consumes R2/C2 bounds and teardown, P1/P2/C3 two-role wire evidence, R6/C7 negotiation/result guards, P3/C8 isolated probes, R7/C9 schema scope and R3/C5 verified principals. Use R8's early handoff and the completed REPAIR/PROVE phase receipts. R4 releases P3's CLI slot. Drafting has no REPAIR packet prerequisite.

| Contract | Decision and evidence to freeze |
|---|---|
| `specs/mcp-downstream-adapter.md` | Compare extending ClientManager's request path with a bounded SDK-backed adapter for one operator-opted-in HTTP peer. Follow each fixture from dispatch to terminal result and cleanup. Record which code owns discovery, request ID, timeout, cancellation and classification, what legacy behavior each choice preserves, and the reason engineering selected the smaller compatible seam. Preserve missing-discriminator legacy results, per-request authorization, secret/truncation boundaries, and no replay. |
| Same adapter contract | Specify modern `server/discover`, complete per-request metadata (version, identity and route-relevant capabilities), `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` and validated `Mcp-Param` header annotation mirroring. Bound offline dialect-aware schema ingestion with default 2020-12. Specify malformed/unsupported failures, cancellation isolation and coexistence with legacy handshake/stdio. Modern stdio awaits its own probe/cancel coverage. Describe bounded subscriptions as a prerequisite to claiming change propagation, refresh stale data on access and exclude TTL polling. |
| Same adapter contract | Start the enabled extension ledger empty. For each candidate record exact upstream source revision, direction, methods, declaration/consumption, operator gate and unsupported outcome. Unknown revisions stay disabled. Include the unconditional Files threat note covering credential-bearing transfers, egress, executor schema mapping, storage and host/server evidence. Transfer awaits an accepted pinned contract or separately approved experimental pilot and all named controls. Structured output remains a separate design. |
| `specs/mcp-continuations.md` | Pin the [elicitation](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation) and [multi-round-trip](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr) revisions. Specify one non-credential form on a declared route, verified origin in gateway-authored UX, review/edit/decline/cancel, no answer in model text/audit/logs. Bind an independent, expiring, single-use gateway handle (at least 128 random bits) to principal, origin, method and arguments. Return native `InputRequiredResult` with this handle. Preserve opaque downstream state byte-for-byte including absent versus empty. Reauthorize the continuation, give its request a new ID and reject repeat rounds, expired/reused/foreign handles and undeclared or URL flows. |
| `specs/mcp-tasks.md` | Pin the [2026-07-28 Tasks extension](https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/2026-07-28/tasks.md). Specify noninteractive T1 request opt-in, tools/call creation, prompt handle return and handle-keyed owner routes, per-operation reauthorization and bounded polling. Separate modern get/update/cancel and terminal result/error from existing legacy tools. Keep independent random handles, downstream IDs and requestor context private. Input-required in T1 yields typed refusal and one cancel. T2 describes separately enabled, single-process owner-only durable state, atomic writes, protected fields, expiry, restart/resume and typed downgrade/unreadable-store behavior. Preserve uncertain work without replay. Authenticated HTTP can resume across gateway restart. Explicit single-owner local stdio bindings die with their gateway process. Only interactive Tasks consume ELICIT. |

**Final deliverable.** End the adapter contract with an owner decision brief referencing the three feature contracts. Supply two or three **selectable** configurations per question, one recommendation, the practical trade-off and the observation that would disqualify it. Label proposals and unknowns. Record an owner answer separately when received.

| Decision | Required detail in each option |
|---|---|
| OQ4 → ELICIT | Name host build, downstream endpoint/build and one non-credential form operation. Show where PMCP identifies the verified origin and how a person reviews, edits, submits, declines or cancels. Name the direct-host and gateway controls for no disclosure or duplicate effects. |
| OQ5 → TASKS | Name T1's consumer/job and T2's native host, transport, session mode and eligibility flags. Choose a finite retention interval, its clock/start, treatment of terminal payloads, null/downstream TTL and interrupted/uncertain work. State what a gateway restart can resume and what ends with the process. |
| OQ11 → MODERN/SKILLS | Name the HTTP pilot endpoint and server/protocol versions, S0 endpoint and (for relay) one dedicated origin/host entry. Select gateway-aware exact bytes or a separately approved, named native projection. Specify host build, model/account class, runtime, feature flags, organization settings and permission mode. Require direct versus gateway evidence of real invocation, digest-change refusal and isolation. |

Candidate choices for the first brief (proposals, subject to direct qualification):

- **OQ4.** Use Claude Code 2.1.331's interactive terminal with a proposed operator-controlled `report-preview/1.0` HTTP pilot. Its one form chooses a report format and returns a receipt without echoing the answer. Recommend authenticated HTTP to PMCP so the reviewer can verify the principal and displayed origin. The alternative uses the same dialog and downstream over single-owner local stdio to PMCP, with lower setup cost and process-lifetime handles. Require deliberate submit, decline and cancel with no auto-answer hook.
- **OQ5.** Recommend a researcher polling a noninteractive report through T1's handle, then T2's native task UI in the interactive terminal. Keep protected terminal data for up to 24 hours from completion. For a batch consumer, use the eligible stream-JSON session described in the host docs and a one-hour terminal window: less retained data, less time to collect. Both options require authenticated HTTP and separately enabled persistence for restart. Bound polling even for null TTL, cap downstream retrieval at its actual expiry, and reconcile uncertain work before cleanup.
- **OQ11.** Use Everything 2.3.0 at loopback port 3001, `/mcp`, with 2026-07-28 and 2025-11-25 controls. Qualify S0 on a dedicated PMCP entry. For relay, try `skills-over-mcp-demo` 0.1.0 on loopback port 3000, `/mcp`, under one operator-bound origin. Recommend a digest-approved, gateway-aware skill that exercises an existing gateway tool. The alternative separately approves one read-only native projection for that origin and proves the alias reaches exactly the authorized tool. It accommodates existing skill text at the cost of another public tool contract. Pin actual server builds and extension revisions in the brief.

For the interactive host candidate, select a direct Pro login, Opus 4.8, v2 runtime, feature flags fetched, user-scoped server entry and Manual mode. At qualification record effective organization settings, approval paths and the built PMCP revision. Direct typing and model activation can differ. Record both outcomes. [Claude Code host requirements](https://code.claude.com/docs/en/mcp) · [Everything server](https://github.com/modelcontextprotocol/servers/tree/main/src/everything) · [Skills demo server](https://github.com/olaservo/skills-over-mcp-demo)

## Verification

D1 changes the four canonical contracts. Record `no_doc_delta` for README and CHANGELOG because D1 changes no shipped behavior or settings. The existing runtime fixtures/receipts constrain the designs. The panel compares both seams against actual paths in `src/pmcp/client/manager.py`, `src/pmcp/server.py` and `src/pmcp/transport/http.py`, including malformed results, timeout, cancellation, redaction, scope loss and tolerated legacy success. It records a verdict per EC, the fixture and section that support it, objections and resolution. PR B checks the early Skills contract still matches the bytes reviewed for PR A. The panel assesses each owner option for feasibility and identifies the feature acceptance evidence still needed.

Use one private run directory under `.dev-skills/evidence/v14/DESIGN/` outside scratch. Set `DESIGN_EVIDENCE` to its path. At review time record SHA-256 of each reviewed file in standard `sha256sum` format (repo-relative filename). Record the panel's metadata-only verdict beside it. Set a passing verdict only after cross-vendor objections are resolved against those bytes. Future document checks use the functions below. The checks compare the reviewed inputs and verdicts. The substantive fixture and UX conclusions come from the panel or subsequent host observation.

```bash
design_review() (
  set -euo pipefail
  packet=$1
  shift
  proof="${DESIGN_EVIDENCE:?}/$packet"
  sha256sum "$@" | cmp - "$proof.sha256"
  test -s "$proof.review.md"
  grep -Fxq 'Verdict: accepted' "$proof.review.md"
)
V_A() { design_review skills specs/mcp-skills.md; }
V_B() (
  set -eu
  V_A
  design_review final specs/mcp-downstream-adapter.md \
    specs/mcp-continuations.md specs/mcp-tasks.md
  for oq in OQ4 OQ5 OQ11; do
    grep -Eq "^#{2,4} ${oq}([[:space:]]|$)" specs/mcp-downstream-adapter.md
  done
  python3 scripts/check_plan_consistency.py plans/phase-plan-v14-DESIGN.md
)
```

V-A and V-B in the tables denote `V_A` and `V_B`. The effective `automation.suite_command` is `V_B`. The review receipt binds conclusions to each EC. A section heading alone cannot establish that its options are usable. Host observations belong in the relevant feature's `host-acceptance.md` with a runner-stamped amendment. Proxy evidence requires a roadmap amendment.

## Execution Notes

Keep one documentation writer in the shared file slot. Ratified Skills goes to S0. At full closeout hand the adapter to MODERN, continuations to E1 and Tasks to T1. E1 still needs MODERN, R3 and OQ4. T1 needs MODERN, R3 and OQ5. Record OQ11 before its pilot. The final handoff includes the OQ4/OQ5/OQ11 brief even when the owner has yet to select an option.

## Acceptance Criteria

- [ ] EC-DESIGN-1 — proven by `V_B` and the reviewed seam comparison in `specs/mcp-downstream-adapter.md`, falsified by a selected seam that replays a timed-out mutation or loses a tolerated legacy result. Path-entered control follows the same fixture from the manager call through result delivery under both designs.
- [ ] EC-DESIGN-2 — proven by `V_B` and the adapter wire table, falsified by an accepted header/body mismatch, network schema lookup or cancellation affecting another request. Path-entered control traces a matched HTTP request and a concurrent surviving call through the chosen seam.
- [ ] EC-DESIGN-3 — proven by `V_B` and the adapter's cache/state decision, falsified by claiming propagation with no bounded subscription, TTL polling or state surviving a principal mismatch. Path-entered control traces stale access and C5 reauthorization through the design.
- [ ] EC-DESIGN-4 — proven by `V_A`, `V_B` and the panel's ledger/decision-brief review, falsified by a route enabled for an unpinned revision, an ungated Files transfer, a changed Skills manifest accepted, or an option missing its host/approval/retention/origin decision. Path-entered controls walk a first-party read, one form round and a noninteractive task through the respective pinned declarations.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surfaces: `specs/mcp-skills.md`, `specs/mcp-downstream-adapter.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md`
- evidence paths: `.dev-skills/evidence/v14/DESIGN/`
- redaction posture: `metadata_only`
- downstream handling: feature owners inherit the ratified contracts

Missing or malformed review evidence yields non-human `contract_bug`. Implementation and release remain subject to their own authority.
