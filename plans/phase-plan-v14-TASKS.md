---
phase_loop_plan_version: 1
phase: TASKS
acceptance_criteria_count: 3
task_summary: Plan gated T1 owner-handle brokerage and T2 native Tasks with protected restart custody and bounded retention.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ed74b0e81b694c843ed0a4fe469f7b9e626f8b3b2f6ec04d53e784f5a95fc73a
---
# TASKS: Owned task broker, native routes and durable custody

## Context and external admission gates

**Planning only. No implementation lane may start until the owner supplies the public HTTPS OIDC issuer, publicly reachable HTTPS JWKS and matching token source, and the coordinator records acceptance of that external gate.** This includes opt-in/config code, SDK API experiments and fixture implementation, not only the live pilot. Drafting/reviewing this plan and the docs-only SL-0 contract-amendment packet are permitted before the OIDC gate; no source, fixtures or SDK experiments belong in that exception. Never substitute loopback/private/plain-HTTP JWKS or weaken `sanitize_public_auth_url`. No tokens or private endpoint values belong in this plan, git, logs or receipts.

Consume REPAIR R3/C5 and the frozen IF-0-MODERN-1 implementation interfaces from the [adapter contract](../specs/mcp-downstream-adapter.md#m3-interface-freeze-and-evidence-boundary), merged through #556. MODERN's implementation freeze is complete; EC-MODERN-3 still awaits the owner's actual endpoint receipt. That distinction authorizes planning, not external endpoint qualification or feature enablement. Record the accepted MODERN endpoint receipt before claiming this phase's pilot qualification. Unstarted SKILLS does not gate this phase. Shared file admission remains serialized with any active Skills writer in roadmap order.

The owner-supplied identity gate is external, not a code defect or an invitation to provision identity infrastructure. Its private receipt records issuer/JWKS validation outcome, token-source availability, verified C5 identity and scope behavior, exact builds and date without bearer values. Owner approval of a host candidate does not establish technical native API/UI support. If any gate is absent, record `external_gate_pending` and stop before implementation; do not silently replace it with mocks. Once admitted, automated tests use synthetic C5 principals and in-process loopback/fixture peers only; they do not call that public issuer or any real provider.

The private DESIGN pilot profile (accepted PR B, SHA-256 `e020310fba4c00279ecb96a845afa4e90b254185fda8fe298e2d0a88d80d629c`; verify the full accepted manifest at handoff) selects the unverified Claude Code 2.1.331 interactive terminal, user-scoped entry and manual approvals. The owner may reject it; do not choose a substitute silently or infer headless/Agent SDK/cloud support. Use [DESIGN's public pins and profile summary](phase-plan-v14-DESIGN.md#pilot-profile-for-the-feature-owners), keeping actual owner observations private. Everything candidate: `@modelcontextprotocol/server-everything@2.4.0`, integrity `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`, `/mcp`. No installation or endpoint run is authorized by this document.

OQ5 selects an interactive researcher: create a noninteractive job, collect/cancel it through T1's gateway handle, then use the same handle in qualified native T2 UI. Separately enabled persistence retains post-policy terminal payloads at most 24 hours from completion, with conservative local timing and downstream/policy caps. T1 alone does not close TASKS. Only interactive T2 depends on qualified ELICIT; noninteractive T1 and persistence design do not wait on unstarted ELICIT or SKILLS. The public identity prerequisite still blocks every implementation lane.

Consume the [Tasks contract](../specs/mcp-tasks.md), SHA-256 `b8f0cb03d0b3f968d092c4d2a3df5f59dcda59b4f793bf73f80d489a5b97c2e1`, ext-tasks `cc9aaac1047a9440b07486e38f37060bbebeef4c` and core `2026-07-28` at `a9a45238191648195b4ebff61afe88d9dfdc0a8b`. Creation uses the pinned explicit top-level `CreateTaskResult = Result & Task` shape; do not implement the source prose's inconsistent nested `task.taskId`. Unknown revisions remain disabled. No modern list/result, unsolicited adoption, general server-request forwarding, legacy protocol translation or stopped-work claim from cancellation acknowledgement.

**SL-0 review status:** Stage-order amendment drafted and contract digest refreshed; panel ratification/merge and SL-0.3 acceptance remain pending. No implementation gate is marked complete. (Status 2026-12-26: the amendment merged in Consiliency/pmcp#559 on 2026-12-04; ratification and SL-0.3 acceptance are not recorded in this repository. The contract digest above was refreshed again for a status line in the contract.)

## Interface Freeze Gates

- [ ] IF-0-TASKS-1 — Freeze four independent operator switches (T1 broker, native T2, interactive consumption, durable store), exact immutable workflow/origin policy, owner-handle API, task lifecycle, wire classification and store format/recovery contract before their packet edits. Full qualification requires native T2 and H-T, not T1 alone.
- [ ] IF-T1 — `gateway.job_start(tool_id, arguments, accept_task: true)`, `gateway.job_get(handle)` and `gateway.job_cancel(handle)` are disjoint from legacy gateway.tasks_*; get/cancel accept no server name, downstream ID or caller requestor_context. Reserve before creation, capture ID before a cancellable await and publish independent 256-bit handle promptly. Freeze a broker record containing principal/operation/origin/revision, private ID/state, creation/expiry/terminal times, poll window, cancel/update sent markers, uncertainty, quota and cleanup ownership. One modern namespace shared by T1 and T2, never legacy registry addressability.
- [ ] IF-T2-STORE — Protected versioned records, stable exclusive lock, AES-256-GCM/AAD, independent generation/live-set checkpoint, write/delete/recovery transactions, conservative retention and offline operator tools. **T-G2 repair/checkpoint design and T-G3 known-ID abandonment decisions block persistence shipment.** No provisional plaintext storage or unauthenticated ownership index. Specify finite readiness scan limits and supported filesystem/ACL/locking semantics before source work.
- [ ] IF-T2-NATIVE — Actual native SDK creation/get/update/cancel, per-request declaration and gateway taskId/Mcp-Name, typed missing-API disabling. Interactive consumption additionally requires ELICIT's completed qualified handoff; preserve form privacy and one-round policy through restart. Native noninteractive qualification is independent of the interactive gate.
- [ ] IF-0-VC-2 — Every literal ID below maps to a lane and EC, production entry and passing JUnit on both SDK legs. Store/crash and production limits require designated-host evidence, and H-T is owner-only. Land the SL-0 canonical amendment before integration; audit/scan unavailability wins audit-policy and audit-route collisions.

## Lane Index & Dependencies

SL-0 — Pre-OIDC contract amendment (docs only)
  Depends on: (none)
  Blocks: SL-1
  Parallel-safe: no

SL-1 — T1 owner broker and legacy separation
  Depends on: SL-0
  Blocks: SL-2, SL-3, SL-5
  Parallel-safe: no

SL-2 — T2 protected store and restart custody
  Depends on: SL-1
  Blocks: SL-3, SL-5
  Parallel-safe: no

SL-3 — T2 native noninteractive delivery
  Depends on: SL-1, SL-2
  Blocks: SL-4, SL-5
  Parallel-safe: no

SL-4 — T2 interactive delivery
  Depends on: SL-3
  Blocks: SL-5
  Parallel-safe: no

External prerequisite for SL-4: qualified IF-0-ELICIT-1, including ELICIT SL-3.3 / H-E. This cross-phase edge blocks interactive tests and source work, not SL-3 native noninteractive qualification.

SL-5 — Evidence and owner qualification closeout
  Depends on: SL-1, SL-2, SL-3, SL-4
  Blocks: (none)
  Parallel-safe: no

The store/native order is a deliberate serialized integration choice, not a claim that native T2 requires persistence enabled. T1a delivers default-off operator schemas, safe broker creation and handle routing; T1b delivers get/cancel/poll custody and legacy exclusion. T2a delivers protected store/transactions and offline tooling only after the recovery freeze; T2b delivers restart/retention and crash controls. T2c adds native noninteractive methods and T1/T2 addressability; T2d adds forms only after ELICIT qualification. Each is a separate coherent PR with its own tests, default-off gates, README/help/security/CHANGELOG entries and rollback behavior. No PR silently enables another switch. The coordinator owns the shared source/documentation slot; acquire it before manager, server/handlers, result_guard, types/config/env/CLI, legacy registry hooks or guard-inventory edits.

## Lanes

### SL-0 — Pre-OIDC contract amendment (docs only)

- **Scope**: Contract owner prepares the adapter-aligned stage-table amendment; coordinator and panel ratify it in a separate docs-only PR before runtime work. This packet may run before the external OIDC gate. The TASKS contract owner also owns the T-G2 offline repair/checkpoint and T-G3 known-ID abandonment proposals, including command UX, authorization/confirmation/audit, transaction/live-set preservation, quotas, rotation and recovery. Panel ratification is required before SL-2 persistence work; do not delegate these decisions implicitly to a runtime writer.
- **Owned files**: `specs/mcp-tasks.md`, `plans/phase-plan-v14-TASKS.md`; no source or tests.
- **Interfaces consumed**: Frozen IF-0-MODERN-1 stage order and the accepted review ruling.
- **Interfaces provided**: Ratified audit-first feature contract and refreshed contract digest; implementation remains externally gated.
- test: Review every stage-row collision against the named inventory; no runtime test execution is authorized here.
- impl: Amend the canonical stage table and associated prose to auth → scoped-audit/scan availability → route → policy → store readiness where applicable → lookup/ownership → feature checks. Feature unavailable wins audit-policy/audit-route collisions without effects; static uninstalled methods retain -32601. Policy checks needing owner equality occur only after private ownership validation; foreign callers cannot revoke records. SL-0 now supplies the canonical stage amendment for panel review; implementation and fixture work remain gated.
- verify: Panel approval, `python3 scripts/check_plan_consistency.py plans/phase-plan-v14-*.md`, `git diff --check`; re-pin the amended contract digest in its phase plan.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | contract/plan row review | (none) | docs consistency and collision review |
| SL-0.2 | impl | SL-0.1 | lane-owned canonical contract and plan including T-G2/T-G3 design proposals | (none) | panel ratification |
| SL-0.3 | verify | SL-0.2 | amendment receipt and refreshed digest | (none) | consistency checker, diff check |

### SL-1 — T1 owner broker and legacy separation

- **Scope**: Register explicitly opted-in owner-handle tools and keep modern custody out of every legacy path.
- **Owned files**: `src/pmcp/client/task_broker.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`, `src/pmcp/client/task_registry.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`, `tests/test_mcp_task_broker.py`
- **Interfaces consumed**: SL-0.3 ratified contract, REPAIR C5, IF-0-MODERN-1 and accepted external identity gate (pre-existing)
- **Interfaces provided**: T1 owner broker and legacy separation receipt and frozen handoff.
- test: Write every assigned parameter ID below before its implementation. Demonstrate the intended failure through the real production entry; for a strengthened control record the failing falsifier separately from its passing sibling. Do not count a missing module/fixture/setup error as a behavioral failure.
- impl: Use real gateway routing and a loopback modern peer, not mocked manager returns. Add only a declared legacy-registry exclusion hook; leave legacy modes, TTLs, forced teardown and connection pinning intact. Use MODERN owned-child transport/cancellation and bounded retained cleanup. Never adopt a task from resources/read/prompts/get or a request without its task declaration.
- verify: V0 on both SDK legs, then the standing guards and required installed-wheel checks. Record actual selected/collected/executed IDs, counts, dispatches, state transitions and byte limits. Missing or skipped required IDs block handoff.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | lane test files | `test_broker_gate` `test_broker_refusal_order` `test_broker_wire` `test_broker_poll` `test_broker_custody` `test_broker_legacy` `test_broker_limits` `test_broker_production_limits` | V0 |
| SL-1.2 | impl | SL-1.1 | lane-owned production files and guard inventories | (none) | V0 |
| SL-1.3 | verify | SL-1.2 | packet receipt, README/help, CHANGELOG | (none) | V0 and guards |

### SL-2 — T2 protected store and restart custody

- **Scope**: Implement separately enabled authenticated-HTTP persistence, store-wide readiness, offline custody tools, crash recovery and retention.
- **Owned files**: `src/pmcp/client/task_store.py`, `src/pmcp/client/task_broker.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`, `src/pmcp/cli_commands/tasks.py`, `tests/test_mcp_task_resume.py`
- **Interfaces consumed**: SL-1.3
- **Interfaces provided**: T2 protected store and restart custody receipt and frozen handoff.
- test: Write every assigned parameter ID below before its implementation. Demonstrate the intended failure through the real production entry; for a strengthened control record the failing falsifier separately from its passing sibling. Do not count a missing module/fixture/setup error as a behavioral failure.
- impl: SL-0’s contract owner freezes and obtains panel approval of the offline repair and known-ID abandonment proposals before persistence can ship; this lane implements the reviewed design. Reject unqualified permissions/locking/key/checkpoint facilities. Use real production read/write/crypto/transaction paths with injected crash boundaries; actual multi-process locking/crash batteries and default-size quotas are slow, designated-host only. Record format/key/checkpoint locations and migration/rollback policy in security documentation. Store-only sent_update/update_sent tests seed authenticated fixture records through the production store writer and exercise real restart recovery; they do not require a live native update route before SL-4. Actual update dispatch/crash tests belong to SL-4.
- verify: V1 on both SDK legs, then the standing guards and required installed-wheel checks. Record actual selected/collected/executed IDs, counts, dispatches, state transitions and byte limits. Missing or skipped required IDs block handoff.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | SL-1.3 | lane test files | `test_task_store_refusal` `test_task_store` `test_task_checkpoint` `test_task_resume` `test_task_retention` `test_task_store_limits` `test_task_durable_limits` | V1 |
| SL-2.2 | impl | SL-2.1 | lane-owned production files and guard inventories | (none) | V1 |
| SL-2.3 | verify | SL-2.2 | packet receipt, README/help, CHANGELOG | (none) | V1 and guards |

### SL-3 — T2 native noninteractive delivery

- **Scope**: Qualify noninteractive native Tasks on the floor/candidate, independently of ELICIT.
- **Owned files**: `src/pmcp/task_upstream.py`, `src/pmcp/client/task_broker.py`, `src/pmcp/client/task_store.py`, `src/pmcp/server.py`, `src/pmcp/tools/handlers.py`, `src/pmcp/transport/http.py`, `src/pmcp/sdk_rejections.py`, `tests/test_mcp_task_upstream.py`, `scripts/wheel_security_checks.py`
- **Interfaces consumed**: SL-1.3, SL-2.3
- **Interfaces provided**: T2 native noninteractive receipt and frozen handoff for SL-4.
- test: Write every assigned parameter ID below before its implementation. Demonstrate the intended failure through the real production entry; for a strengthened control record the failing falsifier separately from its passing sibling. Do not count a missing module/fixture/setup error as a behavioral failure.
- impl: Enter actual registered SDK HTTP methods and serialize native top-level Task results. Match T1 ownership semantics without exposing private IDs; missing APIs disable new routes only. No interactive tests or shared ELICIT source edits belong in this lane. Extend installed-wheel security checks, with no editable checkout substituting for installed package proof.
- verify: V2 on both SDK legs, then the standing guards and required installed-wheel checks. Record actual selected/collected/executed IDs, counts, dispatches, state transitions and byte limits. Missing or skipped required IDs block handoff.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-3.1 | test | SL-1.3, SL-2.3 | lane test files | `test_task_native` `test_task_native_poll` `test_task_native_production_limits` | V2 |
| SL-3.2 | impl | SL-3.1 | lane-owned production files and guard inventories | (none) | V2 |
| SL-3.3 | verify | SL-3.2 | packet receipt, README/help, CHANGELOG | (none) | V2 and guards |

### SL-4 — T2 interactive delivery

- **Scope**: T2d one-round native forms, durable consumption and safe T1 observation, only after qualified ELICIT handoff.
- **Owned files**: `src/pmcp/task_upstream.py`, `src/pmcp/client/task_broker.py`, `src/pmcp/client/task_store.py`, `tests/test_mcp_task_interaction.py`; serialized TASKS integration edits only.
- **Interfaces consumed**: SL-3.3 native broker/store handoff; qualified IF-0-ELICIT-1 (ELICIT SL-3.3), including H-E. The external prerequisite is mandatory before this lane's failing-first tests or implementation.
- **Interfaces provided**: T2 interactive custody and receipt-only delivery qualification.
- test: Write assigned interaction, per-reason native and fast-bound IDs failing-first through real handlers/store/serialized output.
- impl: Consume ELICIT's frozen API; ELICIT alone owns `src/pmcp/interaction.py`. Any required change goes back to that owner as a separately reviewed dependency; TASKS may not edit it. Preserve one update/key and custody across crashes.
- verify: V3 and G on both SDK legs; production-bound repeats in P and owner UI in H-T.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-4.1 | test | SL-3.3 | lane test file, qualified ELICIT handoff | `test_task_interaction` `test_task_interaction_native` `test_task_interaction_limits` `test_task_interaction_production_limits` | V3 |
| SL-4.2 | impl | SL-4.1 | lane-owned TASKS source | (none) | V3 |
| SL-4.3 | verify | SL-4.2 | SDK/store/UI receipts | (none) | V3 G P H-T |

### SL-5 — Evidence and owner qualification closeout

- **Owned files**: `plans/phase-plan-v14-TASKS.md`, `specs/mcp-tasks.md`, `README.md`, `CHANGELOG.md`; metadata receipt and collection/JUnit comparer with its falsifiers. Also owns `scripts/tasks_closeout.py`, `tests/test_mcp_tasks_closeout.py`.
- **Interfaces consumed**: SL-1 owner broker, SL-2 protected store, SL-3 native and SL-4 interactive receipts; qualified ELICIT before interactive acceptance.
- **Interfaces provided**: Qualified IF-0-TASKS-1 with explicit persistence/rollback and host scope.
- test: Verify every required ID, each actual production bound and transaction crash point; no mixed SDK/head or skipped cases, no host acceptance inferred from wire fixtures.
- impl: Return defects to the packet writer, record each EC and open external gate, ratify canonical deltas and the offline operational documentation.
- verify: V0 V1 V2 V3 G, installed wheels, C, booked P, and owner H-T. T1-only or fixture-only completion leaves EC-TASKS-3 open.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-5.1 | test | SL-1.3, SL-2.3, SL-3.3, SL-4.3 | receipts and per-ID evidence | `test_tasks_closeout` | V5C, C and JUnit comparison |
| SL-5.2 | impl | SL-5.1 | metadata verdict and canonical closeout | (none) | H-T review |
| SL-5.3 | verify | SL-5.2 | complete phase | (none) | V0 V1 V2 V3 G V5C C P H-T |

## Ordered refusal, bounds and persistence oracles

T1 after argument validation returns an `isError: true` tool result containing only fixed `-31003` / `Task operation refused` / reason diagnostics. Native T2 returns JSON-RPC errors; never hide them inside successful task output. For every applicable broker/store reason, the individually collected `test_task_native[refusal_<reason>]` and `[<store_reason>]` cases repeat that reason’s broker/store cases through actual native serialization, not a mocked broker. Thus a broker reason tested only through T1 does not qualify its T2 mapping. Both existing and unknown/foreign handles must be exercised at store-wide failures.

| Contract stage / refusal row | Required family cases / exact observable |
|---|---|
| 1 authentication | broker_refusal_order auth_missing/auth_invalid: HTTP 401 before lookup |
| 2a audit/scan availability | broker_refusal_order audit_unavailable/scan_unavailable and audit_policy_collision/audit_route_collision: -31003 unavailable before lookup or effects |
| 2b route/revision, uninstalled native | broker_refusal_order unqualified_route/unknown_revision; task_native never_installed/runtime_disabled_owner: -31003 or native -32601 when uninstalled |
| 2b missing declaration | task_native missing_tasks: -32021 before lookup; task_interaction_native missing_form: -31003 interactive_task_unsupported; T1 has gateway-originated declaration |
| 2c route policy/scope | broker_refusal_order route_policy/scope_denied: access_denied, no lookup/effect |
| 2d prerequisites and M1..M4 | Safe permissions/lock/facility, then metadata format/key/MAC/checkpoint consistency; task_store_refusal metadata_format_generation_collision, metadata_key_rollback_collision, metadata_mac_rollback_collision. Valid pending reservations proceed to bounded completion, not automatic rollback refusal. |
| 2d R1..R5 | Filename/live set, record format, proven generation rollback or reserved-target verification, record key, AEAD/digest; task_store_refusal record_format_generation_collision, record_generation_key_collision, record_key_tag_collision. Complete the authenticated recoverable write/delete and revalidate before lookup; all refusal reasons remain store-wide. |
| 3 handle, owner policy, definition | broker_refusal_order unknown/foreign/expired/operation_denied/definition_changed: T1 -31003; native handles -32602 invalid_handle, owner failures -31003; quarantine intact |
| 4 budget, observation window | broker_refusal_order budget/observation_paused and all bounds/poll families: budget_exceeded / observation_paused |
| 4a interaction expiry | task_interaction expired_unconsumed/expired_repeat: interaction_expired, one cancel maximum |
| 4b consumed/retired input | task_interaction duplicate_update/after_deadline_repeat/retired_before_expiry: repeat_update; consumed-before-expiry stays repeat_update forever |
| 4 invalid response/state | task_interaction wrong_key/wrong_arguments/wrong_action/wrong_schema/malformed_state: malformed_result, pending preserved |
| 5 unsupported task/result | broker_refusal_order unsupported_result and wire wrong-method/unsolicited cases; no success/adoption |
| 5 malformed status/key/fields | broker_refusal_order malformed_result, broker_wire conflicting_terminal and task_interaction changed_key/reused_peer_key: malformed_result |
| 5 unsupported input / second round | broker_custody t1_input_required; task_interaction t2_interactive_safe_get; task_interaction forbidden_form/second_round: interactive_task_unsupported / repeat_round, one authorized cancel except safe T1 observation of approved T2 |
| 5 uncertain creation/update/cleanup | broker_refusal_order creation_uncertain/cleanup_uncertain; task_interaction update_uncertain: no resend or stop claim |
| cleanup reclaimed custody | broker_custody handleless_horizon; task_resume abandon_handleless: custody_reclaimed, quota released, no network |
| base structural/internal/peer/transport | broker_refusal_order invalid_params/internal/peer_error/reserved_peer_code: -32602/-32603 or safe MODERN peer/transport mapping unless post-send custody requires uncertainty |

The feature stage order is auth → scoped-audit/scan availability → route → policy → store-wide readiness/integrity → lookup/ownership, definition and expiry → bounded state/response checks → dispatch/results. Foreign callers cannot mutate records or observe owner-specific policy/definition. Failure before consumption leaves valid keys pending except permanent owner revocation/expiry; after consumption no outcome restores them. The ratified winner of audit-policy and audit-route collisions is unavailable, with no lookup/mutation; SL-0 must land the canonical amendment before implementation. Store readiness is all-or-nothing and revalidated on generation changes; byte/count validation is bounded, not an excuse to partially trust a store.

| Bound / rule | Exact default and paired ID |
|---|---|
| Tasks per principal / total | 32 / 256; broker_limits principal_count/global_count; reserve cleanup space first |
| Downstream ID | 1024 UTF-8 bytes; id_bytes; over-limit retains handle-less uncertainty, never truncate/send oversized header |
| Protected nonterminal / post-policy terminal | 256 KiB / 1 MiB; nonterminal_bytes/terminal_bytes |
| Live admission cap | 64 MiB; store_bytes; no active/durable eviction under index/memory pressure |
| Poll interval | max(1000ms, peer pollIntervalMs), default 5000ms; broker_poll interval_min/interval_absent/interval_peer_longer |
| Poll concurrency | one per handle, two gateway-wide; single_handle/global_two, reauthorize all waiters |
| Attached T2 observation | 720 attempts or one hour, earliest; attempts_720/window_hour, explicit_new_window only |
| Handle-less custody | one hour from local creation attempt; immutable across access/restart; handleless_horizon |
| Non-durable graceful shutdown | 10 seconds monotonic, at most two cancellations; shutdown_budget/shutdown_parallelism; no sent-marker replay |
| Interactive window | min(first form observation + 10 minutes, downstream expiry); expiry_10m/downstream_expiry/no_poll_renew |
| Terminal retention | D=min(L+24h,E,P), L latest working dispatch start or original creation start; retention family, including delayed_terminal_20h |
| Store protection | 0700 dirs / 0600 files or owner ACL, AES-256-GCM, 256-bit external key, fresh 96-bit nonce; task_store cases |
| Interactive inherited limits | one round/request, 32 fields, 128 enum options, 4096B message, 16KiB schema/response, 64KiB state/arguments, depth16, 192KiB record, 32/principal, 256 and 16MiB gateway aggregate; task_interaction_limits and task_interaction_production_limits input_* plus task_interaction one_form; smaller broker/adapter/policy bound wins |

Normal-size cases inject smaller limits but use production admission/IO. Each production-size ID pairs at-default with one-over, checks bytes before counts/allocation and asserts no partial success or quota eviction. Large quotas, real flock competition and actual crash/restart processes are `slow` on the designated host; in-process injected IO crash points stay deterministic and small. Shared interactive record accounting must respect both broker and ELICIT caps without double-free or hiding a tombstone; freeze that ownership at IF-T2-STORE.

### Store transaction and retention obligations

Freeze file layout and supported platforms before writes: operator state directory (default XDG user state fallback), separate external key, generation ledger outside records and independently protected rollback checkpoint. Keep one stable lock for all readers/writers/offline tools. AAD authenticates version/random record ID/opaque origin ID/key_id/nonce/generation/ciphertext length/canonical filename. Ciphertext includes protected principal, operation, arguments/context, downstream ID/state, schema/input mapping and lifecycle data; never bearer or answer bytes, inputResponses or answer hashes. Test corruption separately from valid changed definitions and never infer ownership from unauthenticated plaintext.

Reserve intent/quota before tools/call. After receiving ID, commit the mapping before returning a durable handle; failure retains in-memory cleanup and reports store_unavailable. Reserve the next checkpoint generation and expected digest, atomic same-directory temp-write + file fsync + rename + directory fsync, then commit. Startup accepts only matching committed records or an explicitly recorded recoverable transaction; unrecoverable contradictory state quarantines, while a verified reserved write/deletion completes before lookup; only an earlier authenticated complete-envelope digest proves rollback, never a convenient old copy or altered header alone. Check the entire live set both directions before any lookup. Deletion records an authenticated intent, unlinks the matching record and fsyncs, then commits tombstone/live-set removal; only that transaction can justify a missing file. Compaction retains the live set and generation root. Every crash boundary and missing/extra/resurrected file is mapped in task_store/task_checkpoint.

No in-memory eviction may delete durable custody. Restart reauthenticates and reacquires credentials, reconciles known IDs only through authorized get and preserves sent markers; unknown ID remains creation_uncertain. On valid-but-changed definition or revoked policy, preserve/quarantine bytes without alias rebinding. Lost key, unsupported format, corruption or unavailable lock disables resume while ordinary startup works. Coordinated rollback of all trusted checkpoint/key storage is explicitly outside the threat model, never advertised as detected.

For terminal retention, O is the first local terminal observation, E is the earliest established downstream expiry and P is the stricter policy deadline (unbounded if absent). Persist L, O, uncertainty width O-L and immutable D. Peer lastUpdatedAt cannot extend D; delayed first terminal poll is not completion time. If no trustworthy L or D<=O, deliver the first terminal result once under current authorization, then retain no payload. On uncertain restart time withhold/purge stored terminal payload and expire forms, but retain known-ID active uncertainty. At expiry atomically remove terminal payload/state/handle; no downstream polling, relabeling active work or unaudited deletion. Reapply current output policy on every delivery. The UTC high-water-mark follow-up is distinct from the mandatory record-generation checkpoint.

## Required parameter inventory and failing-first oracles

Every family below is a required parameterized test with literal IDs. A cell listing several IDs requires one collected case per ID; all pass on both SDK legs. Except for the closeout family (which enters its real verifier CLI), each case pairs a successful sibling with its refusal/falsifier through the same production entry, asserts exact code/reason and retained/consumed/revoked state, counts peer effects and scans all exposed surfaces for synthetic sentinels. No direct helper-only test substitutes for routing, audit, wire serialization or restart custody. Unit seams may reduce limits or inject clocks/IO faults; they may not stub the decision being proved. Constructor-default repetitions are separately marked slow.

| Family / module | Required parameter IDs |
|---|---|
| `tests/test_mcp_task_broker.py::test_broker_gate` | default_off independent_t1_t2 interactive_off persistence_off project manifest peer shadowed unknown_revision verified_principal rotation scope_loss shared_secret unauthenticated local_owner local_restart local_not_durable job_start job_get job_cancel strict_arguments requestor_context accept_task_required consumer_declaration no_host_declaration no_session_union no_elicitation runtime_disable owner_get_after_disable owner_cancel_after_disable no_disable_auto_cancel |
| `tests/test_mcp_task_broker.py::test_broker_refusal_order` | auth_missing auth_invalid unqualified_route unknown_revision route_policy scope_denied audit_unavailable unknown foreign expired operation_denied definition_changed budget observation_paused unsupported_result malformed_result interactive_task_unsupported creation_uncertain cleanup_uncertain custody_reclaimed invalid_params internal peer_error reserved_peer_code owner_before_definition foreign_before_policy bytes_before_counts raw_before_decode audit_policy_collision audit_route_collision scan_unavailable |
| `tests/test_mcp_task_broker.py::test_broker_wire` | sync_complete top_level_creation nested_task_refused wrong_method_resource wrong_method_prompt unsolicited undeclared_server new_ids full_meta task_name_header no_legacy_task_params no_inbound_bearer get_working get_completed completed_tool_error get_failed get_cancelled timestamps ttl_integer ttl_bool poll_integer poll_bool ttl_changes null_ttl conflicting_terminal terminal_regression cancel_taskid_only cancel_ack_not_terminal cancel_once cancel_uncertain_marker modern_list_refused modern_result_refused files_creation files_nested_result files_error files_status redaction truncation status_message post_policy_only task_name_header_no_log |
| `tests/test_mcp_task_broker.py::test_broker_custody` | reserve_before_dispatch bind_before_await random_handle independent_handle private_context prompt_return no_initial_poll creation_cancel_window creation_lost_response oversized_id concurrent_get reauthorize_waiters owner_rotation delivery_reauthorize cross_origin cancel_before_send cancel_after_send held_cleanup late_result surviving_b t1_input_required handleless_horizon handleless_reclaim_no_send shutdown_budget shutdown_parallelism shutdown_sent_markers abrupt_loss policy_loss_cleanup known_id_null_ttl_no_eviction known_id_abandon_gate |
| `tests/test_mcp_task_upstream.py::test_task_native_poll` | null_ttl_window attempts_720 window_hour explicit_new_window reconnect_no_renew timer_no_renew cancel_observation |
| `tests/test_mcp_task_broker.py::test_broker_legacy` | list_invisible get_invisible result_invisible cancel_invisible owner_invisible metadata_invisible registry_invisible legacy_20251125 legacy_20250618 legacy_20250326 legacy_20241105 |
| `tests/test_mcp_task_broker.py::test_broker_limits` | principal_count global_count id_bytes nonterminal_bytes terminal_bytes bytes_before_count reserved_cleanup stricter_adapter no_active_eviction |
| `tests/test_mcp_task_broker.py::test_broker_production_limits` | principal_count global_count id_bytes nonterminal_bytes terminal_bytes |
| `tests/test_mcp_task_resume.py::test_task_store_refusal` | store_busy store_unavailable store_version_unsupported store_rollback_detected store_key_unavailable store_corrupt readiness_before_lookup bounded_readiness generation_change full_index_only aead_before_owner owner_before_definition permission_lock_collision metadata_format_generation_collision record_format_generation_collision record_generation_key_collision record_key_tag_collision tag_definition_collision definition_changed policy_revoked ordinary_startup retained_bytes unsupported_platform auth_before_store route_before_store audit_before_store policy_before_store metadata_key_rollback_collision metadata_mac_rollback_collision record_header_corrupt_not_rollback |
| `tests/test_mcp_task_resume.py::test_task_store` | state_location no_project_path directory_0700 file_0600 owner_acl symlink unsafe_existing permissions_unsupported stable_flock second_process no_lock_recreate lock_lifetime versioned_bounds quota_before_create creation_intent id_before_handle temp_write file_fsync rename directory_fsync same_directory crash_intent crash_after_peer crash_mapping_write write_failure_known_id cleanup_once store_unavailable protected_payload no_bearer no_answers no_response_hash no_plaintext_fallback aes256gcm key_external nonce96 fresh_rewrite fresh_migration fresh_rotation aad_version aad_record_id aad_origin_id aad_key_id aad_nonce aad_generation aad_length aad_filename missing_key unknown_key rotation_old_keys migration_no_destructive protected_timestamps sent_cancel sent_update uncertainty cleanup_state offline_init_empty offline_init_existing root_separation rotation_metadata crash_rotation rotation_same_key_id rotation_same_key_bytes rotation_lock rotation_integrity rotation_audit key_id_grammar |
| `tests/test_mcp_task_resume.py::test_task_checkpoint` | ledger_external checkpoint_independent facility_absent reserve_generation commit_digest finish_reserved old_generation unresolved_write digest_corrupt never_select_old missing_live extra_file resurrected_file generation_mismatch no_rebuild_from_disk create_reserve_live_set deletion_intent unlink directory_fsync deletion_commit finish_recorded_delete delete_io delete_inconsistent deletion_rollback compaction_live_set compaction_generation_root quarantine_repair_gate offline_repair_live_set coordinated_rollback_scope ledger_tampered checkpoint_tampered metadata_key_missing metadata_domain_swap ledger_stale checkpoint_restore_exact checkpoint_no_rebuild compaction_resurrection nonlive_before_count complete_envelope_digest startup_reserved_write_complete startup_reserved_delete_complete startup_reserved_contradiction |
| `tests/test_mcp_task_resume.py::test_task_resume` | http_restart reauthenticate reacquire_credential reauthorize_get reauthorize_delivery unknown_creation known_id_get no_original_replay cancel_sent update_sent format revision origin key policy downgrade corrupt unreadable index_pressure local_binding_dead local_store_refused abandon_handleless offline_stopped same_lock owner_identity confirmation audit_unavailable busy known_id_refused remote_refused handleless_restart handleless_no_time durable_shutdown repair_exact repair_stale repair_missing_root repair_audit repair_lock repair_crash repair_markers abandon_known_confirm abandon_known_definition abandon_known_class abandon_known_owner abandon_known_audit abandon_known_integrity abandon_known_crash abandon_known_no_network abandon_known_resurrection repair_reserved_reject_gen1 repair_reserved_delete inspect_read_only repair_ledger_component repair_extra_file repair_audit_after_commit repair_overcount archive_oversized archive_inspect archive_purge archive_key_separation archive_rotation abandon_known_unresolved abandon_known_terminal abandon_known_nonnull_ttl capture_max_valid_envelope capture_metadata_extra capture_metadata_live capture_metadata_declined archive_purge_full archive_rotate_full |
| `tests/test_mcp_task_resume.py::test_task_retention` | creation_lower_bound working_lower_bound delayed_terminal_20h deadline_24h downstream_cap policy_cap peer_future peer_missing peer_malformed peer_unverified peer_timestamp_no_extension missing_l untrusted_l discontinuity lifecycle_violation expired_before_observation deliver_once monotonic retrieval_no_extend reboot_no_extend migration_no_extend unknown_restart_clock current_output_policy deadline_atomic bounded_sweep no_peer_poll known_active_preserved ttl_increase_no_extension |
| `tests/test_mcp_task_upstream.py::test_task_native` | native_create native_get native_cancel no_json_text floor candidate missing_api ordinary_survives never_installed runtime_disabled_owner missing_tasks unknown foreign expired invalid_params internal t1_to_t2 t2_to_t1 same_handle explicit_cancel upstream_name_handle downstream_name_id no_list no_result legacy_preserved refusal_unqualified_route refusal_access_denied refusal_unavailable refusal_invalid_handle refusal_definition_changed refusal_budget_exceeded refusal_observation_paused refusal_unsupported_result refusal_malformed_result refusal_interactive_task_unsupported refusal_creation_uncertain refusal_cleanup_uncertain refusal_custody_reclaimed store_busy store_unavailable store_version_unsupported store_rollback_detected store_key_unavailable store_corrupt |
| `tests/test_mcp_task_interaction.py::test_task_interaction` | elicit_gate caller_form operator_workflow one_form forbidden_form credentials url sampling roots fresh_key deduplicate_get changed_key reused_peer_key second_round accept decline cancel no_decline_content no_cancel_content wrong_key wrong_arguments wrong_action wrong_schema malformed_state pending_survives consume_before_dispatch duplicate_update consume_race update_uncertain crash_before_send crash_after_send expiry_10m downstream_expiry no_poll_renew restart_clock consumed_before_expiry after_deadline_repeat expired_unconsumed expired_repeat retired_before_expiry abandon no_synthetic_accept unauthorized_cleanup cancel_uncertain status_from_first_form error_suppressed terminal_receipt tool_error_receipt notifications audit logs persisted_snapshot answer_erasure t2_interactive_safe_get foreign_update_no_burn owner_revocation_retires_key |
| `tests/test_mcp_task_resume.py::test_task_durable_limits` | record_bytes payload_bytes store_bytes readiness_bound metadata_bytes entry_scan_count replacement_reservation repair_headroom_full_live archive_quota |
| `tests/test_mcp_tasks_closeout.py::test_tasks_closeout` | complete missing_id skipped_id failed_id mixed_head mixed_sdk missing_slow missing_wheel_receipt |
| `tests/test_mcp_task_resume.py::test_task_store_limits` | record_bytes payload_bytes store_bytes readiness_bound durable_quota no_durable_eviction metadata_bytes entry_scan_count replacement_reservation forensic_reservation repair_headroom_full_live archive_quota runtime_workspace_borrow |
| `tests/test_mcp_task_interaction.py::test_task_interaction_limits` | input_fields input_enums input_message input_schema input_response input_state input_arguments input_depth input_record input_principal input_global input_global_bytes |
| `tests/test_mcp_task_interaction.py::test_task_interaction_production_limits` | input_fields input_enums input_message input_schema input_response input_state input_arguments input_depth input_record input_principal input_global input_global_bytes |
| `tests/test_mcp_task_interaction.py::test_task_interaction_native` | native_update_ack missing_form safe_interactive_get refusal_interaction_expired refusal_repeat_update refusal_repeat_round refusal_update_uncertain refusal_malformed_result refusal_interactive_task_unsupported refusal_access_denied refusal_unavailable |
| `tests/test_mcp_task_broker.py::test_broker_poll` | access_only no_catalog_timer interval_min interval_absent interval_peer_longer early_cached global_two single_handle stop_terminal stop_expiry stop_auth |
| `tests/test_mcp_task_upstream.py::test_task_native_production_limits` | poll_attempts |

### Oracle details

**test_broker_gate** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| default_off independent_t1_t2 interactive_off persistence_off project manifest peer shadowed unknown_revision | Four independent operator-only gates, no declaration/handler/state by default, project shadowing removes effective binding; exact extension revision pin. |
| verified_principal rotation scope_loss shared_secret unauthenticated local_owner local_restart local_not_durable | C5 verified tuple; no shared ownership; separate local single-owner random identity dies with process and never persists. |
| job_start job_get job_cancel strict_arguments requestor_context | Real registered gateway tools: start(tool_id,arguments,accept_task=true), get(handle), cancel(handle); no downstream ID/server/context arguments. |
| accept_task_required consumer_declaration no_host_declaration no_session_union no_elicitation | T1 declares gateway consumption per authorized call, not remembered upstream capability; T1 needs no host Tasks declaration or elicitation. |
| runtime_disable owner_get_after_disable owner_cancel_after_disable no_disable_auto_cancel | Stop creation/interactive dispatch while retaining authorized owner get/cancel and existing custody, independently of persistence. |

**test_broker_refusal_order** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| auth_missing auth_invalid | Stage 1: value-free HTTP 401, no lookup. |
| unqualified_route unknown_revision route_policy scope_denied audit_unavailable scan_unavailable | Stage 2: -31003 unqualified_route/access_denied/unavailable respectively; no effect or lookup; audit/scan availability precedes route and policy under the SL-0 amendment. |
| unknown foreign expired operation_denied definition_changed | Stage 3 after readiness: -31003 invalid_handle for unknown/foreign/expired; authenticated owner operation denial access_denied; changed definition definition_changed, intact quarantine. |
| budget observation_paused | Stage 4: budget_exceeded or observation_paused, custody retained; reserve before effect. |
| unsupported_result malformed_result interactive_task_unsupported | Stage 5: exact closed reasons, no ordinary success; T1-created input_required triggers at most one authorized cancel. |
| creation_uncertain cleanup_uncertain custody_reclaimed | Lost/unaddressable creation, unconfirmed cancel, finite handle-less reclamation; no stopped-work or replay claim. |
| invalid_params internal peer_error reserved_peer_code | Base -32602 Invalid params / -32603; peer errors fixed safe code under MODERN reserved-code rule; T1 refusal is isError tool result, never successful task. |
| owner_before_definition foreign_before_policy bytes_before_counts raw_before_decode audit_policy_collision audit_route_collision | Audit-policy and audit-route collisions return -31003 unavailable before lookup or mutation; other collisions keep fixed Task operation refused and data.reason only; no foreign mutation or existence oracle. |

**test_broker_wire** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| sync_complete top_level_creation nested_task_refused wrong_method_resource wrong_method_prompt unsolicited undeclared_server | Real gateway start dispatch: complete remains valid; task requires qualified declaration and tools/call, top-level Task fields not nested task wrapper. |
| new_ids full_meta task_name_header no_legacy_task_params no_inbound_bearer | Fresh metadata/ID, private downstream taskId in Mcp-Name on get/cancel/update; no gateway handle downstream or arbitrary header/credential forwarding. |
| get_working get_completed completed_tool_error get_failed get_cancelled | Complete detailed task result; completed isError stays tool error; failed holds JSON-RPC error; cancelled terminal only on observation. |
| timestamps ttl_integer ttl_bool poll_integer poll_bool ttl_changes null_ttl conflicting_terminal terminal_regression | Validate timestamps, nonnegative ints without bool coercion, immutable terminal outcomes, changing TTL from creation and conflicting result/error refusal. |
| cancel_taskid_only cancel_ack_not_terminal cancel_once cancel_uncertain_marker modern_list_refused modern_result_refused | Only taskId and metadata, no force/notifications; sent marker before send and never auto-resend; no modern list/result route. |
| files_creation files_nested_result files_error files_status redaction truncation status_message post_policy_only | C7/Files admission and current output policy precede observers/storage/output; no raw error/status persisted. |
| task_name_header_no_log | Use a synthetic private downstream ID in Mcp-Name through real get/cancel transport; assert no raw or hashed ID/header value reaches DEBUG request logs, audit, traces or public diagnostics. |

**test_broker_custody** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| reserve_before_dispatch bind_before_await random_handle independent_handle private_context | Reserve operation/cleanup quota first; bind returned ID before next cancellable await, 256-bit independent handle; private derived context, caller context grants nothing. |
| prompt_return no_initial_poll creation_cancel_window creation_lost_response oversized_id | Return promptly under R1, lost ID never replay; overlong ID no truncated header/adoption, bounded handle-less uncertainty with cleanup impossible. |
| concurrent_get reauthorize_waiters owner_rotation delivery_reauthorize cross_origin | One get per handle; shared result only after each caller independently reauthorizes; same-principal rotation and no cross-origin disclosure. |
| cancel_before_send cancel_after_send held_cleanup late_result surviving_b | Retain custody across cancellation/write failure and real held transport close, no replay or cross-request cancellation. |
| t1_input_required | T1-created noninteractive task: typed refusal plus one authorized cancel. |
| handleless_horizon handleless_reclaim_no_send | One-hour immutable horizon, no renewal; reliable expiry releases quota without network/stop claim. |
| shutdown_budget shutdown_parallelism shutdown_sent_markers abrupt_loss policy_loss_cleanup | Non-durable graceful shutdown: 10s monotonic, two concurrent cancels max, authorized known IDs once; uncertainty after budget. No network after policy loss. |
| known_id_null_ttl_no_eviction known_id_abandon_gate | Known-ID active work cannot be deleted by terminal/handle-less timers; abandonment design is T-G3, no implementation invented here. |

**test_task_native_poll** (`tests/test_mcp_task_upstream.py`)

| Parameter IDs | Required paired observation |
|---|---|
| null_ttl_window attempts_720 window_hour explicit_new_window reconnect_no_renew timer_no_renew cancel_observation | Actual native T2 observation stops after 720 attempts or one hour, including null TTL; only explicit owner action opens a new window. Reconnect/timer never renews it; cancellation acknowledgement is not completion. Inject small limits/clocks for non-slow tests. |

**test_broker_legacy** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| list_invisible get_invisible result_invisible cancel_invisible owner_invisible metadata_invisible registry_invisible | Modern records never listed/addressed by legacy server-name/downstream-ID paths, including owner and raw metadata/registry. |
| legacy_20251125 legacy_20250618 legacy_20250326 legacy_20241105 | Existing task modes, ttl/pollInterval, connection-local bounds/pinning and forced teardown unchanged on all four versions. |

**test_broker_limits** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| principal_count global_count id_bytes nonterminal_bytes terminal_bytes bytes_before_count reserved_cleanup stricter_adapter no_active_eviction | Boundary and one-over through production constructors, at small injectable limits first; every bound table row has its own case. |

**test_broker_production_limits** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| principal_count global_count id_bytes nonterminal_bytes terminal_bytes | Slow exact-default repeats; no active/durable eviction, count/byte reservation includes uncertainty, no enormous local matrix. |

**test_task_store_refusal** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| store_busy store_unavailable store_version_unsupported store_rollback_detected store_key_unavailable store_corrupt | Stage 2d exact -31003 reason per condition in the store table; uniform failure for existing, foreign and random handles. |
| readiness_before_lookup bounded_readiness generation_change full_index_only aead_before_owner owner_before_definition | Authenticate every indexed live record before ownership index; no partial index/key/corruption oracle, revalidate changed store generation; bounded inability is store_unavailable. |
| permission_lock_collision metadata_format_generation_collision record_format_generation_collision record_generation_key_collision record_key_tag_collision tag_definition_collision | Permission/symlink/0700 validation precedes opening the stable lock: unsafe path plus competing lock => store_unavailable, no lock open; safe path with held lock => store_busy. Remaining stage 2d collisions follow the ordered ladder; tag corruption beats record-specific changed-definition diagnosis, never compare unauthenticated plaintext. |
| definition_changed policy_revoked ordinary_startup retained_bytes unsupported_platform | After readiness/equality: quarantine intact on changed definition/policy, no server-name rebind; all unusable-store outcomes disable resume only and ordinary startup works. |
| auth_before_store route_before_store audit_before_store policy_before_store | With the real store broken/unavailable: auth failure returns HTTP 401 before any store access; installed-route ineligibility returns unqualified_route before store access; scoped audit/scan failure returns unavailable before route/policy/store work; a route policy/scope denial returns its policy refusal before any store access, so a denied caller cannot probe store health (store_busy/store_corrupt/store_rollback_detected). Count zero store reads/effects; static uninstalled methods retain -32601. |
| metadata_key_rollback_collision metadata_mac_rollback_collision | Metadata key unavailable beats alleged rollback; invalid metadata MAC beats alleged stale epoch. Record generation rollback beats record-key absence; absent record key beats untestable AEAD error. Distinct M/R sub-ladders; no ownership access. |
| record_header_corrupt_not_rollback | A lower generation header without a complete-envelope match to an earlier authenticated committed digest is not R3 rollback; with the key available R5 returns store_corrupt. Metadata-format beats M4 stale epoch; record-format beats R3 proven generation rollback. |

**test_task_store** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| state_location no_project_path directory_0700 file_0600 owner_acl symlink unsafe_existing permissions_unsupported | Operator application-state path, XDG user fallback; owner-only path/files/ACL, refuse unsupported semantics and unsafe preexisting entries. |
| stable_flock second_process no_lock_recreate lock_lifetime | Exclusive stable OS flock for full lifetime; second owner store_busy, never unlink a held lock; real multiprocess controls designated-host only. |
| versioned_bounds quota_before_create creation_intent id_before_handle | Bounded versioned format; reserve memory/disk, persist intent before dispatch and mapping before exposing durable handle. |
| temp_write file_fsync rename directory_fsync same_directory crash_intent crash_after_peer crash_mapping_write | Crash injection at each atomic-write boundary; recover uncertainty, never rerun original tools/call or publish uncommitted durable handle. |
| write_failure_known_id cleanup_once store_unavailable | After learning ID, write failure retains in-memory custody and one authorized cleanup cancel; do not claim committed handle. |
| protected_payload no_bearer no_answers no_response_hash no_plaintext_fallback | Encrypt principal/operation/arguments/context/ID/state/mapping/post-policy payload/schema/expiry; never persist reusable credentials, answer/inputResponses or answer hashes even encrypted. |
| aes256gcm key_external nonce96 fresh_rewrite fresh_migration fresh_rotation | Operator 256-bit key outside store/project, CSPRNG 96-bit fresh nonce per write and rewrite, no key logging. |
| aad_version aad_record_id aad_origin_id aad_key_id aad_nonce aad_generation aad_length aad_filename | Authenticate all header fields and canonical filename, opaque origin ID reveals neither endpoint nor principal; tampering fails closed. |
| missing_key unknown_key rotation_old_keys migration_no_destructive | key_id unavailable is store_key_unavailable; rotation keeps old keys until safely migrated, fresh nonce/generation, preserve recovery bytes. |
| protected_timestamps sent_cancel sent_update uncertainty cleanup_state | Persist lifecycle/expiry/cleanup/sent markers, never reset a cancel/update intent after crash. |
| offline_init_empty offline_init_existing root_separation rotation_metadata crash_rotation | D1/D2 proposals: initialize only verified empty state under stable owner lock; refuse reinitialization over records/missing root; prove separate rollback domain, metadata-key rotation recovery and preservation of sent/consumed markers with fresh AEAD nonce/generation. |
| rotation_same_key_id rotation_same_key_bytes rotation_lock rotation_integrity rotation_audit key_id_grammar | Reject equal cross-role IDs or resolved bytes/aliases; rotation requires stopped-gateway owner lock, whole-store integrity and scoped audit before writes. Invalid noncanonical/overlong key IDs fail before key lookup; test separators, controls and normalization attempts. |

**test_task_checkpoint** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| ledger_external checkpoint_independent facility_absent reserve_generation commit_digest finish_reserved | Generation ledger outside records plus independently protected rollback checkpoint under same lock; unavailable facility disables resume, no rollback-resistance claim. |
| old_generation unresolved_write digest_corrupt never_select_old | Earlier authenticated complete-envelope digest or unrecoverable transaction contradiction => store_rollback_detected; altered header/digest/tag without that historical match => store_corrupt; recoverable reservations complete; never choose an older good copy. |
| missing_live extra_file resurrected_file generation_mismatch no_rebuild_from_disk | Checkpoint authenticates whole live set in both directions before lookup; no inferred deletion or rebuilding trusted checkpoint from untrusted files. |
| create_reserve_live_set deletion_intent unlink directory_fsync deletion_commit finish_recorded_delete | Creation and deletion transactions reserve expected digest/live entry; only recorded recovery may complete unlink/tombstone without replay. |
| delete_io delete_inconsistent deletion_rollback compaction_live_set compaction_generation_root | Deletion IO => store_unavailable, inconsistent state => rollback; compaction preserves authenticated set/root and resurrection defense. |
| quarantine_repair_gate offline_repair_live_set coordinated_rollback_scope | T-G2 must define operator repair before persistence ships; independently restored records detected, coordinated rollback of all trusted storage explicitly outside threat model. |
| ledger_tampered checkpoint_tampered | Forge or remove integrity authentication on ledger/checkpoint bytes, including a forged generation/live-set entry: fail closed before lookup and preserve original evidence, with no rollback acceptance, live-set forgery or reconstitution from records. D1 proposes store_corrupt for forged/unsigned metadata, store_key_unavailable for missing metadata keys, store_unavailable for missing trusted facilities, and store_rollback_detected for authenticated stale state. Panel ratification precedes implementation; never treat a valid MAC as proof against rollback. |
| metadata_key_missing metadata_domain_swap ledger_stale checkpoint_restore_exact checkpoint_no_rebuild compaction_resurrection | D1/D2 proposed controls: unavailable metadata key refuses store_key_unavailable; bad domain/store identity or MAC refuses store_corrupt; signed stale ledger refuses rollback. Restore only independently trusted current checkpoint, never rebuild from record/ledger copies; old files remain rejected after compaction. |
| nonlive_before_count complete_envelope_digest | Authenticate checkpoint/ledger before record enumeration; first non-live filename yields rollback even above 4096 entries. Digests cover complete canonical envelope including header/tag/MAC; payload-only hashing cannot pass. |
| startup_reserved_write_complete startup_reserved_delete_complete startup_reserved_contradiction | M4 admits a valid authenticated pending write/delete to bounded R verification and completion; finish exact target and live-set commit before lookup without replay. Contradictory target remains quarantined; no gen1 fallback. |

**test_task_resume** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| http_restart reauthenticate reacquire_credential reauthorize_get reauthorize_delivery | Fresh auth after restart, reacquire effective downstream credential; stored identity is binding only, get-only reconciliation. |
| unknown_creation known_id_get no_original_replay cancel_sent update_sent | Unknown ID stays creation_uncertain; known ID reconciles via authorized get; no creation/cancel/update replay. |
| format revision origin key policy downgrade corrupt unreadable index_pressure | Validate format/bounds/integrity/origin/revision/key/policy; preserve bytes; page/refuse memory pressure without durable eviction. |
| local_binding_dead local_store_refused | Local process-bound ownership cannot enter durable store or resume. |
| abandon_handleless offline_stopped same_lock owner_identity confirmation audit_unavailable busy known_id_refused remote_refused | Only offline operator pmcp tasks abandon-uncertain --all-handleless; authenticated local owner, confirmation, same lock/gateway stopped, scoped audit; no known-ID/remote abandonment. |
| handleless_restart handleless_no_time durable_shutdown | Real store restart preserves immutable handle-less horizon and sent markers. Trustworthy expiry reclaims without network; uncertain clock pauses creation pending offline owner reclamation. Durable shutdown preserves records/markers without replay. |
| repair_exact repair_stale repair_missing_root repair_audit repair_lock repair_crash repair_markers abandon_known_confirm abandon_known_definition abandon_known_class abandon_known_owner abandon_known_audit abandon_known_integrity abandon_known_crash abandon_known_no_network abandon_known_resurrection | D3/D4 proposed production offline command controls: exact authenticated restore with reserved-target precedence only; stale/missing-root/audit/lock refusals preserve custody; crash completes recorded transaction without marker reset. Single known-ID/null-TTL abandonment requires confirmation, removed definition, correct class/local owner, healthy integrity and audit; deletion-crash and resurrection controls retain checkpoint consistency. Prove zero peer requests and unchanged handle-less known-ID refusal. |
| repair_reserved_reject_gen1 repair_reserved_delete inspect_read_only repair_ledger_component repair_extra_file repair_audit_after_commit repair_overcount archive_oversized archive_inspect archive_purge archive_key_separation archive_rotation abandon_known_unresolved abandon_known_terminal abandon_known_nonnull_ttl | Reserved target is exclusive: reject generation-1 backup when generation 2 is reserved; never restore a deletion target. Inspect changes no bytes; ledger restore follows reserved-target precedence. Extra-file selector cannot select live/reserved names. Over-count targeted repair remains bounded; audit failure after commit never rolls back. Oversized capture uses a bounded, explicitly partial metadata receipt and confirmation, allowing audited extra-file unlink or exact-target live replacement without full read/hash. Archive inspect/purge/rotation enforce separate quotas, role-separated keys and authenticated AES-GCM AAD; purge never touches live records. Known-ID abandonment refuses unresolved, terminal and non-null-TTL records without effects. |
| capture_max_valid_envelope capture_metadata_extra capture_metadata_live capture_metadata_declined archive_purge_full archive_rotate_full | Capture every maximum valid envelope within the derived 2 MiB cap. Oversized extra/live bytes yield acknowledged protected metadata-only evidence with at most 64 KiB partial-prefix digest, never complete digest; then audited unlink/exact-target replacement. Declined acknowledgement preserves bytes. Full 64 MiB archives still purge/rotate using workspace journal/staging with full live admission cap; crash retains journal until accounting completes. |

**test_task_retention** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| creation_lower_bound working_lower_bound delayed_terminal_20h deadline_24h downstream_cap policy_cap | Persist L from creation or latest working dispatch start; D=min(L+24h,E,P), uncertainty width O-L; 20h first poll leaves <=4h. |
| peer_future peer_missing peer_malformed peer_unverified peer_timestamp_no_extension | Peer lastUpdatedAt supplies no unverified clock authority and never extends D. |
| missing_l untrusted_l discontinuity lifecycle_violation expired_before_observation deliver_once | If L unreliable or D<=O, authorized first terminal delivery once, then no retained payload; deadline cleanup must not discard undelivered result. |
| monotonic retrieval_no_extend reboot_no_extend migration_no_extend unknown_restart_clock | Persist immutable L/D; trustworthy elapsed time only; uncertain restart withholds/purges terminal payload and expires forms, preserves active custody. |
| current_output_policy deadline_atomic bounded_sweep no_peer_poll known_active_preserved | Reapply policy at retrieval; at deadline atomically remove payload/state/handle with only content-free accounting; no terminal timer on active tasks. |
| ttl_increase_no_extension | A later larger peer ttl cannot extend earliest established E or D; persist the earlier deadline across retrieval/restart and expire at that earlier boundary. |

**test_task_native** (`tests/test_mcp_task_upstream.py`)

| Parameter IDs | Required paired observation |
|---|---|
| native_create native_get native_cancel no_json_text | Native SDK serialized top-level CreateTaskResult and detailed get; capability gating per request. |
| floor candidate missing_api ordinary_survives never_installed runtime_disabled_owner | Installed SDK seam qualification; missing APIs/uninstalled => -32601; ordinary calls survive; runtime disable keeps installed owner get/cancel. |
| missing_tasks unknown foreign expired invalid_params internal | Native missing Tasks => -32021 before lookup; unknown/foreign/expired => -32602 invalid_handle; base input/internal errors. |
| t1_to_t2 t2_to_t1 same_handle explicit_cancel | Same broker handle/native taskId, identical owner/operation checks; no recreate. |
| upstream_name_handle downstream_name_id no_list no_result legacy_preserved | Upstream Mcp-Name gateway handle, downstream private ID; no modern list/result or translation into legacy task surfaces. |
| refusal_unqualified_route refusal_access_denied refusal_unavailable refusal_invalid_handle refusal_definition_changed refusal_budget_exceeded refusal_observation_paused refusal_unsupported_result refusal_malformed_result refusal_interactive_task_unsupported refusal_creation_uncertain refusal_cleanup_uncertain refusal_custody_reclaimed store_busy store_unavailable store_version_unsupported store_rollback_detected store_key_unavailable store_corrupt | Each named reason independently repeats its applicable broker/store triggers through native errors and T1 isError envelopes. Native invalid_handle is -32602; other feature/store reasons are -31003; exact fixed reason only, no successful envelope. Store errors are identical for owner, foreign and random handles. |

**test_task_interaction** (`tests/test_mcp_task_interaction.py`)

| Parameter IDs | Required paired observation |
|---|---|
| elicit_gate caller_form operator_workflow one_form forbidden_form credentials url sampling roots | Only ELICIT-qualified approved form and current caller declaration; exact ELICIT schema/privacy policy, no invented exception. |
| fresh_key deduplicate_get changed_key reused_peer_key second_round | Fresh gateway key mapping, repeat get does not redisplay, changed/malformed key => malformed_result; second form => repeat_round; retire and one authorized cleanup cancel. |
| accept decline cancel no_decline_content no_cancel_content | Atomically consume before update; exact action; decline/cancel no content then at most one task cancel even when update uncertain; zero protected effects. |
| wrong_key wrong_arguments wrong_action wrong_schema malformed_state pending_survives | Before expiry invalid response => malformed_result, pending key unchanged, no send; immutable original operation. |
| consume_before_dispatch duplicate_update consume_race update_uncertain crash_before_send crash_after_send | Persist consumption/sent intent once, no answer on disk; duplicate => repeat_update; unknown outcome update_uncertain then get-only reconciliation. |
| expiry_10m downstream_expiry no_poll_renew restart_clock consumed_before_expiry after_deadline_repeat expired_unconsumed expired_repeat retired_before_expiry | min(first observation+10m,E); consumed before deadline always repeat_update without cleanup, unconsumed after deadline always interaction_expired and one cancel; retired before deadline repeat_update. |
| abandon no_synthetic_accept unauthorized_cleanup cancel_uncertain | UI abandonment expires without fabricated answer; cleanup unauthorized/unconfirmed => cleanup_uncertain, not cancelled. |
| status_from_first_form error_suppressed terminal_receipt tool_error_receipt notifications audit logs answer_erasure | From first form onward fixed status/error and receipt-only results across all exposed surfaces/restart; no answer/default/state/key/principal or hash in logs/model/audit. |
| t2_interactive_safe_get foreign_update_no_burn owner_revocation_retires_key | T1 observation of approved T2 returns safe waiting status with no form/automatic cancel. Foreign update returns indistinguishable invalid_handle without key consumption or mutation; authorized owner can still submit once. Owner policy/scope revocation, after audit and private equality, returns access_denied and permanently retires the pending key; restoring policy cannot revive it; no unauthorized network cleanup. A definition change (definition_changed) retires the pending key the same way: restoring the old definition cannot revive it. |
| persisted_snapshot | Decrypt authenticated AEAD records using the fixture key and inspect protected payloads, not ciphertext substring absence: no answer/inputResponses, answer hashes or raw statusMessage. Explicitly permit required authenticated encrypted custody fields: principal tuple, opaque state, peer/gateway input-key mappings, schema/expiry, consumed/sent markers. Public surfaces remain scrubbed; required private custody is not a leak. |

**test_task_durable_limits** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| record_bytes payload_bytes store_bytes readiness_bound | Slow production-default store byte/readiness repeats; no quota eviction or unbounded scan. |
| metadata_bytes entry_scan_count replacement_reservation | Slow exact-default D1 repeats for 8 MiB metadata, 4096 entries and independent repair-workspace reservation, designated host only. |
| repair_headroom_full_live archive_quota | Slow exact-default full-live/workspace/archive capacity controls; no eviction, no use of unbounded free-space sampling as reservation. |

**test_tasks_closeout** (`tests/test_mcp_tasks_closeout.py`)

| Parameter IDs | Required paired observation |
|---|---|
| complete missing_id skipped_id failed_id mixed_head mixed_sdk missing_slow missing_wheel_receipt | Enter the actual scripts/tasks_closeout.py CLI with source-bound collection/JUnit/installed-location receipts. Complete passes; remove a required ID, supply a skipped/failed occurrence, mix heads/SDKs or omit production/wheel evidence and require a nonzero exit with the exact missing/invalid row. No endpoint/UI acceptance can be synthesized by this checker. |

**test_task_store_limits** (`tests/test_mcp_task_resume.py`)

| Parameter IDs | Required paired observation |
|---|---|
| record_bytes payload_bytes store_bytes readiness_bound durable_quota no_durable_eviction | Non-slow, injected small production bounds: at/one-over record, payload, live admission cap and finite readiness budget; reserve durable quota before effects, refuse exhaustion without evicting persisted/uncertain custody. Boundary refusal is store_unavailable for readiness, budget_exceeded for admission quotas. |
| metadata_bytes entry_scan_count replacement_reservation forensic_reservation | D1/D3 proposed non-slow at/one-over tests: bounded metadata and directory enumeration, transiently reserve simultaneous old/new transaction staging in the separate workspace for one serialized runtime or offline transaction, release only at durable commit/recovery completion, and switch an over-capture-cap file to metadata-only capture, refusing only on archive/workspace quota exhaustion or declined forensic-loss acknowledgement; no custody eviction. |
| repair_headroom_full_live archive_quota | A full 64 MiB live store retains the independently reserved 32 MiB workspace; runtime and offline staging borrow the workspace transiently; committed admission counts only live bytes and may never permanently consume that workspace. Separate 64 MiB archive exhaustion permits audited purge without touching live custody. Inject small limits for non-slow controls. |
| runtime_workspace_borrow | Reduced-limit runtime replacement borrows one bounded workspace reservation, counts only committed live bytes for admission, releases staging after durable completion and retains reservation across crash. Missing workspace returns store_unavailable, not live quota refusal. |

**test_task_interaction_limits** (`tests/test_mcp_task_interaction.py`)

| Parameter IDs | Required paired observation |
|---|---|
| input_fields input_enums input_message input_schema input_response input_state input_arguments input_depth input_record input_principal input_global input_global_bytes | Non-slow at/one-over tests using reduced production limits for inherited ELICIT bounds and shared accounting, including tombstones/retained cleanup; no active eviction. SL-4 owns this integration; ELICIT owns the underlying API. |

**test_task_interaction_production_limits** (`tests/test_mcp_task_interaction.py`)

| Parameter IDs | Required paired observation |
|---|---|
| input_fields input_enums input_message input_schema input_response input_state input_arguments input_depth input_record input_principal input_global input_global_bytes | Slow exact-default repeats of the corresponding fast input limits, booked host only; no omitted input_* case. |

**test_task_interaction_native** (`tests/test_mcp_task_interaction.py`)

| Parameter IDs | Required paired observation |
|---|---|
| native_update_ack missing_form safe_interactive_get refusal_interaction_expired refusal_repeat_update refusal_repeat_round refusal_update_uncertain refusal_malformed_result refusal_interactive_task_unsupported refusal_access_denied refusal_unavailable | Each reason is a separately collected production native HTTP case returning -31003 with its exact fixed reason; no successful task envelope. native_update_ack serializes the complete empty acknowledgement; missing_form refuses before lookup; safe_interactive_get returns fixed waiting status via T1 without presenting a form or cancelling approved T2 work. Repeat relevant interaction triggers, including duplicate/expired/uncertain and authorization/availability collisions. |

**test_broker_poll** (`tests/test_mcp_task_broker.py`)

| Parameter IDs | Required paired observation |
|---|---|
| access_only no_catalog_timer interval_min interval_absent interval_peer_longer early_cached global_two single_handle stop_terminal stop_expiry stop_auth | T1 access-driven real broker polling: no background catalog timer; max(1000ms, peer interval), absent 5000ms; one per handle/two global, cached early status, stop on terminal/expiry/auth loss. Test coalesced waiters with independent reauthorization. |

**test_task_native_production_limits** (`tests/test_mcp_task_upstream.py`)

| Parameter IDs | Required paired observation |
|---|---|
| poll_attempts | Slow constructor-default 720-attempt bound via actual attached native observer, with controlled clock and loopback fixture; one-over must stop without extending the observation window. |

## Verification

These are **future execution commands**, not evidence that any test exists or passed. This planning PR runs only the consistency checker and documentation checks. After the external gate and packet freeze, record one declared serial sequence: per-packet failing-first then green on SDK 2.2.0, then SDK 2.3.0; each implementation change runs the full standing guard files on both legs. Installed-wheel jobs must prove imports outside the checkout and actual registered/serialized native APIs at the floor and candidate; absent facilities disable only the new route. No network installs or shared-environment changes. The prepared candidate overlay, if used for source tests, is local and first in PYTHONPATH; it is not installed-wheel evidence.

Follow [verification-template.md](verification-template.md), AGENTS.md and CONTRIBUTING.md. Check available memory, pressure, load and effective cgroup limits before every run. Narrow serial affected files only on shared development compute; no full suite, workflow/shell-parser guard, differential, mutation, scaling, actual multi-process crash battery or production-size run there. Those require a coordinator-booked designated host with exclusive project admission, an explicit memory cap based on measured footprint, no unbounded workers, and retained job handle/log/completion status. Agents may not use a private host without that booking. No real peer, manifest refresher or GatewayServer.initialize spawning providers. Unexpected hang/kill is failed or unverified evidence, never an automatic retry loop.

Set absolute prepared `PMCP_PHASE_PYTHON`, expected `PMCP_PHASE_SDK`, private durable `PMCP_PHASE_EVIDENCE`, and a receipt path `PMCP_PHASE_GATE_RECEIPT` **only after coordinator admission**. The existence check below is a run interlock, not proof that a self-created receipt authorizes work. Choose one SDK at a time; clear any inherited PYTHONPATH or set `PMCP_PHASE_PYTHONPATH` explicitly to the reviewed source/overlay locations. Installed-wheel runs must omit source-tree paths and independently assert the installed location.

```bash
tasks_test() (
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
V0() { tasks_test t1 tests/test_mcp_task_broker.py -m "not slow"; }
V1() { tasks_test store tests/test_mcp_task_resume.py -m "not slow"; }
V2() { tasks_test native tests/test_mcp_task_upstream.py -m "not slow"; }
V3() { tasks_test interactive tests/test_mcp_task_interaction.py -m "not slow"; } # qualified ELICIT handoff required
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
G() { tasks_test guards "${phase_guards[@]}" -m "not slow"; }
V5C() { tasks_test inventory tests/test_mcp_tasks_closeout.py -m "not slow"; }
C() { tasks_test collection tests/test_mcp_tasks_closeout.py tests/test_mcp_task_broker.py tests/test_mcp_task_resume.py tests/test_mcp_task_upstream.py tests/test_mcp_task_interaction.py --collect-only -m ""; }
P() { PMCP_PHASE_TEST_TIMEOUT=700 tasks_test production tests/test_mcp_task_broker.py tests/test_mcp_task_resume.py tests/test_mcp_task_upstream.py tests/test_mcp_task_interaction.py "${phase_guards[@]}" -m slow; } # designated-host booking only; 700 s/test
```

No fixed `--basetemp`; evidence stays outside scratch. `--keep-temp` is opt-in before the run and requires owner/purpose/retention deadline and later owned-path cleanup. The EXIT trap records version-probe failures as well as pytest failures, and env -i preserves the selected TMPDIR. Preserve runner exit status and scratch-retention diagnostics; never pipe away failures. Use per-test timeouts and a host-approved bounded outer process supervisor. P uses an explicit 700-second per-test timeout under the booked host supervisor and memory cap; normal tests retain 45 seconds. G includes the frozen MODERN regression files with slow rows excluded; P executes those slow rows too. No lane may change IF-0-MODERN-1 behavior without a reviewed contract amendment. The exact production run includes all slow IDs, not a `-k` omission. Each implementation packet also owns the affected existing guard inventories named by G, plus README/help/CHANGELOG in the shared documentation slot. Source changes update those inventories, run ruff lint/format and single-file mypy, and add README/help/CHANGELOG migration entries in the serialized documentation slot. Persistence additionally needs security documentation. No behavior changelog is needed for this planning-only PR.

**Closeout collection/JUnit gate.** C collects every module with `-m ""` so slow IDs cannot silently disappear. For each literal family row above, expand `module::family[id]`; require the complete expected set in collection output, and exactly a passing, non-skipped JUnit outcome for each required ID from that SDK and source tree. Extract JUnit module/classname plus case name and reject failure/error/skipped even if another occurrence passed. Validate SDK/head/import-location receipts before combining packet files; do not combine different SDKs or source heads, or include intentional red runs as green evidence. Compare both generated per-ID tables, record every mapped/deferred row explicitly and fail on missing or unexecuted required cases. Production rows remain slow-pending until P executes on the booked host; collection alone cannot close them. Native UI/pilot rows cannot be marked done by JUnit. Implement the mechanical comparer `scripts/tasks_closeout.py` as part of the closeout packet, with the `test_tasks_closeout` falsifiers; run `check_plan_consistency` first and require zero blocking and zero unproven families.

The closeout writer implements and qualifies this exact verifier CLI, then runs `V5C` before the inventory comparison. Supply only explicitly selected green run directories for this SDK/tree; the evidence root may also contain red runs, so never glob it blindly. The comparer checks every run's `head`, JSON `version.log`, selectors, exit status, collection and JUnit, plus installed-wheel import-location receipts. A passed-but-skipped or absent required parameter is a failure; packet logs cannot substitute for JUnit.

```bash
"$PMCP_PHASE_PYTHON" scripts/tasks_closeout.py \
  --plan plans/phase-plan-v14-TASKS.md \
  --sdk "$PMCP_PHASE_SDK" --head "$(git rev-parse HEAD)" \
  --collection-run "${PMCP_PHASE_COLLECTION_RUN:?C receipt directory}" \
  --green-runs "${PMCP_PHASE_GREEN_MANIFEST:?explicit manifest of green run directories}" \
  --wheel-receipts "${PMCP_PHASE_WHEEL_MANIFEST:?installed-wheel receipt manifest}" \
  --require-slow --output "$PMCP_PHASE_EVIDENCE/inventory-$PMCP_PHASE_SDK.json"
```

## H-T — owner-only private OQ5 qualification

After the accepted public OIDC gate, MODERN endpoint receipt and applicable implementation packets, the owner verifies pinned package bytes and reads that verified package's README/help to identify supported HTTP and task behavior; do not invent task support or tool/flag names. Start only literal 127.0.0.1 listeners on distinct ephemeral ports and verify effective binds. If no loopback bind or suitable Tasks workflow exists, stop and record unsupported; no wildcard fallback or substitute provider. Actual commands, effective host build/runtime/model/task eligibility/flags/organization settings/manual approval mode and endpoints stay in private evidence. No real pilot runs on shared development compute.

For each SDK leg compare direct peer versus gateway creation, status, polling, cancellation acknowledgement and observed terminal outcome. The researcher starts via T1, collects/cancels only by gateway handle, then observes the same handle in actual native T2 UI without recreating work. Verify cross-principal refusal, rotation and scope loss; no downstream ID/state/context in model output, DEBUG or audit. Enable durability separately and prove authenticated HTTP restart/get-only reconciliation, lost creation response without replay, cancellation/update sent markers, terminal receipt classification and downstream-expiry/24-hour retention behavior. Synthetic-clock fixtures prove the complete deadline algorithm; the owner receipt must state the actual elapsed retention observation rather than claiming a 24-hour live run from them.

Interactive qualification additionally waits for completed ELICIT/H-E. Repeat review/edit/accept/decline/cancel, one question presentation, one update per key, no answer in post-form status/error/result/notification/log/audit or disk snapshot, and zero protected effects on decline/cancel. Record cleanup acknowledgement separately from terminal observation and uncertainty. Native unsupported APIs/UI leave EC-TASKS-3 open even if T1 works. Local process-lifetime death is a separate control, not a durable ownership exception.

Private `.dev-skills/evidence/v14/TASKS/<run>/host-acceptance.md` contains a section per SDK with head/import location, pin/integrity, actual invoked operation, exact private commands and observed binds, identity gate result (no tokens/principal values), T1/native addressability, lifecycle/effect counts, auth/refusal/sentinel controls, observed cleanup outcome, store format/key/checkpoint facility identifiers without key material, restart/retention evidence, known limitations and failures. No answers, reusable credentials or raw peer errors in receipts. A runner-stamped amendment binds observations to the ECs. Actual endpoint/UI support is never inferred from Everything or host version labels.

## Contract gaps and required decisions

- **T-G1 — amendment drafted, ratification pending**: The Tasks stage table now uses auth → audit/scan → route → handle-independent policy → store readiness/integrity → lookup/ownership. Audit collisions return unavailable without mutation; `policy_before_store` refuses without probing store health. SL-0.3 awaits panel acceptance.
- **T-G2 — proposed D1–D3, not yet ratified**: [Operational proposals](../specs/mcp-tasks.md#sl-0-operational-proposals--panel-ratification-pending) specify independent trust locations and metadata authentication, integrity reasons, bounded readiness/accounting, offline initialization/rotation and exact-checkpoint repair. The contract owner owns panel ratification and any revisions before store implementation. No trustworthy checkpoint/key facility means no persistence; a corrupted root is not rebuilt from records.
- **T-G3 — proposed D4, not yet ratified**: The separate single-record offline known-ID/null-TTL abandonment proposal requires authenticated whole-store readiness, local owner confirmation, permanent-definition-removal attestation, scoped audit and checkpoint-preserving deletion. It sends no network request and makes no stop claim. All other active custody remains retained; the existing handle-less command must still refuse known IDs.

- **T-G4 — restart clock**: The Tasks open-items section defers a persisted UTC high-water mark. This is nonblocking only when the specified conservative fallback is implemented and qualified: withhold/purge terminal payload and expire interaction on uncertain time, never extend retention or delete active custody. Claiming durable time continuity instead requires a separately reviewed design and tests.
- **T-G5 — stale anchors corrected**: The Tasks follow-up now consumes frozen adapter integer/sentinel rules and refers to `sanitize_public_auth_url` by symbol. No auth behavior changes.

- **T-G6 — pilot support**: the profile explicitly leaves actual task/native-host eligibility unknown. If the pinned candidate cannot provide the workflow, H-T fails and the owner must select/approve a new pinned input through an amendment. Fixtures cannot close this gap and the plan invents no external invocation.

## Acceptance Criteria

- [ ] EC-TASKS-1 — Owner-handle start/get/cancel, exact modern semantics, prompt custody, bounded polling and no uncertain mutation replay. Per-packet V0 and G plus booked production controls; H-T proves the researcher workflow. Proving/falsifying families: `tests/test_mcp_task_broker.py::test_broker_gate`, `tests/test_mcp_task_broker.py::test_broker_refusal_order`, `tests/test_mcp_task_broker.py::test_broker_wire`, `tests/test_mcp_task_broker.py::test_broker_custody`, `tests/test_mcp_task_broker.py::test_broker_poll`, `tests/test_mcp_task_broker.py::test_broker_limits`, `tests/test_mcp_task_broker.py::test_broker_production_limits`.
- [ ] EC-TASKS-2 — All four legacy revisions, task modes and separate registry/connection semantics preserved; modern records invisible and unaddressable via every legacy route, even to their owner. Proving/falsifying families: `tests/test_mcp_task_broker.py::test_broker_legacy`.
- [ ] EC-TASKS-3 — Independent handles, authenticated origin ownership, protected restart custody, native UI, conservative 24-hour retention and separately qualified one-round interactive privacy. V1/V2/V3/G/C, installed wheels, booked P and H-T required; T1 alone cannot close. Proving/falsifying families: `tests/test_mcp_task_resume.py::test_task_store_refusal`, `tests/test_mcp_task_resume.py::test_task_store`, `tests/test_mcp_task_resume.py::test_task_checkpoint`, `tests/test_mcp_task_resume.py::test_task_resume`, `tests/test_mcp_task_resume.py::test_task_retention`, `tests/test_mcp_task_upstream.py::test_task_native`, `tests/test_mcp_task_upstream.py::test_task_native_poll`, `tests/test_mcp_task_upstream.py::test_task_native_production_limits`, `tests/test_mcp_task_interaction.py::test_task_interaction`, `tests/test_mcp_task_resume.py::test_task_durable_limits`, `tests/test_mcp_task_resume.py::test_task_store_limits`, `tests/test_mcp_task_interaction.py::test_task_interaction_native`, `tests/test_mcp_task_interaction.py::test_task_interaction_limits`, `tests/test_mcp_task_interaction.py::test_task_interaction_production_limits`. Closeout gate: `tests/test_mcp_tasks_closeout.py::test_tasks_closeout`.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surface: `specs/mcp-tasks.md`
- evidence paths: `.dev-skills/evidence/v14/TASKS/`
- redaction posture: `metadata_only`
- downstream handling: qualified IF-0-TASKS-1 only after T1/T2, booked store/crash/bounds and owner H-T evidence. Land the ratified refusal-order amendment and panel-ratify SL-0’s offline recovery/known-ID abandonment designs before relying on them; do not silently broaden the accepted contract.

Missing/malformed code evidence is non-human `blocker_class=contract_bug`; absent public identity infrastructure, actual peer/native UI support or owner receipt is an explicit external gate. Runtime implementation must document new disk persistence and disable/rollback/recovery behavior in CHANGELOG/security docs. This planning PR changes no defaults, source, tests or canonical contracts.
