"""The one command for the servers a user seems to use and has not allowed.

`pmcp trust list-servers`, the log at start and `pmcp doctor` show it.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli
from pmcp.config import loader as config_loader
from pmcp.manifest.loader import load_manifest
from tests.test_policy_at_automatic_start import _launching
from tests.test_server_approval import NO_LISTS, _manifest

SECRET = "sentinel-value"
KEYS = ("SLACK_BOT_TOKEN", "NOTION_TOKEN", "RESEND_API_KEY", "STRIPE_SECRET_KEY")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (*KEYS, "PMCP_MANIFEST_PATH", "PMCP_CONFIG", "PMCP_POLICY"):
        monkeypatch.delenv(key, raising=False)
    config_loader.begin_config_report_cycle()
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _home(name: str, text: str) -> None:
    path = Path(os.environ["HOME"]) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.fixture
def listed(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> Callable[..., str]:
    def run(*more: str) -> str:
        monkeypatch.setattr("sys.argv", ["pmcp", *more, "trust", "list-servers"])
        cli.main()
        shown = capsys.readouterr()
        assert SECRET not in shown.out + shown.err
        return shown.out

    return run


def _command(out: str) -> list[str]:
    """The names in the finished command, or none."""
    lines = [line.strip() for line in out.splitlines()]
    found = [line for line in lines if line.startswith("pmcp trust approve-server ")]
    assert len(found) <= 1
    return found[0].split()[3:] if found else []


def _auto_start(*names: str, **more: Any) -> None:
    config = {"mcpServers": {}, "autoStart": names, **more}
    _home(".mcp.json", json.dumps(config))


def _provisioned() -> None:
    names = dict.fromkeys(["playwright", "context7", "gone"])
    _home(".config/pmcp/provisioned.json", json.dumps(names))


@pytest.mark.parametrize(
    ("arrange", "name", "why"),
    [
        (_provisioned, "playwright", "installed before"),
        (lambda: _auto_start("git", "context7"), "git", "in autoStart"),
        (
            lambda: _home(".config/pmcp/pmcp.env", f"SLACK_BOT_TOKEN={SECRET}\n"),
            "slack",
            "SLACK_BOT_TOKEN is in pmcp's store",
        ),
        (
            lambda: _home(".env", f"NOTION_TOKEN={SECRET}\n"),
            "notion",
            "NOTION_TOKEN is in ~/.env",
        ),
    ],
)
def test_what_says_that_a_server_is_in_use(
    listed: Callable[..., str], arrange: Callable[[], None], name: str, why: str
) -> None:
    assert _command(listed()) == []
    arrange()
    out = listed()
    assert _command(out) == [name]
    assert out.startswith("Off, and you seem to use them:")
    (line,) = [li for li in out.splitlines() if li.startswith(f"  {name}: ")]
    assert line.endswith(f"({why})")


def test_a_key_in_the_environment(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", SECRET)
    out = listed()
    assert _command(out) == ["slack"]
    assert "SLACK_BOT_TOKEN is in the environment" in out


@pytest.mark.parametrize("file", [".env", ".env.pmcp"])
def test_a_key_of_the_project_is_shown_but_not_in_the_command(
    listed: Callable[..., str], project: Path, file: str
) -> None:
    (project / file).write_text(f"RESEND_API_KEY={SECRET}\n")
    _provisioned()
    out = listed()
    assert _command(out) == ["playwright"]
    before, after = out.split("key only in this project's files")
    assert "resend-email" not in before and "(RESEND_API_KEY)" in after
    # One the user stored too is theirs.
    _home(".config/pmcp/pmcp.env", f"RESEND_API_KEY={SECRET}\n")
    assert _command(listed()) == ["playwright", "resend-email"]


def test_servers_that_need_no_approval_are_left_out(
    listed: Callable[..., str], tmp_path: Path, allow_servers: Callable[..., None]
) -> None:
    names = ("chroma", "git", "github", "playwright", "slack", "stripe")
    own = {"mcpServers": {"github": {"command": "mine"}}}
    _auto_start(*names, disableAutoStart=["slack"], **own)
    allow_servers("playwright")
    policy = tmp_path / "policy.yaml"
    policy.write_text(
        "servers:\n  denylist: [stripe]\npackages:\n  denylist: [chroma-mcp]\n"
    )
    out = listed("--policy", str(policy))
    # github is the user's own, slack does not start by itself, the policy
    # denies stripe and the package of chroma.
    assert _command(out) == ["git"]
    assert "playwright" in out.split("\nOn:")[1]


def test_a_key_store_that_cannot_be_read_is_said(listed: Callable[..., str]) -> None:
    assert "could not read" not in listed()
    _home(".config/pmcp/provisioned.json", "[broken")
    assert "could not read" in listed()


def test_the_full_list_is_behind_an_option(
    listed: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    out = listed()
    assert "stripe" not in out and len(out.splitlines()) < 12
    assert "cannot recognise a server that needs no key" in out
    monkeypatch.setattr("sys.argv", ["pmcp", "trust", "list-servers", "--all"])
    cli.main()
    assert "\n  stripe  " in capsys.readouterr().out


def test_what_was_approved_earlier_is_listed_with_the_way_back(
    listed: Callable[..., str],
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    file = project / ".mcp.json"
    entry = {"command": "npx", "args": ["-y", "@playwright/mcp"]}
    file.write_text(json.dumps({"mcpServers": {"web": entry}}))
    ends = [f"trust revoke {file}", "trust revoke-package @playwright/mcp@1.2.3"]

    def pmcp(*argv: str) -> None:
        monkeypatch.setattr("sys.argv", ["pmcp", *argv])
        cli.main()

    pmcp("trust", "approve", str(file))
    pmcp("trust", "approve-package", "@playwright/mcp@1.2.3")
    pmcp("trust", "approve-package", "@acme/other@1.2.3")
    capsys.readouterr()
    out = listed()
    assert "turns on web (playwright)" in out and "@acme/other" not in out
    for end in ends:
        assert f"pmcp {end}\n" in out
        pmcp(*end.split())
        capsys.readouterr()
    assert "On by an approval" not in listed()

    pmcp("trust", "approve", str(file))
    capsys.readouterr()
    file.write_text(file.read_text() + "\n")  # the approval counts for nothing now
    assert "On by an approval" not in listed()


@pytest.mark.parametrize("auto_start", [False, True])
async def test_the_start_writes_one_line(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    auto_start: bool,
) -> None:
    _home(".config/pmcp/provisioned.json", '{"playwright": null}')
    names = {"git", "slack"} if auto_start else set[str]()
    gateway, started = _launching(
        tmp_path, monkeypatch, NO_LISTS, load_manifest(), auto_start=names
    )
    with caplog.at_level(logging.INFO):
        await gateway.initialize()
    assert started == []
    (said,) = [r for r in caplog.records if "approve-server" in r.getMessage()]
    # A warning only for what the user told pmcp to start.
    assert said.levelno == (logging.WARNING if auto_start else logging.INFO)
    command = "pmcp trust approve-server git playwright slack"
    assert (command if auto_start else "approve-server playwright (") in said.message


async def test_a_failure_to_list_them_does_not_stop_the_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*_: Any, **__: Any) -> None:
        raise RuntimeError(SECRET)

    monkeypatch.setattr("pmcp.server.find_servers_off", broken)
    gateway, started = _launching(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start={"marked"}
    )
    await gateway.initialize()
    assert started == [] and SECRET not in caplog.text
    assert "pmcp trust approve-server marked" in caplog.text


async def test_the_opening_instructions_do_not_offer_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow_servers: Callable[..., None]
) -> None:
    manifest = load_manifest()
    marked = sum(bool(s.risk and s.risk.can) for s in manifest.servers.values())
    free = len(manifest.servers) - marked

    async def summary(body: str = NO_LISTS) -> str:
        gateway, _ = _launching(tmp_path, monkeypatch, body, manifest, auto_start=set())
        await gateway.initialize()
        return gateway._capability_summary

    said = await summary()
    assert f"Provisionable ({free} servers)" in said
    assert f"{marked} more are off until the user allows them" in said
    assert "browser automation (" not in said and "browser automation" in said
    assert "playwright" not in said
    # One that the policy denies too is no offer either.
    said = await summary("servers:\n  denylist: [slack]\n")
    assert f"Provisionable ({free} servers)" in said
    allow_servers("playwright")
    said = await summary()
    assert f"Provisionable ({free + 1} servers)" in said
    assert "browser automation (playwright)" in said


def test_doctor_shows_the_command(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def offline(_timeout: float) -> tuple[bool, str]:
        return False, "offline"

    monkeypatch.setattr(cli, "_probe_http_health", offline)
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)

    def line() -> str:
        monkeypatch.setattr("sys.argv", ["pmcp", "doctor"])
        cli.main()
        out = capsys.readouterr().out.splitlines()
        (said,) = [li for li in out if "] servers: " in li]
        return said

    assert line() == "[OK] servers: No server that you seem to use is off."
    _auto_start("git")
    assert line().startswith("[WARN]")
    assert "run: pmcp trust approve-server git (" in line()
