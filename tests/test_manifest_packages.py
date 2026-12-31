"""Every package the shipped manifest runs has been reviewed.

pmcp starts a manifest server with ``npx -y <package>`` or ``uvx <package>``,
often with the user's key in its environment, so a wrong package name runs
somebody else's code. These tests need no network: they compare the manifest
with ``fixtures/reviewed_manifest_packages.yaml``. To add or rename a package,
follow the steps at the top of that file.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from pmcp.provision_gate import _npx_selected_specs
from pmcp.validation import NPM_FILE_TYPE_RE, parse_package_spec

_MANIFEST = Path(__file__).parent.parent / "src/pmcp/manifest/manifest.yaml"
_REVIEWED = Path(__file__).parent / "fixtures/reviewed_manifest_packages.yaml"


#: What may follow an npm name: a version, a range or a dist-tag. Not an alias
#: (``npm:``), a URL, a git host, a GitHub ``owner/repo`` or a path.
_NPM_SELECTOR = re.compile(r"[A-Za-z0-9^~<>=|*][A-Za-z0-9^~<>=|*.+_ -]*")
_PYPI_SPEC = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)"
    r"(?:\[[A-Za-z0-9._, -]*\])?(?P<rest>.*)"
)


def _npm_name(spec: str) -> str:
    name, selector = parse_package_spec(spec)
    if NPM_FILE_TYPE_RE.search(selector or name) or (
        selector is not None and not _NPM_SELECTOR.fullmatch(selector)
    ):
        raise ValueError(f"{spec!r} is not a version of a registry package")
    return name


def _pypi_name(spec: str) -> str:
    match = _PYPI_SPEC.fullmatch(spec)
    if match is None:
        raise ValueError(f"{spec!r} does not name a package")
    rest = match["rest"]
    if rest.startswith("@"):  # uvx's own form: a version or `latest`
        if rest != "@latest":
            Version(rest[1:])
    else:
        SpecifierSet(rest)
    return match["name"]


def _packages(argv: list[str]) -> list[tuple[str, str]]:
    """The ``(registry, package)`` pairs an entry's command line fetches.

    Raises ``ValueError`` for a command line it cannot read, or one that names
    anything but a registry package, so neither is ever skipped.
    """
    if [arg.lower() for arg in argv[:2]] == ["cmd", "/c"]:
        argv = argv[2:]
    launcher, *args = argv
    if launcher in {"npx", "npx.cmd"}:
        specs, unread = _npx_selected_specs(args)
        if unread is not None or not specs:
            raise ValueError(f"cannot read the npx packages of {argv}")
        return [("npm", _npm_name(spec)) for spec in specs]
    if launcher == "uvx":
        if args[:2] == ["--with", "mcp<2"]:
            # A limit on the MCP SDK, which every such server needs anyway.
            args = args[2:]
        return [("pypi", _pypi_name(args[1] if args[0] == "--from" else args[0]))]
    raise ValueError(f"unknown launcher in {argv}")


def _command_lines(entry: dict[str, Any]) -> dict[str, list[str]]:
    """Every command line of an entry, by field: each ``install`` platform's,
    ``command`` with ``args``, and any ``command_<platform>``/``args_<platform>``."""
    lines = {
        f"install.{key}": argv for key, argv in (entry.get("install") or {}).items()
    }
    for key in entry:
        field, _, platform = key.partition("_")
        if field not in {"command", "args"}:
            continue
        suffix = f"_{platform}" if platform else ""
        command = entry.get(f"command{suffix}") or entry.get("command")
        args = entry.get(f"args{suffix}") or entry.get("args") or []
        if command or args:
            lines[f"command{suffix}"] = [command, *args]
    return lines


def _entries() -> dict[str, dict[str, Any]]:
    return yaml.safe_load(_MANIFEST.read_text(encoding="utf-8"))["servers"]


def _used() -> Iterator[tuple[str, dict[str, Any], str, str, str]]:
    """``(server, entry, field, registry, package)`` for the shipped manifest."""
    for name, entry in _entries().items():
        for field, argv in _command_lines(entry).items():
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
            and (not field.startswith("install.") or not entry.get("url"))
        }
    )
    assert not run


def test_the_package_field_names_a_package_the_entry_runs() -> None:
    """A ``packages.denylist`` is matched against it. An entry with no command
    line at all is only connected to, and its ``package`` is a label."""
    wrong = {}
    for name, entry in _entries().items():
        lines = _command_lines(entry).values()
        run = {package for argv in lines for _, package in _packages(argv)}
        if run and entry.get("package") and entry["package"] not in run:
            wrong[name] = entry["package"]
    assert not wrong


def test_every_command_line_of_an_entry_is_read() -> None:
    entry = {
        "install": {"linux": ["npx", "-y", "a"]},
        "command": "npx",
        "args": ["-y", "b"],
        "args_mac": ["-y", "c"],
        "command_windows": "cmd",
        "args_windows": ["/c", "npx", "-y", "d"],
    }
    read = {
        field: [package for _, package in _packages(argv)]
        for field, argv in _command_lines(entry).items()
    }
    assert read == {
        "install.linux": ["a"],
        "command": ["b"],
        "command_mac": ["c"],
        "command_windows": ["d"],
    }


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
        (["uvx", "name@latest"], [("pypi", "name")]),
        (["uvx", "--from", "name[extra]", "bin"], [("pypi", "name")]),
        (["uvx", "--from", "name[extra]>=1,<2", "bin"], [("pypi", "name")]),
        (["npx", "-y", "name@^1.2.3"], [("npm", "name")]),
        (["npx", "-y", "@scope/name@>=1.2.0 <2"], [("npm", "@scope/name")]),
        (["npx", "-y", "name@1.2.3-beta.1"], [("npm", "name")]),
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
        ["npx", "-y", "@scope/name@npm:@other/name"],
        ["npx", "-y", "@scope/name@github:owner/repo"],
        ["npx", "-y", "@scope/name@owner/repo"],
        ["npx", "-y", "@scope/name@https://host.example/name.tgz"],
        ["npx", "-y", "@scope/name@name.tgz"],
        ["npx", "-y", "@scope/name@../name"],
        ["npx", "-y", "-p", "@scope/name@npm:@other/name", "bin"],
        ["uvx", "name@https://host.example/name.whl", "stdio"],
        ["uvx", "name@name.whl"],
        ["uvx", "--from", "name@git+https://git.example/repo", "bin"],
        ["uvx", "--from", "name @ https://host.example/name.whl", "bin"],
        ["uvx", "--with", "extra", "name"],
        ["uvx", "--from", "git+https://git.example/repo", "bin"],
        ["bunx", "name"],
    ],
)
def test_a_command_line_that_cannot_be_read_is_an_error(argv: list[str]) -> None:
    with pytest.raises(ValueError):
        _packages(argv)
