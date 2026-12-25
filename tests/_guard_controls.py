"""Throwaway: run the negative controls of Consiliency/pmcp#475 on hosted CI.

Each control undoes one decision of the guard in a private copy of the
repository; the guard's own tests must then fail. Never merge this branch.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CONTROLS = json.loads((ROOT / "tests/_guard_controls.json").read_text("utf-8"))
SHARDS = 4
GUARDS = "tests/test_workflow_guards.py"
# The tests of the latest round: quick, and most new controls fall to them.
FIRST = [
    f"{GUARDS}::{name}"
    for name in (
        "test_an_ordinary_step_is_accepted",
        "test_a_formatted_command_name_is_refused",
        "test_a_literal_format_beside_an_invocation_is_refused",
        "test_an_alias_write_beside_a_subexpression_string_is_refused",
        "test_single_quotes_in_a_parameter_word",
        "test_a_literal_in_a_workflow_expression_is_read",
        "test_old_arithmetic_does_not_end_the_command",
        "test_publication_commands_are_read_as_words",
        "test_other_publication_tools_are_read_as_words",
        "test_more_static_powershell_spellings_are_refused",
        "test_the_read_twins_of_those_spellings_are_accepted",
        "test_a_refusal_of_a_very_long_script_names_the_work_budget",
        "test_a_doubled_quote_in_a_workflow_literal_is_one_quote",
        "test_publication_commands_are_read_with_both_quote_readings",
        "test_a_step_with_a_split_unread_range_is_refused",
        "test_the_promote_job_reads_every_command_or_refuses",
        "test_an_unfinished_reading_has_its_own_message",
        "test_text_bash_cannot_finish_is_still_read_for_publication",
    )
]


def shard(index: int) -> list[str]:
    return sorted(CONTROLS)[index::SHARDS]


def copy_tree(target: Path) -> Path:
    shutil.copytree(
        ROOT,
        target,
        ignore=shutil.ignore_patterns(
            ".git", ".venv", "node_modules", "__pycache__", ".ci-reports", ".coverage*"
        ),
    )
    return target


def run_guards(tree: Path, selection: list[str], stop: bool) -> tuple[set[str], str]:
    """The failing tests, and "" or the reason the run is not a result."""
    report = tree / "controls-junit.xml"
    report.unlink(missing_ok=True)
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith(("PYTEST_", "COV_", "COVERAGE_"))
    }
    env.update(GUARD_CONTROLS_INNER="1", PYTHONDONTWRITEBYTECODE="1")
    command = [sys.executable, "-B", "-m", "pytest", *selection, "-q", "-n", "0"]
    command += ["-p", "no:cacheprovider", "--no-cov", f"--junitxml={report}"]
    command += [f"--basetemp={tree.parent / 'inner'}"]
    command += ["--maxfail=1"] if stop else []
    done = subprocess.run(
        command, cwd=tree, env=env, capture_output=True, text=True, timeout=650
    )
    if done.returncode not in (0, 1) or not report.exists():
        return (
            set(),
            f"exit {done.returncode}: {done.stdout[-600:]}{done.stderr[-600:]}",
        )
    failed, reason = set(), ""
    for case in ET.parse(report).getroot().iter("testcase"):
        if case.find("error") is not None:
            reason = f"error in {case.get('name')}"
        if case.find("failure") is not None:
            failed.add(f"{case.get('classname')}::{case.get('name')}")
    return failed, reason


def verdict(tree: Path, baseline: set[str], name: str) -> str:
    """KILLED by a test the unedited copy passes, SURVIVED, or INVALID."""
    originals: dict[Path, str] = {}
    try:
        for relative, old, new in CONTROLS[name]["edits"]:
            path = tree / relative
            text = path.read_text("utf-8")
            originals.setdefault(path, text)
            if text.count(old) != 1:
                return f"INVALID anchor found {text.count(old)} times"
            path.write_text(text.replace(old, new), "utf-8")
        reason = ""
        for selection in (CONTROLS[name]["killers"], FIRST, [GUARDS]):
            if not selection:
                continue
            # The whole file is the only run that can show a survivor.
            failed, reason = run_guards(tree, selection, stop=selection != [GUARDS])
            if failed - baseline:
                return f"KILLED by {sorted(failed - baseline)[0]}"
        return f"INVALID {reason}" if reason else "SURVIVED"
    finally:
        for path, text in originals.items():
            path.write_text(text, "utf-8")
