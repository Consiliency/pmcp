# MODERN M3: doctor probe and fixture closeout

The first SL-2 slice routes `doctor --probe` for an effective operator-selected
modern HTTP entry through the same bounded discovery implementation as serving
dispatch. It performs no ordinary operation and changes no running manager.
Entries with a refused modern opt-in now return `unavailable` without legacy resolution or probe fallback. Other eligible entries retain the existing independent-era probe. All new test
peers run in process on literal loopback; no external package is started.

## Parameter status

`tests/test_mcp_modern_probe.py::test_peer_controls` owns these literal IDs.
Every case pairs a refusal or isolation assertion with a successful authorized operation. The direct/gateway pair dispatches twice (once per path); the mixed controls dispatch once to each peer (three peers in `coexist_http_stdio`). The original seven probe cases perform one fresh gateway dispatch each.
These are synthetic controls, not an Everything endpoint receipt.

| ID | This slice |
| --- | --- |
| pinned_direct_control | Done: local stand-in discovery/list/read-only call; malformed discovery refuses before dispatch. Actual pinned endpoint receipt pending |
| gateway_control | Done: matched direct/gateway operation, metadata, resolved headers, result class and dispatch counts |
| coexist_http_stdio | Done: concurrent modern HTTP, legacy HTTP and legacy stdio calls in one manager, no cross-routing |
| modern_stdio_refused | Done: rejected loaded opt-in, zero header resolution/legacy probe/child start; authorized HTTP sibling |
| legacy_20251125 | Done: observed initialize/initialized, negotiated revision and ordinary stdio call |
| legacy_20250618 | Done: observed initialize/initialized, negotiated revision and ordinary stdio call |
| legacy_20250326 | Done: observed initialize/initialized, negotiated revision and ordinary stdio call |
| legacy_20241105 | Done: observed initialize/initialized, negotiated revision and ordinary stdio call |
| provenance | Done: same-name tools retain distinct server identity and legacy risk-hint provenance across modern probing/calls |
| denial | Implemented: CLI server-policy denial, zero contact, authorized sibling |
| probe_redaction | Implemented: no peer text / Files target disclosure or contact |
| probe_installed_identity | Implemented: installed package identity and exact wire metadata |
| probe_redirect | Implemented: refused redirect, zero target contact |
| probe_cookie | Implemented: fresh connections, no response-cookie propagation |
| probe_session_delete | Implemented: no session header propagation or DELETE |
| probe_fresh_call | Implemented: malformed discovery, fresh probe and gateway call |

Additional tests hold the real HTTP transport close across cancellation and
deadline expiry, verify retained ownership and admission accounting, then
release it and require actual close completion. Credential tests prove the
operator binding, missing/inbound credential refusal, arbitrary-header removal
and zero-budget zero contact. The credential consumer grid covers both explicit
and served project roots, neither of whose files may supply this credential.

The fixture controls and canonical spec closeout are complete; IF-0-MODERN-1 freezes the implementation interfaces. Full MODERN acceptance (EC-MODERN-3) remains open for the separate owner endpoint receipts. No historical qualification
matrix observation is replaced by these new synthetic observations. The
[SL-1 designated-host closeout](modern-sl1-inventory.md#designated-host-closeout)
has separately passed on the #554 merge commit, both SDK legs.

## Development verification

Use prepared interpreters only, one SDK leg at a time, with headroom checked
before each run. `PMCP_PROBE_EVIDENCE` is a private durable evidence directory;
`PMCP_PROBE_PYTHON` is the prepared interpreter. Set `PMCP_PROBE_SDK=2.2.0`
for the floor leg and `PMCP_PROBE_SDK=2.3.0` for the candidate leg. For the candidate leg put the
existing SDK 2.3.0 overlay first in `PYTHONPATH` before asserting its version.
No network installation, slow tests or external endpoint is part of this packet.

```bash
export PMCP_PROBE_SDK="${PMCP_PROBE_SDK:-2.2.0}" # set 2.3.0 for the candidate overlay
process_home=$(mktemp -d)
trap 'rm -rf -- "$process_home"' EXIT
export HOME="$process_home" XDG_CONFIG_HOME="$process_home/config"
unset PYTEST_ADDOPTS
while IFS= read -r variable; do
  case "$variable" in npm_config_*|NPM_CONFIG_*) unset "$variable";; esac
done < <(compgen -e)
"$PMCP_PROBE_PYTHON" -c 'from importlib.metadata import version; import sys; assert version("mcp") == sys.argv[1]' "$PMCP_PROBE_SDK"
"$PMCP_PROBE_PYTHON" scripts/pytest_temp.py -- \
  tests/test_mcp_modern_probe.py --timeout=45 -q \
  --junitxml="$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-probe.xml"
```

Run the standing source-change guard packet in full on both legs, plus affected
probe/doctor compatibility controls. Keep exact commands and JUnit in private
receipts. Collection is not execution and unimplemented IDs stay pending.

## Historical slice 1 verification receipt

Both prepared SDK legs (2.2.0 and 2.3.0) executed all seven implemented
parameter IDs and all eight additional credential/cleanup cases. The original 15-case runs passed on each leg, but did **not** exercise debug
logging: a global flag before `doctor` was overwritten by the subparser default.
Review corrected the flag position to `doctor --log-level debug` and added a
wire-entry assertion that the effective logger level really is DEBUG. Those
original runs remain valid functional evidence, not debug-log evidence. The affected
existing probe/doctor compatibility selection passed 129 cases per leg (19
stdio/process-specific cases excluded from this HTTP slice).

The floor full guard packet recorded 4,317 passes, one failure and three
expected skips (44 slow/complexity cases deselected). Its sole failure was the
new cancellation handler’s missing classification inventory entry. After adding
that entry, the entire cancellation guard file passed: 79 passed, two expected
skips. Production source did not change. The candidate full packet then passed
4,318 cases with three expected skips and the same 44 deselections.

Failing-first: all seven initial named cases failed on the main baseline before
the modern doctor integration. A later test-only debug invocation used invalid
uppercase `DEBUG` and failed argument parsing; it was corrected to the accepted
lowercase flag before the original 15-case runs; the later review then found
the subparser override described above. Raw logs/JUnit and exact commands
are retained privately, including all failed invocations. No interrupted run,
slow/complexity execution or external pilot observation is claimed.

### Review r1 correction and verification

The corrected `doctor --log-level debug` position is asserted at the peer’s
wire entry. Ordinary header resolution is trapped for modern definitions,
with and without a project placeholder value. Reference-shaped credentials
are refused through both doctor and gateway refresh, each paired with a valid
literal-credential request. Forged project-source and already-refused modern
definitions make zero requests.

Failing-first on the reviewed head: 12 failed, one positive control passed.
After the fixes, both SDK legs passed all 28 new-file cases and the combined
probe/doctor compatibility selection (157 passed, 19 deselected per leg).
The full standing/inherited guard packet passed **4,331 cases on each leg**,
with three existing Python-version skips and 44 slow/complexity deselections.
Ruff check/format, single-file mypy for all three changed source files and
whitespace checks passed. Owner command blocks were syntax-checked only;
no external package was fetched or started and no slow/complexity case ran.
Raw logs, JUnit, source fingerprints and exact commands are retained privately.

## Owner-only endpoint qualification checklist

Qualification remains on hold pending review and a separate owner decision.
Only the owner may run the [command recipe](modern-m3-owner-commands.md) in
an approved isolated window. Keep endpoint locations, host identity and raw
receipts private. Exclude credential values from evidence.

1. Record the reviewed PMCP commit, installed package version, SDK version,
   runtime, host build, flags, approval mode and eligibility. Record the
   ordinary policy, applicable audit requirements and approved tracing.
   Stop on inherited overrides or incompatible obligations. Preserve the
   scoped advisor profile unchanged. Do not infer host acceptance.
2. Verify the exact Everything package and npm integrity against the
   [DESIGN pin](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs):
   `@modelcontextprotocol/server-everything@2.4.0`,
   `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`.
   Record verified bytes and the exact launch command privately. A mismatch
   blocks the run. Never substitute another version.
3. Arrange supervised cleanup, restrict egress and start private counting
   before first contact. Launch only the verified peer with downstream auth
   where supported. Record its actual `127.0.0.1` listener, ephemeral port,
   ownership and endpoint. Use separate synthetic credentials throughout.
4. Verify direct `server/discover` at `2026-07-28` with full metadata, then
   separately verify `tools/list`, schema and installed read-only behavior,
   then authorize and verify one complete `echo`. Refused discovery means
   unsupported. Stop on failure or unknowns without fallback or replay.
5. Only after direct success and explicit owner opt-in, check the sole
   effective definition for that same peer. Count gateway startup discovery
   and listing separately. Verify an independently owned loopback listener
   on a distinct ephemeral port, authorized gateway discovery and actual
   modern admission via a live `gateway.describe`. Count request-local
   catalog fetches separately. Authorize one matched `gateway.invoke`.
   Decode its text and verify inner success and completeness. Compare both
   peer-facing calls on installed identity, revision, capabilities, method,
   name, arguments, complete result, one dispatch each and zero mutations.
   Allow request-local IDs and the gateway's integer progress token.
6. Record missing and invalid bearer 401s separately. With a valid bearer
   and separate ordinary tool denial require `-31004/access_denied` before
   fetch. Require zero incremental peer traffic for each denial. Independently
   verify synthetic registered-value redaction in delivered output, diagnostics,
   logs and applicable audit, plus credential isolation and HTTP hygiene.
7. Run the matched legacy controls for all four plan revisions with controlled
   peers. Record the initialize/initialized exchange and actual ordinary call,
   then same-gateway modern HTTP, legacy HTTP and legacy stdio coexistence.
   The modern-stdio zero-start refusal applies to `doctor --probe` only.
   Verify legacy tool provenance with two controlled servers advertising
   the same tool name. Require distinct server-qualified tool IDs, dispatch
   only to the selected server, and no foreign result or credential.
8. Confirm cleanup on every exit, including failures, before proceeding.
   Verify no leaked session, cookie, redirect target contact, owned listener
   or process remains. Complete SDK 2.2.0 then 2.3.0 serially in fresh
   environments. Attach private receipts to the final M3 review. Publish
   metadata-only status and leave qualification open on a refused positive
   control or any missing, inconsistent or unknown observation.

Keep the v1 skeleton. In each leg's `private_evidence`, link a row per stage
and control above, including the effective policy and definition, actual
commands and binds, before/after traffic and effect counts, outcomes, failures
or unknowns, and independent teardown evidence. Summaries cannot replace
the individual observations. Fill both legs with observations only.

```json
{
  "schema": "pmcp.modern.m3.owner-receipt.v1",
  "status": "not_run",
  "pmcp_commit": null,
  "pmcp_installed_version": null,
  "runtime": null,
  "host_build": null,
  "flags": null,
  "approval_mode": null,
  "eligibility": null,
  "package_version": "@modelcontextprotocol/server-everything@2.4.0",
  "legs": [
    {
      "sdk_version": "2.2.0",
      "status": "not_run",
      "prepared_environment_private": null,
      "package_integrity_verified": false,
      "launch_command_private": null,
      "peer_bind_and_endpoint_private": null,
      "gateway_bind_and_endpoint_private": null,
      "direct": {"discovery": null, "operation": null, "dispatches": null},
      "gateway": {"discovery": null, "operation": null, "dispatches": null},
      "wire_version_method_metadata_result_comparison": null,
      "auth_denial_zero_peer_dispatch": null,
      "legacy_tool_provenance": null,
      "legacy_four_revision_controls": null,
      "policy_redaction_hygiene": null,
      "cleanup": null,
      "private_evidence": []
    },
    {
      "sdk_version": "2.3.0",
      "status": "not_run",
      "prepared_environment_private": null,
      "package_integrity_verified": false,
      "launch_command_private": null,
      "peer_bind_and_endpoint_private": null,
      "gateway_bind_and_endpoint_private": null,
      "direct": {"discovery": null, "operation": null, "dispatches": null},
      "gateway": {"discovery": null, "operation": null, "dispatches": null},
      "wire_version_method_metadata_result_comparison": null,
      "auth_denial_zero_peer_dispatch": null,
      "legacy_tool_provenance": null,
      "legacy_four_revision_controls": null,
      "policy_redaction_hygiene": null,
      "cleanup": null,
      "private_evidence": []
    }
  ],
  "failures_or_unknowns": ["owner run pending"]
}
```

## Slice 2 receipt and remaining gate

The nine additional IDs complete the 16-case family. Legacy stdio uses an in-process `StdioPeer` at the spawn/pipe boundary; real manager initialize, catalog admission, framing, call correlation and gateway result policy execute, with no child process. The HTTP stand-in is the same loopback `Peer` used for adapter controls. These tests never install or execute Everything.

Failing-first: the loaded modern-stdio entry initially reached legacy header resolution in the real CLI and failed the zero-contact trap. The fix checks `modern_refusal` before header resolution and again in `probe_eligible_target`, returning fixed `unavailable` without contacting a peer. An initial test setup used the invalid local type `stdio`; it was corrected to the actual `local` config type before recording that production failure. Fixture construction also exposed assertion mistakes (per-call progress tokens and legacy resource/prompt list probes), corrected without production changes; these are test-development failures, not passing evidence.

The canonical specification incorporates the slice amendments and IF-0-MODERN-1 freezes implementation interfaces. EC-MODERN-3 remains unchecked until the owner completes the private per-SDK endpoint receipt in this packet. No fixture result satisfies that endpoint gate.

The final eleven-family comparison uses collection and executed JUnit from the same SDK leg and source tree. With the isolated environment above, collect every ID (including slow cases without executing them), then compare against that leg's full standing packet JUnit:

```bash
"$PMCP_PROBE_PYTHON" scripts/pytest_temp.py -- \
  tests/test_mcp_modern_config.py tests/test_mcp_modern_adapter.py \
  tests/test_mcp_modern_probe.py --collect-only -m '' --timeout=45 -q \
  > "$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-collection.txt"
"$PMCP_PROBE_PYTHON" scripts/modern_closeout.py --include-sl2 \
  --collection "$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-collection.txt" \
  --junit "$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-closeout.xml" \
  --json "$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-inventory.json"
```

The local comparison intentionally leaves production and complexity rows pending in that run. Their earlier passing designated-host receipt remains attached to the #554 merge commit; reports from different source heads are never combined to claim `--require-slow` passed on this M3 tree.

### Slice 2 executed verification

| Check | SDK 2.2.0 | SDK 2.3.0 |
|---|---|---|
| Full standing guard packet | 4,340 passed, 3 expected skips, 44 deselected (569.58s) | 4,340 passed, 3 expected skips, 44 deselected (559.09s) |
| Existing probe/doctor compatibility selectors | 129 passed, 19 deselected (6.28s) | 129 passed, 19 deselected (6.35s) |
| Eleven-family collection | 636 collected | 636 collected |
| `modern_closeout.py --include-sl2` | passed | passed |

All 37 cases in the new probe file passed on both SDKs, including all 16 named peer controls. After the floor packet, assertions were strengthened to require exact direct/gateway result equality and unchanged public legacy catalog provenance; the complete 37-case file passed again on the floor leg (2.42s), and the candidate full packet included those final assertions. Production source and existing guards did not change between these runs.

The identical local inventories contain 255 done, 11 mapped, 23 slow-pending, two host-pending and one struck row. There are no missing, skipped or unexecuted active non-slow rows. The consolidated historical inventory has 280 done, 11 mapped and one struck row, with the 25 production/scaling results cited separately to the designated-host run on the #554 merge commit, both SDK legs. No slow or scaling case was executed in this slice. The three full-packet skips require Python 3.11 (`Task.cancelling`, `asyncio.timeout`, and `TaskGroup`); neither MODERN nor the compatibility selectors skipped a case. The 19 compatibility deselections exclude actual-process/stdin signal controls; the new in-process stdio controls all ran.

The compatibility command, under the same isolated prepared environment, was:

```bash
"$PMCP_PROBE_PYTHON" scripts/pytest_temp.py -- \
  tests/test_mcp_probe.py tests/test_cli_doctor_probe.py --timeout=45 -q \
  -k 'not stdio and not probe_passes_bound_root_and_filters_child_env and not probe_sigint' \
  --junitxml="$PMCP_PROBE_EVIDENCE/$PMCP_PROBE_SDK-compatibility.xml"
```

Ruff lint/format, single-file mypy for both changed production files, and whitespace checks passed. No run hung, was killed or was interrupted. The initial setup failure (one case), intended production failure (one case), and fixture-construction failures (eight failed / 29 passed) are retained as failed evidence; none is included in the passing closeout inputs.

### Review r1: legacy HTTP and stdio coexistence

`coexist_http_stdio` now runs one modern HTTP peer, one legacy HTTP peer and one legacy stdio peer in the same gateway. The added HTTP peer is an in-process loopback fixture that requires a legacy session after initialize, advertises `echo`, and returns a distinct legacy result without `resultType`. The control verifies initialize/initialized, the selected legacy revision, distinct catalog owners and results, exactly one tool dispatch to each peer, and no modern discovery on the legacy peer or legacy session headers on the modern peer. Adding the third invocation before connecting its fixture failed the intended success assertion (one failed, 36 deselected); the completed fixture/control then passed (one passed, 36 deselected).

The canonical contract and README now distinguish a config-time refused opt-in from an installed modern adapter's runtime refusal. The gateway retains the refused entry's ordinary legacy serving route; doctor reports the ineffective opt-in as `unavailable` without probing that legacy route. The redundant second `modern_refusal` condition in doctor's already-admitted modern branch was removed.

The review packet runs the affected probe file plus all 17 standing source-change guard files, serially through `scripts/pytest_temp.py` with isolated HOME and `--timeout=45`. SDK 2.2.0: **2,539 passed, 2 skipped** (434.69s). SDK 2.3.0: **2,539 passed, 2 skipped** (434.71s). Both include all 37 probe cases with no probe skips. The two skips are existing Python 3.11-only `asyncio.timeout` and `TaskGroup` checks. Ruff lint/format, single-file mypy and whitespace checks passed. No slow case, real server process, external endpoint or alternate host was used, and no run hung or was interrupted. The broader slice-2 packet above remains the earlier receipt, separate from this review packet.
