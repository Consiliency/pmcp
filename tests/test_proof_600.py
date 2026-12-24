from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_600(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 600, "2ad3cc9fe718197ff2992323c279c656694055c5", "7deb9a65b1461fd1628299dc4b926633fd256e0a"),
        pytrace=False,
    )
