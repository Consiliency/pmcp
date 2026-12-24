"""``scripts/op_live_compat.py`` against a FAKE ``op`` (Consiliency/pmcp#502).

The script is the operator's live check. Nothing here runs the real ``op`` or
reaches 1Password: the ``host`` fixture's fake executable answers every call.
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli
from tests.test_secret_refs_487 import REF, TOKEN, VALUE, Host
from tests.test_secret_refs_487 import host  # noqa: F401 -- the fixture

pytestmark = pytest.mark.skipif(
    os.name != "posix", reason="secret references are POSIX-only"
)

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "op_live_compat.py"
HELP = "  --no-newline\n  --no-color\n  --cache\n  --config string\n"


def _script() -> Any:
    spec = importlib.util.spec_from_file_location("op_live_compat", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _check(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    help_entry: dict[str, Any],
    version_exit: int = 0,
) -> int:
    """``main()`` without its rotation step (exit 2 = every other check passed)."""
    host.write_token()
    host.op.table(
        {
            "--help": help_entry,
            "--version": {"stdout": "2.42.0", "exit": version_exit},
            REF: {"stdout": VALUE},
        }
    )
    # The script's own startup load, with no search for a real ``.env``.
    real = cli.load_startup_env
    monkeypatch.setattr(
        cli, "load_startup_env", lambda: real(dotenv_path=str(host.home / ".env"))
    )
    monkeypatch.setattr(
        sys, "argv", ["op_live_compat.py", "--ref", REF, "--skip-rotation"]
    )
    return int(_script().main())


def test_the_check_passes_and_names_the_script_and_the_op_it_ran(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _check(host, monkeypatch, {"stdout": HELP}) == 2
    out = capsys.readouterr().out
    assert hashlib.sha256(SCRIPT.read_bytes()).hexdigest() in out
    assert os.path.realpath(host.op.path) in out
    assert VALUE not in out and TOKEN not in out and REF not in out


def test_a_help_command_that_fails_is_not_evidence(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The flags are all printed, but the command did not succeed."""
    assert _check(host, monkeypatch, {"stdout": HELP, "exit": 3}) == 1
    out = capsys.readouterr().out
    assert "[FAIL] op documents pmcp's flags" in out
    assert "`op --help` exited 3" in out


def test_a_version_command_that_fails_fails_the_check(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert _check(host, monkeypatch, {"stdout": HELP}, version_exit=3) == 1
    assert "[FAIL] op --version exits 0" in capsys.readouterr().out


def test_a_flag_inside_a_longer_one_is_not_documented(
    host: Host,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    longer = HELP.replace("--cache", "--x--cache")
    assert _check(host, monkeypatch, {"stdout": longer}) == 1
    assert "missing=['--cache']" in capsys.readouterr().out
