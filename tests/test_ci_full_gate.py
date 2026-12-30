"""Exercise the ACTUAL embedded bootstrap with same-run GitHub result fixtures."""

from __future__ import annotations

import copy
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
spec = importlib.util.spec_from_file_location(
    "full_contract", ROOT / ".github/ci-policy/full_contract.py"
)
assert spec and spec.loader
contract = importlib.util.module_from_spec(spec)
spec.loader.exec_module(contract)


def embedded(job: str) -> str:
    code = WORKFLOW["jobs"][job]["steps"][0]["run"]
    assert code.startswith("python3 -I -B - <<'PY'\n") and code.endswith("PY\n")
    return code.split("\n", 1)[1].rsplit("\nPY", 1)[0]


@pytest.fixture
def binding(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    for key, value in {
        "GITHUB_SHA": "a" * 40,
        "GITHUB_RUN_ID": "123",
        "GITHUB_RUN_ATTEMPT": "1",
        "GITHUB_REPOSITORY_ID": "456",
        "GITHUB_EVENT_NAME": "pull_request",
        "GITHUB_OUTPUT": str(tmp_path / "output"),
        "FORCE_FULL": "",
    }.items():
        monkeypatch.setenv(key, value)
    return {job: {"result": "success"} for job in contract.FULL_JOBS}


def evaluate(
    needs: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    change: dict[str, Any] | None = None,
) -> None:
    output = Path(os.environ["GITHUB_OUTPUT"])
    exec(compile(embedded("ci-scope"), "<scope>", "exec"), {})
    decision = json.loads(output.read_text().split("decision=")[-1])
    if change:
        decision.update(change)
    monkeypatch.setenv("SCOPE_DECISION", json.dumps(decision))
    monkeypatch.setenv("NEEDS_JSON", json.dumps(needs))
    exec(compile(embedded("ci-required"), "<gate>", "exec"), {})


def test_full_bootstrap_passes_without_checkout_or_policy(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    evaluate(binding, monkeypatch)
    jobs = WORKFLOW["jobs"]
    assert "needs" not in jobs["test"] and "if" not in jobs["test"]
    assert jobs["ci-required"]["if"] == "always()"
    assert jobs["ci-required"]["needs"] == list(contract.FULL_JOBS)
    assert all(
        "uses" not in s for j in ("ci-scope", "ci-required") for s in jobs[j]["steps"]
    )


@pytest.mark.parametrize("job", contract.FULL_JOBS)
@pytest.mark.parametrize(
    "result", ["failure", "skipped", "cancelled", "neutral", "", "unknown"]
)
def test_every_unsatisfied_pr_job_is_red(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch, job: str, result: str
) -> None:
    binding[job]["result"] = result
    assert not contract.validate_results("pull_request", binding)
    with pytest.raises(AssertionError):
        evaluate(binding, monkeypatch)


@pytest.mark.parametrize("event", ["push", "schedule", "workflow_dispatch"])
def test_only_enumerated_non_pr_skips_apply(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch, event: str
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    for job in contract.PR_ONLY:
        binding[job]["result"] = "skipped"
    assert contract.validate_results(event, binding)
    evaluate(binding, monkeypatch)
    binding["audit"]["result"] = "failure"
    with pytest.raises(AssertionError):
        evaluate(binding, monkeypatch)


@pytest.mark.parametrize(
    "field,value",
    [
        ("mode", "ASSET_V1"),
        ("proof_valid", True),
        ("schema", "unknown"),
        ("identity", {}),
        ("reason", "asset"),
    ],
)
def test_forged_decision_never_passes(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch, field: str, value: Any
) -> None:
    with pytest.raises(AssertionError):
        evaluate(binding, monkeypatch, {field: value})


def test_restriction_remains_full_and_cannot_waive_a_red_suite(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_FULL", "anything")
    evaluate(binding, monkeypatch)
    binding["test"]["result"] = "failure"
    with pytest.raises(AssertionError):
        evaluate(binding, monkeypatch)


def test_missing_dependencies_and_unknown_events_fail(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    missing = copy.deepcopy(binding)
    missing.pop("test")
    assert not contract.validate_results("pull_request", missing)
    with pytest.raises(AssertionError):
        evaluate(missing, monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "merge_group")
    assert not contract.validate_results("merge_group", binding)
    with pytest.raises(AssertionError):
        evaluate(binding, monkeypatch)


def test_stale_attempt_names_full_rerun_recovery(
    binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    with pytest.raises(AssertionError, match="re-run all jobs"):
        evaluate(binding, monkeypatch, {"identity": {}})


# --- the embedded scripts as the runner starts them (Consiliency/pmcp#435) ----
#
# A step fails on any nonzero exit, whatever the exception was, so these run
# each script in its own interpreter instead of catching one exception type.

IDENTITY_REASON = "scope identity mismatch; re-run all jobs in a new attempt"
READS_NEEDS = "json.loads(os.environ['NEEDS_JSON'])"
READS_DECISION = "json.loads(os.environ['SCOPE_DECISION'])"
CHECKS_JOB_SET = "assert set(needs) == set(jobs)"
CHECKS_RESULT = "assert needs[job]['result'] == expected"
CHECKS_REASON = "assert decision['reason'] =="


def run_embedded(job: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", "-B", "-"],
        input=embedded(job),
        capture_output=True,
        text=True,
        check=False,
    )


def scope_decision() -> str:
    result = run_embedded("ci-scope")
    assert result.returncode == 0, result.stderr
    output = Path(os.environ["GITHUB_OUTPUT"]).read_text()
    return output.split("decision=")[-1].strip()


def assert_gate_refuses_at(control: str) -> str:
    """The gate exits nonzero, and at the line holding ``control``."""
    result = run_embedded("ci-required")
    assert result.returncode != 0, result.stdout
    assert "FULL gate satisfied" not in result.stdout
    line = int(re.findall(r'File "<stdin>", line (\d+)', result.stderr)[-1])
    # A statement may span lines; the traceback names its first or its last.
    source = "\n".join(embedded("ci-required").splitlines()[line - 1 : line + 2])
    assert control in source, result.stderr
    return result.stderr


@pytest.fixture
def gate_env(binding: dict[str, Any], monkeypatch: pytest.MonkeyPatch) -> str:
    """A satisfied gate: each test below changes exactly one input of it."""
    decision = scope_decision()
    monkeypatch.setenv("SCOPE_DECISION", decision)
    monkeypatch.setenv("NEEDS_JSON", json.dumps(binding))
    result = run_embedded("ci-required")
    assert result.returncode == 0, result.stderr
    assert "FULL gate satisfied" in result.stdout
    return decision


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("GITHUB_RUN_ATTEMPT", "2"),
        ("GITHUB_SHA", "b" * 40),
        ("GITHUB_RUN_ID", "124"),
        ("GITHUB_REPOSITORY_ID", "457"),
    ],
)
def test_one_mismatched_identity_field_asks_for_a_full_rerun(
    gate_env: str, monkeypatch: pytest.MonkeyPatch, field: str, value: str
) -> None:
    # The decision was made by this run except for one field: a re-run of only
    # the failed jobs (attempt), or another commit (SHA).
    assert json.loads(gate_env)["identity"][field] != value
    monkeypatch.setenv(field, value)
    assert IDENTITY_REASON in assert_gate_refuses_at(IDENTITY_REASON)


def test_force_full_set_only_at_the_gate_is_refused(
    gate_env: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("FORCE_FULL", "1")
    assert_gate_refuses_at(CHECKS_REASON)
    # The same restriction seen by both jobs is a satisfied gate.
    monkeypatch.setenv("SCOPE_DECISION", scope_decision())
    assert run_embedded("ci-required").returncode == 0


@pytest.mark.parametrize("output", ["", None], ids=["empty", "absent"])
def test_missing_scope_output_is_refused(
    gate_env: str, monkeypatch: pytest.MonkeyPatch, output: str | None
) -> None:
    if output is None:
        monkeypatch.delenv("SCOPE_DECISION")
    else:
        monkeypatch.setenv("SCOPE_DECISION", output)
    assert_gate_refuses_at(READS_DECISION)


ALL_GREEN = {job: {"result": "success"} for job in contract.FULL_JOBS}
MALFORMED_NEEDS: dict[str, tuple[Any, str]] = {
    "empty-text": ("", READS_NEEDS),
    "not-json": ("{", READS_NEEDS),
    "null": (None, CHECKS_JOB_SET),
    "empty-map": ({}, CHECKS_JOB_SET),
    "extra-job": ({**ALL_GREEN, "surprise": {"result": "success"}}, CHECKS_JOB_SET),
    # A list of the job names equals the expected set, so only the entry lookup
    # stands between it and a green gate.
    "list-of-names": (list(contract.FULL_JOBS), CHECKS_RESULT),
    "entry-without-result": ({**ALL_GREEN, "test": {"outputs": {}}}, CHECKS_RESULT),
    "entry-null": ({**ALL_GREEN, "test": None}, CHECKS_RESULT),
    "entry-is-text": ({**ALL_GREEN, "test": "success"}, CHECKS_RESULT),
    "result-is-a-list": ({**ALL_GREEN, "test": {"result": ["success"]}}, CHECKS_RESULT),
    "result-is-true": ({**ALL_GREEN, "test": {"result": True}}, CHECKS_RESULT),
}


@pytest.mark.parametrize("case", MALFORMED_NEEDS)
def test_malformed_needs_are_refused(
    gate_env: str, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    needs, control = MALFORMED_NEEDS[case]
    text = needs if isinstance(needs, str) else json.dumps(needs)
    monkeypatch.setenv("NEEDS_JSON", text)
    assert_gate_refuses_at(control)


@pytest.mark.parametrize(
    "case",
    [c for c, (needs, _) in MALFORMED_NEEDS.items() if not isinstance(needs, str)],
)
def test_the_reference_never_accepts_what_the_embedded_gate_refuses(case: str) -> None:
    # The embedded script is the authority. The reference may answer False or
    # raise on a malformed entry, but must not say yes.
    accepted = False
    try:
        accepted = contract.validate_results("pull_request", MALFORMED_NEEDS[case][0])
    except (AttributeError, TypeError):
        pass
    assert accepted is False
