#!/usr/bin/env python3
"""Compare MODERN's eleven-family inventory with collection and passed JUnit.

Evidence must come from one SDK and one source head. A collection is never
execution evidence. SL-1 mode records SL-2 and production runs as pending;
--require-slow closes the production gate after a booked host run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET


HOST_SCALING = {"json_scan_linear", "sse_long_line"}


HTTP_CACHE = {
    "token_rotation",
    "scope_loss",
    "zero_ttl",
    "shared_secret",
    "loopback_fetch_count",
    "approval_latch",
    "no_personal_state",
    "unauth_refusal",
}


def inventory(plan: str) -> list[dict[str, str]]:
    table = plan.split("| Family | Required parameter IDs |", 1)[1].split("\n\n", 1)[0]
    families = re.findall(r"^\| (test_\w+) \| ([^|]+) \|$", table, re.M)
    if len(families) != 11 or len({family for family, _ in families}) != 11:
        raise ValueError("Expected eleven distinct parameter families")
    rows = []
    for family, ids in families:
        module = (
            "config"
            if family == "test_operator_gate"
            else "probe"
            if family == "test_peer_controls"
            else "adapter"
        )
        for case in ids.split():
            node = f"tests/test_mcp_modern_{module}.py::{family}[{case}]"
            mapped, note = node, ""
            if family == "test_refusal_order":
                target = {
                    "missing_operator_gate": "default_off",
                    "disabled_revision": "bad_revision",
                    "unknown_revision": "bad_revision",
                }.get(case)
                if target:
                    mapped = (
                        f"tests/test_mcp_modern_config.py::test_operator_gate[{target}]"
                    )
                    note = "amendment 4: config-time gate"
                elif case == "ineligible_era":
                    mapped, note = "", "struck by amendment 4"
            if family == "test_cache" and case in HTTP_CACHE:
                mapped = node.replace("::test_cache[", "::test_cache_http[")
                note = "amendment 5: HTTP proof"
                if case == "approval_latch":
                    note += "; relay half remains SKILLS S1"
            rows.append(
                {
                    "family": family,
                    "id": case,
                    "node": node,
                    "mapped": mapped,
                    "note": note,
                }
            )
    for case in sorted(HOST_SCALING):
        node = f"tests/test_mcp_modern_adapter.py::test_limits[{case}]"
        rows.append(
            {
                "family": "test_limits",
                "id": case,
                "node": node,
                "mapped": node,
                "note": "designated-host complexity oracle",
            }
        )
    return rows


def compare(
    rows: list[dict[str, str]],
    collections: list[Path],
    junit: list[Path],
    *,
    require_slow: bool = False,
    include_sl2: bool = False,
) -> list[dict[str, str]]:
    collected = {
        line.strip()
        for path in collections
        for line in path.read_text().splitlines()
        if line.startswith("tests/") and "::" in line
    }
    outcomes: dict[str, set[str]] = {}
    for path in junit:
        for case in ET.parse(path).iter("testcase"):
            module = case.attrib.get("classname", "").split(".")[-1]
            node = f"tests/{module}.py::{case.attrib['name']}"
            status = next(
                (
                    tag
                    for tag in ("failure", "error", "skipped")
                    if case.find(tag) is not None
                ),
                "passed",
            )
            outcomes.setdefault(node, set()).add(status)
    result = []
    for source in rows:
        row = dict(source)
        node = row["mapped"]
        observed = outcomes.get(node, set())
        if not node:
            status = "struck"
        elif row["family"] == "test_peer_controls" and not include_sl2:
            status = "SL2-pending"
        elif node not in collected:
            status = "missing"
        elif observed - {"passed"}:
            status = ",".join(sorted(observed - {"passed"}))
        elif observed == {"passed"}:
            status = "mapped" if node != row["node"] else "done"
        elif (
            row["family"] == "test_limits"
            and row["id"] in HOST_SCALING
            and not require_slow
        ):
            status = "host-pending"
        elif row["family"] == "test_production_limits" and not require_slow:
            status = "slow-pending"
        else:
            status = "not-executed"
        row["status"] = status
        result.append(row)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--plan", type=Path, default=Path("plans/phase-plan-v14-MODERN.md")
    )
    parser.add_argument("--collection", type=Path, action="append", required=True)
    parser.add_argument("--junit", type=Path, action="append", default=[])
    parser.add_argument("--require-slow", action="store_true")
    parser.add_argument("--include-sl2", action="store_true")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    rows = compare(
        inventory(args.plan.read_text()),
        args.collection,
        args.junit,
        require_slow=args.require_slow,
        include_sl2=args.include_sl2,
    )
    if args.json:
        args.json.write_text(json.dumps(rows, indent=2) + "\n")
    print("| Family | ID | Status | Mapping / note |")
    print("|---|---|---|---|")
    for row in rows:
        mapping = row["mapped"] if row["mapped"] != row["node"] else ""
        print(
            f"| {row['family']} | {row['id']} | {row['status']} | {mapping} {row['note']} |"
        )
    allowed = {
        "done",
        "mapped",
        "struck",
        "slow-pending",
        "host-pending",
        "SL2-pending",
    }
    return int(any(row["status"] not in allowed for row in rows))


if __name__ == "__main__":
    raise SystemExit(main())
