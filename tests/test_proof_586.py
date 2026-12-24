from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_586(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 586, "97b1ba4c1e29d04e8d1024f16a4bb902cf5dccc9", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
