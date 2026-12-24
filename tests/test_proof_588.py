from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_588(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 588, "e0f0fafbd4f59139a9a0e58a91123412cf2ac55a", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
