---
phase_loop_plan_version: 1
phase: DESIGN
acceptance_criteria_count: 4
task_summary: Ratify the early Skills contract, then the adapter, continuation and Tasks contracts with a separate profile for the answered pilot decisions.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ed74b0e81b694c843ed0a4fe469f7b9e626f8b3b2f6ec04d53e784f5a95fc73a
---
# DESIGN: Modern downstream design

## Context

D1 delivers four canonical contracts in two PRs. The owner answered OQ4, OQ5 and OQ11 on 2026-12-03. DESIGN records one concrete pilot profile beside its review evidence. OQ1a/b/c schedule the feature phases. Drafting can proceed alongside REPAIR and PROVE.

## Interface Freeze Gates

- [x] IF-0-DESIGN-1 — Freeze the selected downstream seam, metadata/header/schema/result/cancellation boundaries and route-by-route extension ledger in `specs/mcp-downstream-adapter.md`. Freeze exact-byte resource and origin policy, opaque continuations and the modern task lifecycle in their three contracts.
- [x] IF-0-VC-2 (plan-local) — Bind cross-vendor verdicts to the reviewed contract bytes, ECs and fixture observations. A design verdict qualifies the contract. Runtime and host acceptance require their own later evidence.

## Lane Index & Dependencies

SL-0 — PR A, early Skills ratification
  Depends on: (none)
  Blocks: SL-1
  Parallel-safe: no

SL-1 — PR B, contract documentation and pilot profile
  Depends on: SL-0
  Blocks: (none)
  Parallel-safe: no

Cross-phase admission precedes dispatch. Release SL-0 only after R8 and P2 freeze. Release SL-1 only after SL-0 and full REPAIR/PROVE closeout. The in-phase lane graph cannot establish those external gates.

## Lanes

### SL-0 — PR A, early Skills ratification

- **Scope**: Ratify the content-only Skills contract and release S0.
- **Owned files**: `specs/mcp-skills.md`
- **Interfaces provided**: `early Skills contract`
- **Interfaces consumed**: `R8 resource fidelity (pre-existing)`, `P2 released SDK matrix (pre-existing)`
- **Parallel-safe**: no
- test: Trace clean and digest-changed reads, the intended existing gateway tool call and refused cross-origin operations against R8/P2 evidence.
- impl: Specify the first-party and relay routes below, including the API gap at the SDK floor.
- verify: Bind independent cross-vendor review to the Skills bytes using V_A. Hand the accepted contract to S0 immediately.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command | Complete |
|---|---|---|---|---|---|---|
| SL-0.1 | test | (none) | R8/P2 receipts | (none) | compare read and call controls | [x] |
| SL-0.2 | impl | SL-0.1 | `specs/mcp-skills.md` | (none) | V_A | [x] |
| SL-0.3 | verify | SL-0.2 | Skills contract and PR A receipt | (none) | V_A | [x] |

Write `specs/mcp-skills.md`. Pin the [SEP-2640 Skills binding](https://github.com/modelcontextprotocol/ext-skills/blob/main/specification/beta/skills.mdx) to the exact reviewed revision and reconcile it with P2's released-SDK handler, declaration and discovery matrix. Separate first-party S0's upstream-only, operator-enabled route from S2 policy and S1 relay. Default configuration advertises nothing new. R8 supplies origin-qualified resource routing and byte/metadata fidelity.

Specify static `skills/list`, `skills/get` and exact-byte `resources/read` with `directoryRead` false. Bind approval to the operator definition, canonical origin, URI and resource digests. Include direct reads before get/after restart, reserved namespace only when enabled, canonical mapping, unchanged frontmatter, finite budgets and whole-file refusal on changed, unsafe or unscannable bytes. Bind caches to caller and upstream freshness. Record how unchanged files reach the intended gateway tool with ordinary authorization. Document explicit exclusions and ambiguity refusal. S1's host identity exposes only one immutable downstream origin plus first-party content. Reject cross-origin reads, prompts, calls and management operations even while a skill is active.

After **R8 + P2** freeze, obtain independent cross-vendor ratification of these bytes and hand them to S0. Record absent floor APIs and S0's typed disablement fixture as an implementation gate. No dependency on P3, full DESIGN or MODERN for this handoff. S1/S2 still require MODERN and S0, with S2 policy before S1 exposure.

### SL-1 — PR B, contract documentation and pilot profile

- **Scope**: Select the smaller compatible seam, ratify the three remaining contracts and deliver the pilot profile.
- **Owned files**: `specs/mcp-downstream-adapter.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md`, `.dev-skills/evidence/v14/DESIGN/*/pilot-profile.md`
- **Interfaces provided**: `IF-0-DESIGN-1`, `reviewed pilot profile`
- **Interfaces consumed**: `early Skills contract` from SL-0, `IF-0-REPAIR-1 (pre-existing)`, `IF-0-REPAIR-2 (pre-existing)`, `IF-0-REPAIR-3 (pre-existing)`, `IF-0-REPAIR-4 (pre-existing)`, `IF-0-PROVE-1 (pre-existing)`
- **Parallel-safe**: no
- test: Follow the same malformed peer, timeout/cancellation, output-schema violation and tolerated legacy result through both seams. Record observations, unknowns, authorization and redaction controls using the completed REPAIR receipts, P3 probe evidence, `ClientManager._send_request` (`src/pmcp/client/manager.py:5566`), `GatewayServer._handle_call_tool` (`src/pmcp/server.py:450`), `create_http_app` (`src/pmcp/transport/http.py:479`) and PROVE's tracked `docs/qualification/v14-wire-matrix.json`.
- impl: Write the contracts below. Record the selected pilot inputs in the PR B evidence directory for the feature owners.
- verify: V_B checks the accepted PR A snapshot and PR B bytes. Record cross-vendor objections and their resolutions per EC.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command | Complete |
|---|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | REPAIR/PROVE receipts and fixtures | (none) | compare each seam against observed outcomes | [x] |
| SL-1.2 | impl | SL-1.1 | three contracts and pilot profile | (none) | V_B | [x] |
| SL-1.3 | verify | SL-1.2 | reviewed contracts and separate receipts | (none) | V_B | [x] |

| Contract | Decision and evidence to freeze |
|---|---|
| `specs/mcp-downstream-adapter.md` | Compare extending ClientManager's request path with a bounded SDK-backed adapter for one operator-opted-in HTTP peer. Follow each fixture from dispatch to terminal result and cleanup. Record which code owns discovery, request ID, timeout, cancellation and classification, what legacy behavior each choice preserves, and the reason engineering selected the smaller compatible seam. Preserve missing-discriminator legacy results, per-request authorization, secret/truncation boundaries, and no replay. |
| Same adapter contract | Specify modern `server/discover`, complete per-request metadata (version, identity and route-relevant capabilities), `MCP-Protocol-Version`, `Mcp-Method`, `Mcp-Name` and validated `Mcp-Param` header annotation mirroring. Bound offline dialect-aware schema ingestion with default 2020-12. Specify malformed/unsupported failures, cancellation isolation and coexistence with legacy handshake/stdio. Modern stdio awaits its own probe/cancel coverage. Describe bounded subscriptions as a prerequisite to claiming change propagation, refresh stale data on access and exclude TTL polling. |
| Same adapter contract | Start the enabled extension ledger empty. For each candidate record exact upstream source revision, direction, methods, declaration/consumption, operator gate and unsupported outcome. Unknown revisions stay disabled. Include the unconditional Files threat note covering credential-bearing transfers, egress, executor schema mapping, storage and host/server evidence. Transfer awaits an accepted pinned contract or separately approved experimental pilot and all named controls. Structured output remains a separate design. |
| `specs/mcp-continuations.md` | Pin the [elicitation](https://modelcontextprotocol.io/specification/2026-07-28/client/elicitation) and [multi-round-trip](https://modelcontextprotocol.io/specification/2026-07-28/basic/patterns/mrtr) revisions. Specify one non-credential form on a declared route, verified origin in gateway-authored UX, review/edit/decline/cancel, no answer in model text/audit/logs. Bind an independent, expiring, single-use gateway handle (at least 128 random bits) to principal, origin, method and arguments. Return native `InputRequiredResult` with this handle. Preserve opaque downstream state byte-for-byte including absent versus empty. Reauthorize the continuation, give its request a new ID and reject repeat rounds, expired/reused/foreign handles and undeclared or URL flows. |
| `specs/mcp-tasks.md` | Pin the [2026-07-28 Tasks extension](https://github.com/modelcontextprotocol/ext-tasks/blob/main/specification/2026-07-28/tasks.md). Specify noninteractive T1 request opt-in, tools/call creation, prompt handle return and handle-keyed owner routes, per-operation reauthorization and bounded polling. Separate modern get/update/cancel and terminal result/error from existing legacy tools. Keep independent random handles, downstream IDs and requestor context private. Input-required in T1 yields typed refusal and one cancel. T2 describes separately enabled, single-process owner-only durable state, atomic writes, protected fields, expiry, restart/resume and typed downgrade/unreadable-store behavior. Preserve uncertain work without replay. Authenticated HTTP can resume across gateway restart. Explicit single-owner local stdio bindings die with their gateway process. Only interactive Tasks consume ELICIT. |

#### Pilot profile for the feature owners

Record these 2026-12-03 decisions in PR B's metadata-only `pilot-profile.md`. Use one unverified candidate, the Claude Code 2.1.331 interactive terminal, with a user-scoped entry and manual approvals. The owner may reject this candidate. At qualification, record effective host build, runtime, feature eligibility, flags, permission mode and organization settings. Compare direct-host with gateway controls and record unknowns. Host acceptance belongs to the feature phase.

- **OQ4, authenticated HTTP elicitation.** Use Everything's existing `trigger-elicitation-request` form over HTTP to PMCP with a verified principal. Show verified downstream origin and support review, edit, submit, decline and cancel. Use synthetic non-credential input. Everything summarizes the response, so the gateway emits only a receipt and suppresses the downstream summary before model output, audit and logs. Check a sentinel across all three surfaces and count effects on decline/cancel.
- **OQ5, researcher Tasks.** An interactive researcher collects or cancels a noninteractive job via its T1 gateway handle, then uses native T2 task UI in the candidate interactive session. Record task eligibility and test actual creation, polling, cancellation and terminal delivery. When durable storage is separately enabled, retain post-policy terminal results for up to 24 hours from completion. Cap retrieval at downstream expiry and bound polling for null TTL. Reconcile uncertain work without replay. Test authenticated HTTP restart/resume and process-lifetime local bindings.
- **OQ11, content-only Skills.** Approve static, digest-pinned gateway-aware content that invokes existing gateway tools. Exclude native tool projection. Qualify S0 on a dedicated gateway entry. For relay, expose one operator-bound origin, keep optional native tools disabled, and verify real invocation and digest-change refusal. Record direct typing and host activation separately.

Use a dedicated single-user machine. Bind each PMCP and downstream listener explicitly to `127.0.0.1`, use distinct ephemeral or isolated ports, and authenticate downstream where supported. Verify the effective binds before admitting a pilot. Keep endpoint details in private evidence. For the modern HTTP and elicitation controls use the pinned Everything build below at `/mcp`, with modern and legacy protocol controls. For relay use the pinned demo at its own `/mcp` entry.

**Public OIDC prerequisite for ELICIT and TASKS.** Before either starts, the owner supplies a public HTTPS OIDC issuer, public HTTPS JWKS and a matching token source. PMCP uses `--auth-mode resource-server`. The JWKS validator calls `sanitize_public_auth_url` (`src/pmcp/auth.py:758`) and rejects loopback, private and plain-HTTP JWKS. Verify principal identity using the public issuer while keeping pilot listeners on loopback. Never copy tokens into evidence.

#### Pinned external pilot inputs

| Pilot server | Exact input |
|---|---|
| Everything | `@modelcontextprotocol/server-everything@2.4.0`, npm integrity `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`. Minimum 2.4.0 includes the 2.3.1 fix for GHSA-38j4-j742-j7r3 and idle-session eviction for P1's optional peer control. [Package metadata](https://registry.npmjs.org/@modelcontextprotocol%2fserver-everything/2.4.0) |
| Skills relay | `skills-over-mcp-demo@0.1.0`. Use the exact commit in the roadmap’s OQ11 pinned external relay input and copy it into the pilot profile. |

## Verification

Record `no_doc_delta` for README and CHANGELOG. D1 changes contracts only. Use separate private PR A and PR B run directories under `.dev-skills/evidence/v14/DESIGN/`. Record standard repo-relative `sha256sum` manifests and a metadata-only `Verdict: accepted` receipt only after cross-vendor objections against those bytes resolve. For PR A, keep the accepted Skills file as `skills.snapshot.md` and pin its receipt directory with `.keep` through handoff. If recovery is necessary, regenerate the snapshot from the PR A merge commit and verify against the accepted review digest. A changed contract during S0 needs separate re-ratification before S0 relies on the change. PR B consumes the historical PR A receipt independently of the working copy.

```bash
design_review() (
  set -euo pipefail
  proof=$1
  shift
  test -s "$proof.sha256" && sha256sum "$@" | cmp - "$proof.sha256" || exit 1
  grep -Fxq 'Verdict: accepted' "$proof.review.md"
)
V_A() (
  set -eu
  proof=${1:?PR A receipt directory}
  cmp specs/mcp-skills.md "$proof/skills.snapshot.md" &&
    design_review "$proof/skills" specs/mcp-skills.md
)
V_B() (
  set -eu
  a=${1:?PR A receipt directory} b=${2:?PR B receipt directory}
  test ! "$a" -ef "$b" && test -f "$a/.keep" && test -s "$a/skills.snapshot.md" || exit 1
  digest=$(sha256sum <"$a/skills.snapshot.md") || exit 1
  printf '%s  specs/mcp-skills.md\n' "${digest%% *}" | cmp - "$a/skills.sha256" || exit 1
  test -s "$b/pilot-profile.md" || exit 1
  grep -Fxq 'Verdict: accepted' "$a/skills.review.md" &&
    design_review "$b/final" specs/mcp-downstream-adapter.md \
      specs/mcp-continuations.md specs/mcp-tasks.md "$b/pilot-profile.md" &&
    python3 scripts/check_plan_consistency.py plans/phase-plan-v14-DESIGN.md
)
```

Use repo-relative paths for both arguments and for the profile in the final manifest. PR A runs `V_A "$DESIGN_A"`. The effective `automation.suite_command` is `V_B "$DESIGN_A" "$DESIGN_B"`. The panel reviews content, fixture evidence and pilot-profile fidelity to the recorded decisions. Operational host evidence requires the feature's `host-acceptance.md` and a runner-stamped amendment. Proxy evidence requires a roadmap amendment.

## Execution Notes

At PR A ratification, release S0 after R8/P2. At PR B closeout, hand the adapter to MODERN, continuations to E1 and Tasks to T1, together with the separate pilot profile. E1 and T1 still require MODERN, R3 and the public OIDC prerequisite. ELICIT gates only interactive Tasks.

## Acceptance Criteria

- [x] EC-DESIGN-1 — proven by `V_B` and the reviewed seam comparison in `specs/mcp-downstream-adapter.md`, falsified by a selected seam that replays a timed-out mutation or loses a tolerated legacy result. Path-entered control follows the same fixture from the manager call through result delivery under both designs.
- [x] EC-DESIGN-2 — proven by `V_B` and the adapter wire table, falsified by an accepted header/body mismatch, network schema lookup or cancellation affecting another request. Path-entered control traces a matched HTTP request and a concurrent surviving call through the chosen seam.
- [x] EC-DESIGN-3 — proven by `V_B` and the adapter's cache/state decision, falsified by claiming propagation with no bounded subscription, TTL polling or state surviving a principal mismatch. Path-entered control traces stale access and C5 reauthorization through the design.
- [x] EC-DESIGN-4 — proven by `V_A`, `V_B` and the panel's extension-ledger review, falsified by a route enabled for an unpinned revision, an ungated Files transfer, or a changed Skills manifest accepted. Path-entered controls walk a first-party read, one form round and a noninteractive task through the respective pinned declarations.

## Closeout evidence

The private PR A receipt records an accepted Skills snapshot. S0 consumed that independent handoff (#534). After REPAIR and PROVE closed, SL-1.1 compared both seams against the same observed fixtures. SL-1.2 delivered the three contracts and separate profile in #536. For SL-1.3 the private PR B receipt retains review rounds 1–3, the final `Verdict: accepted` and V_B exit 0 at head `0fed90bc9403cf63b75982fa49556b8cee51c4a6`. The two independent reviewers approved round three at `f0b9613`. The executive applied only their P2 wording and nits at `0fed90b`, changing one line of continuations and seven of Tasks. The adapter bytes were identical at both heads. V_B bound the historical Skills snapshot, three final contracts and profile to the accepted manifests.

The adapter comparison settles EC-DESIGN-1. Its wire, bounds and cancellation rules settle EC-DESIGN-2. Its principal-bound cache and deferred subscription rules settle EC-DESIGN-3. The revision ledger, Files threat note and four reviewed contracts settle EC-DESIGN-4. Runtime qualification remains open.

D1 handed the accepted adapter contract to MODERN, continuations to E1, Tasks to T1 and the private pilot profile to the feature owners. The owner may reject the unverified host candidate and still owes a public HTTPS OIDC issuer, public HTTPS JWKS and matching token source before ELICIT or TASKS starts.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surfaces: `specs/mcp-skills.md`, `specs/mcp-downstream-adapter.md`, `specs/mcp-continuations.md`, `specs/mcp-tasks.md`
- evidence paths: `.dev-skills/evidence/v14/DESIGN/`
- redaction posture: `metadata_only`
- downstream handling: feature owners inherit the ratified contracts

Missing or malformed review evidence yields non-human `contract_bug`. Implementation and release remain subject to their own authority.
