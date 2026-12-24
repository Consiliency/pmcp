from pathlib import Path

import pytest

from tests._proof import proof

# Names only the new source has. No old code uses them.
STUBS = (
    (
        "src/pmcp/errors.py",
        "\n\nclass StdioLineLimitExceeded(Exception):\n    pass\n",
    ),
    (
        "src/pmcp/client/manager.py",
        "\n\nMAX_REQUEST_ID = 2**31 - 1\n\n\nclass ServerStartError(Exception):\n    pass\n",
    ),
    (
        "src/pmcp/client/request_handles.py",
        "import itertools\n\n_N = itertools.count(1)\n\n\ndef next_request_handle():\n    return next(_N)\n",
    ),
)
ONLY = tuple(
    f"tests/test_{name}.py"
    for name in (
        "startup_diagnostics",
        "request_ids",
        "tools",
        "client_manager",
        "provision_and_task_results",
        "cancel_teardown",
        "errors",
    )
)


def test_proof_603(tmp_path: Path) -> None:
    pytest.fail(
        proof(
            tmp_path,
            603,
            "084e4818071ad430f1a2d37517ba563c1dd0701c",
            "649ac3d6dde601bf8a09b8e553194190c266066c",
            only=ONLY,
            stubs=STUBS,
        ),
        pytrace=False,
    )
