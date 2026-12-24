from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_594(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 594, "ed2c463dfbd18ffb1028c7e844a3b2df8457188f", "b18129b82963c5d02fa5fc1cd6b7639cdb8f9f5c"),
        pytrace=False,
    )
