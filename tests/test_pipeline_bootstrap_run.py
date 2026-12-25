"""Runs the offline Node tests of the pipeline bootstrap script in this suite."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

NODE_TESTS = (
    Path(__file__).resolve().parents[1]
    / "scripts/pipeline-bootstrap/__tests__/run.test.mjs"
)


@pytest.mark.skipif(
    sys.platform == "win32" or not all(map(shutil.which, ("node", "npm", "git"))),
    reason="the bootstrap runs on Linux and its tests need node, npm and git",
)
def test_bootstrap_node_tests_pass() -> None:
    # The Node tests build their own home directory and need no install or network.
    proc = subprocess.run(
        ["node", "--test", str(NODE_TESTS)], capture_output=True, text=True, timeout=300
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
