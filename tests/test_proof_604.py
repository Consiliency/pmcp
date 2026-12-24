from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_604(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 604, "576a4827214f963c7e3494a389cc58449cff7260", "649ac3d6dde601bf8a09b8e553194190c266066c"),
        pytrace=False,
    )
