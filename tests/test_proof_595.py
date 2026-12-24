from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_595(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 595, "fd4a4dced6e49813413d4b797cb63e3fca737843", "3a3b6cc415c94819efd312667de1fec04b491ef5"),
        pytrace=False,
    )
