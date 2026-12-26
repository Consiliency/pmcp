---
phase_loop_plan_version: 1
phase: ELICIT
acceptance_criteria_count: 3
task_summary: Plan gated E1 custody and E2 native one-round HTTP form delivery with receipt-only outcomes.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ed74b0e81b694c843ed0a4fe469f7b9e626f8b3b2f6ec04d53e784f5a95fc73a
---
# ELICIT: Principal-bound form continuations

## Context and external admission gates

**Planning only. No implementation lane may start until the owner supplies the public HTTPS OIDC issuer, publicly reachable HTTPS JWKS and matching token source, and the coordinator records acceptance of that external gate.** This includes opt-in/config code, SDK API experiments and fixture implementation, not only the live pilot. Drafting/reviewing this plan and the docs-only SL-0 contract-amendment packet are permitted before the OIDC gate; no source, fixtures or SDK experiments belong in that exception. Never substitute loopback/private/plain-HTTP JWKS or weaken `sanitize_public_auth_url`. No tokens or private endpoint values belong in this plan, git, logs or receipts.

Consume REPAIR R3/C5 and the frozen IF-0-MODERN-1 implementation interfaces from the [adapter contract](../specs/mcp-downstream-adapter.md#m3-interface-freeze-and-evidence-boundary), merged through #556. MODERN's implementation freeze is complete; EC-MODERN-3 still awaits the owner's actual endpoint receipt. That distinction authorizes planning, not external endpoint qualification or feature enablement. Record the accepted MODERN endpoint receipt before claiming this phase's pilot qualification. Unstarted SKILLS does not gate this phase. Shared file admission remains serialized with any active Skills writer in roadmap order.

The owner-supplied identity gate is external, not a code defect or an invitation to provision identity infrastructure. Its private receipt records issuer/JWKS validation outcome, token-source availability, verified C5 identity and scope behavior, exact builds and date without bearer values. Owner approval of a host candidate does not establish technical native API/UI support. If any gate is absent, record `external_gate_pending` and stop before implementation; do not silently replace it with mocks. Once admitted, automated tests use synthetic C5 principals and in-process loopback/fixture peers only; they do not call that public issuer or any real provider.

The private DESIGN pilot profile (accepted PR B, SHA-256 `e020310fba4c00279ecb96a845afa4e90b254185fda8fe298e2d0a88d80d629c`; verify the full accepted manifest at handoff) selects the unverified Claude Code 2.1.331 interactive terminal, user-scoped entry and manual approvals. The owner may reject it; do not choose a substitute silently or infer headless/Agent SDK/cloud support. Use [DESIGN's public pins and profile summary](phase-plan-v14-DESIGN.md#pilot-profile-for-the-feature-owners), keeping actual owner observations private. Everything candidate: `@modelcontextprotocol/server-everything@2.4.0`, integrity `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`, `/mcp`. No installation or endpoint run is authorized by this document.

OQ4 selects authenticated HTTP with a verified principal, verified origin, review/edit/submit/decline/cancel and receipt-only output. The [continuation contract](../specs/mcp-continuations.md) is pinned at SHA-256 `9d3ac2a175a122784d7d0eeaf19cc02f5973e1ff13e18518604a74b6b2e30f82`. Pin core `2026-07-28` at `a9a45238191648195b4ebff61afe88d9dfdc0a8b`; elicitation/MRTR are core capabilities, not an invented extension. Do not expand into URL elicitation, general server requests, sampling/roots, multi-round forms, durable standalone continuations or modern downstream stdio.

**SL-0 review status:** Stage-order amendment drafted and contract digest refreshed; panel ratification/merge and SL-0.3 acceptance remain pending. No implementation gate is marked complete. (Status 2026-12-26: the amendment merged in Consiliency/pmcp#559 on 2026-12-04; ratification and SL-0.3 acceptance are not recorded in this repository. The contract digest above was refreshed again for a status line in the contract.)

## Interface Freeze Gates

- [ ] IF-0-ELICIT-1 — Before E1 implementation, freeze the operator workflow definition and immutable continuation record; before E2 integration freeze native admission, private peer-key mapping, serialized result/receipt and error seam on both SDK legs. A frozen design is not an enabled runtime capability.
- [ ] IF-E-STATE — E1 owns bounded memory records with handle, C5 tuple, immutable definition/origin, original method/typed arguments, revision, authorization generation, peer input key, state-presence bit/exact state, schema digest, monotonic admission/expiry, single-use state and cleanup custody. No values in repr/log/audit; answers only transient. Interface operations must distinguish authorize/inspect, atomic consume and retire; no await between consumption and dispatch ownership transfer. Freeze names/signatures before shared edits, not a second task store.
- [ ] IF-E-NATIVE — E2 owns the upstream native SDK bridge. E1 sees the bounded unsanitized interaction before generic success conversion/redaction; E2 emits only a gateway-authored native form and gateway handle. Missing native SDK facilities disable just this route while ordinary calls remain usable. Reuse MODERN's owned child-task exchange, per-request metadata/header budgets, private partitions and bounded retained cleanup. Do not reintroduce caller-task transport contexts or force-cancel graceful retirement.
- [ ] IF-0-VC-2 — Every literal ID below is contracted, collected and executed through production paths on both SDK legs; H-E remains independent owner evidence. Land the SL-0 canonical amendment before implementing the ratified audit-first collision mapping.

## Lane Index & Dependencies

SL-0 — Pre-OIDC contract amendment (docs only)
  Depends on: (none)
  Blocks: SL-1
  Parallel-safe: no

SL-1 — E1 operation binding and memory custody
  Depends on: SL-0
  Blocks: SL-2, SL-3
  Parallel-safe: no

SL-2 — E2 native HTTP form and receipt boundary
  Depends on: SL-1
  Blocks: SL-3
  Parallel-safe: no

SL-3 — Evidence and owner qualification closeout
  Depends on: SL-1, SL-2
  Blocks: (none)
  Parallel-safe: no

All implementation lanes are externally gated above; only docs-only SL-0 may precede that gate. Use one writer for manager/result_guard/server/handlers, config/types/env/CLI and guard inventories. E1a freezes operator-only policy/records and bounded admission; E1b integrates consumption and cancellation; E2a qualifies actual SDK native APIs and serializes forms; E2b integrates receipts, all HTTP collision tests and legacy regressions. Each is a coherent default-off PR with its own tests and documentation; no packet enables a partial route. Acquire the shared source and documentation slots before each packet, release afterward. TASKS T1 does not consume E1; only interactive T2 consumes the completed E1/E2 gate.

## Lanes

### SL-0 — Pre-OIDC contract amendment (docs only)

- **Scope**: Contract owner prepares the adapter-aligned stage-table amendment; coordinator and panel ratify it in a separate docs-only PR before runtime work. This packet may run before the external OIDC gate.
- **Owned files**: `specs/mcp-continuations.md`, `plans/phase-plan-v14-ELICIT.md`; no source or tests.
- **Interfaces consumed**: Frozen IF-0-MODERN-1 stage order and the accepted review ruling.
- **Interfaces provided**: Ratified audit-first feature contract and refreshed contract digest; implementation remains externally gated.
- test: Review every stage-row collision against the named inventory; no runtime test execution is authorized here.
- impl: Amend the canonical stage table and associated prose to auth → scoped-audit/scan availability → route → policy → store readiness where applicable → lookup/ownership → feature checks. Feature unavailable wins audit-policy/audit-route collisions without effects; static uninstalled methods retain -32601. Policy checks needing owner equality occur only after private ownership validation; foreign callers cannot revoke records. SL-0 now supplies the canonical stage amendment for panel review; implementation and fixture work remain gated.
- verify: Panel approval, `python3 scripts/check_plan_consistency.py plans/phase-plan-v14-*.md`, `git diff --check`; re-pin the amended contract digest in its phase plan.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | contract/plan row review | (none) | docs consistency and collision review |
| SL-0.2 | impl | SL-0.1 | lane-owned canonical contract and plan | (none) | panel ratification |
| SL-0.3 | verify | SL-0.2 | amendment receipt and refreshed digest | (none) | consistency checker, diff check |

### SL-1 — E1 operation binding and memory custody

- **Scope**: Implement per-origin approved workflow, bounded round-one admission and single-use memory custody behind a disabled route.
- **Owned files**: `src/pmcp/client/continuations.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`, `tests/test_mcp_continuations.py`
- **Interfaces consumed**: SL-0.3 ratified contract, REPAIR C5, IF-0-MODERN-1 and accepted external identity gate (pre-existing)
- **Interfaces provided**: E1 operation binding and memory custody receipt and frozen handoff.
- test: Write every assigned parameter ID below before its implementation. Demonstrate the intended failure through the real production entry; for a strengthened control record the failing falsifier separately from its passing sibling. Do not count a missing module/fixture/setup error as a behavioral failure.
- impl: Use loader and gateway refresh for effective definitions, registered operations for dispatch and real adapter streams for cancellation. Unknown/project/manifest opt-ins cannot grant authority. Establish raw admission before result guards can rewrite state or expose a peer message; reserve memory before allocation, then publish atomically.
- verify: V0 on both SDK legs, then the standing guards and required installed-wheel checks. Record actual selected/collected/executed IDs, counts, dispatches, state transitions and byte limits. Missing or skipped required IDs block handoff.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | lane test files | `test_elicit_gate` `test_elicit_refusal_order` `test_elicit_form` `test_elicit_state` `test_elicit_lifecycle` `test_elicit_limits` `test_elicit_production_limits` | V0 |
| SL-1.2 | impl | SL-1.1 | lane-owned production files and guard inventories | (none) | V0 |
| SL-1.3 | verify | SL-1.2 | packet receipt, README/help, CHANGELOG | (none) | V0 and guards |

### SL-2 — E2 native HTTP form and receipt boundary

- **Scope**: Integrate E1 into actual modern HTTP handlers and native SDK output; qualify without text wrapping.
- **Owned files**: `src/pmcp/interaction.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/transport/http.py`, `src/pmcp/sdk_rejections.py`, `tests/test_mcp_elicitation.py`, `scripts/wheel_security_checks.py`
- **Interfaces consumed**: SL-1.3
- **Interfaces provided**: E2 native HTTP form and receipt boundary receipt and frozen handoff.
- test: Write every assigned parameter ID below before its implementation. Demonstrate the intended failure through the real production entry; for a strengthened control record the failing falsifier separately from its passing sibling. Do not count a missing module/fixture/setup error as a behavioral failure.
- impl: Preserve ordinary HTTP lifetime/authentication handling and legacy URL elicitation. Bind gateway-authored approved labels to operator provenance, suppress terminal peer content before all output/audit/logging. Extend installed-wheel smoke selectors using the existing jobs; workflow edits require the established release-change approval.
- verify: V1 on both SDK legs, then the standing guards and required installed-wheel checks. Record actual selected/collected/executed IDs, counts, dispatches, state transitions and byte limits. Missing or skipped required IDs block handoff.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | SL-1.3 | lane test files | `test_elicit_native` | V1 |
| SL-2.2 | impl | SL-2.1 | lane-owned production files and guard inventories | (none) | V1 |
| SL-2.3 | verify | SL-2.2 | packet receipt, README/help, CHANGELOG | (none) | V1 and guards |

### SL-3 — Evidence and owner qualification closeout

- **Owned files**: `plans/phase-plan-v14-ELICIT.md`, `specs/mcp-continuations.md`, `README.md`, `CHANGELOG.md`; metadata-only receipt and mechanical inventory comparer delivered with its tests after gate admission. Also owns `scripts/elicit_closeout.py`, `tests/test_mcp_elicit_closeout.py`.
- **Interfaces consumed**: SL-1 custody and SL-2 native delivery receipts.
- **Interfaces provided**: IF-0-ELICIT-1 qualified handoff for interactive TASKS only after H-E.
- test: Reconcile every inventory ID and negative comparer control; verify red/green evidence is source-bound and no host observation inferred from fixtures.
- impl: Return defects to the owning packet, record owner receipt verdict and canonical deltas; preserve unknowns and default-off state.
- verify: V0, V1, G on both SDKs, installed wheels, C, booked P and private H-E; no silent deferral of required cases.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-3.1 | test | SL-1.3, SL-2.3 | receipts and inventory | `test_elicit_closeout` | V2C, C and JUnit comparison |
| SL-3.2 | impl | SL-3.1 | metadata verdict and canonical closeout | (none) | H-E review |
| SL-3.3 | verify | SL-3.2 | complete phase | (none) | V0 V1 G V2C C P H-E |

## Bounds and stage mapping

All continuation reasons use `-31002`, fixed `Continuation refused`, only `data.reason`; the nine-reason enum is closed. Authentication remains HTTP 401, absent methods -32601, structural params -32602 and unexpected internals -32603. Runtime peer errors follow MODERN's signed-32-bit/non-reserved safe-code rule, with no peer message/data. Auth precedes scoped-audit/scan availability, then route qualification, policy and private lookup/ownership; ownership is privately established before any owner-specific revocation. Foreign/unknown responses are indistinguishable. Pre-consume response failures preserve pending state until original expiry; owner policy/origin/definition change revokes it. Post-consume errors never restore it. Raw byte/count limits win over decoding/malformed diagnostics at round-one and response boundaries. The refusal family below covers every row of the contract's ordered table, including state fate and collision pairs.

| Bound | Exact default | `test_elicit_limits` ID (production repeat when size/count) |
|---|---|---|
| Rounds / input requests | 1 / 1 | rounds / input_requests |
| Fields / total enum alternatives | 32 / 128 | fields / enum_alternatives |
| Message / schema / response UTF-8 bytes | 4096 / 16 KiB / 16 KiB | message_bytes / schema_bytes / response_bytes |
| Opaque state / original arguments | 64 KiB each | state_bytes / arguments_bytes |
| JSON depth / protected record | 16 / 192 KiB | depth / record_bytes |
| Records per principal / gateway | 32 / 256 | principal_records / global_records |
| Aggregate memory | 16 MiB | global_bytes |
| Interaction expiry | 10 minutes from initial admission, capped by earlier downstream expiry | expiry / downstream_expiry |
| Stronger adapter/policy bound; local cleanup | Smaller bound wins; bounded on-access and sweep, no downstream TTL poll | stricter_limits / sweep |

At and one-over means UTF-8/encoded byte counts rather than character length, and actual object/type depth before parsing/allocation. Tombstones and retained cleanup count toward quotas; never evict active custody. Expiry does not extend on access. One-round actions and fixed one-input limits have normal-size tests; production repetitions of large limits are slow and designated-host only.

## Required parameter inventory and failing-first oracles

Every family below is a required parameterized test with literal IDs. A cell listing several IDs requires one collected case per ID; all pass on both SDK legs. Except for the closeout family (which enters its real verifier CLI), each case pairs a successful sibling with its refusal/falsifier through the same production entry, asserts exact code/reason and retained/consumed/revoked state, counts peer effects and scans all exposed surfaces for synthetic sentinels. No direct helper-only test substitutes for routing, audit, wire serialization or restart custody. Unit seams may reduce limits or inject clocks/IO faults; they may not stub the decision being proved. Constructor-default repetitions are separately marked slow.

| Family / module | Required parameter IDs |
|---|---|
| `tests/test_mcp_continuations.py::test_elicit_gate` | default_off project manifest peer shadowed unknown_revision verified rotation missing_principal shared_secret unauthenticated local_unqualified local_owner_restart allowlist capability implicit_form_empty no_union missing_form undeclared_result |
| `tests/test_mcp_continuations.py::test_elicit_refusal_order` | auth_missing auth_invalid disabled legacy_upstream missing_native_api host_unqualified scope_lost definition_changed origin_changed policy_changed audit_unavailable scan_unavailable unknown foreign missing expired reused method_changed arguments_changed types_changed budget_before_decode budget_before_count extra_key missing_key wrong_key malformed_action invalid_schema malformed_envelope null_state nonstring_state forbidden_method credential url unapproved_schema exposed_secret second_round post_send_timeout post_send_disconnect route_before_lookup owner_before_details foreign_cannot_revoke handle_before_response audit_policy_collision audit_route_collision method_absent invalid_params internal peer_error reserved_peer_code |
| `tests/test_mcp_continuations.py::test_elicit_form` | approved_flat primitives enum multi_select nested executable password api_key token payment credential_disguise one_request multiple_requests state_only sampling roots url_link mode_omitted mode_form metadata_recursive files_recursive secret_message secret_schema secret_default secret_key incomplete_scan approved_origin origin_spoof labels_spoof instruction_spoof |
| `tests/test_mcp_continuations.py::test_elicit_state` | random_handle random_input_key independent_state atomic_publish state_absent state_empty state_unicode state_exact principal origin method arguments revision generation schema_digest two_submissions consume_before_send failed_send consumed_tombstone preconsume_retry foreign_no_burn rotation scope_recheck delivery_reauthorize memory_only restart_dead no_t2_persistence_leak |
| `tests/test_mcp_continuations.py::test_elicit_lifecycle` | new_rpc_id original_operation fresh_metadata mapped_key no_gateway_handle_downstream accept decline cancel decline_content cancel_content abandon expiry interrupt_before_response cancel_before_consume cancel_after_consume held_close surviving_b late_response lost_receipt no_replay initial_deadline continuation_deadline no_human_wait terminal_complete terminal_tool_error terminal_protocol_error receipt_suppression answer_model answer_log answer_audit answer_trace state_log principal_log low_entropy_hash |
| `tests/test_mcp_continuations.py::test_elicit_limits` | rounds input_requests fields enum_alternatives message_bytes schema_bytes response_bytes state_bytes arguments_bytes depth record_bytes principal_records global_records global_bytes expiry downstream_expiry stricter_limits sweep no_active_eviction tombstone_quota expiry_no_access_extension |
| `tests/test_mcp_elicitation.py::test_elicit_native` | tools_call resources_read prompts_get workflow_allowlist native_result gateway_request_state fresh_gateway_key no_json_text floor candidate missing_result_api missing_registration missing_serialization form_declaration per_request legacy_session_ineligible http_principal_bridge receipt_wire auth_scope_failure audit_failure legacy_url_32042 legacy_auth_connect legacy_20251125 legacy_20250618 legacy_20250326 legacy_20241105 |
| `tests/test_mcp_continuations.py::test_elicit_production_limits` | fields enum_alternatives message_bytes schema_bytes response_bytes state_bytes arguments_bytes depth record_bytes principal_records global_records global_bytes |
| `tests/test_mcp_elicit_closeout.py::test_elicit_closeout` | complete missing_id skipped_id failed_id mixed_head mixed_sdk missing_slow missing_wheel_receipt |

### Oracle details

**test_elicit_gate** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| default_off project manifest peer shadowed unknown_revision | No declaration, handle, allocation or disk write without the effective operator workflow binding; project shadowing revokes it. |
| verified rotation missing_principal shared_secret unauthenticated local_unqualified local_owner_restart | Verified C5 tuple only; rotation retains identity; shared/absent identities cannot own records; separately qualified local owner is random and process-lifetime only. |
| allowlist capability implicit_form_empty no_union | Exact operator tool/origin and per-request form declaration (including implicit empty elicitation object); do not union previous callers, sampling, roots or URL consumption. |
| missing_form undeclared_result | Absent current form consumption prevents declaration and independently refuses an unsolicited input-required result. |

**test_elicit_refusal_order** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| auth_missing auth_invalid | Authentication precedes lookup: fixed HTTP 401; no continuation error or record mutation. |
| disabled legacy_upstream missing_native_api host_unqualified | After auth and availability: -31002 unqualified_route, no lookup or mutation; ordinary calls remain usable. |
| scope_lost definition_changed origin_changed policy_changed | After availability and route, with private owner equality: owner access_denied, permanent owner revocation; privately establish equality first. |
| audit_unavailable scan_unavailable | Immediately after auth: unavailable, no lookup/revocation/allocation/consumption; no partial scan or success if audit fails. |
| unknown foreign missing expired reused | Stage 3: invalid_handle; indistinguishable foreign/unknown, foreign untouched, expired retired, consumed retained. |
| method_changed arguments_changed types_changed | Stage 3: invalid_handle, pending remains usable; compare JSON types without coercion. |
| budget_before_decode budget_before_count | Stage 4a: budget_exceeded before malformed response/schema diagnostics, no allocation/consumption. |
| extra_key missing_key wrong_key malformed_action invalid_schema | Stage 4b: invalid_response; pending unchanged, successful resubmission before original expiry. |
| malformed_envelope null_state nonstring_state forbidden_method credential url unapproved_schema exposed_secret | Stage 4b initial: unsupported_interaction; no record or upstream native result. |
| second_round | Stage 5: repeat_round, consumed; no replacement handle or third dispatch. |
| post_send_timeout post_send_disconnect | Stage 5: uncertain, consumed and cleanup retained; never replay. |
| route_before_lookup owner_before_details foreign_cannot_revoke handle_before_response audit_policy_collision audit_route_collision | Ratified collisions: audit_policy_collision and audit_route_collision return -31002 unavailable with no mutation, even for a denied route/policy; route precedes lookup and private equality precedes owner details. Canonicalize in SL-0 before implementation. |
| method_absent invalid_params internal peer_error reserved_peer_code | Base mappings: uninstalled method -32601, invalid params -32602, internal -32603; valid peer code/fixed diagnostics, reserved/invalid code follows MODERN malformed_peer. |

**test_elicit_form** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| approved_flat primitives enum multi_select | Only approved flat primitive and bounded enum/multi-select schema; exact approved digest/labels. |
| nested executable password api_key token payment credential_disguise | Reject forbidden shapes and credential allowlist violations; semantic disguise is not claimed detectable. |
| one_request multiple_requests state_only sampling roots url_link mode_omitted mode_form | Exactly one form elicitation/create request; explicit/omitted form mode per pin; no general server-request relay. |
| metadata_recursive files_recursive secret_message secret_schema secret_default secret_key incomplete_scan | Bound and screen every peer object/key/default/message before stripping all peer metadata; reject registered secret/incomplete scan, never display even benign peer message. |
| approved_origin origin_spoof labels_spoof instruction_spoof | Only gateway-authored operator-approved message/title/labels and verified binding origin reach native output; host UI proof remains H-E. |

**test_elicit_state** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| random_handle random_input_key independent_state atomic_publish | 256-bit independent CSPRNG, unpadded base64url; handle is not ID/hash/encryption of state; install record before publish and private peer-key map. |
| state_absent state_empty state_unicode state_exact | Preserve presence bit and exact opaque string bytes, never normalize/parse/redact; absent omitted downstream, empty transmitted. |
| principal origin method arguments revision generation schema_digest | Bind immutable operation, verified tuple, negotiated revision, authorization generation, approved schema and cleanup/expiry fields. |
| two_submissions consume_before_send failed_send consumed_tombstone | Atomic pending-to-consumed precedes dispatch; one send under race; every post-consume outcome leaves tombstone until expiry. |
| preconsume_retry foreign_no_burn rotation scope_recheck delivery_reauthorize | Bad preconsume input does not burn valid record; foreign cannot revoke; current authorization at dispatch and final delivery. |
| memory_only restart_dead no_t2_persistence_leak | Standalone E1 never persists even when task persistence is enabled; restart kills handles. |

**test_elicit_lifecycle** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| new_rpc_id original_operation fresh_metadata mapped_key no_gateway_handle_downstream | Rebuild authorized continuation once with fresh metadata/ID, original method/arguments and mapped peer input key. |
| accept decline cancel decline_content cancel_content | Accept validates native content; decline/cancel have none, consume and send at most one exact action; zero protected effects on decline/cancel. |
| abandon expiry interrupt_before_response | No synthetic continuation on abandonment/expiry/interruption without response; retire and retain uncertainty. |
| cancel_before_consume cancel_after_consume held_close surviving_b late_response | Cancel only A, retain consumed cleanup custody, discard late result, B completes; no legacy notifications or invented cancel endpoint. |
| lost_receipt no_replay initial_deadline continuation_deadline no_human_wait | Repeated consumed handle refuses; initial and continuation R1 deadlines independent; no HTTP request held for thinking time. |
| terminal_complete terminal_tool_error terminal_protocol_error receipt_suppression | Only fixed action receipt; isError true stays failed; valid protocol error retains safe code, never success or peer text. |
| answer_model answer_log answer_audit answer_trace state_log principal_log low_entropy_hash | Sentinels absent from model output, serialization, DEBUG, scoped audit, tracing and error summaries; answers transient only, no hashes as telemetry. |

**test_elicit_limits** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| rounds input_requests fields enum_alternatives message_bytes schema_bytes response_bytes state_bytes arguments_bytes depth record_bytes principal_records global_records global_bytes expiry downstream_expiry stricter_limits sweep | At-boundary and one-over pairs for every bound in the bound table; clocks controlled, no sleeps or large local allocations. |
| no_active_eviction tombstone_quota expiry_no_access_extension | Non-slow reduced-limit production tests: admission refuses without evicting active records; consumed tombstones and held cleanup retain quota until eligible retirement; repeated access cannot extend initial expiry. |

**test_elicit_native** (`tests/test_mcp_elicitation.py`)

| Parameter IDs | Required paired observation |
|---|---|
| tools_call resources_read prompts_get workflow_allowlist | Actual registered upstream handlers serialize native InputRequiredResult on the three eligible methods; initial pilot only allowlisted tool, other workflows stay disabled. |
| native_result gateway_request_state fresh_gateway_key no_json_text | SDK result path, not JSON in text; upstream requestState always gateway handle, mapped input key independent. |
| floor candidate missing_result_api missing_registration missing_serialization | Installed floor/candidate qualification removes each necessary API in turn; fixed disabled status, no declaration, ordinary call succeeds. |
| form_declaration per_request legacy_session_ineligible | Consume current request form support only, legacy session-level declarations never qualify native route. |
| http_principal_bridge receipt_wire auth_scope_failure audit_failure | Enter authenticated HTTP SDK bridge, policy and actual serialized error/receipt; fail before effects when scoped audit unavailable. |
| legacy_url_32042 legacy_auth_connect legacy_20251125 legacy_20250618 legacy_20250326 legacy_20241105 | Existing auth.py URL elicitation, gateway.auth_connect and four negotiated legacy ordinary calls remain unchanged. |

**test_elicit_production_limits** (`tests/test_mcp_continuations.py`)

| Parameter IDs | Required paired observation |
|---|---|
| fields enum_alternatives message_bytes schema_bytes response_bytes state_bytes arguments_bytes depth record_bytes principal_records global_records global_bytes | Slow production-limit at/one-over repeats on designated host only, through production admission and custody; include consumed tombstones and pending cleanup. |

**test_elicit_closeout** (`tests/test_mcp_elicit_closeout.py`)

| Parameter IDs | Required paired observation |
|---|---|
| complete missing_id skipped_id failed_id mixed_head mixed_sdk missing_slow missing_wheel_receipt | Enter the actual scripts/elicit_closeout.py CLI with source-bound collection/JUnit/installed-location receipts. Complete passes; remove a required ID, supply a skipped/failed occurrence, mix heads/SDKs or omit production/wheel evidence and require a nonzero exit with the exact missing/invalid row. No endpoint/UI acceptance can be synthesized by this checker. |

## Verification

These are **future execution commands**, not evidence that any test exists or passed. This planning PR runs only the consistency checker and documentation checks. After the external gate and packet freeze, record one declared serial sequence: per-packet failing-first then green on SDK 2.2.0, then SDK 2.3.0; each implementation change runs the full standing guard files on both legs. Installed-wheel jobs must prove imports outside the checkout and actual registered/serialized native APIs at the floor and candidate; absent facilities disable only the new route. No network installs or shared-environment changes. The prepared candidate overlay, if used for source tests, is local and first in PYTHONPATH; it is not installed-wheel evidence.

Follow [verification-template.md](verification-template.md), AGENTS.md and CONTRIBUTING.md. Check available memory, pressure, load and effective cgroup limits before every run. Narrow serial affected files only on shared development compute; no full suite, workflow/shell-parser guard, differential, mutation, scaling, actual multi-process crash battery or production-size run there. Those require a coordinator-booked designated host with exclusive project admission, an explicit memory cap based on measured footprint, no unbounded workers, and retained job handle/log/completion status. Agents may not use a private host without that booking. No real peer, manifest refresher or GatewayServer.initialize spawning providers. Unexpected hang/kill is failed or unverified evidence, never an automatic retry loop.

Set absolute prepared `PMCP_PHASE_PYTHON`, expected `PMCP_PHASE_SDK`, private durable `PMCP_PHASE_EVIDENCE`, and a receipt path `PMCP_PHASE_GATE_RECEIPT` **only after coordinator admission**. The existence check below is a run interlock, not proof that a self-created receipt authorizes work. Choose one SDK at a time; clear any inherited PYTHONPATH or set `PMCP_PHASE_PYTHONPATH` explicitly to the reviewed source/overlay locations. Installed-wheel runs must omit source-tree paths and independently assert the installed location.

```bash
elicit_test() (
  set -eu
  umask 077
  test -s "${PMCP_PHASE_GATE_RECEIPT:?accepted owner/coordinator gate receipt}"
  phase_py=${PMCP_PHASE_PYTHON:?absolute prepared interpreter}
  phase_evidence=${PMCP_PHASE_EVIDENCE:?private durable evidence root}
  mkdir -p "$phase_evidence"
  phase_run=$(mktemp -d "$phase_evidence/$1.XXXXXXXX")
  shift
  phase_home=$(mktemp -d)
  trap 'phase_exit=$?; printf "%s\n" "$phase_exit" > "$phase_run/status"; rm -rf -- "$phase_home"' EXIT
  mkdir -p "$phase_home/config" "$phase_home/cache" "$phase_home/data" "$phase_home/state"
  phase_env=(env -i "PATH=$PATH" "HOME=$phase_home" "TMPDIR=${TMPDIR:-/tmp}"
    "XDG_CONFIG_HOME=$phase_home/config" "XDG_CACHE_HOME=$phase_home/cache"
    "XDG_DATA_HOME=$phase_home/data" "XDG_STATE_HOME=$phase_home/state"
    "PYTHONPATH=${PMCP_PHASE_PYTHONPATH:-}" PYTHONNOUSERSITE=1 PYTEST_ADDOPTS=)
  git rev-parse HEAD > "$phase_run/head"
  printf '%s\n' "$@" > "$phase_run/selectors"
  "${phase_env[@]}" "$phase_py" -c 'import json, sys, pmcp; from importlib.metadata import version; assert version("mcp") == sys.argv[1]; print(json.dumps({"python":sys.version, "package":pmcp.__file__, "sdk":version("mcp")}))' \
    "${PMCP_PHASE_SDK:?expected SDK release}" > "$phase_run/version.log" 2>&1
  "${phase_env[@]}" "$phase_py" scripts/pytest_temp.py -- "$@" -q -n 0 --timeout="${PMCP_PHASE_TEST_TIMEOUT:-45}" \
    --junitxml="$phase_run/results.xml" > "$phase_run/pytest.log" 2>&1 && phase_rc=0 || phase_rc=$?
  printf '%s\n' "$phase_rc" > "$phase_run/status"
  exit "$phase_rc"
)
V0() { elicit_test e1 tests/test_mcp_continuations.py -m "not slow"; }
V1() { elicit_test e2 tests/test_mcp_elicitation.py -m "not slow"; }
phase_guards=(
  tests/test_exception_text_sinks.py tests/test_file_content_echo.py
  tests/test_parse_error_echo.py tests/test_argument_error_echo.py
  tests/test_downstream_frame_echo.py tests/test_env_leak_229.py
  tests/test_spawn_env_sites.py tests/test_store_reader_inventory.py
  tests/test_credential_predicate_guard.py tests/test_credential_roots.py
  tests/test_task_units.py tests/test_cancel_teardown.py tests/test_task_tracking_cap.py
  tests/test_catalog_overlay_discovery.py tests/test_auth_operator_messages.py
  tests/test_scoped_advisor_audit.py tests/test_mcp_principal.py
  tests/test_mcp_modern_adapter.py tests/test_mcp_modern_config.py
  tests/test_mcp_modern_probe.py tests/test_transport_http.py
)
G() { elicit_test guards "${phase_guards[@]}" -m "not slow"; }
V2C() { elicit_test inventory tests/test_mcp_elicit_closeout.py -m "not slow"; }
C() { elicit_test collection tests/test_mcp_elicit_closeout.py tests/test_mcp_continuations.py tests/test_mcp_elicitation.py --collect-only -m ""; }
P() { PMCP_PHASE_TEST_TIMEOUT=700 elicit_test production tests/test_mcp_continuations.py tests/test_mcp_elicitation.py "${phase_guards[@]}" -m slow; } # designated-host booking only; 700 s/test
```

No fixed `--basetemp`; evidence stays outside scratch. `--keep-temp` is opt-in before the run and requires owner/purpose/retention deadline and later owned-path cleanup. The EXIT trap records version-probe failures as well as pytest failures, and env -i preserves the selected TMPDIR. Preserve runner exit status and scratch-retention diagnostics; never pipe away failures. Use per-test timeouts and a host-approved bounded outer process supervisor. P uses an explicit 700-second per-test timeout under the booked host supervisor and memory cap; normal tests retain 45 seconds. G includes the frozen MODERN regression files with slow rows excluded; P executes those slow rows too. No lane may change IF-0-MODERN-1 behavior without a reviewed contract amendment. The exact production run includes all slow IDs, not a `-k` omission. Each implementation packet also owns the affected existing guard inventories named by G, plus README/help/CHANGELOG in the shared documentation slot. Source changes update those inventories, run ruff lint/format and single-file mypy, and add README/help/CHANGELOG migration entries in the serialized documentation slot. Persistence additionally needs security documentation. No behavior changelog is needed for this planning-only PR.

**Closeout collection/JUnit gate.** C collects every module with `-m ""` so slow IDs cannot silently disappear. For each literal family row above, expand `module::family[id]`; require the complete expected set in collection output, and exactly a passing, non-skipped JUnit outcome for each required ID from that SDK and source tree. Extract JUnit module/classname plus case name and reject failure/error/skipped even if another occurrence passed. Validate SDK/head/import-location receipts before combining packet files; do not combine different SDKs or source heads, or include intentional red runs as green evidence. Compare both generated per-ID tables, record every mapped/deferred row explicitly and fail on missing or unexecuted required cases. Production rows remain slow-pending until P executes on the booked host; collection alone cannot close them. Native UI/pilot rows cannot be marked done by JUnit. Implement the mechanical comparer `scripts/elicit_closeout.py` as part of the closeout packet, with the `test_elicit_closeout` falsifiers; run `check_plan_consistency` first and require zero blocking and zero unproven families.

The closeout writer implements and qualifies this exact verifier CLI, then runs `V2C` before the inventory comparison. Supply only explicitly selected green run directories for this SDK/tree; the evidence root may also contain red runs, so never glob it blindly. The comparer checks every run's `head`, JSON `version.log`, selectors, exit status, collection and JUnit, plus installed-wheel import-location receipts. A passed-but-skipped or absent required parameter is a failure; packet logs cannot substitute for JUnit.

```bash
"$PMCP_PHASE_PYTHON" scripts/elicit_closeout.py \
  --plan plans/phase-plan-v14-ELICIT.md \
  --sdk "$PMCP_PHASE_SDK" --head "$(git rev-parse HEAD)" \
  --collection-run "${PMCP_PHASE_COLLECTION_RUN:?C receipt directory}" \
  --green-runs "${PMCP_PHASE_GREEN_MANIFEST:?explicit manifest of green run directories}" \
  --wheel-receipts "${PMCP_PHASE_WHEEL_MANIFEST:?installed-wheel receipt manifest}" \
  --require-slow --output "$PMCP_PHASE_EVIDENCE/inventory-$PMCP_PHASE_SDK.json"
```

## H-E — owner-only private OQ4 qualification

After the identity gate and actual MODERN endpoint receipt, the owner verifies pinned package integrity, reads the verified package README/help for HTTP mode/bind options, fills the exact command in the private receipt and starts literal 127.0.0.1 listeners on distinct ephemeral ports. Verify actual binds before any test; if only wildcard binding is available, stop. No agent fetches/executes Everything on shared development compute or guesses its flags. Authenticate downstream where supported; never reuse the inbound bearer as a downstream credential.

Compare direct Everything `trigger-elicitation-request` with gateway delivery on each SDK leg in the selected host. Record actual native API/UI availability, effective host build/runtime/model eligibility/flags/organization/permission mode, operator workflow digest and endpoint identity privately. Verify visible gateway-authored origin cannot be spoofed by peer labels/message; review and edit before accept, decline and cancel; count zero protected effects for decline/cancel. Use only synthetic non-credential answers. Capture model-visible output, DEBUG logs and scoped audit to prove the sentinel and downstream summary absent, including tool error and protocol error paths. Verify concurrent request B survives interrupted A, lost-receipt reuse refuses, a second round is refused, and legacy ordinary calls still work. Record all failures/unknowns; unsupported UI leaves the gate open even when fixtures pass.

Private `.dev-skills/evidence/v14/ELICIT/<run>/host-acceptance.md` must have a per-SDK section with head/imported location, package integrity, exact invocation and observed binds, principal-verification outcome (no identity/token value), direct/gateway native result classes, review/edit/accept/decline/cancel observations, effect counts, sentinel absence and cleanup/uncertainty outcomes. Raw private endpoint/host details never enter committed text. A runner-stamped amendment binds those observations to ECs; no screenshots or JSON imitation alone establish native delivery.

## Contract gaps and required decisions

- **E-G1 — amendment drafted, ratification pending**: The continuation contract now adopts auth → audit/scan → route → handle-independent policy → lookup/ownership, with owner-specific revocation only after private equality. Both audit collisions return -31002 unavailable without mutation. SL-0.3 remains pending panel acceptance; this does not enable E1.

- **E-G2 — native API and host availability**: contract admission requires actual serialized native APIs and qualified host UI; neither a version label nor the private candidate profile proves them. E2 qualifies floor/candidate facilities after the external gate; H-E proves UI separately. Missing facilities disable the route, not ordinary calls.
- **E-G3 — stale follow-up**: The continuation follow-up now points to frozen MODERN integer/sentinel rules. No integer coercion or mirror implementation changes are authorized.

## Acceptance Criteria

- [ ] EC-ELICIT-1 — One approved native non-credential form and receipt identify the verified origin; URL/credential/spoofed/undeclared forms and legacy native entry refuse; H-E proves review/edit/submit/decline/cancel and privacy. Proving/falsifying families: `tests/test_mcp_continuations.py::test_elicit_gate`, `tests/test_mcp_continuations.py::test_elicit_form`, `tests/test_mcp_elicitation.py::test_elicit_native`.
- [ ] EC-ELICIT-2 — Independent opaque handles, exact private state, typed binding, expiry and finite memory with no cross-principal lookup oracle; C/JUnit and booked P required. Proving/falsifying families: `tests/test_mcp_continuations.py::test_elicit_refusal_order`, `tests/test_mcp_continuations.py::test_elicit_state`, `tests/test_mcp_continuations.py::test_elicit_limits`, `tests/test_mcp_continuations.py::test_elicit_production_limits`. Closeout gate: `tests/test_mcp_elicit_closeout.py::test_elicit_closeout`.
- [ ] EC-ELICIT-3 — Single authorized continuation, no duplicate effects or replay; real bounded cleanup, terminal receipt-only errors and concurrent surviving calls; H-E confirms protected-effect counts. Proving/falsifying families: `tests/test_mcp_continuations.py::test_elicit_lifecycle`.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surface: `specs/mcp-continuations.md`
- evidence paths: `.dev-skills/evidence/v14/ELICIT/`
- redaction posture: `metadata_only`
- downstream handling: IF-0-ELICIT-1 handoff to interactive T2 only after fixture, SDK, production-bound and H-E evidence. Land SL-0’s ratified E-G1 amendment before relying on its order; no silent contract amendment.

Missing/malformed implementation evidence is non-human `blocker_class=contract_bug`; missing owner identity/endpoint/UI evidence remains an explicit external gate. This planning PR enables no route, changes no canonical contract and needs no runtime CHANGELOG delta.
