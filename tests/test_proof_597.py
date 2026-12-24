from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_597(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 597, "1117c73db18134eb29859b1323d8d64189dd3fb2", "2ef43abe4fdaf211bb3554f00c99ae25c9a8dabf"),
        pytrace=False,
    )
