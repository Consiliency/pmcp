"""The published capability claims fail closed on incomplete or false evidence."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

ROOT = Path(__file__).resolve().parents[1]
CHECKER = ROOT / "scripts/check_wire_matrix.py"
FIXTURES = ROOT / "tests/fixtures/wire_matrix"
MATRIX = ROOT / "docs/qualification/v14-wire-matrix.json"


def run_checker(path, *args):
    return subprocess.run(
        [sys.executable, str(CHECKER), str(path), *map(str, args)],
        capture_output=True,
        text=True,
        check=False,
    )


def test_published_matrix_and_positive_fixture():
    for path in (MATRIX, FIXTURES / "complete.json"):
        result = run_checker(path)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize(
    "case",
    json.loads((FIXTURES / "negative.json").read_text()),
    ids=lambda case: case["name"],
)
def test_negative_fixtures(tmp_path, case):
    """Each committed mutation is a copy of the complete positive fixture."""
    matrix = json.loads((FIXTURES / "complete.json").read_text())
    target = matrix
    for key in case["path"][:-1]:
        target = target[key]
    key = case["path"][-1]
    if case["operation"] == "remove":
        del target[key]
    elif case["operation"] == "append":
        target[key].append(copy.deepcopy(target[key][0]))
    else:
        target[key] = case["value"]
    path = tmp_path / f"{case['name']}.json"
    path.write_text(json.dumps(matrix))
    result = run_checker(path)
    assert result.returncode == 1, result.stderr
    assert case["error"] in result.stderr, result.stderr


@pytest.mark.parametrize(
    "payload",
    [
        '{"schema_version": 1, "schema_version": 1}',
        '{"cells": [{"sdk": "2.2.0", "sdk": "2.3.0"}]}',
        '{"schema_version": NaN}',
        "[]",
        "{",
    ],
)
def test_invalid_json_has_clean_failure(tmp_path, payload):
    path = tmp_path / "bad.json"
    path.write_text(payload)
    result = run_checker(path)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


def test_missing_receipt_fails_closed(tmp_path):
    result = run_checker(MATRIX, "--sdk-receipt", tmp_path)
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


def _junit_name(selector):
    file, name = selector.split("::", 1)
    raw = file.removesuffix(".py").replace("/", ".") + "\0" + name
    return "case-" + hashlib.sha256(raw.encode()).hexdigest()


@pytest.fixture
def sdk_receipt(tmp_path):
    """Synthetic public receipt with the same layout as P2's downloaded artifact."""
    matrix = json.loads((FIXTURES / "complete.json").read_text())
    ci = matrix["evidence"]["sdk_qualification"]
    receipt = tmp_path / "receipt"
    receipt.mkdir()
    for label, sdk in (("floor", "2.2.0"), ("candidate", "2.3.0")):
        cells = [cell for cell in matrix["cells"] if cell["sdk"] == sdk]
        rows = [
            {
                k: v
                for k, v in cell.items()
                if k not in {"source", "note", "test_result"}
            }
            for cell in cells
            if cell["source"] == "P2"
        ]
        (receipt / f"rows-{label}.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "sdk": sdk,
                    "python": ci["legs"][label]["python"],
                    "rows": rows,
                }
            )
        )
        (receipt / f"resolution-{label}.txt").write_text(
            f"mcp=={sdk}\nmcp-types=={sdk}\nhttpx2==2.12.0\n"
        )
        names = {_junit_name(cell["selector"]) for cell in cells}
        suite = ET.Element("testsuite")
        for name in sorted(names):
            ET.SubElement(suite, "testcase", name=name)
        for i in range(ci["legs"][label]["cases"] - len(names)):
            ET.SubElement(suite, "testcase", name=f"case-extra-{i}")
        (receipt / f"junit-{label}.xml").write_bytes(ET.tostring(suite))
    (receipt / "summary.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run": {
                    k: ci[k] for k in ("run_id", "run_attempt", "sha", "event_name")
                },
                "legs": ci["legs"],
            }
        )
    )
    return matrix, receipt


def _save_receipt_matrix(tmp_path, matrix, receipt):
    matrix["evidence"]["sdk_qualification"]["files"] = {
        p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in receipt.iterdir()
    }
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps(matrix))
    return path


def test_sdk_receipt_reconciles(sdk_receipt, tmp_path):
    matrix, receipt = sdk_receipt
    path = _save_receipt_matrix(tmp_path, matrix, receipt)
    result = run_checker(path, "--sdk-receipt", receipt)
    assert result.returncode == 0, result.stderr
    # The published digest must also bind the bytes, not just parsed values.
    with (receipt / "rows-floor.json").open("a") as stream:
        stream.write("\n")
    result = run_checker(path, "--sdk-receipt", receipt)
    assert result.returncode == 1
    assert "receipt digest mismatch" in result.stderr


@pytest.mark.parametrize(
    "mutation,error",
    [
        ("skipped", "skipped or failed JUnit case"),
        ("missing-selector", "selector absent from version-matched JUnit"),
        ("duplicate-case", "missing or duplicate JUnit case"),
        ("wire-observation", "wire observations differ from receipt"),
        ("wrong-sdk", "receipt version mismatch"),
        ("wrong-pin", "receipt resolution mismatch"),
        ("wrong-sha", "receipt identity mismatch"),
    ],
)
def test_sdk_receipt_rejects_false_evidence(sdk_receipt, tmp_path, mutation, error):
    matrix, receipt = sdk_receipt
    if mutation in {"skipped", "missing-selector", "duplicate-case"}:
        path = receipt / "junit-floor.xml"
        root = ET.fromstring(path.read_bytes())
        if mutation == "skipped":
            ET.SubElement(root[0], "skipped")
        elif mutation == "missing-selector":
            # Keep counts unchanged to prove selector reconciliation, not counting.
            root[0].set("name", "case-not-the-proving-selector")
        else:
            root[1].set("name", root[0].get("name"))
        path.write_bytes(ET.tostring(root))
    elif mutation in {"wire-observation", "wrong-sdk"}:
        path = receipt / "rows-floor.json"
        data = json.loads(path.read_text())
        if mutation == "wire-observation":
            data["rows"][0]["observation"] = "served"
        else:
            data["sdk"] = "2.3.0"
        path.write_text(json.dumps(data))
    elif mutation == "wrong-pin":
        (receipt / "resolution-floor.txt").write_text("mcp==2.3.0\n")
    else:
        path = receipt / "summary.json"
        data = json.loads(path.read_text())
        data["run"]["sha"] = "0" * 40
        path.write_text(json.dumps(data))
    path = _save_receipt_matrix(tmp_path, matrix, receipt)
    result = run_checker(path, "--sdk-receipt", receipt)
    assert result.returncode == 1
    assert error in result.stderr, result.stderr
