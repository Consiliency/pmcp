from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_590(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 590, "2960eaada81429a9415cd0d6524a90ecd6c2ccdc", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
