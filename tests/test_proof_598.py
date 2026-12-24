from pathlib import Path

import pytest

from tests._proof import proof


def test_proof_598(tmp_path: Path) -> None:
    pytest.fail(
        proof(
            tmp_path,
            598,
            "86bf5965687f9d0bc3330275ff7590381ddc8db4",
            "e622d21843fb291a3477124c9b438f38d33cca4c",
            only=(
                "tests/test_provision_and_task_results.py",
                "tests/test_lazy_start_credential_gate.py",
                "tests/test_credential_gates_handlers.py",
                "tests/test_task_tracking_cap.py",
                "tests/test_tools.py",
            ),
        ),
        pytrace=False,
    )
