---
phase_loop_plan_version: 1
phase: MODERN
acceptance_criteria_count: 3
task_summary: Implement and qualify one operator-selected modern HTTP peer alongside legacy peers.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: e31f80b65a4b0729a783bec6b6eb91f506e15f728c2a19d511926845d1cd8445
---
# MODERN downstream HTTP adapter

## Context

Implement Phase 4 against the [ratified adapter contract](../specs/mcp-downstream-adapter.md). The [PROVE matrix](../docs/qualification/v14-wire-matrix.json) records 78 historical observations, including refused modern-only discovery on both SDK releases. Keep these observations intact. The release target is one explicitly selected streamable HTTP origin alongside the four negotiated legacy versions. Extension forwarding, subscriptions, modern stdio, strict application output validation, structured projection and fleet migration stay outside this phase.

## Interface Freeze Gates

- [ ] IF-0-MODERN-1 — Freeze the qualified config, manager dispatch, result admission and probe interfaces after M3 records both endpoint paths, SDK versions and legacy controls. Downstream lanes consume only the qualified routes.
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

REPAIR, PROVE and DESIGN precede M2. Record shared slot admission before integration. M2 takes types/loader/env/CLI after R5/R8. M1 takes manager and result_guard after M2 and R6. Declare changes to existing result-guard oracles before editing them. Preserve R6 defaults for E1 and T1. M3 takes probe/doctor and the single documentation slot after M1. For overlaps with S2/S1, E1/E2 and T1/T2 follow the roadmap order, skipping gated owners and appending arrivals behind the current writer.

## Lanes

### SL-0 — M2 operator configuration

- **Owned files**: `src/pmcp/config/modern.py`, `src/pmcp/types.py`, `src/pmcp/config/loader.py`, `src/pmcp/env_store.py`, `src/pmcp/cli.py`, `tests/test_mcp_modern_config.py`
- **Interfaces consumed**: ratified adapter contract (pre-existing)
- **Interfaces provided**: effective operator definition
- test: Write the named production-path pairs first and record their intended failures.
- impl: Freeze one immutable effective origin, revision, credentials binding and route allowlist. Exercise the effective loader and CLI. Defaults write no state. Project shadowing removes opt-in. Manifest, peer and incoming claims cannot enable it. Disablement withdraws descriptors and declarations, cancels pending work and invalidates ephemeral caches while preserving durable custody.
- verify: V0 below.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | tests/test_mcp_modern_config.py | `test_operator_gate` | V0 |
| SL-0.2 | impl | SL-0.1 | lane-owned integration files | (none) | V0 |
| SL-0.3 | verify | SL-0.2 | packet evidence | (none) | V0 |

### SL-1 — M1 manager dispatch and result admission

- **Owned files**: `src/pmcp/client/modern_adapter.py`, `src/pmcp/client/manager.py`, `src/pmcp/client/result_guard.py`, `tests/test_mcp_modern_adapter.py`
- **Interfaces consumed**: effective operator definition from SL-0
- **Interfaces provided**: qualified-fixture manager dispatch
- test: Write the named production-path pairs first and record their intended failures.
- impl: Use request-scoped httpx2.AsyncClient and a bounded SSE decoder behind ClientManager. Drive the public gateway route into a recording loopback peer and instrument dispatch, observer delivery, audit and cleanup. Run each oracle below at the production boundary.
- verify: V1 below.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | tests/test_mcp_modern_adapter.py | `test_discovery`, `test_mirrors`, `test_schema`, `test_limits`, `test_refusal_order`, `test_results`, `test_cancellation`, `test_cache` | V1 |
| SL-1.2 | impl | SL-1.1 | lane-owned integration files | (none) | V1 |
| SL-1.3 | verify | SL-1.2 | packet evidence | (none) | V1 |

### SL-2 — M3 qualification and publication

- **Owned files**: `src/pmcp/client/probe.py`, `src/pmcp/cli_commands/doctor.py`, `tests/test_mcp_modern_probe.py`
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
| limits | At limit succeeds and one over refuses without partial success. JSON body or SSE event 1 MiB, cumulative response 4 MiB, depth 64, nodes 65,536, pending 32 per peer. Schema 256 KiB, depth 64, nodes 16,384, ref edges 256. Catalog 256 entries, 32 pages, 4 MiB. Repeated cursor or incomplete catalog publishes nothing. Before decode check both inbound and generated mirrors at 32 parameter fields, 128 ASCII bytes/name, 2048 encoded bytes/value including Mcp-Name, 8192 aggregate including names. No truncation. Future Tasks IDs have a separate 1024 UTF-8 byte ceiling in T1; direct Tasks remains disabled for every ID length. Exercise tighter existing ceilings, bytes before counts/decoding, duplicate JSON members and non-finite numbers. |
| results | Drive tools/call, resources/read and prompts/get. Valid explicit complete passes even with application output-schema mismatch. Malformed protocol envelope, wrong ID or contradictory markers refuse before success. Missing discriminator passes only on negotiated supported legacy versions. Unknown/missing/disabled variants, input-required, upload and state-only refuse. Gate both declarations and direct extension calls including unknown revisions. R8 admits exact blobs or refuses whole response before scanning. Preserve ordinary redaction/truncation. Recursively drop Files metadata from discovery, listings, errors, progress and results before caches, observers, output, audit and logs. Check sentinel absence, fixed counts, unrelated metadata, opaque text, unsanitizable envelope refusal and zero transfer attempts. |
| cancellation | Two concurrent POSTs have distinct manager IDs and same-task context entry/exit per owner. Timeout/disconnect A, complete B once. Attribute progress per request, preserve control/body, inactivity and absolute ceilings. Delayed cleanup retains custody, late A discarded. Release pending on success, refusal, write failure, timeout and cancellation. Never issue legacy cancel, session create/delete, reconnect/resume or replay. Overflow SSE, then succeed on a new authorized call. Reject all 3xx without target contact. Fresh client per request, no cookie persistence or cross-principal connection reuse. |
| cache | Partition by verified issuer/claim name/original value, effective origin/definition, revision and policy generation. Rotate token, lose scope, change policy/definition, disconnect, expire freshness or invalidate. Reauthorize before hit/dispatch, refresh stale on access, fail closed on refresh loss. Private ttlMs 0, zero TTL polls. At 256 descriptors or 4 MiB evict only cache entries, preserve custody. Shared-secret and dedicated Skills loopback descriptors/catalogs/schemas die at request end. Across two requests retain Skills approval and approval_changed latch until its own reset. Neither mode grants personal state. Other unauthenticated routes refuse. Single-owner local stdio binding dies on restart. |
| refusal_order | Run every row below, with adjacent-stage collisions and a successful authorized sibling. Hidden/direct and excluded/direct cases use malformed mirrors to detect information leaks. |

| First applicable condition | Expected wire outcome |
|---|---|
| Raw ingress exceeds bound before authentication | Value-free HTTP 413 |
| Missing/invalid authentication | HTTP 401, no adapter reason |
| Missing operator gate, wrong revision/era/transport | -31004 unqualified_route |
| Current policy, hidden tool or principal mismatch | -31004 access_denied |
| Required audit unavailable | -31004 unavailable |
| Previously excluded tool | -31004 schema_unsupported before mirror inspection |
| Raw header bytes/counts | -31004 budget_exceeded before decode |
| Invalid/missing/extraneous mirror | HTTP 400 / -32020 header_mismatch |
| Schema/body/catalog/in-flight limits | -31004 budget_exceeded before parse/expansion |
| Newly rejected schema | -31004 schema_unsupported |
| Redirect | -31004 redirect_refused |
| Invalid JSON, envelope, ID or contradictory state | -31004 malformed_peer |
| Missing/unknown/disabled result variant | -31004 unsupported_result |
| Deadline expired | -31004 request_timeout |
| Caller cancellation | -31004 request_cancelled with usable writer, otherwise cleanup only |
| Loss after possible dispatch | -31004 outcome_uncertain |
| Pre-dispatch failure or stale refresh failure | -31004 unavailable |

Assert fixed message `Adapter request refused` and only data.reason for adapter errors. Also exercise unknown method -32601, unsupported version -32022, valid peer error preserving code with safe diagnostics, existing classified refusal and internal fault -32603. No peer text in diagnostics. Subscriptions remain gated: direct listen refuses, zero streams/queues allocated. Future propagation qualification owns the one stream/principal/origin, 32 gateway-wide, 256 notifications/1 MiB per stream limits.

### M3 endpoint controls

Use the OQ11 `@modelcontextprotocol/server-everything@2.4.0` integrity pin in the [DESIGN pilot inputs](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs). Owner verifies package bytes and explicit loopback binds on distinct isolated ports. Run direct discovery and an ordinary read-only operation on the pinned HTTP endpoint, then repeat through the opted-in gateway with the same peer and operation. Compare observed version, method, metadata, result class and effect counts. A refused direct discovery remains unsupported and blocks qualification. Compare legacy initialize/initialized and actual ordinary calls for 2025-11-25, 2025-06-18, 2025-03-26 and 2024-11-05 via controlled peers. Exercise legacy tool provenance, auth denial and secret redaction. Keep pilot/host receipts private and record failures or unknowns explicitly. No host acceptance by proxy.

## Verification

Run serially in prepared environments with isolated HOME and XDG config before imports/collection, npm config overrides unset, and no pytest worker addopts. Use only synthetic identities and loopback fakes for pytest. Record head, environment, exact selectors, outcomes, skips and private evidence directory outside runner scratch. Book heavy/production-limit runs on the designated test host. Run SDK 2.2.0 then 2.3.0 serially in their respective prepared environments for actual dispatch/mirror and probe controls. Keep each release’s logs separate. Planned commands in packet order:

```bash
set -eu
: "${test_process_home:?fresh private directory for this run}"
export HOME="$test_process_home" XDG_CONFIG_HOME="$test_process_home/config"
mkdir -p "$XDG_CONFIG_HOME"
while IFS= read -r var; do
  case "$var" in npm_config_*|NPM_CONFIG_*) unset "$var" ;; esac
done < <(compgen -e)
: "${test_evidence_dir:?private durable directory for this packet and SDK}"
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_modern_config.py -q --junitxml="$test_evidence_dir/V0.xml"
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_modern_adapter.py tests/test_mcp_result_guards.py -q --junitxml="$test_evidence_dir/V1.xml"
uv run --locked python scripts/pytest_temp.py -- tests/test_mcp_modern_probe.py -q --junitxml="$test_evidence_dir/V2.xml"
```

Use the prepared interpreter directly in the candidate environment so lock resolution cannot replace its SDK. Confirm installed distribution version before each run. Each packet PR records its new parameter IDs and failure observations. Full limit fixtures and both release runs require booked capacity. Report interrupted runs as unverified. Attach owner direct/gateway receipts separately at V2.

## Acceptance Criteria

- [ ] EC-MODERN-1 — A valid route reaches the peer once. Unauthorized metadata, network schema retrieval, partial catalogs or any incorrect refusal falsify the gate. Proving and falsifying pairs: `tests/test_mcp_modern_config.py::test_operator_gate`, `tests/test_mcp_modern_adapter.py::test_discovery`, `tests/test_mcp_modern_adapter.py::test_mirrors`, `tests/test_mcp_modern_adapter.py::test_schema`, `tests/test_mcp_modern_adapter.py::test_limits`, `tests/test_mcp_modern_adapter.py::test_refusal_order`.
- [ ] EC-MODERN-2 — One complete result reaches its authorized caller. Replay, cross-request leakage, an enabled extension or failed independent call falsifies the gate. Proving and falsifying pairs: `tests/test_mcp_modern_adapter.py::test_results`, `tests/test_mcp_modern_adapter.py::test_cancellation`, `tests/test_mcp_modern_adapter.py::test_cache`.
- [ ] EC-MODERN-3 — Both direct and gateway pilot receipts and all legacy controls are required. A missing direct observation, changed authorization/redaction/provenance or inferred support leaves the gate open. Proving and falsifying pairs: `tests/test_mcp_modern_probe.py::test_peer_controls`.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surface: `specs/mcp-downstream-adapter.md`
- evidence paths: `.dev-skills/evidence/v14/MODERN/`
- redaction posture: `metadata_only`
- downstream handling: document the exact qualified route, bounds, revisions and explicit refusals, then hand IF-0-MODERN-1 to feature owners. Missing or malformed evidence is non-human `blocker_class=contract_bug`. A changed contract requires review before reliance.
