---
phase_loop_plan_version: 1
phase: SKILLS
acceptance_criteria_count: 4
task_summary: Deliver digest-pinned first-party Skills, then qualify a policy-bound single-origin relay.
roadmap: specs/phase-plans-v14.md
roadmap_sha256: ed74b0e81b694c843ed0a4fe469f7b9e626f8b3b2f6ec04d53e784f5a95fc73a
---
# SKILLS: Qualified Skills delivery

> **Status (2026-12-26):** S0 (first-party content) shipped in 4.0.0, off by
> default (Consiliency/pmcp#534, hardened in Consiliency/pmcp#563). S1, S2 and
> the H0 and H1 host checks are still open.

## Context

OQ1b admits S0 now. [R8](https://github.com/Consiliency/pmcp/pull/520) and [P2](https://github.com/Consiliency/pmcp/pull/524) are merged. The independently ratified [Skills contract](../specs/mcp-skills.md) has receipt SHA-256 `fa2970939887b6f99ee74e2f30c4b7cf1fbd4d37d98193ba81e54569badd995f`. S0 needs neither P3, full DESIGN nor downstream MODERN. OQ1c admits S2 and S1 only after S0 and MODERN. OQ11 limits delivery to approved static content naming existing gateway tools. Activation grants no execution permissions. S0 alone leaves EC-SKILLS-2 through EC-SKILLS-4 open.

## Interface Freeze Gates

- [ ] IF-0-SKILLS-1 — Consume the ratified wire, approval, exact-byte and host-policy contract above. Compare its received bytes and R8 constants/refusal types at handoff. Changed contract bytes or changed R8 limits/types require independent re-ratification. P2 qualifies the released SDK registration seam. The installed S0 floor fixture qualifies the actual handlers.
- [ ] IF-0-VC-2 (plan-local) — Each packet has a production-path control, a falsifier and a serial verification command below. Each packet PR maps every named negative control in its packet and applicable oracle tables to a pytest node ID, including the parameter ID for distinct cases. A missing mapping blocks that PR. Record owner-run host observations separately. Runtime claims about a host or pilot require the operator receipt and runner-stamped amendment.

## Lane Index & Dependencies

SL-0 — S0a packaged content and verification
  Depends on: (none)
  Blocks: SL-1, SL-2
  Parallel-safe: no

SL-1 — S0b gateway integration, then gated S2 and S1 packets
  Depends on: SL-0
  Blocks: SL-2
  Parallel-safe: no

SL-2 — Documentation and evidence closeout
  Depends on: SL-0, SL-1
  Blocks: (none)
  Parallel-safe: no

SL-1 has one writer because the first-party and relay packets both change the gateway's resource handlers. Land **S0a and S0b in one default-off S0 PR**, with SL-0 owning all edits to `src/pmcp/skills/upstream.py` and the wheel smoke script, and SL-1 owning route integration and inventory files. The S0 PR owns both lanes’ S0 rows, and the S0 writer holds both lanes' Owned files (including the inventory files the new module's guard rows go into) for that PR. Verify package contents in SL-0, then exercise the registered handlers in the combined PR. Then land S2, S1a and S1b in separate PRs, in that order. Stop after S0 until the H0 qualification and MODERN closeout receipts exist. REPAIR is merged. Book the S0 shared-file slot for `server.py`, `env_store.py`, `config/loader.py`, `client/manager.py` and `resource_routing.py` before integration. After MODERN take the S2/S1 slots for types, loader, doctor, manager, handlers and server in roadmap order, then release them. Serialize the documentation slot as well.

## Lanes

### SL-0 — S0a packaged content and verification

- **Scope**: Ship one first-party entry naming `gateway.health`, its supporting file and a verifier usable before any route is enabled.
- **Owned files**: `src/pmcp/skills/__init__.py`, `src/pmcp/skills/upstream.py`, `src/pmcp/skills/builtin/**`, `pyproject.toml`, `scripts/wheel_security_checks.py`, `tests/test_mcp_skills_package.py`
- **Interfaces provided**: `verified static manifest and exact-byte result`
- **Interfaces consumed**: `R8 bounded admission (pre-existing)`, `IF-0-SKILLS-1 (pre-existing)`
- test: Load the distributed manifest through the package reader. Verify installed distribution/version, manifest pin, every member's identity, representation, MIME, size and digest. Compare a clean entry and supporting file byte-for-byte, then vary one input per refusal and run the paired failures in the oracle below.
- impl: Explicitly include the manifest and members in wheel artifacts. Extend `scripts/wheel_security_checks.py`, already invoked by install-smoke and min-version-smoke on built wheels. Keep the installed-location assertion in that script. Exercise the installed package reader and registered S0 handlers through named pytest controls it selects in both jobs. Source-tree tests can run in an editable environment. Validate the complete static manifest before publication. Keep bodies lazy. Use a custom safe YAML 1.2 core loader. Plain PyYAML `safe_load` resolves YAML 1.1 scalars and accepts duplicate keys with last value winning.
- verify: V0 and both hosted wheel smokes. A missing packaged file must fail smoke even when present in the checkout. The combined S0 PR carries its README and changelog entry. Wheel inclusion changes no dependency resolution. The existing jobs already run the smoke script. If the S0 implementation must change `.github/workflows/test.yml`, the owner applies `release-change-approved` to that PR after its final push.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-0.1 | test | (none) | package tests | `test_installed_manifest_bytes` | V0 |
| SL-0.2 | impl | SL-0.1 | first-party package and wheel inclusion | (none) | V0 |
| SL-0.3 | verify | SL-0.2 | package verification on the S0 branch | (none) | V0 on the S0 branch |

**Frontmatter oracle.** Use the [Agent Skills specification](https://github.com/agentskills/agentskills/blob/217be548739f21d6008915c29aefe320ea1a90af/docs/specification.mdx) at upstream commit `217be548739f21d6008915c29aefe320ea1a90af`. Admit required `name` and `description`, and optional `license`, `compatibility` and string-to-string `metadata`. Unknown keys, including `allowed-tools`, and **type or constraint violations of admitted keys** (e.g. nested metadata value or 1,025-character description) yield `unsafe_metadata`. With otherwise matching valid frontmatter, set `frontmatter.name` unequal to the final skill directory segment and assert the whole entry is withheld. Reject anchors, aliases, explicit tags, duplicate/non-string keys at any depth, non-finite numbers and non-JSON objects. Prove that plain `on` remains a string. Compare approved, advertised and parsed frontmatter recursively by JSON type/value, order-sensitive for arrays and order-independent for object keys. Valid unequal frontmatter yields `frontmatter_mismatch`; preserve original Unicode, whitespace and line endings.

**Refusal oracle for S0 and S1.** Evaluate only what can be observed within bounds. Among detected reasons apply the contract's total order, left to right within each row. Stop before lookup or further dispatch once refusal is established.

| Evaluation stage | Ranked reasons | Paired observation |
|---|---|---|
| Classify raw route and wrapper, authorize principal/definition/origin/resource, require scoped audit and availability | `unqualified_route`, `access_denied`, `unavailable` | Unqualified claimed URI beats malformed spelling or missing membership. Denied or unavailable audit reveals no entry state. |
| Check request shape, then unambiguous ownership | `invalid_cursor`, `invalid_content`, `ambiguous_uri` | Any list cursor fails. An authorized canonical read with competing owners cannot choose the first. |
| Check approval latch and membership | `approval_changed`, `not_a_skill`, `unlisted_file` | A latched entry refuses before refetch or file checks. Get of a supporting URI and read of a nonmember have distinct reasons. |
| Bound before parsing/decoding, validate static shape, screen metadata and bytes, then compare integrity | `budget_exceeded`, `dynamic_entry`, `unsafe_metadata`, `secret_match`, `size_mismatch`, `digest_mismatch`, `frontmatter_mismatch` | Oversize blob with bad padding hits the size bound before decoding. Within bounds bad padding is `invalid_content`. A scan hit before its work limit or alongside a wrong digest yields `secret_match`; reaching the limit without completing the scan yields `budget_exceeded`. |

Assert the contract's fixed error messages and exact single-field `data.reason` with zero contents. Only `invalid_cursor`, `unlisted_file` and `not_a_skill` use -32602. Other table reasons use -31001. Unknown methods use -32601 and internal faults retain -32603. Cover all eight R8 reason mappings in the contract.

Apply the [manifest, read and catalog limits](../specs/mcp-skills.md#manifest-and-read-decisions) at list, get and read. Run the boundary and one-over controls at injected lower bounds in V0/V4 and at production limits in Skills-heavy (Verification). Cover 512 files/16 MiB per skill, 6 MiB raw/8 MiB encoded per file, depth 64, 1 MiB JSON per entry, 4 MiB per page, 128 candidates and 32 peer pages. Charge all pages, keys and discarded fields against one 64 MiB scan budget per evaluation with at most 4,096 forms and 1 MiB pattern bytes. Respect tighter effective ceilings. Screen encoded and decoded canonical padded base64, strict UTF-8 text and all nested metadata, including the Files key. Emit exactly one verified item with approved URI and MIME (entry file is UTF-8 `text/markdown`). Refuse the whole affected file/entry on failure. Strip all downstream protocol `_meta` only after examination. Exclude an entry only if bounded isolation preserves unique ownership. Otherwise refuse the entire catalog, including on cursor loops, missing pages or one-page overflow.

### SL-1 — S0b gateway integration, then gated S2 and S1 packets

- **Scope**: Integrate S0 on the upstream route, then deliver the operator policy, dedicated gateway identity and relay through serialized PRs.
- **Owned files**: `src/pmcp/env_store.py`, `src/pmcp/server.py`, `src/pmcp/config/loader.py`, `src/pmcp/client/manager.py`, `src/pmcp/resource_routing.py`, `src/pmcp/skills/policy.py`, `src/pmcp/skills/relay.py`, `src/pmcp/types.py`, `src/pmcp/cli.py`, `src/pmcp/cli_commands/doctor.py`, `src/pmcp/tools/handlers.py`, `tests/test_mcp_skills_upstream.py`, `tests/test_mcp_skills_policy.py`, `tests/test_mcp_skills_identity.py`, `tests/test_mcp_skills_relay.py`, `README.md`, `CHANGELOG.md`, `tests/test_exception_text_sinks.py`, `tests/test_parse_error_echo.py`, `tests/test_task_tracking_cap.py`, `tests/test_cancel_teardown.py`, `tests/test_store_reader_inventory.py`, `tests/test_catalog_overlay_discovery.py`, `tests/test_spawn_env_sites.py`, `tests/test_argument_error_echo.py`, `tests/test_scoped_advisor_audit.py`, `tests/test_rejection_differential_506.py`, `tests/fixtures/rejection_differential_bb4d121.json`
- **Interfaces provided**: `S0 gateway route`, `S2 operator binding`, `single-origin relay`
- **Interfaces consumed**: `verified static manifest and exact-byte result`, `P2 registration seam (pre-existing)`
- test: Enter registered HTTP handlers, the configuration loader, gateway tool dispatch and the manager with instrumented local peers. Each packet first shows its intended failure, then the successful control through the same entry point.
- impl: Take only the files needed for the current packet. Update README and CHANGELOG with each operator-visible change. The new packet tests own the Skills oracles for env_store, server and Skills policy. Existing `tests/test_env_store.py`, `tests/test_server.py`, `tests/test_policy.py` and `tests/test_cli.py` remain baseline regressions.
- verify: V1 through V4 at the packet boundaries below. Each real-host/pilot observation is owner/operator-run.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-1.1 | test | SL-0.2 | S0b upstream tests | `test_registered_first_party_route` | V1 |
| SL-1.2 | impl | SL-1.1 | env, config/connection admission, resource classifier and server | (none) | V1 |
| SL-1.3 | verify | SL-1.2 | installed floor, both installed-wheel CI jobs, S0 host receipt | (none) | V1 and both wheel CI jobs (install-smoke, min-version-smoke) for merge, H0 for qualification |
| SL-1.4 | test | SL-1.3 | S2 policy tests, after MODERN | `test_effective_operator_binding` | V2 |
| SL-1.5 | impl | SL-1.4 | policy, types, loader, doctor and CLI wiring | (none) | V2 |
| SL-1.6 | verify | SL-1.5 | effective operator policy | (none) | V2 |
| SL-1.7 | test | SL-1.6 | S1a identity tests | `test_single_origin_dispatch` | V3 |
| SL-1.8 | impl | SL-1.7 | server startup, manager, handlers, README | (none) | V3 |
| SL-1.9 | verify | SL-1.8 | identity dispatch | (none) | V3 |
| SL-1.10 | test | SL-1.9 | S1b relay tests | `test_cold_mapped_read` | V4 |
| SL-1.11 | impl | SL-1.10 | relay, manager, resource routing and server | (none) | V4 |
| SL-1.12 | verify | SL-1.11 | relay and operator pilot receipt | (none) | V4 and H1 |

**S0b — upstream route.** Use the operator-only env_store switch and SHA-256 of the packaged manifest. Try the switch and pin in project scope alone, then repeat with operator and project settings unset. In each case assert no new methods, declarations, reservations or stored state. On modern HTTP revision `2026-07-28`, register the pinned SEP-2640 methods and publish their discovery declaration together. Verify Resources, `capabilities.extensions["io.modelcontextprotocol/skills"] = {}`, `skills/list`, `skills/get` and first-party resource entries. Use `resultType: "complete"`, one list page, `ttlMs: 0`, `cacheScope: "private"`, and `directoryRead` false. A direct `resources/directory/read` request returns -32601. Reauthorize every direct read against `pmcp::<published URI>`, including a member of an approved, undiscoverable entry before get and after restart. In the installed-wheel smoke at the SDK floor remove each required registration/declaration facility in turn. Assert typed disabled status, no declaration/reservation, direct method -32601 and ordinary gateway call success. With facilities available, wrong pin or installed version keeps the declaration and reservation, returns an empty Skills list and omits all first-party files from the resource inventory. Authorized first-party get/read yields `approval_changed`. Changing bytes under the same pin yields whole-file refusal then invalidation.

The case-folded `pmcp` downstream server-name refusal keys on the **operator switch**, even when the missing SDK facility disables the route. Check existing definitions on enable, new configuration and case variants on connection attempts before policy-ID use or connection. The SDK-disabled route still makes no URI reservation. Disabling all Skills routes withdraws declarations and reservations, invalidates dispatch bindings and restores ordinary R8.

Classify original wire spelling and canonically decoded wrapper before any resource lookup or normalization that could erase differences. Remove ASCII tab/LF/CR throughout, trim U+0000–0020 at both ends, and use **ASCII lowercase** for scheme and host solely for reservation. Preserve raw spelling for admission. Exercise mixed case, userinfo, port, percent and backslash for bare/wrapped reads and inventory. Repeat with ignored controls (`\t`, `\n`, `\r` embedded anywhere and leading/trailing U+0000–U+0020), for both bare and decoded wrapped URIs. Reservation must catch each spelling while exact admission refuses it. S0 claims enabled first-party and malformed skill authorities. Suppress downstream imitations, admit only the exact published URI. Under S0 and S1, `skill:///pmcp/x` has an empty, malformed `skill://` authority. Both claim it for refusal. Expect `invalid_content` on qualified routes, `unqualified_route` on unqualified routes, zero R8 dispatches and no downstream inventory row. Keep `skill:/pmcp/x` and `skill:pmcp/x` as ordinary R8 inventory and read controls under both, within the S1 origin boundary. With both switches off, repeat an ordinary canonical `skill://` list/read through R8. On legacy HTTP, stdio and HTTP negotiated to a revision other than `2026-07-28`, enabled claimed reads and direct Skills calls yield `unqualified_route` before lookup, with no Skills inventory or declaration. Check scoped audit availability before serving or dispatching. For Skills methods and claimed reads, inspect allowed and refused audit records. Their only decision fields are operation, trusted scope, outcome and fixed reason. Seed distinct frontmatter, body, argument, peer-metadata and secret markers and assert none appears in the record.

**S2 — operator binding (requires S0 and MODERN).** Bind the effective operator definition and serving origin to original/mapped entry and member URIs, digest, size, MIME, representation, frontmatter and allowed tool targets. Validate the contract's origin-ID grammar and case-folded uniqueness, reserving `pmcp` even with S0 off. Try project-only S2 binding and S1 relay opt-in, peer opt-in and same-name project shadowing. Each fails to establish a relay binding. With S2/S1 unset and S0 off, assert zero Skills state writes, declarations, methods, reserved origins and downstream Skills capabilities. Drive doctor through the CLI for these controls and for a valid operator binding. Test definition/endpoint changes, revocation, explicit exclusions and doctor status with a policy that was valid before the change. The sole local operator is the pilot principal. Scope decisions to the dedicated entry/process and reauthorize against effective policy on each operation. Peer or caller metadata supplies no identity. S0's independent setting cannot activate relay. Keep S1 unexposed.

**S1a — enforce the identity first (requires effective S2).** Dedicate the identity to A plus approved first-party content. Start only A **eagerly at identity startup**. Reads, describe and invoke cannot lazy-start even A, and `connect_server` is closed. While A is offline, refuse requests that depend on A. Keep the manager’s existing automatic reconnect for A alone. Reconnect invalidates cached admission and preserves the approval-drift latch. Filter tool/resource/prompt inventories, health and direct calls by resolved origin. Default-deny every gateway tool except the four in the contract. Exercise every denied name in its table, including omitted tools called directly with otherwise valid A arguments. Count B traffic, starts, credential flows, writes and other effects.

For `gateway.catalog_search`, use a matching nonempty query, `include_offline: true`, seeded CLI/manifest candidates and an empty registry cache. Check scoped counts and diagnostics, empty auxiliary arrays and zero calls to their producers. For describe/invoke check A and the per-target allowlist before lookup and recheck the resolved origin and ID before returning or dispatching. With allowlisted A offline, seed its descriptions cache with a matching descriptor. Assert describe refuses with zero returned descriptors and zero starts. Repeat the offline refusal for invoke and the resolved-target mismatch for both methods. Seed a provisioned B with identifiable status and assert `gateway.health` omits B. Inspect the **raw top-level `task` key before model validation**. Exercise `task: {"enabled": false}`, `task: null` and `task: {}`. Each refuses before dispatch. With the key absent, a task-required target still refuses. An approved synchronous A control dispatches exactly once. Denials create zero tasks. Publish the single-origin limitation in README and `gateway.health`.

**S1b — static relay and exposure (requires S1a and S2).** Consume MODERN discovery of both declarations on the qualified A connection. Map `skill://team/report/notes/a.md` to `skill://demo/team/report/notes/a.md`. Preserve the original authority and skill name. Admit only reversible, injective mappings with segment-boundary containment and unique nonoverlapping approved roots. Collisions, including matching file records with two owners, require explicit exclusion or disambiguation. Refuse dynamic entries, traversal, unsupported absolute embedded references and other schemes. Mutate a canonical member URI with a query, a fragment, an empty path segment and a percent-escaped path segment in turn. Each fails admission. Nested entry files are supporting data only. List/get validate complete manifests with lazy bodies. Match each direct read to its approved member without a prior get, including after restart. Check policy on the bound `server_name::original-uri`.

Claim every `skill://` read and every URI under an approved root on S1, including empty or malformed authorities and decoded wrappers. Only the exact published mapped member succeeds. Bare original, wrapped A member, foreign URI and unapproved file yield no bytes and zero R8 fallback. Suppress peer aliases in both inventories. Preserve ordinary R8 outside the namespace. Verify the **raw** serving-connection result at the manager boundary before `_guard_result` can drop Files metadata or manager/server redaction can rewrite bytes. Preserve result-shape guards. Enforce the common oracle on both local and relayed content. On legacy HTTP, stdio and HTTP negotiated to a revision other than `2026-07-28`, exercise every claimed form (first-party, mapped, bare original, foreign, unapproved, empty/malformed authority, noncanonical spelling, approved-root and wrapped forms), plus direct `skills/list` and `skills/get`. Every call yields `unqualified_route` before lookup, with zero peer or R8 dispatch, no declaration and no Skills inventory rows.

Through `skills/list`, `skills/get`, `resources/list` and `resources/read`, seed downstream protocol `_meta` at each applicable result, entry, file-row and content-item level. A benign key/value accepted by `safe_resource_meta` must disappear at every level of the successful Skills response. Repeat at each level with a registered secret, the Files key and a depth-65 container (outer result at depth zero). Assert screening happens before stripping. Withhold the affected entry or whole read, and refuse a catalog whose failure cannot be isolated. Check incoming cache fields on list/get/read by omitting and malforming each of `ttlMs` and `cacheScope` separately. Refuse invalid input with `invalid_content` and assert successful responses emit `ttlMs: 0` and `cacheScope: "private"`.

Fetch A's fresh manifest on every admissible get, including after a host-observed mismatch. Withhold stale results on failed refresh. Drift latches `approval_changed` after first detection, even if A later restores its original response. Invalidate admission on disconnect, policy/definition/approval change or integrity failure. Drive the manager’s A reconnect after restoring the original manifest. The next authorized request still refuses with `approval_changed`. Operator re-approval or restart clears the in-memory latch and persisted approval must validate again. Recheck authorization before each read. No body cache, list snapshot or continuation cursor exists. Record cursor persistence as inapplicable by construction and verify supplied-cursor refusal.

### SL-2 — Documentation and evidence closeout

- **Scope**: Reconcile the per-PR documentation, packet receipts and owner/operator observations against the four roadmap ECs.
- **Owned files**: none
- **Interfaces provided**: `SKILLS closeout receipt`
- **Interfaces consumed**: `verified static manifest and exact-byte result`, `S0 gateway route`, `S2 operator binding`, `single-origin relay`
- **Parallel-safe**: no
- test: Check for missing or mixed-route evidence and confirm private receipts identify their builds and controls.
- impl: Record the verdict for each EC and unresolved observations. For EC-SKILLS-2, record how S1 claiming all `skill://` satisfies the enabled-origin reservation criterion. Only approved published members can be served within the namespace. Reads outside it still obey the origin boundary. Record `no_doc_delta` for the reducer once README and CHANGELOG match the reviewed packet behavior. Return defects to the writer. Keep the ratified spec as the canonical target.
- verify: V5 and runner-stamped H0/H1. Hold qualification open where host/pilot evidence is missing.

| Task ID | Type | Depends on | Files in scope | Tests owned | Test command |
|---|---|---|---|---|---|
| SL-2.1 | test | SL-0.3, SL-1.12 | packet receipts | (none) | V5 |
| SL-2.2 | impl | SL-2.1 | metadata-only verdict | (none) | review H0/H1 |
| SL-2.3 | verify | SL-2.2 | all four ECs, Skills-heavy on the designated host (SDK floor leg, after S1b) | (none) | V5, Skills-heavy and both wheel-smoke receipts, plus stamped observations |

## Verification

Use the prepared absolute interpreter for the relevant installed package, isolated HOME/XDG before imports, no editable checkout in installed-wheel controls, and no real services in automated checks. Run packet selectors serially after the repository headroom check. Reserve the Python 3.10 floor/candidate run for the admitted shared runner or CI. Each invocation creates private evidence outside pytest scratch. Save the checkout, imported package location, SDK, selectors and outcome there. Run the project's scratch wrapper for red and green checks.

```bash
skills_test() (
  set -eu
  umask 077
  py=${PMCP_SKILLS_PYTHON:?absolute prepared interpreter}
  root=$(pwd -P) || exit $?
  mkdir -p .dev-skills/evidence/v14/SKILLS || exit $?
  run=$(mktemp -d "$root/.dev-skills/evidence/v14/SKILLS/$1.XXXXXXXX") || exit $?
  shift
  isolated=$(mktemp -d) || exit $?
  trap 'rm -rf -- "$isolated"' EXIT
  mkdir -p "$isolated/config" "$isolated/cache" "$isolated/data" "$isolated/tmp" || exit $?
  clean=(env -i "PATH=$PATH" "HOME=$isolated" "XDG_CONFIG_HOME=$isolated/config"
         "XDG_CACHE_HOME=$isolated/cache" "XDG_DATA_HOME=$isolated/data"
         "TMPDIR=$isolated/tmp" PYTEST_ADDOPTS= PYTHONNOUSERSITE=1)
  git rev-parse HEAD > "$run/head" || exit $?
  printf '%s\n' "$@" > "$run/selectors" || exit $?
  "${clean[@]}" "$py" -c 'import sys, pmcp; from importlib.metadata import version; print(sys.version, pmcp.__file__, version("mcp")); assert version("mcp") == sys.argv[1]; assert sys.version_info[:2] == (3, 10)' \
    "${PMCP_SKILLS_SDK:?expected SDK release}" > "$run/version.log" 2>&1 || exit $?
  "${clean[@]}" "$py" scripts/pytest_temp.py -- "$@" -q -n 0 \
    --junitxml="$run/results.xml" > "$run/pytest.log" 2>&1 && skills_rc=0 || skills_rc=$?
  printf '%s\n' "$skills_rc" > "$run/status" || exit $?
  exit "$skills_rc"
)
# Each packet runs its behavioral selectors and the shared source-inventory selectors.
skills_guards=(
  tests/test_exception_text_sinks.py::test_no_exception_reaches_text_except_through_the_renderer
  tests/test_parse_error_echo.py::test_every_imported_module_is_classified
  tests/test_task_tracking_cap.py::test_every_downstream_request_method_is_classified
  tests/test_cancel_teardown.py::test_every_cancellation_handler_is_classified
  tests/test_store_reader_inventory.py::test_every_environment_variable_pmcp_reads_is_classified
  tests/test_store_reader_inventory.py::test_no_function_in_src_reads_a_store_around_the_entry_point
  tests/test_catalog_overlay_discovery.py::test_no_diagnostic_on_these_paths_reads_a_config_field
  tests/test_spawn_env_sites.py::test_every_spawn_site_has_a_driver
  tests/test_argument_error_echo.py::test_every_field_that_copies_a_caller_input_is_triaged
)
V0() { skills_test package tests/test_mcp_skills_package.py "${skills_guards[@]}"; }
V1() { skills_test upstream tests/test_mcp_skills_upstream.py tests/test_mcp_resource_fidelity.py "${skills_guards[@]}"; }
V2() { skills_test policy tests/test_mcp_skills_policy.py "${skills_guards[@]}"; }
V3() { skills_test identity tests/test_mcp_skills_identity.py "${skills_guards[@]}"; }
V4() { skills_test relay tests/test_mcp_skills_relay.py tests/test_mcp_resource_fidelity.py "${skills_guards[@]}"; }
skills_leg() (
  export PMCP_SKILLS_PYTHON=$1 PMCP_SKILLS_SDK=$2
  V0 && V1 && V2 && V3 && V4
)
V5() {
  skills_leg "${PMCP_SDK22_PYTHON:?prepared floor}" 2.2.0 &&
    skills_leg "${PMCP_SDK23_PYTHON:?prepared candidate}" 2.3.0
}
```

V5 is the effective `automation.suite_command` for the focused phase regressions. Its two Python 3.10 legs run serially. Each packet owns its necessary rows in the inventory files above and exercises any additional affected guard selectors, including scoped audit in `tests/test_scoped_advisor_audit.py`. When observable rejection output changes, the packet also owns the affected rejection-differential scenarios and fixture rows and runs `skills_test rejection-differential tests/test_rejection_differential_506.py`. Retain both CI wheel receipts from `scripts/wheel_security_checks.py` for installed-location, package contents and floor registration. V1 covers route behavior in the prepared environment. Preserve ordinary legacy, redaction, denied-route and audit regressions.

V0–V5 use lowered injected limits in the ordinary selection. Mark true-limit boundary and one-over cases `slow`. Run the following serial command only on the designated test host under booking, admission and an enforced memory cap. EC-SKILLS-2 and EC-SKILLS-3 require both the ordinary receipts and the Skills-heavy receipt for the production limits.

```bash
skills_test Skills-heavy tests/test_mcp_skills_package.py tests/test_mcp_skills_relay.py -m slow
```

## Execution Notes

**H0 — owner/operator-run first-party qualification.** Use the dedicated user-scoped entry and eligible interactive host. Claude Code 2.1.331 interactive terminal is an unverified candidate. MCP Skills are unsupported in `claude -p`, Agent SDK, cloud sessions and the custom base URL/auth configurations listed in the contract. Record exact build, model, eligibility, flags, runtime, organization settings and permission mode privately. Observe discovery, list/get, verified read, origin label, consent bound to the complete URI/digest set, and exactly one authorized `tools/call` to `gateway.health` attributed to activation. In a fresh Manual-mode run deny the load prompt or set `Skill(mcp__<server>__*)` deny, **and deny `ReadMcpResourceTool`**. Record zero skill-driven dispatches. Tabulate route, consent and dispatch counts separately for approved activation, denied activation, direct typing and plain resource inspection. Repeat with changed bytes and revoked consent. S0 merges default-off on V0/V1 and CI, including both installed-wheel jobs. H0 and the applicable integrity controls gate S0 qualification and, together with MODERN closeout, S2 admission.

**H1 — owner/operator-run pilot and host qualification.** Use `skills-over-mcp-demo@0.1.0` at the exact commit in the [pinned external pilot inputs](phase-plan-v14-DESIGN.md#pinned-external-pilot-inputs) with `--dice-roller` off and approved gateway-aware content. Consume MODERN's distinct Everything 2.4.0 integrity-pinned control. Compare direct-host and gateway behavior on the dedicated single-user machine, each listener verified on a distinct 127.0.0.1 port, downstream authenticated where supported. Record origin and member confinement, cache and consent changes across restart, byte fidelity, and no implicit execution or permission from nested content. With A's skill active, observe its intended synchronous tool call after per-call approval showing target and arguments, then deny a fresh call and count zero dispatches. Blanket gateway approval fails. Attempt B resource/prompt/known tool and the contract's denied management operations, record zero side effects, and repeat an approved A read. Qualify only this identity and route.

Store H0 and H1 in their respective private `.dev-skills/evidence/v14/SKILLS/<run>/host-acceptance.md` receipts. Use the runner-stamped amendment to bind actual observations to ECs. Record unknowns explicitly. Proxy evidence requires a roadmap amendment. Broader exposure requires the owner's acknowledgement, amended contract, and same-name/same-URI UI, cache and approval evidence.

## Acceptance Criteria

- [ ] EC-SKILLS-1 — proven by `V1` (`tests/test_mcp_skills_upstream.py::test_registered_first_party_route`) and stamped H0, falsified by a denied activation dispatch or a direct-typing count attributed to activation. Path-entered control loads the approved entry and observes the gateway's actual health call.
- [ ] EC-SKILLS-2 — proven by `V0`, `V1`, `V4` (`tests/test_mcp_skills_relay.py::test_cold_mapped_read`), `Skills-heavy`, both wheel-smoke receipts (installed-package proof; an editable V0 is not it) and H1, falsified by a wrapped relay alias returning bytes, a missing member admitted or a partial catalog published. Path-entered control reads a mapped supporting file via the registered handler before get and after restart.
- [ ] EC-SKILLS-3 — proven by `V0` (`tests/test_mcp_skills_package.py::test_installed_manifest_bytes`), `V2` (`tests/test_mcp_skills_policy.py::test_effective_operator_binding`), `V1`, `V4`, `Skills-heavy`, both wheel-smoke receipts (installed-package proof) and H0/H1, falsified by a stale approval succeeding, rewritten bytes or unapproved per-call effects. Path-entered controls compare exact installed/relayed bytes, change one byte and re-enter the same handler under the old approval.
- [ ] EC-SKILLS-4 — proven by `V3` (`tests/test_mcp_skills_identity.py::test_single_origin_dispatch`), `V2`, `V4` and H1, falsified by any B traffic, lookup-triggered start, task creation or configuration write. Path-entered controls dispatch a permitted synchronous A call and repeat a permitted A read after denials.

## Spec Closeout Plan

- schema: `spec_delta_closeout.v1`
- decision: `canonical_spec_update`
- target surfaces: `specs/mcp-skills.md`
- evidence paths: `.dev-skills/evidence/v14/SKILLS/`
- redaction posture: `metadata_only`
- downstream handling: `none`

The accepted DESIGN contract already supplies the canonical update. A behavioral change requires independent re-ratification. Missing or malformed evidence yields non-human `contract_bug`.
