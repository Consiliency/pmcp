"""Closeout evidence must not confuse collection, skips, or mapped IDs."""

from pathlib import Path

from scripts.modern_closeout import compare, inventory


def test_mappings_and_stage_boundaries() -> None:
    rows = inventory(
        (
            Path(__file__).resolve().parents[1] / "plans/phase-plan-v14-MODERN.md"
        ).read_text()
    )
    assert len({row["family"] for row in rows}) == 11
    gates = {row["id"]: row for row in rows if row["family"] == "test_refusal_order"}
    assert gates["disabled_revision"]["mapped"].endswith(
        "test_operator_gate[bad_revision]"
    )
    assert gates["missing_operator_gate"]["mapped"].endswith(
        "test_operator_gate[default_off]"
    )
    assert gates["ineligible_era"]["mapped"] == ""
    latch = next(row for row in rows if row["id"] == "approval_latch")
    assert "test_cache_http" in latch["mapped"] and "SKILLS S1" in latch["note"]


def test_collection_cannot_satisfy_execution_and_skip_cannot_be_hidden(
    tmp_path: Path,
) -> None:
    node = "tests/test_mcp_modern_adapter.py::test_results[tools_call]"
    row = {
        "family": "test_results",
        "id": "tools_call",
        "node": node,
        "mapped": node,
        "note": "",
    }
    collection = tmp_path / "collection"
    collection.write_text(node + "\n")
    assert compare([row], [collection], [])[0]["status"] == "not-executed"
    report = tmp_path / "junit.xml"
    report.write_text(
        '<testsuite><testcase classname="tests.test_mcp_modern_adapter" name="test_results[tools_call]"/><testcase classname="tests.test_mcp_modern_adapter" name="test_results[tools_call]"><skipped/></testcase></testsuite>'
    )
    assert compare([row], [collection], [report])[0]["status"] == "skipped"
    report.write_text(
        '<testsuite><testcase classname="tests.test_mcp_modern_adapter" name="test_results[tools_call]"/></testsuite>'
    )
    assert compare([row], [collection], [report])[0]["status"] == "done"
    assert compare([row], [], [report])[0]["status"] == "missing"


def test_production_and_sl2_require_explicit_execution(tmp_path: Path) -> None:
    nodes = [
        "tests/test_mcp_modern_adapter.py::test_production_limits[json_bytes]",
        "tests/test_mcp_modern_probe.py::test_peer_controls[pinned_direct_control]",
    ]
    rows = [
        {
            "family": "test_production_limits",
            "id": "json_bytes",
            "node": nodes[0],
            "mapped": nodes[0],
            "note": "",
        },
        {
            "family": "test_peer_controls",
            "id": "pinned_direct_control",
            "node": nodes[1],
            "mapped": nodes[1],
            "note": "",
        },
    ]
    collection = tmp_path / "collection"
    collection.write_text("\n".join(nodes))
    assert [row["status"] for row in compare(rows, [collection], [])] == [
        "slow-pending",
        "SL2-pending",
    ]
    assert [
        row["status"]
        for row in compare(rows, [collection], [], require_slow=True, include_sl2=True)
    ] == ["not-executed", "not-executed"]


def test_host_gate_requires_both_scaling_oracles(tmp_path: Path) -> None:
    rows = [
        row
        for row in inventory(
            (
                Path(__file__).resolve().parents[1] / "plans/phase-plan-v14-MODERN.md"
            ).read_text()
        )
        if row["id"] in ("json_scan_linear", "sse_long_line")
    ]
    assert len(rows) == 2
    collection = tmp_path / "collection"
    collection.write_text("\n".join(row["node"] for row in rows))
    assert [r["status"] for r in compare(rows, [collection], [])] == [
        "host-pending"
    ] * 2
    assert [
        r["status"] for r in compare(rows, [collection], [], require_slow=True)
    ] == ["not-executed"] * 2
    report = tmp_path / "junit.xml"
    for outcome, expected in (
        ("<skipped/>", "skipped"),
        ("<failure/>", "failure"),
        ("", "done"),
    ):
        report.write_text(
            "<testsuite>"
            + "".join(
                f'<testcase classname="tests.test_mcp_modern_adapter" name="test_limits[{row["id"]}]">{outcome}</testcase>'
                for row in rows
            )
            + "</testsuite>"
        )
        assert [
            r["status"]
            for r in compare(rows, [collection], [report], require_slow=True)
        ] == [expected] * 2
    assert [r["status"] for r in compare(rows, [], [report], require_slow=True)] == [
        "missing"
    ] * 2
