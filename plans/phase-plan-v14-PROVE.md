---
phase_loop_plan_version: 1
phase: PROVE
acceptance_criteria_count: 3
task_summary: Qualify both wire roles on SDK 2.2.0 and 2.3.0, gate isolated doctor probes on target eligibility, and publish the reviewed matrix.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: e31f80b65a4b0729a783bec6b6eb91f506e15f728c2a19d511926845d1cd8445
---
# PROVE: Wire qualification and isolated diagnostics

## Context

Deliver C3 (wire evidence) and C8 (operator diagnostics) in packets P1–P3. PMCP serves upstream clients through the SDK and speaks to downstream peers through its own client manager. A successful upstream discovery request says nothing about the downstream role. Start P1 on the 2.2.0 lock alongside REPAIR. P2 waits for P1 and R2. P3a may land as a modules-only PR after R6. P3b needs both P3a and R4. Full phase closeout consumes REPAIR. No owner decision is due here.

## Interface Freeze Gates

- [x] IF-0-PROVE-1 — Publish the SL-3 metadata-only JSON matrix at `docs/qualification/v14-wire-matrix.json`, keyed by PMCP role, peer protocol era, transport, actual SDK version and case. Record observed wire result or explicit unsupported/unknown, plus the proving selector. Doctor reports only versions observed on a fresh bounded probe for that server.
- [x] IF-0-VC-2 (plan-local) — The prepared interpreter asserts its SDK version before collection. Each supported matrix cell and the doctor entry point have an exercised control, a failing observable and a durable receipt.

## Lane Index & Dependencies

SL-0 — P1 wire baseline
  Depends on: (none)
  Blocks: SL-1, SL-3
  Parallel-safe: no

SL-1 — P2 serial SDK qualification
  Depends on: SL-0
  Blocks: SL-3
  Parallel-safe: no

SL-2 — P3a isolated probe module
  Depends on: (none)
  Blocks: SL-3, SL-4
  Parallel-safe: no

SL-4 — P3b doctor command integration
  Depends on: SL-2
  Blocks: SL-3
  Parallel-safe: no

SL-3 — Evidence and documentation closeout
  Depends on: SL-0, SL-1, SL-2, SL-4
  Blocks: (none)
  Parallel-safe: no

External gates require admission before machine dispatch. Hold SL-1 for R2, SL-2 for R6, SL-4 for R4 and SL-3 for REPAIR closeout, even when the in-phase graph reports a ready lane. After P1 lands, R6 owns the oracle transition in `tests/mcp2x/test_wire_baseline.py`. P2 uses the merged oracle for its checkout.

## Lanes

### SL-0 — P1 wire baseline

- **Scope**: Exercise both PMCP roles against the legacy initialize/session and modern 2026-07-28 discovery/per-request protocols on the current lock.
- **Owned files**: `tests/mcp2x/test_wire_baseline.py`, `tests/fixtures/mcp_wire/**`
- **Interfaces provided**: `two-role wire baseline`
- **Interfaces consumed**: `GatewayServer (pre-existing)`, `ClientManager (pre-existing)`
- **Parallel-safe**: no
- test: Drive the actual gateway HTTP app with a wire client, and the production downstream client against a controlled peer. Capture sanitized request/response expectations. Pair each rejected mismatch with an otherwise identical valid request.
- impl: Cover discovery versus initialize, version/method/name headers disagreeing with the body, private/zero cache defaults and shortened legacy idle expiry. Shorten `session_idle_timeout` in the fixture by monkeypatching `pmcp.transport.http.StreamableHTTPSessionManager` with `functools.partial`, following `test_legacy_sessions_reclaim_capacity` (`tests/test_transport_http.py:58`). Use the real app without editing `http.py`. Establish a session, expire it, observe 404, then initialize a new session and complete a fresh read. Count dispatches to exclude replay. Keep 2025-11-25 and earlier supported cases. For a modern-only peer that rejects legacy initialize with structured `-32022`, assert failed negotiation, zero ordinary calls and no modern discovery by ClientManager. Separately force an initialize success selecting an unknown revision. Pre-R6, `_send_initialize` (`src/pmcp/client/manager.py:5320`) records it and sends initialized. Assert this tolerated selection as unsupported modern behavior. R6 changes that oracle to `UnsupportedProtocolVersion` before initialized and preserves the legacy control. Use the same four role/era rows in P2.
- verify: V1 on locked 2.2.0. Assert HTTP status **and** JSON-RPC body on mismatches. The diagnostics header table `_KNOWN_HEADER_NAMES` (`src/pmcp/transport/http.py:396`) is descriptive and cannot supply the oracle.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | `tests/mcp2x/test_wire_baseline.py` | whole baseline file | V1 |
| SL-0.2 | impl | SL-0.1 | `tests/fixtures/mcp_wire/**` | (none) | V1 |
| SL-0.3 | verify | SL-0.2 | baseline | (none) | V1 |

### SL-1 — P2 serial SDK qualification

- **Scope**: Characterize released 2.2 floor and 2.3 candidate with P1 and R2's frozen SSE behavior before considering a lock change.
- **Owned files**: `tests/mcp2x/test_sdk_qualification.py`, `.github/workflows/sdk-qualification.yml`
- **Interfaces provided**: `released SDK matrix`
- **Interfaces consumed**: `two-role wire baseline`, `IF-0-REPAIR-1 (pre-existing)`
- **Parallel-safe**: no
- test: Use the production streamable HTTP path below and above the R2 byte limit. Expect the recorded transport/version enforcement status, typed failure where supported, pending-call cleanup, owner-task transport exit, closed HTTP client and successful fresh call with no replay. Exercise unchanged legacy SSE.
- impl: Add one standalone advisory job outside `ci-required`. Resolve isolated Python 3.10 environments for `mcp==2.2.0` and `mcp==2.3.0` and run them serially. The qualification test branches on the imported release: on 2.2 explicitly exercise and assert unsupported caller-settable enforcement, on 2.3 prove streamable enforcement. Both assert legacy SSE is unsupported. No skip/xfail can establish a result. The same test file must pass in the ordinary locked 2.2.0/Python 3.12 `test` job. Require Python 3.10 only in the qualification matrix. Run the same real gateway schemas on both with `get_tool_input_schema` unset. Exercise a valid and mismatched annotated `Mcp-Param`, record the response and actual `tools/list` fallback's policy/audit effects (including whether listing ran). Characterize differences per version. Qualify registration of custom handlers, extension declarations and upstream `server/discover` against both SDKs and record which APIs can serve S0. Save the metadata-only P2 handler/declaration/discovery rows with the version-matched JUnit in the P2 run receipt. Retain it for PR A and SL-3. S0 owns the startup fixture proving typed disablement with ordinary handlers working at the floor when an API is missing. Its success gates S0.
- verify: V2 on hosted CI, with Python 3.10 resolution and runtime, the exact 2.2.0 floor and the released `mcp==2.3.0` candidate. Preserve the existing range, install/minimum-version smoke, coverage and workflow guards. Use SHA-pinned actions, read-only permissions, a bounded job timeout and PR triggers without tags or privileged events, meeting `scripts/check_workflows.py`. Keep `test.yml`, guard files and `uv.lock` outside P2. A lock promotion needs a separate evidence-backed PR. The new filename is outside the current `release-diff-ack` guarded path list. If that guard subsequently matches it, the owner reviews the diff, applies `release-change-approved` and reruns the check. Structural guard failures require correcting the workflow itself. Later hook wiring needs signature proof and a serialized `server.py` slot. E2/T2 inherit the qualification pattern.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | `tests/mcp2x/test_sdk_qualification.py` | whole qualification file | V2 |
| SL-1.2 | impl | SL-1.1 | standalone workflow | (none) | V2 |
| SL-1.3 | verify | SL-1.2 | qualification job | (none) | V2 and workflow guard CI |

### SL-2 — P3a isolated probe module

- **Scope**: Probe only a preauthorized target on a disposable connection, within one monotonic deadline.
- **Owned files**: `src/pmcp/client/probe.py`, `tests/test_mcp_probe.py`
- **Interfaces provided**: `isolated probe report`
- **Interfaces consumed**: `R6 / IF-0-REPAIR-2 (pre-existing)`
- **Parallel-safe**: no
- test: Use modern-only, legacy-only, dual-era, malformed and silent peers. Assert independent HTTP closure or stdio child reaping on timeout/cancellation, no mutation/replay, and a subsequent read on a pre-existing live connection. Seed a synthetic secret and check report, stderr and logs.
- impl: Try discovery and legacy initialize on independent disposable connections within the budget. Preserve successful revisions even if the other attempt fails. Freeze report fields: `server` (selected alias), `transport` (streamable-http/sse/stdio/unknown), `modern_versions` and `legacy_versions` (observed wire revisions only, empty if unobserved), `modern_status` and `legacy_status` (observed/unknown), and `reason` (the first failure in attempt order, discovery before legacy initialize; none/unavailable/credential_unavailable/timeout/cancelled/malformed/unsupported). A dual-era verdict requires two successful exchanges. Omit URLs, headers, peer messages and credential values. No live manager/cache access.
- verify: V3a exercises the whole module file. P3a may merge after R6, independently of CLI availability.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | (none) | `tests/test_mcp_probe.py` | whole probe module file | V3a |
| SL-2.2 | impl | SL-2.1 | `src/pmcp/client/probe.py` | (none) | V3a |
| SL-2.3 | verify | SL-2.2 | probe module | (none) | V3a |

### SL-4 — P3b doctor command integration

- **Scope**: Wire `pmcp doctor --probe SERVER` through the existing eligibility checks before starting any process or connecting to a downstream.
- **Owned files**: `src/pmcp/cli.py`, `src/pmcp/cli_commands/doctor.py`, `tests/test_cli.py`, `tests/test_cli_doctor_probe.py`, `README.md`, `CHANGELOG.md`
- **Interfaces provided**: `doctor probe CLI`
- **Interfaces consumed**: `isolated probe report` from SL-2, `R4 CLI release (pre-existing)`, `run_status / status --probe eligibility (pre-existing)`
- **Parallel-safe**: no
- test: Enter the actual CLI parser and dispatch. Compare status and doctor for custom policy/config and project trust. Trap stdio spawn and HTTP connect on denied, unknown, self-referential, untrusted or credential-unavailable targets. Use one permitted synthetic target as positive control. Verify ordinary doctor retains its existing health checks with zero downstream probes.
- impl: Factor and reuse the eligibility pipeline in `run_status` (`src/pmcp/cli.py:1379`): same `--project`, `--policy` and `--config` handling, `PolicyManager`, active project trust-store root scoped around `load_configs`, project-config trust, `filter_self_references`, and `is_server_allowed`. Resolve only an eligible requested target. Honor `credential_unavailable` and `resolve_remote_headers` fail-closed (missing or unavailable references block the doctor probe). Pass only the approved effective definition to P3a. Preserve status behavior. Wire the parser (`doctor_parser`, `cli.py:641`) and `run_doctor` (`cli.py:2310`) to report the frozen fields. Use existing `--timeout` (default 3 seconds) across attempts. Keep ordinary startup probe-free.
- verify: V3b covers doctor/probe and status regressions. Document invocation, fields, refusals and deadline in the shared docs slot.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-4.1 | test | SL-2.3 | `tests/test_cli_doctor_probe.py` (new; all P3b cases, selected whole) | doctor/probe/status cases | V3b |
| SL-4.2 | impl | SL-4.1 | CLI, doctor and operator docs | (none) | V3b |
| SL-4.3 | verify | SL-4.2 | CLI regressions | (none) | V3b |

### SL-3 — Evidence and documentation closeout

- **Scope**: Publish IF-0-PROVE-1 for DESIGN after reviewed P1/P2/P3 and REPAIR closeout.
- **Owned files**: `docs/qualification/v14-wire-matrix.json`, `scripts/check_wire_matrix.py`
- **Interfaces provided**: `IF-0-PROVE-1`
- **Interfaces consumed**: `two-role wire baseline`, `released SDK matrix`, `isolated probe report`, `doctor probe CLI`
- **Parallel-safe**: no
- test: Feed the checker a complete fixture and copies with a missing/duplicate cell, a skipped selector or an unsupported observation labeled as a pass. Only the complete, correctly classified fixture exits zero.
- impl: Commit a metadata-only JSON object with `schema_version: 1`, `cells` and `probe`. Each cell carries role, peer era, transport, exact SDK, case, observed outcome, support classification and exercised pytest node ID. Transcribe observed outcomes from version-matched passing receipts. Keep unsupported/unknown observations explicit even when the test asserting them passed. Include the P3 fixed-field profile and selectors for each modern/legacy/dual/malformed/timeout control. Archive logs and JUnit privately, publish no addresses, workstation paths or payloads.
- verify: Run `python3 scripts/check_wire_matrix.py docs/qualification/v14-wire-matrix.json` in SL-3 and V4. The checker declares required keys independently of the submitted rows. For both 2.2.0 and 2.3.0 require both roles × both eras over streamable HTTP, with each applicable P1 case (discovery/handshake, header mismatch, cache, idle expiry/reinitialize and modern-only rejection). Require each P2 schema/header/fallback, handler/declaration/discovery and SSE enforcement case, including legacy SSE for both releases. Require the P3 controls. Reject absent/duplicate keys, empty selectors, skipped cases, unrecognized observations and any capability marked supported on an unknown or unsupported observation. An expected rejection can establish the corresponding refusal behavior. In particular, caller-settable SSE enforcement is unsupported on 2.2.0 streamable and both legacy SSE cells. Reconcile the workflow receipts against each row, including the version log, JUnit and wire observation. Compare P3b's README and CHANGELOG with the accepted CLI behavior and record `no_doc_delta` for each only if it matches. Resolve differences in the serialized docs slot before closeout.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-3.1 | test | SL-0.3, SL-1.3, SL-2.3, SL-4.3 | `tests/fixtures/wire_matrix/`, `tests/test_check_wire_matrix.py` | (none) | exercise checker |
| SL-3.2 | impl | SL-3.1 | tracked matrix and checker | (none) | check_wire_matrix.py |
| SL-3.3 | verify | SL-3.2 | matrix, receipts and docs | (none) | V4 |

## Verification

Future checks use prepared interpreters by absolute path. Narrow packets default the floor to the worktree venv. For V2/V4 the CI job supplies both Python 3.10 environments and saves the resolution receipt. Read the roadmap Verification section for headroom, shared-host admission and worker caps. Use the scratch runner in an isolated process environment. Record checkout, owner, job, selectors, exit status and JUnit outside scratch. Remove only the recorded isolation directories after confirming children have exited. Failure or interruption cannot supply a passing receipt.

```bash
prove_begin() {
  umask 077
  prove_root="$(pwd -P)/.dev-skills/evidence/v14/PROVE"
  mkdir -p "$prove_root" && prove_run=$(mktemp -d "$prove_root/run-XXXXXXXX") &&
    printf 'Evidence: %s\n' "$prove_run"
}
prove_test() (
  set -eu
  py=$1 expected=$2 label=$3 mode=$4
  shift 4
  trap 'rc=$?; printf "%s\n" "$rc" >"$prove_run/$label.exit-status"' EXIT
  case "$py" in /*) ;; *) exit 2 ;; esac
  test -x "$py" || exit 2
  case_dir=$(mktemp -d) || exit 1
  printf '%s\n' "$case_dir" >"$prove_run/$label.isolation-path" || exit 1
  mkdir -m 700 "$case_dir"/{home,config,cache,tmp} || exit 1
  isolated=(env -i PATH="$(dirname "$py"):/usr/bin:/bin"
    HOME="$case_dir/home" XDG_CONFIG_HOME="$case_dir/config"
    XDG_CACHE_HOME="$case_dir/cache" TMPDIR="$case_dir/tmp"
    PYTHONNOUSERSITE=1 PYTEST_ADDOPTS=)
  "${isolated[@]}" "$py" -c '
import sys, mcp
from importlib.metadata import version
actual = version("mcp")
print(actual, sys.version.split()[0], flush=True)
if actual != sys.argv[1] or (sys.argv[2] == "matrix" and sys.version_info[:2] != (3, 10)):
    sys.exit("unexpected SDK or Python version")
' "$expected" "$mode" >"$prove_run/$label.version.log" 2>&1 || exit $?
  "${isolated[@]}" "$py" scripts/pytest_temp.py -- "$@" -q -n 0 \
    --junitxml="$prove_run/$label.xml" >"$prove_run/$label.log" 2>&1
)
prove_narrow() (
  : "${PMCP_SDK22_PYTHON=$(pwd -P)/.venv/bin/python}"
  : "${PMCP_SDK22_PYTHON:?prepared floor interpreter required}"
  label=$1
  shift
  prove_begin && prove_test "$PMCP_SDK22_PYTHON" 2.2.0 "$label" packet "$@"
)
prove_matrix() (
  : "${PMCP_SDK22_PYTHON:?prepared Python 3.10 floor required}"
  : "${PMCP_SDK23_PYTHON:?prepared Python 3.10 candidate required}"
  prefix=$1
  shift
  sse=tests/test_mcp_sse_limits.py
  prove_test "$PMCP_SDK22_PYTHON" 2.2.0 "$prefix-floor" matrix "$@" \
    "$sse::test_signature_gate_22_and_23" "$sse::test_invalid_limit_is_value_free" \
    "$sse::test_legacy_sse_reports_unsupported" &&
    prove_test "$PMCP_SDK23_PYTHON" 2.3.0 "$prefix-candidate" matrix "$@" "$sse"
)
V1() { prove_narrow P1 "$@"; }
V2() ( prove_begin && prove_matrix P2 "$@" )
V3a() { prove_narrow P3a "$@"; }
V3b() { prove_narrow P3b tests/test_cli_doctor_probe.py; }
V4() (
  prove_begin &&
    prove_matrix V4 tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py \
      tests/mcp2x/test_dependency_bounds.py tests/mcp2x/test_client_transport.py \
      tests/mcp2x/test_server_handlers.py &&
    prove_test "$PMCP_SDK22_PYTHON" 2.2.0 V4-module packet tests/test_mcp_probe.py &&
    prove_test "$PMCP_SDK22_PYTHON" 2.2.0 V4-cli packet tests/test_cli_doctor_probe.py tests/test_cli.py -k 'probe or doctor or status' &&
    python3 scripts/check_wire_matrix.py docs/qualification/v14-wire-matrix.json
)
```

V4 is the effective `automation.suite_command` after REPAIR and the three packets. Review the selected R2 node IDs at its handoff. Real below-limit/overflow/teardown/recovery cases run only on the candidate. Keep affected legacy, policy and redaction assertions and the hosted workflow guard/coverage results. Archive distinct V4 receipts, including explicit unsupported observations.

## Execution Notes

Land P1 and P2 separately. P3a can merge after R6, then P3b takes the CLI/docs slot after R4. SL-3 can publish the matrix in the final integration PR after consuming all producers. P2 hands its reviewed SDK receipt directly to early Skills design. Full DESIGN consumes the committed matrix. Repair writers have priority. An observed incompatibility requires an explicit outcome. Floor increases, lock promotion and host acceptance have separate gates.

## SL-3 publication receipt

- Matrix: `docs/qualification/v14-wire-matrix.json`, schema 1; 78 cells covering
  both roles, both eras, exact SDK releases 2.2.0/2.3.0 and the applicable P1/P2
  cases. The checker declares coverage and allowed observations independently.
  `tests/fixtures/wire_matrix/complete.json` is the committed positive fixture;
  `negative.json` contains copy-and-mutate negative fixtures exercised by
  `tests/test_check_wire_matrix.py`.
- P1/P2 source: successful `sdk-qualification` main push run `47140833476`,
  attempt `1`, merged head `c84b2a94755f6a9256309100a3603c65af941e93`.
  Its downloaded artifact records Python `3.10.22`, 33 passing floor cases and
  72 passing candidate cases, with 21 observed P2 rows per release and no skips.
  The matrix stores the artifact file digests and identity. Receipt reconciliation
  compares all P2 wire observations and both versions' P1/P2 selectors against
  sanitized JUnit hashes, exact SDK pins and runtime versions.
- Current floor recheck after the peer correction: 30 passing cases across the
  complete P1 and P2 files on SDK `2.2.0`, Python `3.10.21`, serial with isolated
  HOME/config/cache/temp. The peer self-test first failed on the old missing-header
  404; it now distinguishes missing session (400) from unknown session (404).
  The downloaded main artifact predates that test-fixture correction; its rows
  remain the published two-version observations. PR-head `sdk-qualification`
  run `47143137795` subsequently reran both releases with the corrected peer:
  33 floor and 72 candidate cases passed.
- P3: 147 passing cases, zero failures/errors/skips, across the complete
  `tests/test_mcp_probe.py` and `tests/test_cli_doctor_probe.py` on SDK `2.2.0`,
  Python `3.10.21`. The matrix records the fixed profile, 26 exercised controls
  and a digest of the private JUnit receipt. These include modern/legacy/dual,
  malformed, timeout/cancellation/cleanup, preserved live reads, ordinary doctor,
  permitted CLI entry and denied/unknown/self/untrusted/credential refusals.
  The existing CLI file's `probe or doctor or status` selection additionally
  passes 48 cases (60 deselected), using the same isolated serial runner.
- Panel qualifications: unsupported caller-settable SSE enforcement retains
  the SDK/HTTP-library 1 MiB (1048576-byte) default: the HTTP library supplies
  it on 2.2.0, while the SDK helper supplies it on 2.3.0 legacy SSE. The explicitly
  labeled `tolerated-unknown-selection` regression records the merged R6 refusal before
  initialized, not modern downstream support. README doctor/probe invocation,
  fields, refusals, deadline and exit behavior match P3b (`no_doc_delta`);
  CHANGELOG's doctor/probe entry also matches (`no_doc_delta`).
- Checker: 185 passing tests, including committed negative fixtures, duplicate
  JSON members, deeply nested input, bounded reads, strict receipt types and
  schemas, JUnit outcome/identity validation, SDK and probe receipt tampering,
  and value-free failure diagnostics. The published matrix also passes
  reconciliation with the actual downloaded SDK
  artifact and private P3 JUnit. Raw logs/JUnit remain private; only metadata
  and repository selectors are published.
- EC-PROVE-1..3 and the distinct **V4 integration gate passed** on the
  designated test host on 2026-12-03 at commit
  `96b126e66dbac8ae6e40060e47756201ab3e4d5d`, using Python `3.10.22`.
  V4-floor (SDK `2.2.0`): 75 passed; V4-candidate (SDK `2.3.0`): 114 passed;
  V4-module (SDK `2.2.0`): 92 passed; V4-cli (SDK `2.2.0`): 103 passed
  (60 deselected). All four reports have zero failures, errors and skips.
  The matrix records `integration.status: passed_v4`, the tested commit,
  per-label SDK/Python versions, counts and full JUnit SHA256 digests; the
  checker validates this metadata. The candidate used the locked constraints
  with only `mcp` and `mcp-types` changed to `2.3.0`.
- The V4 commit differs from the subsequent reviewed head `2dd013a` only in
  tests (the Python 3.12 deep-JSON diagnostic assertion). This closeout adds
  checker validation, checker tests, receipt metadata, the SSE fixture note
  and plan text. Runtime/package code under `src/` and dependency constraints
  are unchanged from the V4 commit. V4 was not rerun for these changes; the
  updated checker is tested separately and reconciles the archived SDK and
  probe receipts. No lock promotion or host qualification follows from this
  publication.

Reconciliation commands (downloaded artifact and private JUnit supplied by the
receipt owner; no operator configuration is needed by the standard-library
checker):

```bash
python3 scripts/check_wire_matrix.py docs/qualification/v14-wire-matrix.json
python3 scripts/check_wire_matrix.py docs/qualification/v14-wire-matrix.json \
  --sdk-receipt "$SDK_RECEIPT_DIR" --probe-junit "$PROBE_JUNIT"
# Prepared, isolated environment as in prove_test above:
prove_narrow SL3-checker tests/test_check_wire_matrix.py
```

## Acceptance Criteria

- [x] EC-PROVE-1 — reconfirmed by V4-floor and V4-candidate; proven by `V1 tests/mcp2x/test_wire_baseline.py`, falsified by accepting a mismatched envelope, serving an expired session or classifying a legacy-only downstream as modern. Path-entered controls send a matched request via the real gateway HTTP app and a fresh legacy read via ClientManager.
- [x] EC-PROVE-2 — reconfirmed by V4-floor and V4-candidate; proven by `V2 tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py`, falsified by a wrong imported SDK, unsupported case labeled supported, replay after overflow, or a header result attributed to a hook that was unset. Path-entered controls use the real SDK HTTP transport and gateway tool listing under each asserted version.
- [x] EC-PROVE-3 — reconfirmed by V4-module and V4-cli; proven by `V3a tests/test_mcp_probe.py` and `V3b`, falsified by a dual-era claim after one observed handshake, a denied target spawned or contacted, surviving timed-out child, disrupted live call or secret in output. Path-entered controls invoke the doctor dispatch and complete an independent live request after probe cleanup.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `no_spec_delta`
- target surfaces: `tests/mcp2x/`, `src/pmcp/cli_commands/doctor.py`, `src/pmcp/client/probe.py`
- evidence paths: `.dev-skills/evidence/v14/PROVE/`
- redaction posture: `metadata_only`
- downstream handling: `none`

Missing or malformed evidence yields non-human `contract_bug`. Exact host claims require the roadmap's host receipt and runner-stamped amendment. Proxy evidence requires a roadmap amendment.
