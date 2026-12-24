#!/usr/bin/env python3
"""Validate the v14 wire contract, optionally reconciling downloaded CI evidence.

The required cells and observations below are independent of the input JSON.
A passing assertion about an unsupported capability never promotes its support.
Only repository selectors, fixed vocabulary and receipt metadata are accepted.

    python3 scripts/check_wire_matrix.py docs/qualification/v14-wire-matrix.json
    # Also verify the downloaded SDK artifact and private P3 JUnit:
    # append --sdk-receipt DIR --probe-junit FILE
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import hashlib
import json
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET

SDKS = ("2.2.0", "2.3.0")
LEGACY = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
KEY = ("role", "peer_era", "transport", "sdk", "case")
WIRE_FIELDS = (*KEY, "observation", "support", "selector")
SUPPORTED = frozenset(
    "served routed advertised declared_unset accepted_dispatched "
    "rejected_header_mismatch empty_object omitted declared delivered "
    "typed_failure_closed_no_replay private_zero_cache initialized_read "
    "expired_404_reinitialized_no_replay refused_before_initialized".split()
)
UNSUPPORTED = frozenset(
    "absent registration_refused no_declared_header_unvalidated "
    "policy_hidden_tool_unvalidated unaudited not_advertised method_not_found "
    "delivered_unenforced refused_no_discovery".split()
)
SSE_NOTE = (
    "Caller-settable enforcement is unsupported; the SDK/HTTP-library "
    "1 MiB (1048576-byte) default applies."
)
UNKNOWN_NOTE = (
    "Tolerated-unknown-selection regression: R6 now refuses the unknown "
    "selection before initialized; this proves refusal, not modern support."
)
P1 = "tests/mcp2x/test_wire_baseline.py::"
P2 = "tests/mcp2x/test_sdk_qualification.py::"
P3A = "tests/test_mcp_probe.py::"
P3B = "tests/test_cli_doctor_probe.py::"


@dataclass(frozen=True)
class Expected:
    observation: str
    selector: str
    source: str


def required_cells() -> dict[tuple[str, ...], Expected]:
    """Freeze applicable P1/P2 cases; never infer coverage from submitted rows."""
    required = {}

    def add(
        role, era, case, observation, selector, source, transport="streamable-http"
    ):
        for sdk in SDKS:
            observed = (
                observation[sdk] if isinstance(observation, dict) else observation
            )
            required[(role, era, transport, sdk, case)] = Expected(
                observed, selector, source
            )

    for method in ("server/discover", "tools/list"):
        add(
            "gateway",
            "modern",
            f"baseline/cache/{method}",
            "private_zero_cache",
            P1 + f"test_gateway_modern_discovery_and_cache_defaults[{method}]",
            "P1",
        )
    for header, mismatch in (
        ("MCP-Protocol-Version", "2099-01-01"),
        ("Mcp-Method", "tools/list"),
        ("Mcp-Name", "gateway.list_pending"),
    ):
        add(
            "gateway",
            "modern",
            f"baseline/header/{header}",
            "rejected_header_mismatch",
            P1 + f"test_gateway_modern_header_mismatch[{header}-{mismatch}]",
            "P1",
        )
    for version in LEGACY:
        add(
            "gateway",
            "legacy",
            f"baseline/initialize/{version}",
            "initialized_read",
            P1 + f"test_gateway_legacy_initialize_and_list[{version}]",
            "P1",
        )
        add(
            "downstream",
            "legacy",
            f"baseline/initialize/{version}",
            "initialized_read",
            P1 + f"test_downstream_legacy_initialize_and_read[{version}]",
            "P1",
        )
    add(
        "gateway",
        "legacy",
        "baseline/idle-expiry-reinitialize",
        "expired_404_reinitialized_no_replay",
        P1 + "test_gateway_legacy_idle_expiry_and_fresh_read",
        "P1",
    )
    for public in ("False", "True"):
        add(
            "downstream",
            "modern",
            f"baseline/modern-only-rejection/{public}",
            "refused_no_discovery",
            P1 + f"test_downstream_modern_only_negotiation_unsupported[{public}]",
            "P1",
        )
        add(
            "downstream",
            "modern",
            f"baseline/tolerated-unknown-selection/{public}",
            "refused_before_initialized",
            P1 + f"test_downstream_unknown_selection_refused[{public}]",
            "P1",
        )

    # This literal contract is deliberately separate from P2's runtime MATRIX.
    for era in ("modern", "legacy"):
        handler = P2 + "test_custom_handler_extension_and_discovery"
        for case, modern, legacy in (
            ("discovery/server-discover", "served", "method_not_found"),
            ("handler/custom-request", "routed", "routed"),
            ("extension/declaration", "advertised", "not_advertised"),
        ):
            add(
                "gateway",
                era,
                case,
                modern if era == "modern" else legacy,
                handler,
                "P2",
            )
    handler = P2 + "test_custom_handler_extension_and_discovery"
    add(
        "gateway",
        "modern",
        "handler/initialize-override",
        "registration_refused",
        handler,
        "P2",
    )
    add(
        "gateway",
        "legacy",
        "initialize/experimental-capability",
        {"2.2.0": "empty_object", "2.3.0": "omitted"},
        handler,
        "P2",
    )
    add(
        "gateway",
        "modern",
        "mcp-param/schema-hook",
        {"2.2.0": "absent", "2.3.0": "declared_unset"},
        P2 + "test_schema_hook_is_candidate_only",
        "P2",
    )
    add(
        "gateway",
        "modern",
        "mcp-param/shipped-schema",
        "no_declared_header_unvalidated",
        P2 + "test_shipped_schemas_declare_no_param_header",
        "P2",
    )
    for case, observation in (
        ("annotated-match", "accepted_dispatched"),
        ("annotated-mismatch", "rejected_header_mismatch"),
        ("annotated-missing-header", "rejected_header_mismatch"),
    ):
        add(
            "gateway",
            "modern",
            f"mcp-param/{case}",
            observation,
            P2 + "test_annotated_param_header_is_checked_through_the_listing",
            "P2",
        )
    for case, observation in (
        ("fallback-policy-scope", "policy_hidden_tool_unvalidated"),
        ("fallback-audit", "unaudited"),
    ):
        add(
            "gateway",
            "modern",
            f"mcp-param/{case}",
            observation,
            P2 + "test_listing_fallback_follows_policy_and_writes_no_audit",
            "P2",
        )
    add(
        "downstream",
        "modern",
        "negotiation/modern-only-peer",
        "refused_no_discovery",
        P2 + "test_modern_only_peer_is_refused_without_discovery",
        "P2",
    )
    for transport in ("streamable-http", "sse"):
        streamable = transport == "streamable-http"
        selector = P2 + (
            "test_streamable_http_event_limit"
            if streamable
            else "test_legacy_sse_takes_no_limit"
        )
        for case, observation in (
            (
                "keyword",
                {"2.2.0": "absent", "2.3.0": "declared"} if streamable else "absent",
            ),
            (
                "over-limit",
                {
                    "2.2.0": "delivered_unenforced",
                    "2.3.0": "typed_failure_closed_no_replay",
                }
                if streamable
                else "delivered_unenforced",
            ),
        ):
            add(
                "downstream",
                "legacy",
                f"sse-limit/{case}",
                observation,
                selector,
                "P2",
                transport,
            )
        if streamable:
            add(
                "downstream",
                "legacy",
                "sse-limit/at-limit",
                "delivered",
                selector,
                "P2",
                transport,
            )
    return required


PROBE_PROFILE = {
    "fields": [
        "server",
        "transport",
        "modern_versions",
        "legacy_versions",
        "modern_status",
        "legacy_status",
        "reason",
    ],
    "transports": ["streamable-http", "sse", "stdio", "unknown"],
    "statuses": ["observed", "unknown"],
    "reasons": [
        "none",
        "unavailable",
        "credential_unavailable",
        "timeout",
        "cancelled",
        "malformed",
        "unsupported",
    ],
    "versions": "observed_on_fresh_disposable_connections_only",
    "deadline": "one_monotonic_budget_cleanup_may_finish_after_deadline",
    "reason_order": "first_failure_discovery_before_initialize",
    "dual_era": "requires_two_successful_exchanges",
}
# Control name -> (observed behavior, exact exercised node).
PROBE_CONTROLS = {
    "modern": (
        "modern_observed_legacy_unknown",
        P3A + "test_independent_era_observations[True-None-unsupported]",
    ),
    "legacy": (
        "modern_unknown_legacy_observed",
        P3A + "test_independent_era_observations[False-2025-11-25-unsupported]",
    ),
    "dual": (
        "both_observed",
        P3A + "test_independent_era_observations[True-2025-11-25-none]",
    ),
    "neither": (
        "both_unknown",
        P3A + "test_independent_era_observations[False-None-unsupported]",
    ),
    "malformed": (
        "malformed_not_observed",
        P3A + "test_legacy_selection_must_be_observed[result0-malformed]",
    ),
    "timeout": (
        "timeout_closed",
        P3A + "test_timeout_closes_http_and_preserves_prior_success[server/discover]",
    ),
    "partial_success": (
        "modern_preserved_after_timeout",
        P3A + "test_timeout_closes_http_and_preserves_prior_success[initialize]",
    ),
    "cancelled": (
        "cancelled_closed",
        P3A + "test_cancellation_disposes_before_report[initialize]",
    ),
    "stdio_timeout": (
        "timeout_reaped",
        P3A + "test_stdio_owned_children_reaped[silent-timeout]",
    ),
    "stdio_dual": (
        "both_observed_reaped",
        P3A + "test_stdio_owned_children_reaped[dual-none]",
    ),
    "sse": ("both_observed_closed", P3A + "test_sse_disposable_connections[dual]"),
    "cli_live": (
        "report_redacted_live_read_preserved",
        P3B + "test_wire_report_preserves_live_connection",
    ),
    "cli_permitted": (
        "selected_target_only",
        P3B + "test_doctor_probe_dispatches_selected_target",
    ),
    "cli_zero_budget": (
        "timeout_no_spawn",
        P3B + "test_zero_budget_reports_timeout_without_spawn",
    ),
    "cli_plain": (
        "health_checks_no_downstream_probe",
        P3B + "test_plain_doctor_keeps_health_checks_without_downstream_probe",
    ),
}
for _gate in ("denied", "unknown", "self", "untrusted"):
    for _transport in ("stdio", "http"):
        PROBE_CONTROLS[f"cli_{_gate}_{_transport}"] = (
            "unavailable_no_contact",
            P3B + f"test_ineligible_never_contacts[{_gate}-{_transport}]",
        )
for _failure in ("missing", "unavailable", "op-reference"):
    PROBE_CONTROLS[f"cli_credential_{_failure}"] = (
        "credential_unavailable_no_contact",
        P3B + f"test_remote_credentials_fail_closed[{_failure}]",
    )


class _MatrixError(ValueError):
    """A checker-owned diagnostic containing only fixed, value-free text."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise _MatrixError(message)


def object_fields(value, fields, label):
    require(
        isinstance(value, dict) and set(value) == set(fields), f"invalid {label} fields"
    )


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON member")
        result[key] = value
    return result


def reject_constant(_):
    raise _MatrixError("invalid JSON constant")


def bounded_read(path: Path, limit: int = 8 * 1024 * 1024) -> bytes:
    # Bound the actual read, including files that grow after a stat check.
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    require(len(raw) <= limit, "input exceeds byte limit")
    return raw


def read_json(path: Path):
    return json.loads(
        bounded_read(path, 2 * 1024 * 1024),
        object_pairs_hook=unique_object,
        parse_constant=reject_constant,
    )


def support_for(observation):
    if observation in SUPPORTED:
        return "supported"
    if observation in UNSUPPORTED:
        return "unsupported"
    require(observation == "unknown", "unrecognized observation")
    return "unknown"


def notes_for(key):
    _, _, transport, sdk, case = key
    if case.startswith("sse-limit/") and (transport == "sse" or sdk == "2.2.0"):
        return SSE_NOTE
    if "tolerated-unknown-selection" in case:
        return UNKNOWN_NOTE
    return ""


def validate(matrix):
    object_fields(matrix, ("schema_version", "cells", "probe", "evidence"), "matrix")
    require(
        type(matrix["schema_version"]) is int and matrix["schema_version"] == 1,
        "unsupported schema version",
    )
    required = required_cells()
    require(isinstance(matrix["cells"], list), "invalid cells")
    seen = set()
    for cell in matrix["cells"]:
        object_fields(cell, (*WIRE_FIELDS, "source", "test_result", "note"), "cell")
        require(all(isinstance(v, str) for v in cell.values()), "invalid cell value")
        key = tuple(cell[field] for field in KEY)
        require(key not in seen, "duplicate cell")
        seen.add(key)
        require(key in required, "unexpected cell")
        require(bool(cell["selector"].strip()), "empty selector")
        require(cell["test_result"] == "passed", "skipped or unproven case")
        require(
            cell["support"] == support_for(cell["observation"]),
            "support contradicts observation",
        )
        expected = required[key]
        require(
            cell["observation"] == expected.observation,
            "unexpected observation for cell",
        )
        require(cell["selector"] == expected.selector, "incorrect proving selector")
        require(cell["source"] == expected.source, "incorrect evidence source")
        require(cell["note"] == notes_for(key), "incorrect qualification note")
    require(seen == set(required), "missing required cells")
    probe = matrix["probe"]
    object_fields(probe, ("sdk", "profile", "controls"), "probe")
    require(probe["sdk"] == "2.2.0", "unqualified probe SDK")
    require(probe["profile"] == PROBE_PROFILE, "invalid probe profile")
    require(isinstance(probe["controls"], list), "invalid probe controls")
    seen = set()
    for control in probe["controls"]:
        object_fields(
            control, ("case", "observation", "selector", "test_result"), "probe control"
        )
        require(
            all(isinstance(v, str) for v in control.values()),
            "invalid probe control value",
        )
        case = control["case"]
        require(case not in seen, "duplicate probe control")
        seen.add(case)
        require(case in PROBE_CONTROLS, "unexpected probe control")
        require(bool(control["selector"].strip()), "empty selector")
        require(control["test_result"] == "passed", "skipped or unproven case")
        require(
            (control["observation"], control["selector"]) == PROBE_CONTROLS[case],
            "incorrect probe observation or selector",
        )
    require(seen == set(PROBE_CONTROLS), "missing probe controls")
    validate_evidence(matrix["evidence"])


def digest(path):
    return hashlib.sha256(bounded_read(path)).hexdigest()


def validate_legs(legs):
    object_fields(legs, ("floor", "candidate"), "CI legs")
    required = required_cells()
    for label, sdk in zip(("floor", "candidate"), SDKS):
        leg = legs[label]
        object_fields(leg, ("sdk", "python", "cases", "rows"), "CI leg")
        require(
            leg["sdk"] == sdk
            and isinstance(leg["python"], str)
            and re.fullmatch(r"3\.10\.[0-9]+", leg["python"]) is not None,
            "wrong SDK or Python version",
        )
        selectors = {
            expected.selector for key, expected in required.items() if key[3] == sdk
        }
        require(
            type(leg["cases"]) is int
            and leg["cases"] >= len(selectors)
            and type(leg["rows"]) is int
            and leg["rows"] == 21,
            "invalid receipt counts",
        )


def validate_evidence(evidence):
    object_fields(
        evidence, ("sdk_qualification", "probe", "docs", "integration"), "evidence"
    )
    ci = evidence["sdk_qualification"]
    object_fields(
        ci,
        ("run_id", "run_attempt", "sha", "event_name", "legs", "files"),
        "CI evidence",
    )
    for name, pattern in (
        ("run_id", r"[0-9]{1,20}"),
        ("run_attempt", r"[1-9][0-9]*"),
        ("sha", r"[0-9a-f]{40}"),
    ):
        require(
            isinstance(ci[name], str) and re.fullmatch(pattern, ci[name]) is not None,
            "invalid CI identity",
        )
    require(ci["event_name"] == "push", "CI evidence must be from merged main")
    validate_legs(ci["legs"])
    files = {"summary.json"} | {
        f"{prefix}-{label}.{suffix}"
        for label in ("floor", "candidate")
        for prefix, suffix in (
            ("rows", "json"),
            ("junit", "xml"),
            ("resolution", "txt"),
        )
    }
    object_fields(ci["files"], files, "receipt digests")
    probe = evidence["probe"]
    object_fields(
        probe,
        ("sdk", "python", "tests", "failures", "errors", "skipped", "junit_sha256"),
        "probe evidence",
    )
    require(
        probe["sdk"] == "2.2.0"
        and isinstance(probe["python"], str)
        and re.fullmatch(r"3\.10\.[0-9]+", probe["python"]) is not None,
        "wrong probe version",
    )
    require(
        type(probe["tests"]) is int
        and probe["tests"] >= len(PROBE_CONTROLS)
        and all(
            type(probe[k]) is int and probe[k] == 0
            for k in ("failures", "errors", "skipped")
        ),
        "unproven probe receipt",
    )
    for value in [*ci["files"].values(), probe["junit_sha256"]]:
        require(
            isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None,
            "invalid receipt digest",
        )
    require(
        evidence["docs"]
        == {"README.md": "no_doc_delta", "CHANGELOG.md": "no_doc_delta"},
        "unreconciled operator docs",
    )
    validate_integration(evidence["integration"])


def validate_integration(receipt):
    if receipt == "pending_v4":
        return
    object_fields(receipt, ("status", "sha", "legs"), "V4 receipt")
    require(receipt["status"] == "passed_v4", "invalid V4 status")
    require(
        isinstance(receipt["sha"], str)
        and re.fullmatch(r"[0-9a-f]{40}", receipt["sha"]) is not None,
        "invalid V4 commit",
    )
    versions = {
        "V4-floor": "2.2.0",
        "V4-candidate": "2.3.0",
        "V4-module": "2.2.0",
        "V4-cli": "2.2.0",
    }
    object_fields(receipt["legs"], versions, "V4 legs")
    for label, sdk in versions.items():
        leg = receipt["legs"][label]
        object_fields(
            leg,
            ("sdk", "python", "tests", "failures", "errors", "skipped", "junit_sha256"),
            "V4 leg",
        )
        require(
            leg["sdk"] == sdk
            and isinstance(leg["python"], str)
            and re.fullmatch(r"3\.10\.[0-9]+", leg["python"]) is not None,
            "wrong V4 SDK or Python version",
        )
        require(
            type(leg["tests"]) is int
            and leg["tests"] > 0
            and all(
                type(leg[k]) is int and leg[k] == 0
                for k in ("failures", "errors", "skipped")
            ),
            "unproven V4 receipt",
        )
        require(
            isinstance(leg["junit_sha256"], str)
            and re.fullmatch(r"[0-9a-f]{64}", leg["junit_sha256"]) is not None,
            "invalid V4 receipt digest",
        )


def passed_cases(path, *, sanitized=False):
    text = bounded_read(path).decode("utf-8")
    require("<!" not in text and "\0" not in text, "invalid JUnit input")
    root = ET.fromstring(text)
    require(root.tag in {"testsuites", "testsuite"}, "invalid JUnit root")
    for element in root.iter():
        require("}" not in element.tag, "namespaced JUnit element")
        require(
            element.tag not in {"failure", "error", "skipped"},
            "skipped or failed JUnit case",
        )
        if element.tag in {"testsuites", "testsuite"}:
            require(
                all(
                    re.fullmatch(r"0+", element.get(field, "0")) is not None
                    for field in ("failures", "errors", "skipped")
                ),
                "skipped or failed JUnit suite",
            )
    cases = list(root.iter("testcase"))
    require(bool(cases), "empty JUnit")
    names = set()
    for case in cases:
        require(
            bool(case.get("name", "").strip())
            and (sanitized or bool(case.get("classname", "").strip())),
            "missing or duplicate JUnit case",
        )
        name = (
            case.get("name", "")
            if sanitized
            else case.get("classname", "") + "\0" + case.get("name", "")
        )
        require(name and name not in names, "missing or duplicate JUnit case")
        names.add(name)
    return names


def junit_name(selector, *, sanitized=False):
    file, name = selector.split("::", 1)
    key = file.removesuffix(".py").replace("/", ".") + "\0" + name
    return "case-" + hashlib.sha256(key.encode()).hexdigest() if sanitized else key


def reconcile_sdk(matrix, directory):
    ci = matrix["evidence"]["sdk_qualification"]
    for filename, sha256 in ci["files"].items():
        require(digest(directory / filename) == sha256, "receipt digest mismatch")
    summary = read_json(directory / "summary.json")
    object_fields(summary, ("schema_version", "run", "legs"), "summary")
    object_fields(
        summary["run"], ("run_id", "run_attempt", "sha", "event_name"), "summary run"
    )
    validate_legs(summary["legs"])
    require(
        type(summary["schema_version"]) is int
        and summary["schema_version"] == 1
        and summary["run"]
        == {key: ci[key] for key in ("run_id", "run_attempt", "sha", "event_name")}
        and summary["legs"] == ci["legs"],
        "receipt identity mismatch",
    )
    for label, sdk in zip(("floor", "candidate"), SDKS):
        receipt = read_json(directory / f"rows-{label}.json")
        object_fields(
            receipt, ("schema_version", "sdk", "python", "rows"), "rows receipt"
        )
        require(
            type(receipt["schema_version"]) is int and receipt["schema_version"] == 1,
            "unsupported receipt schema version",
        )
        require(
            receipt["sdk"] == sdk and receipt["python"] == ci["legs"][label]["python"],
            "receipt version mismatch",
        )
        pins = (
            bounded_read(directory / f"resolution-{label}.txt", 2 * 1024 * 1024)
            .decode("utf-8")
            .splitlines()
        )
        # Match normalized package names and lowercase, exact version pins.
        # No aliases, comments, URLs, whitespace or requirement operators.
        pin_pattern = (
            r"[a-z0-9]+(?:-[a-z0-9]+)*=="
            r"(?:[0-9]+!)?[0-9]+(?:\.[0-9]+)*"
            r"(?:(?:a|b|rc)[0-9]+)?(?:\.post[0-9]+)?(?:\.dev[0-9]+)?"
            r"(?:\+[a-z0-9]+(?:\.[a-z0-9]+)*)?"
        )
        require(
            all(re.fullmatch(pin_pattern, pin) is not None for pin in pins),
            "receipt resolution mismatch",
        )
        for package, version in (
            ("mcp", sdk),
            ("mcp-types", sdk),
            ("httpx2", "2.12.0"),
        ):
            require(
                [pin for pin in pins if pin.startswith(package + "==")]
                == [f"{package}=={version}"],
                "receipt resolution mismatch",
            )
        cells = [cell for cell in matrix["cells"] if cell["sdk"] == sdk]
        rows = [
            {field: cell[field] for field in WIRE_FIELDS}
            for cell in cells
            if cell["source"] == "P2"
        ]

        def order(row):
            return tuple(row[field] for field in KEY)

        require(isinstance(receipt["rows"], list), "invalid receipt rows")
        for row in receipt["rows"]:
            object_fields(row, WIRE_FIELDS, "receipt row")
            require(
                all(isinstance(value, str) for value in row.values()),
                "invalid receipt row value",
            )
        require(
            sorted(rows, key=order) == sorted(receipt["rows"], key=order),
            "wire observations differ from receipt",
        )
        names = passed_cases(directory / f"junit-{label}.xml", sanitized=True)
        require(len(names) == ci["legs"][label]["cases"], "JUnit count mismatch")
        require(
            all(
                junit_name(cell["selector"], sanitized=True) in names for cell in cells
            ),
            "selector absent from version-matched JUnit",
        )


def reconcile_probe(matrix, path):
    receipt = matrix["evidence"]["probe"]
    require(digest(path) == receipt["junit_sha256"], "probe receipt digest mismatch")
    names = passed_cases(path)
    require(len(names) == receipt["tests"], "probe JUnit count mismatch")
    require(
        all(
            junit_name(control["selector"]) in names
            for control in matrix["probe"]["controls"]
        ),
        "probe selector absent from JUnit",
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("matrix", type=Path)
    parser.add_argument("--sdk-receipt", type=Path)
    parser.add_argument("--probe-junit", type=Path)
    args = parser.parse_args(argv)
    try:
        matrix = read_json(args.matrix)
        validate(matrix)
        if args.sdk_receipt:
            reconcile_sdk(matrix, args.sdk_receipt)
        if args.probe_junit:
            reconcile_probe(matrix, args.probe_junit)
    except _MatrixError as error:
        print("wire matrix invalid: " + str(error), file=sys.stderr)
        return 1
    except (
        ValueError,
        TypeError,
        KeyError,
        OSError,
        ET.ParseError,
        RecursionError,
        MemoryError,
    ):
        # Do not echo input paths, values, exception messages or peer material.
        print("wire matrix invalid: malformed or unavailable input", file=sys.stderr)
        return 1
    print(
        f"wire matrix valid: {len(matrix['cells'])} cells; {len(matrix['probe']['controls'])} probe controls"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
