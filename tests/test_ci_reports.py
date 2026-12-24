"""Public-report canaries and failure-path checks (raw reports must stay local)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "ci_reports", ROOT / "scripts/ci_reports.py"
)
assert spec and spec.loader
reports = importlib.util.module_from_spec(spec)
spec.loader.exec_module(reports)

REFUSAL = "::error::Diagnostic evidence missing or unsafe; upload refused\n"
INCOMPLETE = (
    "::warning::Timing evidence incomplete; observed phases retained; "
    "not success evidence\n"
)


def inputs(raw: Path) -> None:
    raw.mkdir()
    (raw / "junit.xml").write_text(
        '<testsuites><testsuite><testcase name="test_ok" time="0.5"/></testsuite></testsuites>'
    )
    (raw / "timings.json").write_text(
        json.dumps(
            {
                "schema": 2,
                "expected_workers": 1,
                "unattributed_reports": 0,
                "workers": [
                    {
                        "worker": "gw0",
                        "collected_total": 1,
                        "finished": True,
                        "crashed": False,
                        "phases": [
                            {
                                "id": "a" * 64,
                                "phase": "teardown",
                                "outcome": "passed",
                                "seconds": 0.5,
                            }
                        ],
                    }
                ],
            }
        )
    )
    (raw / "environment.json").write_text(
        json.dumps(
            {
                "tools": dict.fromkeys(("python", "uv", "node", "npm"), "1.2.3"),
                "dependencies": dict.fromkeys(
                    (
                        "pytest",
                        "pytest-xdist",
                        "pytest-cov",
                        "coverage",
                        "mcp",
                        "anyio",
                        "uvicorn",
                        "sse-starlette",
                    ),
                    "1.2.3",
                ),
                "runner": {"ImageOS": "ubuntu24", "ImageVersion": "20261019.1.0"},
            }
        )
    )


@pytest.fixture
def run_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, value in {
        "GITHUB_SHA": "b" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "2",
        "GITHUB_EVENT_NAME": "pull_request",
    }.items():
        monkeypatch.setenv(key, value)


def test_text_attributes_properties_and_parameter_canaries_are_discarded() -> None:
    canary = "REJECTED-CANARY-DO-NOT-UPLOAD"
    data = f'''<testsuites><testsuite name="{canary}" hostname="/private/home">
    <properties><property name="secret" value="{canary}"/></properties>
    <testcase classname="/private/{canary}" name="test_x[{canary}]" file="{canary}" time="1.25">
    <failure message="{canary}">{canary}&#27;[31m&#10;forged line</failure>
    <system-out>{canary}</system-out><system-err>{canary}</system-err>
    </testcase></testsuite></testsuites>'''.replace("&#27;", "[ESC]")
    safe, count = reports.sanitize_junit(data.encode())
    assert count == 1
    assert canary.encode() not in safe
    assert b"private" not in safe and b"forged" not in safe and b"ESC" not in safe
    assert b"failure" in safe and b' time="1.25"' in safe
    assert reports.sanitize_junit(data.encode())[0] == safe


@pytest.mark.parametrize(
    "data",
    [
        b'<!DOCTYPE x [<!ENTITY x "secret">]><testsuite/>',
        b"<broken",
        b"<testsuite/>",
        b'<testsuite><testcase time="NaN"/></testsuite>',
        b'<testsuite><testcase><x:error xmlns:x="urn:unknown"/></testcase></testsuite>',
    ],
)
def test_malformed_empty_entities_and_namespaced_reports_are_refused(
    data: bytes,
) -> None:
    with pytest.raises((ValueError, reports.ET.ParseError)):
        reports.sanitize_junit(data)


def test_success_is_bound_and_only_allowlisted_files_exist(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, run_identity: None
) -> None:
    raw, safe = tmp_path / "raw", tmp_path / "safe"
    inputs(raw)
    (raw / "unsafe.log").write_text("SECRET-CANARY")
    monkeypatch.setattr(sys, "argv", ["ci_reports", str(raw), str(safe)])
    assert reports.main() == 0
    assert {p.name for p in safe.iterdir()} == {
        "junit-123-2-controller.xml",
        "timings-123-2-controller.json",
        "timings-123-2-gw0.json",
        "environment-123-2-controller.json",
    }
    result = json.loads((safe / "timings-123-2-controller.json").read_text())
    assert result["run"] == {
        "sha": "b" * 40,
        "run_id": "123",
        "run_attempt": "2",
        "event_name": "pull_request",
    }
    worker = result["workers"][0]
    assert worker["report"] == "timings-123-2-gw0.json"
    assert "phases" not in worker
    detail = json.loads((safe / worker["report"]).read_text())
    assert detail["run"] == result["run"] and detail["worker"] == "gw0"
    assert detail["phases"][0]["phase"] == "teardown"
    assert all("SECRET-CANARY" not in p.read_text() for p in safe.iterdir())


@pytest.mark.parametrize(
    "change",
    [
        "missing-junit",
        "missing-worker",
        "invalid-worker",
        "invalid-identity",
        "invalid-json",
    ],
)
def test_failure_never_installs_safe_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    run_identity: None,
    change: str,
) -> None:
    raw, safe = tmp_path / "raw", tmp_path / "safe"
    inputs(raw)
    if change == "missing-junit":
        (raw / "junit.xml").unlink()
    elif change == "missing-worker":
        (raw / "timings.json").unlink()
    elif change == "invalid-worker":
        (raw / "timings.json").write_text('{"worker":"SECRET-CANARY"}')
    elif change == "invalid-identity":
        monkeypatch.setenv("GITHUB_SHA", "SECRET-CANARY")
    else:
        (raw / "timings.json").write_text("SECRET-CANARY")
    monkeypatch.setattr(sys, "argv", ["ci_reports", str(raw), str(safe)])
    assert reports.main() == 1
    assert not safe.exists()
    # A traceback goes to stderr, so checking stdout alone would miss one.
    captured = capsys.readouterr()
    assert "SECRET-CANARY" not in captured.out + captured.err
    assert (captured.out, captured.err) == (REFUSAL, "")


def test_report_size_is_bounded_before_parse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "large"
    file.write_bytes(b"x" * 20)
    monkeypatch.setattr(reports, "MAX_BYTES", 10)
    with pytest.raises(ValueError):
        reports.bounded_read(file)


def test_workflow_upload_cannot_run_on_sanitizer_failure() -> None:
    doc: dict[str, Any] = yaml.safe_load(
        (ROOT / ".github/workflows/test.yml").read_text()
    )
    steps = doc["jobs"]["test"]["steps"]
    sanitize = next(step for step in steps if step.get("id") == "sanitize")
    upload = next(step for step in steps if step.get("name") == "Upload safe reports")
    assert sanitize["if"] == "always()"
    assert not sanitize.get("continue-on-error")
    assert "steps.sanitize.outcome == 'success'" in upload["if"]
    assert "vars.PMCP_CI_DISABLE_REPORTS == ''" in upload["if"]
    assert upload["with"]["path"] == ".ci-reports/safe/"
    assert upload["with"]["retention-days"] == 14


@pytest.mark.parametrize(
    "mutation",
    ["missing-worker", "crash", "unfinished", "no-collection", "unknown-report"],
)
def test_partial_controller_inventory_is_visible(tmp_path: Path, mutation: str) -> None:
    raw = tmp_path / "raw"
    inputs(raw)
    path = raw / "timings.json"
    data = json.loads(path.read_text())
    if mutation == "missing-worker":
        data["expected_workers"] = 2
    elif mutation == "crash":
        data["workers"][0]["crashed"] = True
    elif mutation == "unfinished":
        data["workers"][0]["finished"] = False
    elif mutation == "no-collection":
        data["workers"][0]["collected_total"] = None
    else:
        data["unattributed_reports"] = 1
    path.write_text(json.dumps(data))
    timing = reports.sanitize_timings(raw)
    assert timing["complete"] is False
    assert timing["workers"][0]["phases"]


def test_timing_ids_are_rederived_and_missing_junit_time_is_not_invented(
    tmp_path: Path,
) -> None:
    raw = tmp_path / "raw"
    inputs(raw)
    timing = reports.sanitize_timings(raw)
    assert timing["workers"][0]["phases"][0]["id"] != "a" * 64
    safe, _ = reports.sanitize_junit(b'<testsuite><testcase name="one"/></testsuite>')
    assert b"time=" not in safe


def test_environment_recorder_fixed_inventory_and_private_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    spec = importlib.util.spec_from_file_location(
        "ci_environment", ROOT / "scripts/ci_environment.py"
    )
    assert spec and spec.loader
    recorder = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(recorder)
    values = {"uv": "uv 0.13.1", "node": "v22.1.0", "npm": "10.9.0"}
    monkeypatch.setattr(
        recorder.subprocess,
        "check_output",
        lambda command, **kwargs: values[command[0]],
    )
    monkeypatch.setattr(recorder.importlib.metadata, "version", lambda name: "1.2.3")
    monkeypatch.setenv("SECRET_CANARY", "NEVER-UPLOAD")
    result = recorder.environment()
    assert set(result) == {"schema", "tools", "dependencies", "runner"}
    assert set(result["dependencies"]) == set(recorder.PACKAGES)
    assert "NEVER-UPLOAD" not in json.dumps(result)
    values["uv"] = "SECRET-CANARY /private/path"
    with pytest.raises(ValueError, match="^unexpected tool version$"):
        recorder.environment()


def test_deep_json_uses_fixed_refusal_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    run_identity: None,
) -> None:
    raw, safe = tmp_path / "raw", tmp_path / "safe"
    inputs(raw)
    # 2000 levels parse without error on Python 3.12 and later, and the refusal
    # then comes from the schema check instead of the RecursionError catch.
    deep = "[" * 100_000 + '"SECRET-CANARY"' + "]" * 100_000
    with pytest.raises(RecursionError):
        json.loads(deep)
    (raw / "timings.json").write_text(deep)
    monkeypatch.setattr(sys, "argv", ["ci_reports", str(raw), str(safe)])
    assert reports.main() == 1
    captured = capsys.readouterr()
    assert captured.out == REFUSAL
    assert captured.err == "" and not safe.exists()


@pytest.mark.parametrize(
    ("started", "replacements", "status", "output"),
    [
        pytest.param(128, 0, 0, "", id="128-started"),
        pytest.param(127, 1, 0, INCOMPLETE, id="127-started-1-replacement"),
        pytest.param(128, 1, 1, REFUSAL, id="128-started-1-replacement"),
    ],
)
def test_worker_bound_counts_replacements_and_never_truncates(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    run_identity: None,
    started: int,
    replacements: int,
    status: int,
    output: str,
) -> None:
    """The bound is on workers seen: a crashed worker and its replacement are two."""
    raw, safe = tmp_path / "raw", tmp_path / "safe"
    inputs(raw)
    path = raw / "timings.json"
    data = json.loads(path.read_text())
    [template] = data["workers"]
    names = [f"gw{number}" for number in range(started + replacements)]
    # xdist sets the expected count once, at startup, and gives each replacement
    # a new id. The crashed worker stays in the inventory.
    data["expected_workers"] = started
    data["workers"] = [
        {**template, "worker": name, "crashed": index < replacements}
        for index, name in enumerate(names)
    ]
    path.write_text(json.dumps(data))
    monkeypatch.setattr(sys, "argv", ["ci_reports", str(raw), str(safe)])
    assert reports.main() == status
    captured = capsys.readouterr()
    assert (captured.out, captured.err) == (output, "")
    if status:
        assert not safe.exists()
        return
    controller = json.loads((safe / "timings-123-2-controller.json").read_text())
    assert controller["complete"] is (replacements == 0)
    assert controller["expected_workers"] == started
    assert [worker["worker"] for worker in controller["workers"]] == names
    assert all((safe / worker["report"]).is_file() for worker in controller["workers"])
