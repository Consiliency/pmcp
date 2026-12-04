# MODERN M3: opted-in doctor probe

This first SL-2 slice routes `doctor --probe` for an effective operator-selected
modern HTTP entry through the same bounded discovery implementation as serving
dispatch. It performs no ordinary operation and changes no running manager.
Other eligible entries retain the existing independent-era probe. All new test
peers run in process on literal loopback; no external package is started.

## Parameter status

`tests/test_mcp_modern_probe.py::test_peer_controls` owns these literal IDs.
Each implemented case also performs a fresh successful doctor observation and
an authorized manager refresh / gateway call, with exactly one tool dispatch.
These are synthetic controls, not an Everything endpoint receipt.

| ID | This slice |
| --- | --- |
| pinned_direct_control | Pending: synthetic direct-operation control and separate owner pilot receipt |
| gateway_control | Pending: matched direct/gateway observation comparison |
| coexist_http_stdio | Pending: same-gateway mixed transport control |
| modern_stdio_refused | Pending: zero-child-start control |
| legacy_20251125 | Pending: legacy ordinary-call control |
| legacy_20250618 | Pending: legacy ordinary-call control |
| legacy_20250326 | Pending: legacy ordinary-call control |
| legacy_20241105 | Pending: legacy ordinary-call control |
| provenance | Pending: legacy provenance control |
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

The full MODERN acceptance gate and IF-0-MODERN-1 remain open. Final M3 must
complete the nine outstanding IDs, both SDK comparisons, owner endpoint
receipts and the canonical spec closeout
amendments already listed in the phase plan. No historical qualification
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

## Synthetic verification receipt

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

This checklist is preparation, not authorization for lane agents to contact or
start the pilot. The owner runs it separately in an approved isolated window.
Keep endpoint locations, host identity, credentials and raw receipts private.

1. Record the reviewed PMCP commit, installed package version, SDK version,
   runtime, host build, flags, approval mode and eligibility. Record failures or
   unknown fields explicitly; do not infer host acceptance from gateway tests.
2. Verify the exact Everything package and npm integrity against the
   [DESIGN pin](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs):
   `@modelcontextprotocol/server-everything@2.4.0`,
   `sha512-UmDlgGHtETDRXDlnOGZtBCLkfY8Gjq45RsyJ0i3qMbfculso+nK33n5bJahAzL68Gi80BZqdhzE/lCiUG3HCBA==`.
   Record verified bytes and the exact launch command privately. A mismatch
   blocks the run; do not silently substitute another version.
3. Confirm explicit literal loopback binds and distinct isolated peer/gateway
   ports before startup. Record actual listening addresses, endpoint paths,
   egress restrictions and process cleanup ownership. Never expose the test
   endpoints publicly or use production credentials.
4. On the pinned HTTP endpoint, observe direct `server/discover` with full
   metadata, then one explicitly authorized read-only ordinary operation. Record
   wire version, method, metadata, result class and effect/dispatch counts. A
   refused direct discovery is unsupported and blocks qualification; no
   initialize fallback, mutation for era detection or automatic replay.
5. Opt the same endpoint into PMCP and repeat the same read-only operation via
   the gateway. Compare direct and gateway results and effect counts. Record
   both authentication denial (missing/invalid bearer, zero peer dispatch) and
   policy denial, installed identity, redaction and HTTP hygiene observations.
   A diagnostic discovery report alone cannot substitute for either operation.
6. Run the matched legacy controls for all four plan revisions with controlled
   peers. Record the initialize/initialized exchange and actual ordinary call,
   then mixed HTTP/stdio coexistence and modern-stdio zero-start refusal.
   Explicitly check legacy tool provenance: two controlled servers advertising
   the same tool name must retain distinct server-qualified tool IDs, dispatch
   only to the selected server, and expose no foreign result or credential.
7. Repeat the required observations on each prepared SDK leg, serially. Verify
   no leaked session, cookie, redirect target contact or owned process remains.
   Attach private receipts to the final M3 review. Publish metadata-only status;
   leave qualification open on any missing, refused or unknown observation.

The [owner command recipe](modern-m3-owner-commands.md) supplies the integrity
check, fail-closed launch placeholders, exact gateway opt-in and matched `echo`
requests. It is for the owner’s approved environment only, never a lane-agent
run on shared development compute. Unverified package flags are intentionally
left for the owner to fill from the verified package’s README/help; a wildcard
bind is not an acceptable substitute.

Private receipt skeleton (fill both SDK legs with observations, never inferred successes):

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
