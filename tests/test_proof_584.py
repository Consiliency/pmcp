from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_584(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 584, "8058c3f09b92755685e2ba42f1b76b4df805c784", "b7663fb0ef749a3f9a53e1ca51cfde0720e0ff09"),
        pytrace=False,
    )
