"""THROWAWAY, never merged. Runs a change's own tests with and without the change.

Every ``test_proof_*`` item fails on purpose: a failure is how its report gets
into the job log. Read the report, not the colour.
"""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

REPO = "https://github.com/Consiliency/pmcp"


def sh(cwd: Path, *command: str) -> str:
    done = subprocess.run(command, cwd=cwd, capture_output=True, text=True)
    assert done.returncode == 0, f"{command}: {done.stdout[-1500:]}{done.stderr[-1500:]}"
    return done.stdout


def checkout(tmp: Path, head: str, base: str) -> Path:
    tree = tmp / "tree"
    tree.mkdir()
    sh(tree, "git", "init", "-q")
    sh(tree, "git", "fetch", "-q", "--depth", "1", REPO, head)
    sh(tree, "git", "fetch", "-q", "--depth", "1", REPO, base)
    sh(tree, "git", "checkout", "-q", head)
    sh(tree, "uv", "sync", "--locked", "--all-extras", "--python", "3.12")
    return tree


def run(tree: Path, tmp: Path, label: str, tests: list[str], limit: int = 600) -> str:
    home = tmp / f"home-{re.sub('[^a-z0-9]+', '-', label.lower())}"
    home.mkdir()
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("PYTEST_", "COV_", "PMCP_CI_"))
    }
    env.update(HOME=str(home), PYTHONDONTWRITEBYTECODE="1")
    command = [str(tree / ".venv/bin/python"), "-m", "pytest", "-p", "no:cacheprovider"]
    command += ["-q", "-rfE", "--tb=no", "--no-cov", "-o", "timeout=120", *tests]
    env["COLUMNS"] = "240"
    try:
        done = subprocess.run(
            command, cwd=tree, env=env, capture_output=True, text=True, timeout=limit
        )
        text, code = done.stdout, str(done.returncode)
    except subprocess.TimeoutExpired as late:
        text, code = (late.stdout or b"").decode(), "TIMEOUT"
    lines = text.splitlines()
    bad = [line[:300] for line in lines if line.startswith(("FAILED", "ERROR"))]
    total = next((x for x in reversed(lines) if re.search(r"\d+ (passed|failed|error)", x)), text[-600:])
    shown = bad[:90] + ([f"... and {len(bad) - 90} more"] if len(bad) > 90 else [])
    return "\n".join([f"### {label}: exit={code} :: {total}", *shown])


def proof(tmp: Path, number: int, head: str, base: str, shims: tuple = (), only: tuple = (), stubs: tuple = ()) -> str:
    """The change's test files at its head, then with its non-test files as before."""
    tree = checkout(tmp, head, base)
    changed = sh(tree, "git", "diff", "--name-status", "--no-renames", base, head).splitlines()
    tests, old = [], []
    for line in changed:
        status, name = line.split("\t")
        if name.startswith("tests/"):
            if Path(name).name.startswith("test_") and (not only or name in only):
                tests.append(name)
        elif not name.endswith(".md"):
            old.append((status, name))
    report = [f"PR {number} head {head} base {base}", f"old: {old}", f"tests: {tests}"]
    report.append(run(tree, tmp, "WITH the change", tests))
    for status, name in old:
        if status == "A":
            (tree / name).unlink()
        else:
            sh(tree, "git", "checkout", base, "--", name)
    for name in tests:  # a constant the old source lacks must not be the failure
        path = tree / name
        path.write_text(
            re.sub(r'(installer, "EXIT_DRAIN_SECONDS", [^)]*)\)', r"\1, raising=False)", path.read_text())
        )
    for name, before, after in shims:  # a helper the old source lacks: do nothing
        path = tree / name
        assert path.read_text().count(before) == 1
        path.write_text(path.read_text().replace(before, after))
    for name, text in stubs:  # names the old source lacks, so that tests import
        path = tree / name
        path.write_text((path.read_text() if path.exists() else "") + text)
    report.append(run(tree, tmp, "WITHOUT the change", tests))
    return "\n".join(report)
