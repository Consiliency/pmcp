"""Throwaway: the mutation loop, one test per row of _mutate_workflow.sh."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests import _guard_controls as controls

ROWS = [
    line.split("|")
    for line in subprocess.run(
        ["scripts/_mutate_workflow.sh", "--list"],
        cwd=controls.ROOT,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    if line.strip()
]


def _run(tree: Path, *command: str) -> subprocess.CompletedProcess[str]:
    identity = {
        f"GIT_{role}_{field}": value
        for role in ("AUTHOR", "COMMITTER")
        for field, value in (("NAME", "mutant"), ("EMAIL", "mutant@example.invalid"))
    }
    env = {**os.environ, **identity, "PYTHONDONTWRITEBYTECODE": "1"}
    return subprocess.run(command, cwd=tree, env=env, capture_output=True, text=True)


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    tree = controls.copy_tree(tmp_path_factory.mktemp("loop") / "tree")
    for command in (
        ["git", "init", "-q"],
        ["git", "add", "-A", "-f"],
        ["git", "commit", "-qm", "base"],
        ["git", "tag", "base"],
    ):
        done = _run(tree, *command)
        assert done.returncode == 0, done.stderr
    return tree


def _check(repo: Path) -> subprocess.CompletedProcess[str]:
    return _run(
        repo, sys.executable, "-B", "scripts/check_workflows.py", "--base-ref", "base"
    )


def test_the_unmutated_tree_passes(repo: Path) -> None:
    done = _check(repo)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("row", ROWS, ids=[row[0] for row in ROWS])
def test_mutant(repo: Path, row: list[str]) -> None:
    name, expected, tags = row[:3]
    try:
        done = _run(repo, "bash", "scripts/_mutate_workflow.sh", name)
        assert done.returncode == 0, done.stderr
        for command in (["git", "add", "-A"], ["git", "commit", "-qm", name]):
            done = _run(repo, *command)
            assert done.returncode == 0, done.stdout + done.stderr
        done = _check(repo)
        output = done.stdout + done.stderr
        assert done.returncode == int(expected), output
        assert tags == "-" or all(tag in output for tag in tags.split()), output
    finally:
        _run(repo, "git", "reset", "-q", "--hard", "base")
        _run(repo, "git", "clean", "-fdq")
