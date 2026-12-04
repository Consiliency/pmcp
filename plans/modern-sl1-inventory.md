# MODERN SL-1 parameter closeout inventory

Both SDK 2.2.0 and SDK 2.3.0 have the same results below. `done` and `mapped` require collected IDs **and passing, non-skipped JUnit** on both releases. Production and complexity cases are now done, citing the designated-host run on the #554 merge commit, both SDK legs. The SL-2 gate remains open. All sixteen M3 fixture controls now have passing JUnit on both SDKs; see [the probe packet](modern-m3-probe.md) for the separate pending owner endpoint qualification.

| SDK | Historical M1d development packet |
|---|---|
| 2.2.0 | 4301 passed, 3 skipped, 44 deselected in 572.18s (0:09:32) |
| 2.3.0 | 4301 passed, 3 skipped, 44 deselected in 559.43s (0:09:19) |

The three skips are existing Python 3.11-only lifetime/teardown cases in the prepared Python 3.10 environments. No active SL-1 row is skipped. The 44 deselections are 42 designated-host slow cases and two scaling checks excluded from the development packet.

Status totals: **280 done, 11 mapped, one struck** (290 planned rows plus two mandatory complexity oracles). See [closeout commands and scope](modern-sl1-closeout.md).

## Designated-host closeout

The designated-host run on the #554 merge commit, both SDK legs, completed on
2026-12-04 against `cddcc33eb875af4c5799434064db193fc874db6d`:

| Packet | SDK 2.2.0 | SDK 2.3.0 |
|---|---|---|
| Normal (including both complexity oracles) | 575 passed, 0 failed/errors/skipped | 575 passed, 0 failed/errors/skipped |
| Production limits and ingress connection close | 24 passed, 0 failed/errors/skipped | 24 passed, 0 failed/errors/skipped |
| Skills-heavy limits | 18 passed, 0 failed/errors/skipped | 18 passed, 0 failed/errors/skipped |

JUnit count assertions and `modern_closeout.py --require-slow` passed on both
legs. The two generated inventories were identical: 292 rows — 264 done,
11 mapped, 16 SL2-pending and one struck. The current table additionally marks
all sixteen M3 fixture controls done; those are separate from this SL-1 run. The run completed without interruption, timeout or OOM. Private
receipts retain the execution details; this metadata summary closes SL-1,
EC-MODERN-1 and EC-MODERN-2, not endpoint qualification or SL-2.

| Family | ID | Status | Mapping / scope |
|---|---|---|---|
| `test_operator_gate` | `one_peer` | done |  |
| `test_operator_gate` | `second_peer` | done |  |
| `test_operator_gate` | `default_off` | done |  |
| `test_operator_gate` | `shadow` | done |  |
| `test_operator_gate` | `manifest` | done |  |
| `test_operator_gate` | `peer_claim` | done |  |
| `test_operator_gate` | `inbound_claim` | done |  |
| `test_operator_gate` | `bad_origin` | done |  |
| `test_operator_gate` | `bad_revision` | done |  |
| `test_operator_gate` | `route_allowlist` | done |  |
| `test_operator_gate` | `removed_hook` | done |  |
| `test_discovery` | `discover` | done |  |
| `test_discovery` | `wrong_id` | done |  |
| `test_discovery` | `wrong_version` | done |  |
| `test_discovery` | `malformed` | done |  |
| `test_discovery` | `endpoint_only` | done |  |
| `test_discovery` | `metadata` | done |  |
| `test_discovery` | `installed_identity` | done |  |
| `test_discovery` | `empty_ledger` | done |  |
| `test_discovery` | `consent_intersection` | done |  |
| `test_discovery` | `per_request` | done |  |
| `test_discovery` | `per_origin` | done |  |
| `test_discovery` | `per_principal` | done |  |
| `test_discovery` | `no_fallback` | done |  |
| `test_discovery` | `no_mutating_probe` | done |  |
| `test_mirrors` | `method` | done |  |
| `test_mirrors` | `version` | done |  |
| `test_mirrors` | `resolved_tool` | done |  |
| `test_mirrors` | `resolved_prompt` | done |  |
| `test_mirrors` | `resolved_resource` | done |  |
| `test_mirrors` | `alias` | done |  |
| `test_mirrors` | `header_case` | done |  |
| `test_mirrors` | `string` | done |  |
| `test_mirrors` | `bool` | done |  |
| `test_mirrors` | `int_min` | done |  |
| `test_mirrors` | `int_max` | done |  |
| `test_mirrors` | `int_under` | done |  |
| `test_mirrors` | `int_over` | done |  |
| `test_mirrors` | `bool_as_int` | done |  |
| `test_mirrors` | `int_as_bool` | done |  |
| `test_mirrors` | `float_as_int` | done |  |
| `test_mirrors` | `wrong_type` | done |  |
| `test_mirrors` | `null` | done |  |
| `test_mirrors` | `absent` | done |  |
| `test_mirrors` | `unicode` | done |  |
| `test_mirrors` | `controls` | done |  |
| `test_mirrors` | `crlf` | done |  |
| `test_mirrors` | `edge_space` | done |  |
| `test_mirrors` | `literal_sentinel` | done |  |
| `test_mirrors` | `marker_case` | done |  |
| `test_mirrors` | `raw_octets` | done |  |
| `test_mirrors` | `malformed_base64` | done |  |
| `test_mirrors` | `invalid_utf8` | done |  |
| `test_mirrors` | `missing` | done |  |
| `test_mirrors` | `duplicate` | done |  |
| `test_mirrors` | `extra` | done |  |
| `test_mirrors` | `null_extra` | done |  |
| `test_mirrors` | `unequal` | done |  |
| `test_mirrors` | `no_bearer` | done |  |
| `test_mirrors` | `no_arbitrary_headers` | done |  |
| `test_mirrors` | `log_scrub` | done |  |
| `test_schema` | `default_dialect` | done |  |
| `test_schema` | `draft2020` | done |  |
| `test_schema` | `draft07` | done |  |
| `test_schema` | `unsupported_dialect` | done |  |
| `test_schema` | `invalid_meta` | done |  |
| `test_schema` | `local_pointer` | done |  |
| `test_schema` | `unresolved` | done |  |
| `test_schema` | `cycle` | done |  |
| `test_schema` | `remote` | done |  |
| `test_schema` | `file` | done |  |
| `test_schema` | `relative` | done |  |
| `test_schema` | `dynamic` | done |  |
| `test_schema` | `recursive` | done |  |
| `test_schema` | `rebasing` | done |  |
| `test_schema` | `offline_dns` | done |  |
| `test_schema` | `offline_http` | done |  |
| `test_schema` | `offline_file` | done |  |
| `test_schema` | `properties` | done |  |
| `test_schema` | `array` | done |  |
| `test_schema` | `ref_annotation` | done |  |
| `test_schema` | `composition` | done |  |
| `test_schema` | `conditional` | done |  |
| `test_schema` | `unvisited` | done |  |
| `test_schema` | `invalid_leaf` | done |  |
| `test_schema` | `empty_suffix` | done |  |
| `test_schema` | `invalid_token` | done |  |
| `test_schema` | `control_suffix` | done |  |
| `test_schema` | `folded_collision` | done |  |
| `test_schema` | `excluded_direct` | done |  |
| `test_schema` | `valid_sibling` | done |  |
| `test_schema` | `inert_annotation` | done |  |
| `test_limits` | `json_bytes` | done |  |
| `test_limits` | `event_bytes` | done |  |
| `test_limits` | `response_bytes` | done |  |
| `test_limits` | `json_depth` | done |  |
| `test_limits` | `json_nodes` | done |  |
| `test_limits` | `inflight` | done |  |
| `test_limits` | `schema_bytes` | done |  |
| `test_limits` | `schema_depth` | done |  |
| `test_limits` | `schema_nodes` | done |  |
| `test_limits` | `ref_edges` | done |  |
| `test_limits` | `catalog_entries` | done |  |
| `test_limits` | `catalog_pages` | done |  |
| `test_limits` | `catalog_bytes` | done |  |
| `test_limits` | `incoming_fields` | done |  |
| `test_limits` | `incoming_name_bytes` | done |  |
| `test_limits` | `incoming_value_bytes` | done |  |
| `test_limits` | `incoming_total` | done |  |
| `test_limits` | `outgoing_fields` | done |  |
| `test_limits` | `outgoing_name_bytes` | done |  |
| `test_limits` | `outgoing_value_bytes` | done |  |
| `test_limits` | `outgoing_total` | done |  |
| `test_limits` | `descriptor_count` | done |  |
| `test_limits` | `descriptor_bytes` | done |  |
| `test_refusal_order` | `raw_ingress` | done |  |
| `test_refusal_order` | `auth` | done |  |
| `test_refusal_order` | `missing_operator_gate` | mapped | `tests/test_mcp_modern_config.py::test_operator_gate[default_off]`; amendment 4: config-time gate |
| `test_refusal_order` | `disabled_revision` | mapped | `tests/test_mcp_modern_config.py::test_operator_gate[bad_revision]`; amendment 4: config-time gate |
| `test_refusal_order` | `unknown_revision` | mapped | `tests/test_mcp_modern_config.py::test_operator_gate[bad_revision]`; amendment 4: config-time gate |
| `test_refusal_order` | `ineligible_era` | struck | struck by amendment 4 |
| `test_refusal_order` | `ineligible_transport` | done |  |
| `test_refusal_order` | `policy` | done |  |
| `test_refusal_order` | `audit` | done |  |
| `test_refusal_order` | `excluded` | done |  |
| `test_refusal_order` | `raw_mirrors` | done |  |
| `test_refusal_order` | `mirror_validation` | done |  |
| `test_refusal_order` | `admission_budget` | done |  |
| `test_refusal_order` | `new_schema` | done |  |
| `test_refusal_order` | `redirect` | done |  |
| `test_refusal_order` | `malformed` | done |  |
| `test_refusal_order` | `variant` | done |  |
| `test_refusal_order` | `deadline` | done |  |
| `test_refusal_order` | `cancel` | done |  |
| `test_refusal_order` | `uncertain` | done |  |
| `test_refusal_order` | `unavailable` | done |  |
| `test_refusal_order` | `method` | done |  |
| `test_refusal_order` | `wire_version` | done |  |
| `test_refusal_order` | `peer_error` | done |  |
| `test_refusal_order` | `classified` | done |  |
| `test_refusal_order` | `internal` | done |  |
| `test_refusal_order` | `hidden_bad_mirror` | done |  |
| `test_refusal_order` | `excluded_bad_mirror` | done |  |
| `test_refusal_order` | `subscriptions` | done |  |
| `test_refusal_order` | `raw_before_decode` | done |  |
| `test_results` | `tools_call` | done |  |
| `test_results` | `resources_read` | done |  |
| `test_results` | `prompts_get` | done |  |
| `test_results` | `output_schema_mismatch` | done |  |
| `test_results` | `explicit_complete` | done |  |
| `test_results` | `malformed_complete` | done |  |
| `test_results` | `wrong_id` | done |  |
| `test_results` | `contradictory` | done |  |
| `test_results` | `missing_legacy` | done |  |
| `test_results` | `missing_modern` | done |  |
| `test_results` | `unknown` | done |  |
| `test_results` | `disabled` | done |  |
| `test_results` | `input_required` | done |  |
| `test_results` | `upload` | done |  |
| `test_results` | `state_only` | done |  |
| `test_results` | `duplicate_member` | done |  |
| `test_results` | `nonfinite` | done |  |
| `test_results` | `disabled_declaration` | done |  |
| `test_results` | `direct_extension` | done |  |
| `test_results` | `unknown_revision` | done |  |
| `test_results` | `task_id_1024` | done |  |
| `test_results` | `task_id_1025` | done |  |
| `test_results` | `exact_blob` | done |  |
| `test_results` | `whole_blob_refusal` | done |  |
| `test_results` | `redact` | done |  |
| `test_results` | `truncate` | done |  |
| `test_results` | `files_discovery` | done |  |
| `test_results` | `files_listing` | done |  |
| `test_results` | `files_error` | done |  |
| `test_results` | `files_progress` | done |  |
| `test_results` | `files_complete` | done |  |
| `test_results` | `opaque_text` | done |  |
| `test_results` | `unrelated_meta` | done |  |
| `test_results` | `drop_count` | done |  |
| `test_results` | `no_transfer` | done |  |
| `test_results` | `unsanitizable` | done |  |
| `test_results` | `secret_discovery` | done |  |
| `test_results` | `secret_listing` | done |  |
| `test_results` | `secret_error` | done |  |
| `test_results` | `secret_progress` | done |  |
| `test_request_lifecycle` | `distinct_ids` | done |  |
| `test_request_lifecycle` | `owner_context` | done |  |
| `test_request_lifecycle` | `timeout_a` | done |  |
| `test_request_lifecycle` | `disconnect_a` | done |  |
| `test_request_lifecycle` | `b_survives` | done |  |
| `test_request_lifecycle` | `control_deadline` | done |  |
| `test_request_lifecycle` | `body_deadline` | done |  |
| `test_request_lifecycle` | `inactivity` | done |  |
| `test_request_lifecycle` | `absolute` | done |  |
| `test_request_lifecycle` | `unrelated_progress` | done |  |
| `test_request_lifecycle` | `retained_cleanup` | done |  |
| `test_request_lifecycle` | `late_response` | done |  |
| `test_request_lifecycle` | `release_success` | done |  |
| `test_request_lifecycle` | `release_refusal` | done |  |
| `test_request_lifecycle` | `release_write` | done |  |
| `test_request_lifecycle` | `release_timeout` | done |  |
| `test_request_lifecycle` | `release_cancel` | done |  |
| `test_request_lifecycle` | `cancel_no_writer` | done |  |
| `test_request_lifecycle` | `no_legacy_cancel` | done |  |
| `test_request_lifecycle` | `no_session_create` | done |  |
| `test_request_lifecycle` | `no_session_delete` | done |  |
| `test_request_lifecycle` | `no_resume` | done |  |
| `test_request_lifecycle` | `overflow_fresh_call` | done |  |
| `test_request_lifecycle` | `disable_withdraws` | done |  |
| `test_request_lifecycle` | `disable_cancels_drains` | done |  |
| `test_request_lifecycle` | `disable_clears_cache` | done |  |
| `test_request_lifecycle` | `disable_refuses_new` | done |  |
| `test_request_lifecycle` | `disable_keeps_custody` | done |  |
| `test_request_lifecycle` | `redirects_discover` | done |  |
| `test_request_lifecycle` | `redirects_listing` | done |  |
| `test_request_lifecycle` | `redirects_call` | done |  |
| `test_request_lifecycle` | `cookie_isolation` | done |  |
| `test_request_lifecycle` | `session_id_isolation` | done |  |
| `test_request_lifecycle` | `pool_isolation` | done |  |
| `test_cache` | `issuer` | done |  |
| `test_cache` | `claim_name` | done |  |
| `test_cache` | `original_value` | done |  |
| `test_cache` | `normalization` | done |  |
| `test_cache` | `host_spoof` | done |  |
| `test_cache` | `requestor_spoof` | done |  |
| `test_cache` | `ip_spoof` | done |  |
| `test_cache` | `clientinfo_spoof` | done |  |
| `test_cache` | `origin` | done |  |
| `test_cache` | `definition` | done |  |
| `test_cache` | `revision` | done |  |
| `test_cache` | `policy_generation` | done |  |
| `test_cache` | `token_rotation` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[token_rotation]`; amendment 5: HTTP proof |
| `test_cache` | `scope_loss` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[scope_loss]`; amendment 5: HTTP proof |
| `test_cache` | `disconnect` | done |  |
| `test_cache` | `invalidate` | done |  |
| `test_cache` | `expired` | done |  |
| `test_cache` | `stale_refresh` | done |  |
| `test_cache` | `stale_failure` | done |  |
| `test_cache` | `repeated_cursor` | done |  |
| `test_cache` | `incomplete_catalog` | done |  |
| `test_cache` | `zero_ttl` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[zero_ttl]`; amendment 5: HTTP proof |
| `test_cache` | `zero_polls` | done |  |
| `test_cache` | `eviction` | done |  |
| `test_cache` | `no_custody_delete` | done |  |
| `test_cache` | `shared_secret` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[shared_secret]`; amendment 5: HTTP proof |
| `test_cache` | `loopback_fetch_count` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[loopback_fetch_count]`; amendment 5: HTTP proof |
| `test_cache` | `approval_latch` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[approval_latch]`; amendment 5: HTTP proof; relay half remains SKILLS S1 |
| `test_cache` | `no_personal_state` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[no_personal_state]`; amendment 5: HTTP proof |
| `test_cache` | `unauth_refusal` | mapped | `tests/test_mcp_modern_adapter.py::test_cache_http[unauth_refusal]`; amendment 5: HTTP proof |
| `test_cache` | `local_restart` | done |  |
| `test_cache` | `tighter_ceiling` | done |  |
| `test_peer_controls` | `pinned_direct_control` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `gateway_control` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `coexist_http_stdio` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `modern_stdio_refused` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `legacy_20251125` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `legacy_20250618` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `legacy_20250326` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `legacy_20241105` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `provenance` | done | M3 fixture evidence, both SDK legs; owner endpoint receipt separate |
| `test_peer_controls` | `denial` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_redaction` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_installed_identity` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_redirect` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_cookie` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_session_delete` | done | #555 M3 probe packet, both SDK legs |
| `test_peer_controls` | `probe_fresh_call` | done | #555 M3 probe packet, both SDK legs |
| `test_production_limits` | `json_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `event_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `response_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `json_depth` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `json_nodes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `inflight` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `schema_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `schema_depth` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `schema_nodes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `ref_edges` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `catalog_entries` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `catalog_pages` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `catalog_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `incoming_fields` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `incoming_name_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `incoming_value_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `incoming_total` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `outgoing_fields` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `outgoing_name_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `outgoing_value_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `outgoing_total` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `descriptor_count` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_production_limits` | `descriptor_bytes` | done | designated-host run on the #554 merge commit, both SDK legs |
| `test_limits` | `json_scan_linear` | done | designated-host run on the #554 merge commit, both SDK legs; complexity oracle |
| `test_limits` | `sse_long_line` | done | designated-host run on the #554 merge commit, both SDK legs; complexity oracle |

## Additional closeout proofs

`test_request_lifecycle[cancel_with_writer]`, `[cancel_retained_cleanup]`, `[bounded_cleanup]`, and `[cancel_completed_child]` also execute and pass on both SDKs. They prove the M1b-deferred writable-upstream cancellation branch, prompt caller cancellation with retained transport-close custody, finite cleanup budgets, and retrieval of a child fault that completes in the same turn as caller cancellation.

`test_excluded_identity_is_keyed`, `test_partition_build_retains_cancelled_cleanup`, and `test_client_cleanup_once[once]` / `[disabled]` also pass on both SDKs: keyed secret-safe exclusions, build-path cancellation custody, and one client close with no later shielded phase after disable.

The twelve `test_config_build_cancellation` combinations (held close / mid-stream, refresh / startup, release / timeout / force) pass on both SDKs. Cancelled callers return promptly, retired custody remains until close completes or its finite budget expires, explicit shutdown can force the drain, and refresh retries afterward.

The following additional slow cases also executed and passed in the designated-host run on the #554 merge commit, both SDK legs:

| Node ID | Status |
|---|---|
| `tests/test_mcp_modern_adapter.py::test_production_ingress_connection_close` | done |
| `tests/test_mcp_skills_package.py::test_production_files_per_skill[512-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_files_per_skill[513-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_total_bytes_per_skill[0-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_total_bytes_per_skill[1-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_file_bytes[0-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_file_bytes[1-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_yaml_depth[64-True]` | done |
| `tests/test_mcp_skills_package.py::test_production_yaml_depth[65-False]` | done |
| `tests/test_mcp_skills_package.py::test_production_candidates[128-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_candidates[129-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_entry_json_bound[0-1]` | done |
| `tests/test_mcp_skills_package.py::test_production_entry_json_bound[1-0]` | done |
| `tests/test_mcp_skills_package.py::test_production_page_bound[0-5]` | done |
| `tests/test_mcp_skills_package.py::test_production_page_bound[1-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_secret_forms[4096-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_secret_forms[4097-budget_exceeded]` | done |
| `tests/test_mcp_skills_package.py::test_production_secret_pattern_bytes[0-None]` | done |
| `tests/test_mcp_skills_package.py::test_production_secret_pattern_bytes[1-budget_exceeded]` | done |
