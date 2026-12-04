# MODERN SL-1 closeout (M1d)

M1d closes the non-slow SL-1 parameter inventory. Production-size and live
connection checks are **collected, not executed** until the designated host
is booked. SL-2's sixteen peer-control IDs remain M3 work. The relay half of
`approval_latch` remains SKILLS S1; its first-party HTTP proof is included.

Use `scripts/modern_closeout.py` for the eleven-family comparison. It applies
amendments 4/5: three config-time refusal IDs map to `test_operator_gate`, eight
cache IDs map to `test_cache_http`, and `ineligible_era` is struck. It requires
both collection and passing JUnit for each active non-slow row. Skips, failures,
and missing executions fail the check; a second passing occurrence cannot hide
an earlier failure in the supplied evidence. Use only reports from one SDK and
one source head, excluding deliberately failing-first reports.

The full per-ID table is in [modern-sl1-inventory.md](modern-sl1-inventory.md).
`done` means executed and passed on **both** SDK releases. `mapped` means the
amended target executed and passed on both releases. `slow-pending` means
collected on both releases, with no execution claim. It does not close the
production gate. The two complexity checks outside the plan table are
`host-pending` until the designated-host run executes them. They are mandatory
in `--require-slow` mode, despite not carrying the slow marker.

## Initial audit and failing-first evidence

The initial collection found 29 absent non-slow SL-1 IDs, 15 absent production
IDs, and the 16 deferred SL-2 IDs. Existing `owner_context`, `disconnect_a`, and
`no_resume` cases were strengthened to observe their actual transport events.
The initially absent SL-1 IDs were:

| Family | Initially missing IDs |
|---|---|
| discovery | consent_intersection, per_origin, per_principal |
| limits | descriptor_count, descriptor_bytes |
| results | missing_legacy, disabled, disabled_declaration, direct_extension, unknown_revision, exact_blob, whole_blob_refusal, redact, truncate, files_error, files_progress, no_transfer, unsanitizable, secret_discovery, secret_listing, secret_error, secret_progress |
| request_lifecycle | control_deadline, body_deadline, inactivity, absolute, unrelated_progress, retained_cleanup, cancel_no_writer |
| production_limits (slow) | json_bytes, event_bytes, response_bytes, json_depth, json_nodes, inflight, schema_bytes, schema_depth, schema_nodes, ref_edges, catalog_entries, catalog_pages, catalog_bytes, descriptor_count, descriptor_bytes |

Those stronger controls passed before production changes. New lifecycle tests
failed for inactivity/absolute progress handling, retained timeout cleanup,
and cancellation with an available writer. Files metadata drop observations
failed for peer errors and progress. Registered-secret discovery capabilities
were present in the cached descriptor. Those failures were observed through
production gateway/manager paths before their respective fixes. Follow-up
regressions also reproduced a cancelled caller waiting on delayed cleanup, an
unretrieved child fault racing with caller cancellation, and cache admission
that failed to count growth from short-secret redaction. The cancellation
handler remains synchronous; the teardown guard's no-await rule is unchanged.

Review regressions reproduced secret retention in excluded identities,
uncharged listing redaction growth, cancellation interrupting transport close,
and unbounded cleanup. These now exercise the transport's actual close hook.
The control-deadline stream ends with a valid result after roughly one second,
with refresh overhead allowed inside a shorter elapsed-time bound. Raising the
configured deadline from 0.06 to 60 seconds makes its refusal assertion fail.
Silent inactivity and unrelated progress have distinct stream bodies.
All catalog builds use one child-owner helper: partition fetch, refresh and
startup seed. Cancelling the caller signals its scope before config delivery
withdraws the candidate gracefully. Retired adapters retain pending custody
until bounded cleanup completes, without raw task cancellation. New config
builds refuse while those owners drain; explicit opt-out or shutdown may still
force-cancel them. Held-close and mid-stream cancellation proofs cover both
refresh and startup, asserting real close completion after release, bounded
cleanup expiry, explicit shutdown, and a successful retry after the drain. Startup tests call
the seed directly, without starting a gateway manifest refresher. Excluded identities use a random per-manager HMAC key
that never appears in representations. The client closes once, and forced
disable starts no later shielded cleanup phase.
The closeout checker rejects absent, skipped or failed complexity-oracle
evidence, and the designated-host commands enforce a memory cap.

No live provider, real credential, or gateway manifest refresher is used.
Production constructors have small-limit tests on the development host. The
schema-depth repeat explicitly preserves the stricter enclosing JSON depth
limit: schema-local admission at 64 is tested separately, and a listing whose
wrapper exceeds the JSON ceiling is refused whole. The peer inflight repeat
uses distinct verified callers so the existing eight-request per-caller share
is never raised to manufacture a 32-request positive control.

## Designated-host commands

Run only after the coordinator supplies the booked host/run window. Keep the
two SDK legs serial under the host's project admission lock and measured memory
cap. The commands assume prepared interpreters and a local SDK 2.3.0 overlay;
there are no network installs. Set the four variables below to absolute paths.
The evidence directory must be private and outside pytest scratch. These
commands rerun the non-slow inventory on that same source head so the final
comparison never combines stale source evidence with the production run.

```bash
set -eu
: "${floor_python:?prepared SDK 2.2.0 interpreter}"
: "${candidate_python:?prepared interpreter for the SDK 2.3.0 overlay}"
: "${candidate_overlay:?local SDK 2.3.0 overlay directory}"
: "${test_evidence_dir:?private durable evidence directory}"
mkdir -p "$test_evidence_dir"
chmod 700 "$test_evidence_dir"

git rev-parse HEAD > "$test_evidence_dir/head.txt"
verify_sl1() (
  run_cap=(systemd-run --user --scope -p MemoryMax=4G -p MemorySwapMax=0)
  sdk=$1
  python=$2
  run_home=$(mktemp -d "$test_evidence_dir/home.XXXXXX")
  trap 'rm -rf -- "$run_home"' EXIT
  export HOME="$run_home" XDG_CONFIG_HOME="$run_home/config"
  mkdir -p "$XDG_CONFIG_HOME"
  unset PYTEST_ADDOPTS
  while IFS= read -r var; do
    case "$var" in npm_config_*|NPM_CONFIG_*) unset "$var" ;; esac
  done < <(compgen -e)
  export PYTHONPATH="$PWD/src:$PWD"
  if [[ $sdk == 2.3.0 ]]; then
    export PYTHONPATH="$candidate_overlay:$PYTHONPATH"
  fi
  "$python" -c 'import sys; from importlib.metadata import version; assert version("mcp") == sys.argv[1]' "$sdk"
  "${run_cap[@]}" "$python" scripts/pytest_temp.py -- --collect-only -q -m 'not slow and not live' \
    tests/test_mcp_modern_config.py tests/test_mcp_modern_adapter.py \
    > "$test_evidence_dir/$sdk-normal.collection"
  "${run_cap[@]}" "$python" scripts/pytest_temp.py -- --collect-only -q -m slow \
    tests/test_mcp_modern_adapter.py tests/test_mcp_skills_package.py \
    > "$test_evidence_dir/$sdk-slow.collection"
  "${run_cap[@]}" "$python" scripts/pytest_temp.py -- -q -m 'not slow and not live' \
    tests/test_mcp_modern_config.py tests/test_mcp_modern_adapter.py \
    --junitxml="$test_evidence_dir/$sdk-normal.xml" \
    > "$test_evidence_dir/$sdk-normal.log" 2>&1
  "${run_cap[@]}" "$python" scripts/pytest_temp.py -- -q -m slow \
    tests/test_mcp_modern_adapter.py::test_production_limits \
    tests/test_mcp_modern_adapter.py::test_production_ingress_connection_close \
    --junitxml="$test_evidence_dir/$sdk-production.xml" \
    > "$test_evidence_dir/$sdk-production.log" 2>&1
  "${run_cap[@]}" "$python" scripts/pytest_temp.py -- -q -m slow \
    tests/test_mcp_skills_package.py \
    --junitxml="$test_evidence_dir/$sdk-skills-heavy.xml" \
    > "$test_evidence_dir/$sdk-skills-heavy.log" 2>&1
  "$python" - "$test_evidence_dir/$sdk-production.xml" "$test_evidence_dir/$sdk-skills-heavy.xml" <<'PYTHON'
import sys
import xml.etree.ElementTree as ET
for path, expected_count in zip(sys.argv[1:], (24, 18)):
    cases = list(ET.parse(path).iter("testcase"))
    assert len(cases) == expected_count, (path, len(cases))
    assert all(not any(c.find(tag) is not None for tag in ("skipped", "failure", "error")) for c in cases), path
PYTHON
  "$python" scripts/modern_closeout.py --require-slow \
    --collection "$test_evidence_dir/$sdk-normal.collection" \
    --collection "$test_evidence_dir/$sdk-slow.collection" \
    --junit "$test_evidence_dir/$sdk-normal.xml" \
    --junit "$test_evidence_dir/$sdk-production.xml" \
    --json "$test_evidence_dir/$sdk-inventory.json" \
    > "$test_evidence_dir/$sdk-inventory.md"
)
verify_sl1 2.2.0 "$floor_python"
verify_sl1 2.3.0 "$candidate_python"
```

Expected slow selection per SDK: **23 adapter bounds, one live pre-auth 413
same-connection/fresh-connection check, and 18 Skills-heavy cases**. Inspect
JUnit: none may skip. Keep execution logs and receipts outside runner scratch.
A timeout, interruption, or failed case does not close this gate. The normal run
also executes both complexity oracles, `json_scan_linear` and `sse_long_line`;
`--require-slow` requires their passing JUnit records too. Each pytest process
tree runs under an enforced 4 GiB memory cap with no swap. If the scope cannot
apply that cap, stop; do not fall back to an uncapped run.

For the later full MODERN closeout, collect and execute `test_peer_controls`
on the pinned endpoint as SL-2 requires. Supply its collection and JUnit to
`modern_closeout.py --require-slow --include-sl2`; that mode also requires all
sixteen peer controls to execute and pass. Attach the independent owner
endpoint receipts required by M3. M1d does not claim those controls.


## Development verification packet

Both SDK legs use the isolated environment and version assertion shown above,
with their respective prepared interpreter/overlay. The complete serial packet
is below; the project default excludes `slow` and `live`. Its pass/skip counts
are recorded in [the inventory report](modern-sl1-inventory.md). All seventeen
mandatory guard files, the three transport/lifetime files, and the three
Skills files run in full under that selection. Only the two explicitly named
scaling checks are excluded from the adapter file.

```bash
lane_files=(
  tests/test_mcp_modern_config.py
  tests/test_mcp_modern_adapter.py
  tests/test_modern_closeout.py
  tests/test_mcp_result_guards.py
  tests/test_mcp_skills_upstream.py
  tests/test_mcp_skills_package.py
  tests/test_mcp_skills_hardening.py
  tests/test_http_transport.py
  tests/test_transport_http.py
  tests/test_mcp_lifetimes.py
  tests/test_exception_text_sinks.py
  tests/test_file_content_echo.py
  tests/test_parse_error_echo.py
  tests/test_argument_error_echo.py
  tests/test_downstream_frame_echo.py
  tests/test_env_leak_229.py
  tests/test_spawn_env_sites.py
  tests/test_store_reader_inventory.py
  tests/test_credential_predicate_guard.py
  tests/test_credential_roots.py
  tests/test_task_units.py
  tests/test_cancel_teardown.py
  tests/test_task_tracking_cap.py
  tests/test_catalog_overlay_discovery.py
  tests/test_auth_operator_messages.py
  tests/test_scoped_advisor_audit.py
  tests/test_mcp_principal.py
)
"$python" scripts/pytest_temp.py -- "${lane_files[@]}" \
  -k 'not json_scan_linear and not sse_long_line' --timeout=45 -q \
  --junitxml="$test_evidence_dir/$sdk-closeout.xml"
```

The three expected skips are `test_a_genuine_cancellation_is_never_turned_into_an_answer[task]`
(`Task.cancelling`), `test_a_timeout_scope_around_the_teardown_still_reports_timeout`
(`asyncio.timeout`), and `test_a_taskgroup_sibling_failure_kills_the_tree`
(`TaskGroup`): all require Python 3.11 and the prepared environments use 3.10.
None is an active SL-1 inventory row. Static verification also runs Ruff check
and format-check on the changed Python files, and single-file mypy on
`client/manager.py`, `client/modern_adapter.py`, and the closeout checker.
