"""Every pmcp module imports without a deprecation warning raised by pmcp itself.

pmcp 4.0.0 shipped ``from importlib.abc import Traversable``. That name was
deprecated in Python 3.12 and removed in 3.14, so 4.0.0 could not start on
3.14 even though the package declares ``Requires-Python >=3.10``. CI tests on
3.12, where the import still worked but already raised a DeprecationWarning;
promoting pmcp-attributed deprecations to errors at import time turns the next
such removal into a CI failure instead of a crashed gateway.

The import runs in a fresh interpreter: the test process has already imported
most of pmcp, and an import only warns the first time it runs.
"""

from __future__ import annotations

import subprocess
import sys

_IMPORT_EVERY_MODULE = r"""
import importlib, pkgutil, sys, warnings

for category in (DeprecationWarning, PendingDeprecationWarning):
    warnings.filterwarnings("error", category=category, module=r"pmcp(\..*)?$")

import pmcp

failed = []
for info in pkgutil.walk_packages(pmcp.__path__, "pmcp."):
    try:
        importlib.import_module(info.name)
    except Exception as exc:
        failed.append(f"{info.name}: {type(exc).__name__}: {exc}")
print("\n".join(failed))
sys.exit(1 if failed else 0)
"""


def test_every_module_imports_without_pmcp_deprecations() -> None:
    result = subprocess.run(
        [sys.executable, "-I", "-c", _IMPORT_EVERY_MODULE],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
