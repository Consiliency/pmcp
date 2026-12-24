from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_583(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 583, "d7b51606e8c3febba68b6de57ed53cde38ec5c4f", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
