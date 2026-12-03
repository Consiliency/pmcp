---
phase_loop_plan_version: 1
phase: PROVE
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ceeb33bb8a9dd8278188b97dd4594552469fecafd7a31a2aabec7171d8278e67
---
# PROVE: Wire qualification and isolated diagnostics

## Context

Deliver C3 (wire evidence) and C8 (operator diagnostics) in three PRs. PMCP serves upstream clients through the SDK and speaks to downstream peers through its own client manager. A successful upstream discovery request says nothing about the downstream role. Start P1 on the 2.2.0 lock alongside REPAIR. P2 waits for P1 and R2. P3 modules wait for R6, and its CLI integration also waits for R4. Full phase closeout consumes REPAIR. No owner decision is due here.

## Interface Freeze Gates

- [ ] IF-0-PROVE-1 — Freeze the matrix keyed by PMCP role, peer protocol era, transport, actual SDK version and case. Record observed wire result or explicit unsupported/unknown, plus the proving selector. Doctor reports only versions observed on a fresh bounded probe for that server.
- [ ] IF-0-VC-2 — The prepared interpreter asserts its SDK version before collection. Each supported matrix cell and the doctor entry point have an exercised control, a failing observable and a durable receipt.

## Lane Index & Dependencies

SL-0 — P1 wire baseline
  Depends on: (none)
  Blocks: SL-1, SL-3
  Parallel-safe: no

SL-1 — P2 serial SDK qualification
  Depends on: SL-0
  Blocks: SL-3
  Parallel-safe: no

SL-2 — P3 isolated doctor probes
  Depends on: (none)
  Blocks: SL-3
  Parallel-safe: no

SL-3 — Evidence and documentation closeout
  Depends on: SL-0, SL-1, SL-2
  Blocks: (none)
  Parallel-safe: no

## Lanes

### SL-0 — P1 wire baseline

- **Scope**: Exercise both PMCP roles against the legacy initialize/session and modern 2026-07-28 discovery/per-request protocols on the current lock.
- **Owned files**: `tests/mcp2x/test_wire_baseline.py`, `tests/fixtures/mcp_wire/**`
- **Interfaces provided**: `two-role wire baseline`
- **Interfaces consumed**: `GatewayServer (pre-existing)`, `ClientManager (pre-existing)`
- **Parallel-safe**: no
- test: Drive the actual gateway HTTP app with a wire client, and the production downstream client against a controlled peer. Capture sanitized request/response expectations. Pair each rejected mismatch with an otherwise identical valid request.
- impl: Cover discovery versus initialize, version/method/name headers disagreeing with the body, private/zero cache defaults and shortened legacy idle expiry. Establish a session, expire it, observe 404, then initialize a new session and complete a fresh read. Count dispatches to exclude replay. Keep 2025-11-25 and earlier supported cases. For a modern-only downstream, assert the actual unsupported boundary. Use the same four role/era rows in P2.
- verify: V1 on locked 2.2.0. Assert HTTP status **and** JSON-RPC body on mismatches. The diagnostics header table in `src/pmcp/transport/http.py` is descriptive and cannot supply the oracle.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | `tests/mcp2x/test_wire_baseline.py` | `test_role_era_wire` | V1 |
| SL-0.2 | impl | SL-0.1 | `tests/fixtures/mcp_wire/**` | (none) | V1 |
| SL-0.3 | verify | SL-0.2 | baseline | (none) | V1 |

### SL-1 — P2 serial SDK qualification

- **Scope**: Characterize released 2.2 floor and 2.3 candidate with P1 and R2's frozen SSE behavior before considering a lock change.
- **Owned files**: `tests/mcp2x/test_sdk_qualification.py`, `.github/workflows/test.yml`, `uv.lock`
- **Interfaces provided**: `released SDK matrix`
- **Interfaces consumed**: `two-role wire baseline`, `IF-0-REPAIR-1 (pre-existing)`
- **Parallel-safe**: no
- test: Use the production streamable HTTP path below and above the R2 byte limit. Expect the recorded transport/version enforcement status, typed failure where supported, pending-call cleanup, owner-task transport exit, closed HTTP client and successful fresh call with no replay. Exercise unchanged legacy SSE.
- impl: Add one serial qualification job with independent prepared interpreters. Run the same real gateway schemas on both with `get_tool_input_schema` unset. Exercise a valid and mismatched annotated `Mcp-Param`, record the response and actual `tools/list` fallback's policy/audit effects (including whether listing ran). Characterize differences per version. Qualify registration of custom handlers, extension declarations and upstream `server/discover` against both SDKs and record which APIs can serve S0. S0 owns the startup fixture proving typed disablement with ordinary handlers working at the floor when an API is missing. Its success gates S0.
- verify: V2 on hosted CI, with Python 3.10 resolution and runtime, the exact 2.2.0 floor and a released 2.3 patch. Preserve the existing range, install/minimum-version smoke, coverage and workflow guards. Retain 2.2.0 in the matrix if a separate evidence-backed decision updates the lock. Later hook wiring needs signature proof and a serialized `server.py` slot. E2/T2 inherit the qualification pattern.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.3 | `tests/mcp2x/test_sdk_qualification.py` | `test_released_sdk_contract` | V2 |
| SL-1.2 | impl | SL-1.1 | workflow and conditional lock | (none) | V2 |
| SL-1.3 | verify | SL-1.2 | qualification job | (none) | V2 and workflow guard CI |

### SL-2 — P3 isolated doctor probes

- **Scope**: Add an explicit wire probe to `pmcp doctor` that leaves ordinary startup and live gateway connections alone.
- **Owned files**: `src/pmcp/client/probe.py`, `src/pmcp/cli_commands/doctor.py`, `src/pmcp/cli.py`, `tests/test_mcp_probe.py`, `tests/test_cli.py`, `README.md`, `CHANGELOG.md`
- **Interfaces provided**: `isolated probe report`
- **Interfaces consumed**: `IF-0-REPAIR-2 (pre-existing)`, `run_doctor (pre-existing)`
- **Parallel-safe**: no
- test: Compare modern-only, legacy-only, dual-era, malformed and silent disposable peers. On timeout/cancellation assert independent HTTP closure or stdio child reaping, then complete a request on the pre-existing live connection. Seed a synthetic secret and assert its absence in reported fields, stderr and logs.
- impl: After R6, probe on a separate bounded connection/process, using modern discovery and an independent legacy handshake as appropriate. Keep successful observed revisions even if the other attempt fails. Use `unknown` for unobserved outcomes. Keep the existing doctor health check separate. After R4 also releases the CLI, wire an explicit server selector (proposed `pmcp doctor --probe SERVER`) through the parser and `run_doctor`, using the existing doctor timeout. Never run this probe at startup or mutate the live manager/cache. Document invocation, deadline and limitations in the shared docs slot.
- verify: V3 covers module isolation, real command parsing/dispatch, no-opt-in behavior and legacy stdio. Use synthetic configuration and local peers throughout.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | (none) | `tests/test_mcp_probe.py` | `test_doctor_wire_probe` | V3 |
| SL-2.2 | impl | SL-2.1 | probe, doctor, CLI and operator docs | (none) | V3 |
| SL-2.3 | verify | SL-2.2 | probe and existing CLI tests | (none) | V3 |

### SL-3 — Evidence and documentation closeout

- **Scope**: Reconcile every matrix cell and P3's documented behavior with signed-off packet receipts after REPAIR.
- **Owned files**: none
- **Interfaces provided**: `IF-0-PROVE-1`
- **Interfaces consumed**: `two-role wire baseline`, `released SDK matrix`, `isolated probe report`
- **Parallel-safe**: no
- test: Reject missing cells, zero collected cases, unsupported paths reported as passes, or a version assertion from a different interpreter.
- impl: Reconcile the reviewed workflow results with the run-local matrix and check the P3 README/help and migration entry. Record each packet's cross-vendor review tied to its content and ECs. Record `freshness-ok` for the read-only sweep when the operator docs match P3.
- verify: Use V4 and the workflow job receipts. The official conformance harness remains observational.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-3.1 | test | SL-0.3, SL-1.3, SL-2.3 | packet evidence | (none) | V1–V3 |
| SL-3.2 | impl | SL-3.1 | run receipt | (none) | matrix review |
| SL-3.3 | verify | SL-3.2 | read-only | (none) | V4 |

## Verification

Future verification uses the prepared interpreters named below, by absolute path. The P2 job prepares/resolves on Python 3.10 and preserves a resolver receipt. Assert the Python minor there before collection. Reserve CI or an admitted validation host for the serial matrix, workflow guards and heavy regressions. For narrow iterations check memory, swap, effective cgroup limits, load and pressure first as in CONTRIBUTING. Use a new private process HOME before imports, synthetic configuration and the scratch runner. Record checkout, owner, host/job, selectors, exit and sanitized logs/JUnit outside scratch. Remove only this run's isolation after its children exit. A failed or interrupted run cannot supply a passing receipt.

```bash
umask 077
prove_root=".dev-skills/evidence/v14/PROVE"
mkdir -p "$prove_root" && prove_run=$(mktemp -d "$prove_root/run-XXXXXXXX") || exit 1
prove_test() (
  set -eu
  py=$1 expected=$2 label=$3
  shift 3
  case_home=$(mktemp -d)
  printf '%s\n' "$case_home" >"$prove_run/$label.isolation-path"
  mkdir "$case_home/config"
  isolated=(env -i PATH="$(dirname "$py"):/usr/bin:/bin" HOME="$case_home"
    XDG_CONFIG_HOME="$case_home/config" PYTHONNOUSERSITE=1)
  "${isolated[@]}" "$py" -c '
import sys, mcp
from importlib.metadata import version
v = version("mcp")
print(v, sys.version.split()[0], flush=True)
assert v == "2.2.0" if sys.argv[1] == "floor" else v.startswith("2.3.")
if sys.argv[2] == "matrix": assert sys.version_info[:2] == (3, 10)
' "$expected" "${prove_mode:-packet}" >"$prove_run/$label.version.log" || exit 1
  "${isolated[@]}" "$py" scripts/pytest_temp.py -- "$@" -q -n 0 \
    --junitxml="$prove_run/$label.xml" >"$prove_run/$label.log" 2>&1
)
V1() { prove_test "$PMCP_SDK22_PYTHON" floor P1 "$@"; }
V2() (
  prove_mode=matrix
  prove_test "$PMCP_SDK22_PYTHON" floor P2-floor "$@" &&
    prove_test "$PMCP_SDK23_PYTHON" candidate P2-candidate "$@"
)
V3() { prove_test "$PMCP_SDK22_PYTHON" floor P3 "$@"; }
V4() {
  V2 tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py \
    tests/mcp2x/test_dependency_bounds.py tests/mcp2x/test_client_transport.py \
    tests/mcp2x/test_server_handlers.py tests/test_mcp_sse_limits.py &&
  V3 tests/test_mcp_probe.py tests/test_cli.py -k 'probe or doctor'
}
```

Packet commands are the EC selectors below. For P2 run P1's baseline alongside its own selector in both environments. V4 is the effective `automation.suite_command` after all three PRs. Keep the affected legacy, policy and redaction assertions and the required hosted CI guard/coverage results. After child exit, remove only the isolated directories recorded in this run's receipt.

## Execution Notes

One PR per P packet. The closeout lane consumes their evidence without adding a fourth PR. Obtain the workflow slot for P2 and the CLI/docs slots for P3. Repair writers have priority. Default configuration must keep existing behavior, capabilities and state. A newly observed incompatibility is an explicit result to resolve or report, never grounds to silently increase the floor, promote the lock or certify a host.

## Acceptance Criteria

- [ ] EC-PROVE-1 — proven by `V1 tests/mcp2x/test_wire_baseline.py::test_role_era_wire`, falsified by accepting a mismatched envelope, serving an expired session or classifying a legacy-only downstream as modern. Path-entered controls send a matched request via the real gateway HTTP app and a fresh legacy read via ClientManager.
- [ ] EC-PROVE-2 — proven by `V2 tests/mcp2x/test_wire_baseline.py tests/mcp2x/test_sdk_qualification.py::test_released_sdk_contract`, falsified by a wrong imported SDK, unsupported case labeled supported, replay after overflow, or a header result attributed to a hook that was unset. Path-entered controls use the real SDK HTTP transport and gateway tool listing under each asserted version.
- [ ] EC-PROVE-3 — proven by `V3 tests/test_mcp_probe.py::test_doctor_wire_probe`, falsified by a dual-era claim after one observed handshake, surviving timed-out child, disrupted live call or secret in output. Path-entered controls invoke the doctor dispatch and complete an independent live request after probe cleanup.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `no_spec_delta`
- target surfaces: `tests/mcp2x/`, `src/pmcp/cli_commands/doctor.py`, `src/pmcp/client/probe.py`
- evidence paths: `.dev-skills/evidence/v14/PROVE/`
- redaction posture: `metadata_only`
- downstream handling: `none`

Missing or malformed evidence yields non-human `contract_bug`. Exact host claims require the roadmap's host receipt and runner-stamped amendment. Proxy evidence requires a roadmap amendment.
