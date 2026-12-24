from pathlib import Path

import pytest

from tests._proof import proof


# The old source has no keep_every_entry: equal keys simply overwrote each other.
SHIM = (
    "tests/test_structured_redaction.py",
    "    keep_every_entry,\n    redact_registered_in,",
    "    redact_registered_in,",
)
NAME = "from pmcp.types import InvokeOutput\n"
SHIM_2 = (
    "tests/test_structured_redaction.py",
    NAME,
    NAME + "\n\ndef keep_every_entry(entries):\n    return {key: value for key, value, _ in entries}\n",
)


def test_proof_597(tmp_path: Path) -> None:
    pytest.fail(
        proof(tmp_path, 597, "1117c73db18134eb29859b1323d8d64189dd3fb2", "2ef43abe4fdaf211bb3554f00c99ae25c9a8dabf", shims=(SHIM, SHIM_2)),
        pytrace=False,
    )
