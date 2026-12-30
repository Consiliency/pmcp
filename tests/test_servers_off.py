"""The one command for the servers a user seems to use and has not allowed.

`pmcp trust list-servers`, the log at start and `pmcp doctor` show it.
"""

from __future__ import annotations

import json
import logging
import os
import shlex
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli, trust_store
from pmcp.config import loader as config_loader
from pmcp.manifest.loader import credential_lookup_keys, load_manifest
from pmcp.provision_gate import marked_servers
from pmcp.servers_off import GENERAL_KEYS, NEW_SERVERS
from tests.test_policy_at_automatic_start import _launching
from tests.test_server_approval import NO_LISTS, _manifest

SECRET = "sentinel-value"


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for server in load_manifest().servers.values():
        for key in credential_lookup_keys(server):
            monkeypatch.delenv(key, raising=False)
    for key in ("PMCP_MANIFEST_PATH", "PMCP_CONFIG", "PMCP_POLICY"):
        monkeypatch.delenv(key, raising=False)
    # Never the gateway of the person who runs the tests.
    monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    # As for a pmcp installed under the home directory.
    monkeypatch.setattr(cli, "find_dotenv", lambda: os.environ["HOME"] + "/.env")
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


@pytest.mark.parametrize("value", ["", "  ", "${SLACK_BOT_TOKEN}"])
@pytest.mark.parametrize("layer", ["environment", "store", "home", "project"])
def test_an_empty_key_is_no_key(
    listed: Callable[..., str],
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    layer: str,
    value: str,
) -> None:
    line = f"SLACK_BOT_TOKEN='{value}'\n"
    if layer == "environment":
        monkeypatch.setenv("SLACK_BOT_TOKEN", value)
        # Nor does one behind it count: the gateway takes the first it finds.
        _home(".config/pmcp/pmcp.env", f"SLACK_BOT_TOKEN={SECRET}\n")
    elif layer == "store":
        _home(".config/pmcp/pmcp.env", line)
    elif layer == "home":
        _home(".env", line)
    else:
        (project / ".env").write_text(line)
    assert "slack" not in listed()


def test_a_key_that_could_be_for_something_else_is_not_in_the_command(
    listed: Callable[..., str],
    monkeypatch: pytest.MonkeyPatch,
    allow_servers: Callable[..., None],
) -> None:
    monkeypatch.setenv("POSTGRES_URL", SECRET)
    _home(".config/pmcp/pmcp.env", f"GITHUB_PERSONAL_ACCESS_TOKEN={SECRET}\n")
    out = listed()
    assert _command(out) == [] and "seem to use" not in out
    assert "POSTGRES_URL could also belong to: postgres\n" in out
    token = "GITHUB_PERSONAL_ACCESS_TOKEN could also belong to:"
    assert f"{token} github, github-remote\n" in out
    # What shows that one of the two is used says nothing about the other.
    _auto_start("github")
    out = listed()
    assert _command(out) == ["github"] and f"{token} github-remote\n" in out
    allow_servers("github")
    out = listed()
    assert _command(out) == [] and f"{token} github-remote\n" in out


@pytest.mark.parametrize(
    "entry",
    [
        {"command": "mine", "env": {"SLACK_BOT_TOKEN": "x"}},
        {"command": "mine", "env": {"TOKEN": "${SLACK_BOT_TOKEN}"}},
        {"url": "https://x.example", "headers": {"A": "Bearer ${SLACK_BOT_TOKEN}"}},
        {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-slack"]},
    ],
)
def test_a_key_that_the_users_own_entry_explains(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch, entry: dict[str, Any]
) -> None:
    monkeypatch.setenv("SLACK_BOT_TOKEN", SECRET)
    assert _command(listed()) == ["slack"]
    _home(".mcp.json", json.dumps({"mcpServers": {"mine": entry}}))
    out = listed()
    assert _command(out) == []
    assert "SLACK_BOT_TOKEN could also belong to: slack" in out


def test_a_models_key_says_nothing_about_a_browser_server(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """``browser-use`` needed it up to 4.0.1, and has no key now."""
    monkeypatch.setenv("OPENAI_API_KEY", SECRET)
    _home(".config/pmcp/pmcp.env", f"OPENAI_API_KEY={SECRET}\n")
    out = listed()
    assert _command(out) == [] and "browser-use" not in out


TO_ALLOW = "\nTo allow one: pmcp trust approve-server NAME\n"


def test_servers_listed_only_apart_come_with_the_command_once(
    listed: Callable[..., str], project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert TO_ALLOW not in listed()
    (project / ".env").write_text(f"SLACK_BOT_TOKEN={SECRET}\n")
    assert listed().count(TO_ALLOW) == 1
    monkeypatch.setenv("POSTGRES_URL", SECRET)
    assert listed().count(TO_ALLOW) == 1
    _auto_start("git")  # the finished command shows how
    assert TO_ALLOW not in listed()


@pytest.mark.parametrize(
    ("key", "name"),
    [
        ("CLOUDFLARE_API_TOKEN", "cloudflare"),
        ("GITLAB_TOKEN", "gitlab-duo"),
        ("HEROKU_API_KEY", "heroku"),
    ],
)
def test_a_key_that_a_vendors_own_tool_reads_is_listed_apart(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch, key: str, name: str
) -> None:
    monkeypatch.setenv(key, SECRET)
    out = listed()
    assert _command(out) == [] and f"{key} could also belong to: {name}\n" in out


@pytest.mark.parametrize("layer", [".env", "environment"])
def test_a_key_of_a_server_that_is_new_counts_only_in_the_store(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch, layer: str
) -> None:
    line = f"RESEND_API_KEY={SECRET}\n"
    if layer == "environment":
        monkeypatch.setenv("RESEND_API_KEY", SECRET)
    else:
        _home(layer, line)
    out = listed()
    assert _command(out) == []
    assert "RESEND_API_KEY could also belong to: resend-email\n" in out
    if layer == ".env":
        _home(".env", "")
        monkeypatch.delenv("RESEND_API_KEY", raising=False)
        _home(".config/pmcp/pmcp.env", line)
        assert _command(listed()) == ["resend-email"]


def test_the_list_of_new_servers_names_marked_ones_with_a_key() -> None:
    marked = marked_servers()
    assert all(credential_lookup_keys(marked[name][0]) for name in NEW_SERVERS)


def test_every_model_key_of_a_marked_server_counts_as_a_general_one() -> None:
    marked = [server for server, _risk in marked_servers().values()]
    keys = {key for server in marked for key in credential_lookup_keys(server)}
    assert GENERAL_KEYS <= keys
    makers = ("OPENAI_", "ANTHROPIC_", "GEMINI_", "GOOGLE_API", "MISTRAL_")
    assert {key for key in keys if key.startswith(makers)} <= GENERAL_KEYS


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


def test_what_cannot_be_read_is_said(
    listed: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "Could not read" not in listed()
    _home(".config/pmcp/provisioned.json", "[broken")
    Path(os.environ["HOME"], ".env").write_bytes(b"A=\xff\n")
    assert "Could not read ~/.config/pmcp/provisioned.json, ~/.env: " in listed()
    monkeypatch.setattr("pmcp.env_store.user_store_state", lambda: "unreadable")
    assert "provisioned.json, pmcp's key store, ~/.env: " in listed()


@pytest.mark.parametrize(
    "name", ["trust.json", "package_approvals.json", "server_approvals.json"]
)
def test_a_damaged_approval_file_does_not_stop_the_list(
    listed: Callable[..., str], name: str
) -> None:
    _provisioned()
    _home(f".config/pmcp/{name}", "{broken")
    out = listed()
    assert _command(out) == ["playwright"]
    assert "are not listed" in out and name in out
    assert ("No server approvals." in out) is (name != "server_approvals.json")
    assert out.rstrip().endswith("pmcp trust list-servers --all")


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

    # The keys that an approval names are shown.
    can = "@playwright/mcp@1.2.3 can start for an agent (playwright)"
    assert f"{can}\n" in out
    spec = ("trust", "approve-package", "@playwright/mcp@1.2.3")
    pmcp(*spec, "--keys", "A_TOKEN,B_TOKEN")
    capsys.readouterr()
    assert f"{can}, with the keys A_TOKEN, B_TOKEN\n" in listed()
    pmcp("trust", "revoke-package", "@playwright/mcp@1.2.3")

    pmcp("trust", "approve", str(file))
    capsys.readouterr()
    file.write_text(file.read_text() + "\n")  # the approval counts for nothing now
    assert "On by an approval" not in listed()


@pytest.mark.parametrize("folder", ["my app", "it's", 'a"b', "$HOME", "$(id)", "-x"])
def test_the_command_that_withdraws_a_file_is_quoted_for_the_shell(
    listed: Callable[..., str],
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    folder: str,
) -> None:
    file = project / folder / ".mcp.json"
    file.parent.mkdir()
    entry = {"command": "npx", "args": ["-y", "@playwright/mcp"]}
    file.write_text(json.dumps({"mcpServers": {"web": entry}}))
    trust_store.record(file, file.read_bytes(), "project", trust_store.APPROVED)

    lines = [line.strip() for line in listed().splitlines()]
    (command,) = [li for li in lines if li.startswith("pmcp trust revoke ")]
    argv = shlex.split(command)
    assert argv == ["pmcp", "trust", "revoke", str(file)]
    assert command == shlex.join(argv)  # `shlex.split` expands no `$`, a shell does
    # It works as printed.
    monkeypatch.setattr("sys.argv", argv)
    cli.main()
    assert "pmcp trust revoke " not in listed()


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


@pytest.mark.parametrize("why", ["own entry", "server", "package", "disabled"])
async def test_the_start_leaves_out_what_needs_no_approval(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    why: str,
) -> None:
    _home(".config/pmcp/provisioned.json", '{"playwright": null, "git": null}')
    body, names = NO_LISTS, set[str]()
    if why == "server":
        body = "servers:\n  denylist: [git]\n"
    elif why == "package":
        body = "packages:\n  denylist: [mcp-server-git]\n"
    elif why == "disabled":
        _home(".config/pmcp/provisioned.json", '{"playwright": null}')
        names = {"git"}
    own = config_loader.manifest_server_to_config(load_manifest().servers["git"])
    gateway, _ = _launching(
        tmp_path,
        monkeypatch,
        body,
        load_manifest(),
        auto_start=names,
        configured=[own] if why == "own entry" else [],
    )
    if why == "disabled":
        monkeypatch.setattr("pmcp.server.load_disabled_auto_start", lambda **_: {"git"})
    with caplog.at_level(logging.INFO):
        await gateway.initialize()
    (said,) = [m for m in caplog.messages if "approve-server" in m]
    assert "pmcp trust approve-server playwright (" in said


async def test_the_start_names_an_installed_server_that_left_the_catalog(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    names = '{"okta": "K", "fetch": null, "an-agents-own-name": null}'
    _home(".config/pmcp/provisioned.json", names)
    gateway, started = _launching(
        tmp_path, monkeypatch, NO_LISTS, load_manifest(), auto_start=set()
    )
    with caplog.at_level(logging.INFO):
        await gateway.initialize()
    said = [m for m in caplog.messages if "from provisioned" in m]
    assert len(said) == 2 and started == []  # `fetch` is still there
    (gone,) = [m for m in said if "pmcp's catalog no longer has it" in m]
    assert gone.startswith("Skipping startup entry server 'okta' from provisioned")
    assert "an-agents-own-name" not in caplog.text


async def test_the_start_warns_once_about_a_broken_list_of_installed_servers(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    _home(".config/pmcp/provisioned.json", "[broken")
    gateway, _ = _launching(
        tmp_path, monkeypatch, NO_LISTS, _manifest(), auto_start=set()
    )
    await gateway.initialize()
    assert caplog.text.count("Could not load provisioned registry") == 1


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
    _home(".env", f"POSTGRES_URL={SECRET}\n")  # not sure, so no warning
    said = line()
    assert said.startswith("[OK] servers: Off, with a key that may be for something")
    assert said.endswith(": postgres (see pmcp trust list-servers)")
    _auto_start("git")
    assert line().startswith("[WARN]")
    assert "run: pmcp trust approve-server git (" in line()
    _auto_start()
    _home(".env", "")
    monkeypatch.delenv("POSTGRES_URL")
    _home(".config/pmcp/provisioned.json", "[broken")
    assert line().startswith("[WARN] servers: Could not read ~/.config/pmcp/prov")


def test_the_guides_show_commands_that_can_be_run() -> None:
    root = Path(__file__).parent.parent
    texts = [
        (root / name).read_text(encoding="utf-8")
        for name in ("CHANGELOG.md", "MIGRATING.md", "README.md")
    ]
    assert not [text for text in texts if "uvx pmcp@`" in text]
    refusal = texts[2].split("**The exact version is approved.**")[1]
    (command,) = refusal.split("```")[1].splitlines()[1:-1]
    assert command.split()[-2:] == ["--keys", "EXAMPLE_TOKEN"]
