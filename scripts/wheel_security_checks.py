"""Run the focused SDK rejection checks and the S0 Skills controls using the
installed wheel.

install-smoke (fresh resolve) and min-version-smoke (declared floors) both run this
against the built wheel, never the checkout: a Skills package member missing
from the wheel fails here even when the checkout still has it.
"""

import importlib.metadata as metadata
import pathlib
import sys
import pmcp
import pytest
from pmcp.skills import upstream

prefix = pathlib.Path(sys.prefix).resolve()
assert pathlib.Path(pmcp.__file__).resolve().is_relative_to(prefix)
print("installed pmcp:", pmcp.__file__)
# The S0 package reader resolves the installed package, not the checkout.
skills_root = pathlib.Path(str(upstream.packaged_root())).resolve()
assert skills_root.is_relative_to(prefix), skills_root
print("installed skills package:", skills_root)
print("packaged skills manifest sha256:", upstream.packaged_manifest_sha256())
print({name: metadata.version(name) for name in ("mcp", "aiohttp", "httpx2", "pytest")})
raise SystemExit(
    pytest.main(
        [
            "-o",
            "pythonpath=",
            "tests/test_http_transport.py",
            "tests/test_parse_error_echo.py",
            # S0a: the installed manifest, members and verifier. S0b: the
            # registered handlers at this SDK, including each required SDK
            # facility removed in turn.
            "tests/test_mcp_skills_package.py",
            "tests/test_mcp_skills_upstream.py",
            # aiohttp requests that succeed, against a local server.
            "tests/test_floor_http_client.py",
            "-q",
            "-k",
            "sdk or plumbing or received_error"
            " or test_mcp_skills_package or test_mcp_skills_upstream"
            " or test_floor_http_client or test_a_rejected_response_body",
        ]
    )
)
