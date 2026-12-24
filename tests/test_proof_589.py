from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_589(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 589, "0995447617b591d38e229ff679981bb702eb107a", "ec87d4d0638f931be71950e002d69ec700b78521"),
        pytrace=False,
    )
