from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_587(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 587, "3fbc592a80ffde52775b36515eceeda1a4362f86", "e12e820be07bb238028b5fe42c5ac57f6003c610"),
        pytrace=False,
    )
