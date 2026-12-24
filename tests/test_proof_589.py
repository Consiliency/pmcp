from pathlib import Path

import pytest

from tests._proof import proof


SHIMS = (
    (
        "tests/test_valid_json_results.py",
        "from pmcp.server import GatewayServer, _with_json_numbers\n",
        "from pmcp.server import GatewayServer\n\n_with_json_numbers = lambda value: value\n",
    ),
)


def test_proof_589(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 589, "0995447617b591d38e229ff679981bb702eb107a", "ec87d4d0638f931be71950e002d69ec700b78521", SHIMS),
        pytrace=False,
    )
