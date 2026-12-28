"""The `packages` denylist and npm packages: what `npx` and `npm exec` fetch.

While a denylist is in force, a command passes only if every part before the
tool's name is understood. Offline: nothing here runs npm. `uvx` has the same
tests in `test_python_packages_in_policy.py`.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from pmcp.manifest.loader import load_manifest
from pmcp.manifest.version_checker import (
    _NPM_BOOLEAN_FLAGS,
    _NPM_SKIP_FLAGS,
    _NPM_VALUE_FLAGS,
)
from pmcp.policy.policy import PolicyManager
from pmcp.provision_gate import _npm_command_specs, _npm_package, manifest_refusal
from tests.test_pkgid_panel_fixes import _manifest_server, _policy

NO_LISTS = "servers: {}\n"
UNRELATED = "packages:\n  denylist: [nothing-of-this-name]\n"
DENY = 'packages:\n  denylist: [denied-server, "@acme/denied"]\n'


def _refusal(policy: PolicyManager, argv: list[str]) -> str | None:
    server = _manifest_server("own", command=argv[0], args=argv[1:])
    return manifest_refusal(server, policy)


# --- commands that can be read ------------------------------------------------

_USUAL = [
    (["npx", "pkg"], ["pkg"]),
    (["npx", "-y", "pkg"], ["pkg"]),
    (["npx", "--yes", "@acme/pkg@latest", "stdio"], ["@acme/pkg"]),
    (["npx", "-y", "pkg@1.2.3", "--package=other", "-c", "x"], ["pkg"]),
    (["npx", "-y", "pkg@^1.2", "--port", "80"], ["pkg"]),
    (["npx", "-y", "@acme/pkg@>=1.2.0 <2"], ["@acme/pkg"]),
    (["npx", "-y", "pkg@1.x || 2.x"], ["pkg"]),
    (["npx", "-y", "pkg@1.0.0-beta.1+build"], ["pkg"]),
    (["npx", "-y", "short@npm:@acme/pkg@1.0"], ["@acme/pkg"]),
    (["npx", "-q", "-y", "--", "pkg"], ["pkg"]),
    (["npx", "--no-install", "pkg"], ["pkg"]),
    (["npx", "--silent", "-y", "pkg"], ["pkg"]),
    (["npx", "-y", "--prefer-offline", "pkg"], ["pkg"]),
    (["npx", "-y", "--prefer-online", "--ignore-scripts", "pkg"], ["pkg"]),
    (["npx", "--offline", "pkg"], ["pkg"]),
    (["npx", "--loglevel", "error", "-y", "pkg"], ["pkg"]),
    (["npx", "--loglevel=silent", "pkg"], ["pkg"]),
    (["npx", "-y", "-p", "@acme/pkg", "command"], ["@acme/pkg"]),
    (["npx", "-y", "--package", "pkg", "-p", "other", "command"], ["pkg", "other"]),
    (["npx", "--package=pkg", "node", "server.js"], ["pkg"]),
    (["npx", "-p=pkg", "--", "command", "npx"], ["pkg"]),
    (["npx", "-y", "mcp-remote", "https://example.test/mcp"], ["mcp-remote"]),
    (["npx.cmd", "-y", "pkg"], ["pkg"]),
    (["C:\\node\\NPX.CMD", "pkg"], ["pkg"]),
    (["npx", "-y", "@acme/pkg.tgz"], ["@acme/pkg.tgz"]),
    (["npx", "-y", "@acme/pkg.tar@1.0.0"], ["@acme/pkg.tar"]),
    (["npx", "-y", "@acme/x.tar.gz@npm:pkg"], ["pkg"]),
    (["npm", "exec", "pkg"], ["pkg"]),
    (["npm", "exec", "--no-install", "pkg"], ["pkg"]),
    (["npm", "exec", "-y", "@acme/pkg@latest", "--", "--port", "80"], ["@acme/pkg"]),
    (["npm", "exec", "--yes", "--package=pkg", "--", "command", "-x"], ["pkg"]),
    (["npm", "--silent", "x", "--", "pkg", "--package=other"], ["pkg"]),
    (["npm.cmd", "exec", "--", "pkg"], ["pkg"]),
    (["npm", "--", "exec", "pkg"], ["pkg"]),
]


@pytest.mark.parametrize(("argv", "names"), _USUAL, ids=lambda v: " ".join(v))
def test_a_usual_command_is_read(
    tmp_path: Path, argv: list[str], names: list[str]
) -> None:
    read = _npm_command_specs(argv[0], argv[1:])
    assert read is not None and read[1] is None
    assert [_npm_package(spec) for spec in read[0]] == names
    assert _refusal(_policy(tmp_path, UNRELATED), argv) is None
    for name in names:
        policy = _policy(tmp_path, f"packages:\n  denylist: ['{name}']\n")
        assert f"{name} is on a packages.denylist" in (_refusal(policy, argv) or "")


def test_no_catalog_entry_is_refused_by_an_unrelated_denylist(
    tmp_path: Path, allow_servers: Callable[..., None]
) -> None:
    policy = _policy(tmp_path, UNRELATED)
    servers = load_manifest().servers
    allow_servers(*servers)
    assert sum(server.command == "npx" for server in servers.values()) > 50
    assert not [n for n, s in servers.items() if manifest_refusal(s, policy)]


@pytest.mark.parametrize(
    "argv",
    [
        ["npm", "run", "start"],
        ["npm", "start", "exec"],
        ["npm", "--prefix", "/srv/app", "run", "serve"],
        ["npm", "run", "serve", "--unknown", "exec"],
        ["npm"],
        ["node", "exec", "denied-server"],
    ],
)
def test_other_commands_are_not_read(tmp_path: Path, argv: list[str]) -> None:
    assert _npm_command_specs(argv[0], argv[1:]) is None
    assert _refusal(_policy(tmp_path, DENY), argv) is None


# --- commands that cannot ------------------------------------------------------

_UNREADABLE = [
    (["npx", "https://user:hunter2@example.test/x.tgz"], "https://<redacted>"),
    (["npx", "pkg@https://user:hunter2@example.test/x.tgz"], "pkg@<redacted>"),
    (["npx", "hunter2@example.test:owner/repo"], "<redacted>"),
    (["npx", "hunter2@example/repo"], "<redacted>"),
    (["npx", "pkg@${VERSION}"], "pkg@<redacted>"),
    (["npx", "-p", "pkg@git+ssh://git@example.test/x", "c"], "<redacted>"),
    (["npx", "github:owner/repo"], "github:owner/repo"),
    (["npx", "pkg@github:owner/repo"], "pkg@<redacted>"),
    (["npx", "pkg@owner/repo"], "<redacted>"),
    (["npx", "owner/repo"], "owner/repo"),
    (["npx", "./dir"], "./dir"),
    (["npx", "pkg@file:dir"], "<redacted>"),
    (["npx", "pkg@./dir"], "<redacted>"),
    (["npx", "pkg.tgz"], "pkg.tgz"),
    (["npx", "pkg.tgz@npm:other"], "<redacted>"),
    (["npx", "pkg@pkg.tar.gz"], "pkg@<redacted>"),
    (["npx", "@acme/pkg@pkg.tgz"], "@acme/pkg@<redacted>"),
    (["npx", "pkg@npm:"], "<redacted>"),
    (["npx", "pkg@npm:owner/repo"], "<redacted>"),
    (["npx", "a@npm:b@npm:c"], "<redacted>"),
    (["npx", ""], "''"),
    (["npx", "-c", "hunter2 x"], "-c"),
    (["npx", "--call=hunter2"], "--call<redacted>"),
    (["npx", "--registry", "https://example.test", "pkg"], "--registry"),
    (["npx", "--no-audit", "pkg"], "--no-audit"),
    (["npx", "-yp", "pkg", "command"], "-y<redacted>"),
    (["npx", "--pack=pkg", "command"], "--pack<redacted>"),
    (["npx", "---", "pkg"], "---"),
    (["npx", "-p"], "-p"),
    (["npx", "--package=", "pkg"], "--package<redacted>"),
    (["npx", "--loglevel", "-y", "pkg"], "--loglevel"),
    # Another package runner, or a text only a shell can read.
    (["npx", "-y", "npm@latest", "exec", "x"], "npm@<redacted>"),
    (["npx", "npx", "x"], "npx"),
    (["npx", "short@npm:npm", "exec", "x"], "<redacted>"),
    (["npx", "-p", "pkg", "npx", "x"], "npx"),
    (["npx", "-p", "pkg", "/usr/bin/uvx", "x"], "/usr/bin/uvx"),
    (["npx", "-p", "pkg", "true; hunter2"], "<redacted>"),
    (["npx", "-p", "pkg", "A=hunter2", "x"], "<redacted>"),
    # npm reads its options up to `--`, also behind the package.
    (["npm", "exec", "pkg", "--port", "80"], "--port"),
    (["npm", "exec", "-p", "pkg", "command"], "-p"),
    (["npm", "exec", "--yes", "true", "pkg"], "--yes"),
    (["npm", "--unknown", "exec", "pkg"], "--unknown"),
    (["npm", "exe", "-c", "x"], "-c"),
    (["npm", "x", "--", "npm", "exec", "x"], "npm"),
]


@pytest.mark.parametrize(("argv", "shown"), _UNREADABLE)
def test_an_unreadable_command_is_refused_only_under_a_denylist(
    tmp_path: Path, argv: list[str], shown: str
) -> None:
    refusal = _refusal(_policy(tmp_path, UNRELATED), argv)
    assert refusal is not None
    runner = argv[0]
    assert f"{runner} command would fetch could not be determined" in refusal
    assert "What can be read is listed in the README" in refusal
    assert shown in refusal
    assert "hunter2" not in refusal
    assert _refusal(_policy(tmp_path, NO_LISTS), argv) is None


def test_an_alias_is_judged_by_the_package_behind_it(tmp_path: Path) -> None:
    policy = _policy(tmp_path, DENY)
    for spec in ("x@npm:denied-server@1", "@a/x@NPM:denied-server"):
        refusal = _refusal(policy, ["npx", "-y", spec])
        assert "denied-server is on a packages.denylist" in (refusal or "")
    assert _refusal(policy, ["npx", "-y", "denied-server@npm:other"]) is None


def test_an_alias_in_the_package_field_is_too(tmp_path: Path) -> None:
    server = _manifest_server(
        "own", command="bunx", args=["short"], package="short@npm:denied-server@1"
    )
    refusal = manifest_refusal(server, _policy(tmp_path, DENY))
    assert "denied-server is on a packages.denylist" in (refusal or "")
    assert manifest_refusal(server, _policy(tmp_path, UNRELATED)) is None


# --- every spelling -------------------------------------------------------------


def _spellings_of_a_denied_package() -> Iterator[list[str]]:
    """Commands in which the denied package is npm's own to find, by the ways
    npm has to write one. npm fetches it or fails; none hides it from npm alone.
    """
    specs: list[str] = []
    for name in ("denied-server", "@acme/denied"):
        for tail in ("", "@1.0.0", "@^1", "@>=1 <2", "@latest", "@", "@*", "@v1"):
            spec = name + tail
            specs += [spec, f"npm:{spec}"]
            specs += [f"{a}@{p}:{spec}" for a in ("x", "@a/x") for p in ("npm", "NPM")]
    urls = ["https://example.test/d.tgz", "git+ssh://git@example.test/d.git"]
    urls += ["git@example.test:o/d.git", "github:o/d", "gist:1", "o/d", "o/d#main"]
    urls += ["file:d", "./d", "../d", "/d", "~/d", ".", "d.tgz", "d.tar.gz", "C:\\d"]
    specs += urls + [f"x@{url}" for url in urls] + [f"@a/x@{url}" for url in urls]

    known = sorted(_NPM_BOOLEAN_FLAGS | _NPM_SKIP_FLAGS)
    valued = sorted(_NPM_VALUE_FLAGS)
    before = [[], ["-yq"], ["--unknown"], ["--unknown=x"], ["---"]]
    before += [[flag] for flag in known]
    before += [[flag, "x"] for flag in valued] + [[f"{flag}=x"] for flag in valued]

    denied = "denied-server"
    selectors = [["-p", denied], ["--package", denied], [f"--package={denied}"]]
    selectors += [[f"-p={denied}"], ["--packag", denied], [f"--pack={denied}"]]
    selectors += [["-package", denied], [f"-package={denied}"]]
    for runner in (["npx"], ["npm", "exec"], ["npm", "x"], ["npm", "exe"]):
        for spec in specs:
            yield [*runner, spec, "stdio"]
            yield [*runner, "-y", "--", spec]
            for option in (["--package", spec], [f"--package={spec}"]):
                yield [*runner, "-y", *option, "command"]
                yield [*runner, "-p", "other", *option, "command"]
        # npx takes a word after a switch for the package, `npm exec` for its value.
        words = ["true", "false", "null"] if runner[0] == "npm" else []
        after = [[flag, word] for flag in known for word in words]
        for options in before + after:
            yield [*runner, *options, denied, "stdio"]
            for selector in selectors:
                if runner == ["npm", "exec"] or not options[1:]:
                    yield [*runner, *options, *selector, "command"]
        for call in (["-c", denied], ["--call", denied], [f"--call={denied}"]):
            yield [*runner, *call]
            yield [*runner, "--package=other", *call]
    for selector in selectors:
        # npm finds an option anywhere before `--`, and npx after an option
        # that makes it pass over the next word.
        yield ["npm", "exec", "other", *selector]
        yield ["npm", *selector, "exec", "other"]
        yield ["npx", "--no-audit", "other", *selector]
    for start in (["npm", "exec"], ["npm@10", "x"], ["npx"], ["npx@latest"]):
        yield ["npx", "-y", *start, denied]
        yield ["npm", "exec", "--", *start, denied]
        yield ["uvx", "--from", "nodejs", start[0], *start[1:], denied]


def test_no_spelling_of_a_denied_package_passes(tmp_path: Path) -> None:
    policy = _policy(tmp_path, DENY)
    commands = list(_spellings_of_a_denied_package())
    assert len(commands) > 5000
    passed = [argv for argv in commands if _refusal(policy, argv) is None]
    assert passed == []
