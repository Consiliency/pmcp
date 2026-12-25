from __future__ import annotations

from pathlib import Path

import pytest

from tests import _guard_controls as controls


@pytest.fixture(scope="module")
def tree(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return controls.copy_tree(tmp_path_factory.mktemp("controls") / "tree")


@pytest.fixture(scope="module")
def baseline(tree: Path) -> set[str]:
    failed, reason = controls.run_guards(tree, [controls.GUARDS], stop=False)
    assert reason == ""
    print("baseline failures:", sorted(failed))
    return failed


def test_the_unedited_copy_passes(baseline: set[str]) -> None:
    # Only the entry-point tests may fail: the copy is not a git repository.
    assert all("TestCheckerEntryPoint" in name for name in baseline), baseline


@pytest.mark.parametrize("name", controls.shard(2))
def test_control_is_killed(tree: Path, baseline: set[str], name: str) -> None:
    result = controls.verdict(tree, baseline, name)
    print(name, result)
    assert result.startswith("KILLED"), f"{name}: {result}"
