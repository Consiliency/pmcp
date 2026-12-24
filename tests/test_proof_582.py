from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_582(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 582, "ed27dd7d27f8335e6671492da789d98252a96f96", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
