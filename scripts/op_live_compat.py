#!/usr/bin/env python3
"""Live compatibility check for 1Password secret references (Consiliency/pmcp#487 P2).

OPERATOR-RUN ONLY. This is the P2 merge gate of plan section 3.10: it talks to
the real ``op`` CLI and the real 1Password service account, so it never runs
in CI or the test suite. Its output is VALUE-FREE: it prints check names,
pass/fail, exit classes and short SHA-256 digest prefixes -- never a secret
value, the token, or ``op``'s stderr.

It first prints the SHA-256 of this script file, so a kept receipt says which
version of the check ran.

What it checks, with pmcp's own code paths (``pmcp.secret_refs``):

1. the token is found where pmcp looks for it (plan 3.1), and its source;
2. the ``op`` pmcp would execute passes the trust check (plan 3.4), and that
   binary documents every flag pmcp passes: ``--no-newline`` (in
   ``op read --help``) and the global flags ``--no-color``, ``--cache`` and
   ``--config`` (in ``op --help``, the only place ``op`` lists them);
   ``op --version`` and each help command must exit 0;
3. ``op read --no-newline --no-color --cache=false --config <dir> -- <ref>``
   resolves the given reference through pmcp's resolver (bounded, typed);
4. ``--cache=false`` reads the CURRENT value after an item edit: the script
   resolves, asks the operator to change the field in 1Password, resolves
   again, and compares digests (they must differ). ``--skip-rotation``
   leaves this step out (then the gate is incomplete and the script says so).

Usage (on the target host, as the gateway's user)::

    uv run --locked python scripts/op_live_compat.py \\
        --ref 'op://PMCP Gateway/<item>/<field>' [--op-path /usr/bin/op]

Exit status: 0 when every check passed (gate met), 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import re
import subprocess
import sys
import time
from pathlib import Path

#: Each help command, and the flags pmcp passes that it must document.
REQUIRED_FLAGS = {
    ("read", "--help"): ("--no-newline",),
    ("--help",): ("--no-color", "--cache", "--config"),
}


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]


def _result(name: str, ok: bool, detail: str = "") -> bool:
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{(': ' + detail) if detail else ''}")
    return ok


def _script_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def _documents(help_text: str, flag: str) -> bool:
    """Is ``flag`` in ``help_text`` as a whole word, not inside a longer flag?"""
    return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", help_text) is not None


def _help_problems(executable: str, env: dict[str, str]) -> list[str]:
    """What stops ``executable``'s help from proving pmcp's flags: value-free."""
    problems: list[str] = []
    for help_args, flags in REQUIRED_FLAGS.items():
        shown = subprocess.run(
            [executable, *help_args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
        )
        if shown.returncode != 0:
            problems.append(f"`op {' '.join(help_args)}` exited {shown.returncode}")
            continue
        missing = [flag for flag in flags if not _documents(shown.stdout, flag)]
        if missing:
            problems.append(f"missing={missing}")
    return problems


async def _resolve(reference: str) -> tuple[str | None, str | None]:
    from pmcp.credential_state import CredentialUnavailableError
    from pmcp.secret_refs import SPAWN_RESOLUTION_SECONDS, resolve_reference

    try:
        value = await resolve_reference(
            reference, time.monotonic() + SPAWN_RESOLUTION_SECONDS
        )
    except CredentialUnavailableError as exc:
        return None, exc.reason
    return value, None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--ref", required=True, help="a supported op:// reference")
    parser.add_argument("--op-path", default=None, help="explicit op executable")
    parser.add_argument(
        "--skip-rotation",
        action="store_true",
        help="skip the --cache=false rotation check (gate then incomplete)",
    )
    args = parser.parse_args()
    print(f"       script sha256: {_script_sha256()}")

    from pmcp import cli, secret_refs
    from pmcp.credential_state import CredentialUnavailableError

    # The same startup steps the gateway runs: capture CREDENTIALS_DIRECTORY,
    # drop the op names from the environment, load the stores.
    cli.load_startup_env()
    if args.op_path:
        secret_refs.set_operator_op_path(args.op_path)

    ok = True
    if secret_refs.parse_reference(args.ref) is None:
        _result("reference grammar (plan 3.3)", False, "reference_unsupported")
        return 1
    ok &= _result("reference grammar (plan 3.3)", True)

    state, source = secret_refs.token_status()
    ok &= _result(
        "service-account token (plan 3.1)",
        state == "usable",
        f"state={state} source={source}",
    )
    for entry in secret_refs.token_path_report():
        print(f"       searched: {entry}")

    try:
        executable = secret_refs.trusted_op_executable()
    except CredentialUnavailableError as exc:
        _result("trusted op executable (plan 3.4)", False, exc.reason)
        return 1
    ok &= _result("trusted op executable (plan 3.4)", True, executable)

    env = {"PATH": secret_refs.OP_FIXED_PATH, "HOME": os.path.expanduser("~")}
    version = subprocess.run(
        [executable, "--version"],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    print(f"       op --version: {version.stdout.strip()[:40]}")
    ok &= _result("op --version exits 0", version.returncode == 0)
    problems = _help_problems(executable, env)
    ok &= _result("op documents pmcp's flags", not problems, "; ".join(problems))

    first, reason = asyncio.run(_resolve(args.ref))
    ok &= _result(
        "resolve through pmcp (op read ... --cache=false)",
        first is not None,
        reason or f"digest={_digest(first or '')}",
    )
    if first is None:
        return 1

    if args.skip_rotation:
        print("[SKIP] --cache=false rotation check: the P2 gate is INCOMPLETE")
        return 1 if not ok else 2
    input(
        "Now change the referenced field in 1Password (keep the old value to "
        "restore it), then press Enter... "
    )
    second, reason = asyncio.run(_resolve(args.ref))
    rotated = second is not None and _digest(second) != _digest(first)
    ok &= _result(
        "--cache=false reads the current value after an edit",
        rotated,
        reason or f"before={_digest(first)} after={_digest(second or '')}",
    )
    del first, second
    print("GATE MET" if ok else "GATE NOT MET")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
