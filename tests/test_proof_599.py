from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_599(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 599, "b08bf036993c800c4c40d0e73b3a0cefc7cd2cbf", "2ef43abe4fdaf211bb3554f00c99ae25c9a8dabf"),
        pytrace=False,
    )
