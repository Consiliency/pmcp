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


@pytest.fixture
def checker():
    # Load only the stdlib checker, without depending on scripts being a package.
    import runpy

    return runpy.run_path(str(CHECKER))["main"].__globals__


@pytest.mark.parametrize("kind", ["array", "object"])
def test_deep_json_fails_without_traceback(tmp_path, kind):
    opening, closing = ("[", "]") if kind == "array" else ('{"private-value":', "}")
    path = tmp_path / "deep.json"
    path.write_text(opening * 1000 + "0" + closing * 1000)
    result = run_checker(path)
    assert result.returncode == 1
    # Python 3.10 hits the recursion limit while parsing; 3.12+ parses the
    # input and then refuses its fields. Either way: one fixed line, no
    # traceback and no input value.
    assert result.stderr in {
        "wire matrix invalid: malformed or unavailable input\n",
        "wire matrix invalid: invalid matrix fields\n",
    }
    assert "Traceback" not in result.stderr
    assert "private-value" not in result.stderr


@pytest.mark.parametrize("error", [MemoryError, RecursionError, ValueError])
def test_library_errors_never_expose_values(checker, monkeypatch, capsys, error):
    def fail(_):
        raise error("PRIVATE-INPUT-MUST-NOT-LEAK")

    monkeypatch.setitem(checker, "read_json", fail)
    assert checker["main"]([str(MATRIX)]) == 1
    assert (
        capsys.readouterr().err
        == "wire matrix invalid: malformed or unavailable input\n"
    )


@pytest.mark.parametrize(
    "payload,reason",
    [
        ('{"schema_version": 1, "schema_version": 1}', "duplicate JSON member"),
        ('{"schema_version": NaN}', "invalid JSON constant"),
    ],
)
def test_checker_errors_keep_fixed_diagnostics(tmp_path, payload, reason):
    path = tmp_path / "bad.json"
    path.write_text(payload)
    result = run_checker(path)
    assert result.returncode == 1
    assert result.stderr == f"wire matrix invalid: {reason}\n"


@pytest.mark.parametrize("sanitized", [False, True])
@pytest.mark.parametrize("outcome", ["failure", "error", "skipped", "unknown"])
def test_namespaced_junit_children_rejected(checker, tmp_path, sanitized, outcome):
    path = tmp_path / "junit.xml"
    path.write_text(
        '<testsuite><testcase classname="suite" name="case">'
        f'<x:{outcome} xmlns:x="urn:test"/></testcase></testsuite>'
    )
    with pytest.raises(ValueError, match="namespaced JUnit element"):
        checker["passed_cases"](path, sanitized=sanitized)


@pytest.mark.parametrize("field", ["classname", "name"])
@pytest.mark.parametrize("value", [None, "", "  "])
def test_probe_case_identifiers_required(checker, tmp_path, field, value):
    suite = ET.Element("testsuite")
    case = ET.SubElement(suite, "testcase", classname="suite", name="case")
    if value is None:
        del case.attrib[field]
    else:
        case.set(field, value)
    path = tmp_path / "junit.xml"
    path.write_bytes(ET.tostring(suite))
    with pytest.raises(ValueError, match="missing or duplicate JUnit case"):
        checker["passed_cases"](path)


@pytest.mark.parametrize("tag", ["testsuites", "testsuite"])
@pytest.mark.parametrize("field", ["failures", "errors", "skipped"])
def test_junit_suite_outcomes_rejected(checker, tmp_path, tag, field):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    (root if tag == "testsuites" else suite).set(field, "1")
    ET.SubElement(suite, "testcase", classname="suite", name="case")
    path = tmp_path / "junit.xml"
    path.write_bytes(ET.tostring(root))
    with pytest.raises(ValueError, match="skipped or failed JUnit suite"):
        checker["passed_cases"](path)


@pytest.mark.parametrize("label", ["floor", "candidate"])
@pytest.mark.parametrize(
    "field,value",
    [("cases", 1), ("cases", True), ("cases", 33.0), ("rows", 21.0), ("rows", True)],
)
def test_matrix_receipt_counts_are_strict(tmp_path, label, field, value):
    matrix = json.loads((FIXTURES / "complete.json").read_text())
    matrix["evidence"]["sdk_qualification"]["legs"][label][field] = value
    path = tmp_path / "matrix.json"
    path.write_text(json.dumps(matrix))
    result = run_checker(path)
    assert result.returncode == 1
    assert "invalid receipt counts" in result.stderr


@pytest.mark.parametrize(
    "filename", ["summary.json", "rows-floor.json", "rows-candidate.json"]
)
@pytest.mark.parametrize(
    "field,value",
    [
        ("schema_version", True),
        ("schema_version", 1.0),
        ("schema_version", 2),
        ("extra", "private"),
    ],
)
def test_receipt_envelopes_are_strict(sdk_receipt, tmp_path, filename, field, value):
    matrix, receipt = sdk_receipt
    path = receipt / filename
    data = json.loads(path.read_text())
    data[field] = value
    path.write_text(json.dumps(data))
    result = run_checker(
        _save_receipt_matrix(tmp_path, matrix, receipt), "--sdk-receipt", receipt
    )
    assert result.returncode == 1
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("label", ["floor", "candidate"])
@pytest.mark.parametrize("field", ["rows", "cases"])
def test_summary_counts_reject_floats(sdk_receipt, tmp_path, label, field):
    matrix, receipt = sdk_receipt
    path = receipt / "summary.json"
    data = json.loads(path.read_text())
    data["legs"][label][field] = float(data["legs"][label][field])
    path.write_text(json.dumps(data))
    result = run_checker(
        _save_receipt_matrix(tmp_path, matrix, receipt), "--sdk-receipt", receipt
    )
    assert result.returncode == 1
    assert "invalid receipt counts" in result.stderr


@pytest.mark.parametrize("pin", ["mcp==2.2.0", "mcp==2.3.0"])
def test_resolution_requires_one_sdk_pin(sdk_receipt, tmp_path, pin):
    matrix, receipt = sdk_receipt
    with (receipt / "resolution-floor.txt").open("a") as stream:
        stream.write(pin + "\n")
    result = run_checker(
        _save_receipt_matrix(tmp_path, matrix, receipt), "--sdk-receipt", receipt
    )
    assert result.returncode == 1
    assert "receipt resolution mismatch" in result.stderr


@pytest.mark.parametrize(
    "reader", ["read_json", "digest", "passed_cases", "resolution"]
)
def test_every_input_read_is_bounded(checker, monkeypatch, sdk_receipt, reader):
    import io

    matrix, receipt = sdk_receipt
    filename = "resolution-floor.txt" if reader == "resolution" else "oversized"
    target = receipt / filename
    target.touch()
    original_open = Path.open

    class GrowingInput(io.BytesIO):
        def read(self, size=-1):
            # Model a stream that grew after stat; never allocate unbounded data.
            assert 0 < size <= 8 * 1024 * 1024 + 1, "unbounded input read"
            return b" " * size

    def open_input(path, *args, **kwargs):
        return (
            GrowingInput() if path == target else original_open(path, *args, **kwargs)
        )

    monkeypatch.setattr(Path, "open", open_input)
    with pytest.raises(ValueError, match="byte limit"):
        if reader == "resolution":
            # Isolate resolution parsing from the earlier digest checks.
            monkeypatch.setitem(
                checker,
                "digest",
                lambda path: matrix["evidence"]["sdk_qualification"]["files"][
                    path.name
                ],
            )
            checker["reconcile_sdk"](matrix, receipt)
        else:
            checker[reader](target)


@pytest.fixture
def probe_receipt(tmp_path):
    matrix = json.loads((FIXTURES / "complete.json").read_text())
    suite = ET.Element("testsuite", failures="0", errors="0", skipped="0")
    selectors = {control["selector"] for control in matrix["probe"]["controls"]}
    for selector in sorted(selectors):
        file, name = selector.split("::", 1)
        ET.SubElement(
            suite,
            "testcase",
            classname=file.removesuffix(".py").replace("/", "."),
            name=name,
        )
    for i in range(matrix["evidence"]["probe"]["tests"] - len(selectors)):
        ET.SubElement(suite, "testcase", classname="extra", name=f"case-{i}")
    path = tmp_path / "probe.xml"
    path.write_bytes(ET.tostring(suite))
    return matrix, path


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "digest",
        "count",
        "selector",
        "duplicate",
        "skipped",
        "namespace",
        "suite-failure",
        "classname",
        "name",
    ],
)
def test_probe_junit_reconciliation(probe_receipt, tmp_path, mutation):
    matrix, path = probe_receipt
    root = ET.fromstring(path.read_bytes())
    if mutation == "count":
        root.remove(root[-1])
    elif mutation == "selector":
        root[0].set("name", "absent-selector")
    elif mutation == "duplicate":
        root.append(copy.deepcopy(root[0]))
    elif mutation == "skipped":
        ET.SubElement(root[0], "skipped")
    elif mutation == "namespace":
        ET.SubElement(root[0], "{urn:test}failure")
    elif mutation == "suite-failure":
        root.set("failures", "1")
    elif mutation in {"classname", "name"}:
        root[0].set(mutation, "")
    path.write_bytes(ET.tostring(root))
    matrix["evidence"]["probe"]["junit_sha256"] = hashlib.sha256(
        path.read_bytes()
    ).hexdigest()
    if mutation == "digest":
        path.write_bytes(path.read_bytes() + b"\n")
    matrix_path = tmp_path / "matrix.json"
    matrix_path.write_text(json.dumps(matrix))
    result = run_checker(matrix_path, "--probe-junit", path)
    assert result.returncode == (0 if mutation is None else 1), result.stderr
    assert "Traceback" not in result.stderr


@pytest.mark.parametrize("sanitized", [False, True])
@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-le", "utf-16-be", "utf-32"])
def test_junit_rejects_non_utf8(checker, tmp_path, sanitized, encoding):
    path = tmp_path / "junit.xml"
    path.write_bytes(
        (
            '<!DOCTYPE testsuite [<!ENTITY outcome "case">]>'
            '<testsuite><testcase classname="suite" name="&outcome;"/></testsuite>'
        ).encode(encoding)
    )
    with pytest.raises(ValueError):
        checker["passed_cases"](path, sanitized=sanitized)


@pytest.mark.parametrize("sanitized", [False, True])
@pytest.mark.parametrize("outcome", ["failure", "error", "skipped"])
@pytest.mark.parametrize("placement", ["suite", "nested-case", "wrapper"])
def test_junit_rejects_outcomes_anywhere(
    checker, tmp_path, sanitized, outcome, placement
):
    root = ET.Element("testsuites")
    suite = ET.SubElement(root, "testsuite")
    case = ET.SubElement(suite, "testcase", classname="suite", name="case")
    parent = {
        "suite": suite,
        "nested-case": ET.SubElement(case, "details"),
        "wrapper": ET.SubElement(root, "details"),
    }[placement]
    ET.SubElement(parent, outcome)
    path = tmp_path / "junit.xml"
    path.write_bytes(ET.tostring(root))
    with pytest.raises(ValueError, match="skipped or failed JUnit"):
        checker["passed_cases"](path, sanitized=sanitized)


@pytest.mark.parametrize("label", ["floor", "candidate"])
@pytest.mark.parametrize(
    "extra",
    [
        "mcp-types==2.2.0",
        "mcp-types==2.3.0",
        "httpx2==2.12.0",
        "httpx2==9.0.0",
        "MCP==2.2.0",
        "mcp_types==2.2.0",
        "mcp.types==2.2.0",
        "bad--name==1.0",
        "other @ https://example.invalid/package.whl",
        "other>=1.0",
        "other==",
        "other==1.0 # comment",
        " other==1.0",
        "other==1.0 ",
        "# comment",
        "",
    ],
)
def test_resolution_rejects_noncanonical_or_duplicate_pins(
    sdk_receipt, tmp_path, label, extra
):
    matrix, receipt = sdk_receipt
    with (receipt / f"resolution-{label}.txt").open("a") as stream:
        stream.write(extra + "\n")
    result = run_checker(
        _save_receipt_matrix(tmp_path, matrix, receipt), "--sdk-receipt", receipt
    )
    assert result.returncode == 1
    assert "receipt resolution mismatch" in result.stderr


@pytest.mark.parametrize(
    "mutation",
    [
        None,
        "pending",
        "bare-pass",
        "missing-leg",
        "missing-digest",
        "bad-digest",
        "bad-sha",
        "wrong-sdk",
        "wrong-python",
        "zero-tests",
        "float-tests",
        "bool-tests",
        "failure",
        "error",
        "skipped",
        "extra-field",
    ],
)
def test_v4_integration_receipt(checker, mutation):
    matrix = json.loads((FIXTURES / "complete.json").read_text())
    receipt = matrix["evidence"]["integration"]
    leg = receipt["legs"]["V4-candidate"]
    if mutation == "pending":
        matrix["evidence"]["integration"] = "pending_v4"
    elif mutation == "bare-pass":
        matrix["evidence"]["integration"] = "passed_v4"
    elif mutation == "missing-leg":
        del receipt["legs"]["V4-cli"]
    elif mutation == "missing-digest":
        del leg["junit_sha256"]
    elif mutation == "bad-digest":
        leg["junit_sha256"] = "not-a-digest"
    elif mutation == "bad-sha":
        receipt["sha"] = "96b126e"
    elif mutation == "wrong-sdk":
        leg["sdk"] = "2.2.0"
    elif mutation == "wrong-python":
        leg["python"] = "3.12.3"
    elif mutation in {"zero-tests", "float-tests", "bool-tests"}:
        leg["tests"] = {"zero-tests": 0, "float-tests": 114.0, "bool-tests": True}[
            mutation
        ]
    elif mutation in {"failure", "error", "skipped"}:
        leg[
            {"failure": "failures", "error": "errors", "skipped": "skipped"}[mutation]
        ] = 1
    elif mutation == "extra-field":
        receipt["host"] = "private-value"
    if mutation in {None, "pending"}:
        checker["validate"](matrix)
    else:
        with pytest.raises(ValueError, match="V4"):
            checker["validate"](matrix)
