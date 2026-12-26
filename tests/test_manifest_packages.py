"""Every package the shipped manifest runs has been reviewed.

pmcp starts a manifest server with ``npx -y <package>`` or ``uvx <package>``,
often with the user's key in its environment, so a wrong package name runs
somebody else's code. These tests need no network: they compare the manifest
with ``fixtures/reviewed_manifest_packages.yaml``. To add or rename a package,
follow the steps at the top of that file.
"""

from __future__ import annotations

import datetime
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.provision_gate import _npx_selected_specs
from pmcp.validation import parse_package_spec

_MANIFEST = Path(__file__).parent.parent / "src/pmcp/manifest/manifest.yaml"
_REVIEWED = Path(__file__).parent / "fixtures/reviewed_manifest_packages.yaml"


def _packages(argv: list[str]) -> list[tuple[str, str]]:
    """The ``(registry, package)`` pairs an entry's command line fetches.

    Raises ``ValueError`` for a command line it cannot read, so a new launcher
    or option needs a change here and is never skipped.
    """
    if [arg.lower() for arg in argv[:2]] == ["cmd", "/c"]:
        argv = argv[2:]
    launcher, *args = argv
    if launcher in {"npx", "npx.cmd"}:
        specs, unread = _npx_selected_specs(args)
        if unread is not None or not specs:
            raise ValueError(f"cannot read the npx packages of {argv}")
        return [("npm", parse_package_spec(spec)[0]) for spec in specs]
    if launcher == "uvx":
        spec = args[1] if args[:1] == ["--from"] else args[0]
        name = spec.split("[")[0].split("==")[0].split("@")[0]
        if spec.startswith("-") or not name or set(name) & set(":/<>=~! "):
            raise ValueError(f"cannot read the uvx package of {argv}")
        return [("pypi", name)]
    raise ValueError(f"unknown launcher in {argv}")


def _used() -> Iterator[tuple[str, dict[str, Any], str, str, str]]:
    """``(server, entry, field, registry, package)`` for the shipped manifest."""
    servers = yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))["servers"]
    for name, entry in servers.items():
        lines = dict(entry.get("install") or {})
        if entry.get("command"):
            lines["command"] = [entry["command"], *(entry.get("args") or [])]
        for field, argv in lines.items():
            for registry, package in _packages(argv):
                yield name, entry, field, registry, package


def _reviewed() -> dict[tuple[str, str], dict[str, Any]]:
    rows = yaml.safe_load(_REVIEWED.read_text(encoding="utf-8"))["packages"]
    listed = {(row["registry"], row["package"]): row for row in rows}
    assert len(listed) == len(rows), "a package is listed twice"
    return listed


def test_every_manifest_package_is_reviewed() -> None:
    reviewed = _reviewed()
    unreviewed = sorted(
        {
            f"{server}: {registry} {package}"
            for server, _, _, registry, package in _used()
            if (registry, package) not in reviewed
        }
    )
    assert not unreviewed, (
        "manifest.yaml names packages nobody has reviewed; check them and add "
        f"them to {_REVIEWED.name}: {unreviewed}"
    )


def test_a_missing_package_is_never_one_pmcp_runs() -> None:
    """An entry with a ``url`` is connected to; its install lines are not run."""
    reviewed = _reviewed()
    run = sorted(
        {
            f"{server}: {package}"
            for server, entry, field, registry, package in _used()
            if reviewed.get((registry, package), {}).get("status") == "missing"
            and (field == "command" or not entry.get("url"))
        }
    )
    assert not run


def test_the_reviewed_list_is_complete_and_current() -> None:
    used = {(registry, package) for _, _, _, registry, package in _used()}
    for key, row in _reviewed().items():
        assert key in used, f"{key} is no longer in manifest.yaml; remove it"
        assert row["registry"] in {"npm", "pypi"}, key
        assert row["status"] in {"ok", "deprecated", "missing"}, key
        assert bool(row["publisher"]) is (row["status"] != "missing"), key
        datetime.date.fromisoformat(row["reviewed"])


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["npx", "-y", "@scope/name@latest", "stdio"], [("npm", "@scope/name")]),
        (["npx", "-y", "-p", "@scope/name", "bin"], [("npm", "@scope/name")]),
        (["cmd", "/c", "npx", "-y", "name"], [("npm", "name")]),
        (["uvx", "name", "stdio"], [("pypi", "name")]),
        (["uvx", "name@1.2.3"], [("pypi", "name")]),
        (["uvx", "--from", "name[extra]", "bin"], [("pypi", "name")]),
    ],
)
def test_packages_are_read_from_a_command_line(
    argv: list[str], expected: list[tuple[str, str]]
) -> None:
    assert _packages(argv) == expected


@pytest.mark.parametrize(
    "argv",
    [
        ["npx", "--registry", "https://registry.example", "name"],
        ["npx", "-y", "github:owner/repo"],
        ["uvx", "--with", "extra", "name"],
        ["uvx", "--from", "git+https://git.example/repo", "bin"],
        ["bunx", "name"],
    ],
)
def test_a_command_line_that_cannot_be_read_is_an_error(argv: list[str]) -> None:
    with pytest.raises(ValueError):
        _packages(argv)
