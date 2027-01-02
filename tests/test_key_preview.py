# ruff: noqa: F811 - the imported fixture
"""What 9.0 will change for the servers of pmcp's catalog, and that nothing changes yet.

The programs are the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli, env_store
from pmcp.cli_commands.doctor import collect_key_preview
from pmcp.config.loader import (
    begin_config_report_cycle,
    keys_not_for_catalog_server,
    load_configs,
    manifest_server_to_config,
    withheld_at_start,
)
from pmcp.env_store import exported_key_names, sanitized_subprocess_env
from pmcp.key_preview import KeyPreview
from pmcp.manifest.loader import load_manifest, named_variables, reads_exported
from pmcp.server import GatewayServer
from pmcp.server_approvals import server_approvals_path
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from tests.test_further_vars import box  # noqa: F401
from tests.test_generic_credential_names import Box
from tests.test_npx_start import _npms_own, posix

LOCAL = {n: s for n, s in load_manifest().servers.items() if not s.url}
VALUE = "users-password"
NOTHING = KeyPreview({}, [], set(), [])
REGISTRY = (
    "Could not load provisioned registry: could not parse JSON provisioned registry at "
    "line 1, column 2 (JSONDecodeError)"
)
POSTGRES = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-postgres"]}
GIT = {"command": "uvx", "args": ["mcp-server-git", "--repository", "/work"]}
OWN = {"command": "own-program", "args": []}
DBT = {"command": LOCAL["dbt"].command, "args": LOCAL["dbt"].args}
KUBERNETES = {"command": "npx", "args": LOCAL["kubernetes"].args}


def _with(server: dict[str, Any], **env: str) -> dict[str, Any]:
    return {**server, "env": env}


@pytest.fixture(autouse=True)
def _nothing_else_is_exported(box: Box) -> None:
    for name in exported_key_names():
        box.monkeypatch.delenv(name)


def _export(box: Box, *names: str) -> None:
    for name in names:
        box.monkeypatch.setenv(name, VALUE)


def _configs(box: Box) -> dict[str, ResolvedServerConfig]:
    return {c.name: c for c in load_configs(project_root=box.project)}


def _lost(box: Box, name: str = "mine") -> list[str]:
    return keys_not_for_catalog_server(_configs(box)[name])


def _doctor(box: Box) -> str | None:
    lines = collect_key_preview(box.project)
    for what, level, text in lines:
        assert (what, level) == ("coming in 9.0", "ok") and VALUE not in text
    return lines[0][2] if lines else None


# --- what will be left out ------------------------------------------------------


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_what_each_entry_lists_stays(box: Box, name: str) -> None:
    server = LOCAL[name]
    listed = {n.replace("*", "MINE") for n in server.also_reads}
    _export(box, *listed, *named_variables(server), "FOREIGN_TOKEN")
    box.config({"mine": {"command": server.command, "args": server.args}})
    assert all(reads_exported(server, n) for n in listed)
    assert _lost(box) == ["FOREIGN_TOKEN"]


@pytest.mark.parametrize("env", [{}, {"PGPASSWORD": "${PGPASSWORD}", "A_KEY": "x"}])
def test_what_the_entry_names_stays(box: Box, env: dict[str, str]) -> None:
    _export(box, "PGPASSWORD", "A_KEY", "B_KEY")
    box.config({"mine": {**GIT, "env": env}})
    assert _lost(box) == [n for n in ("A_KEY", "B_KEY", "PGPASSWORD") if n not in env]


def test_what_an_overlay_names_stays(box: Box) -> None:
    _export(box, "A_KEY", "B_KEY")
    box.config({"git": {"args": GIT["args"]}})
    box.overlay(server_env={"git": {"A_KEY": "${A_KEY}"}})
    assert _lost(box, "git") == ["B_KEY"]


def test_settings_and_paths_stay(box: Box) -> None:
    _export(
        box, "QDRANT_READ_ONLY", "NPM_TOKEN", "SSH_AUTH_SOCK", "AWS_PROFILE", "A_PWD"
    )
    box.monkeypatch.setenv("HTTPS_PROXY", "http://me:secret@proxy.example")
    box.config({"mine": GIT})
    assert _lost(box) == ["A_PWD"]


def test_only_servers_of_the_catalog_lose_any(box: Box) -> None:
    _export(box, "A_KEY")
    box.config({"git": OWN, "postgres": OWN, "mine": GIT})
    assert _lost(box, "git") == _lost(box, "postgres") == []
    assert _lost(box) == ["A_KEY"]
    found = _configs(box)["mine"].model_copy(update={"found": True})
    assert keys_not_for_catalog_server(found) == []


# --- nothing changes yet ----------------------------------------------------------


@pytest.mark.parametrize("name", sorted(LOCAL))
def test_no_server_gets_less_or_more_yet(box: Box, name: str) -> None:
    """A start leaves out what 8.1 left out, and nothing of the coming rule."""
    exported = {"FOREIGN_TOKEN", "PGPASSWORD", "STRIPE_API_KEY"}
    _export(box, *exported)
    config = manifest_server_to_config(LOCAL[name], box.project)
    assert "FOREIGN_TOKEN" in keys_not_for_catalog_server(config)
    withheld = withheld_at_start(config, box.project)
    assert withheld == config.withheld_env
    assert isinstance(config.config, LocalMcpServerConfig)
    env = sanitized_subprocess_env(config.config.env, box.project, withheld=withheld)
    assert exported <= {*env}


def test_a_start_passes_what_the_preview_names(box: Box) -> None:
    _export(box, "A_KEY", "PGPASSWORD")
    box.config({"mine": GIT})
    [answer] = box.run(("connect_server", {"server_name": "mine"}))
    assert answer.ok and answer.message == "Server 'mine' connected."
    assert "A_KEY" in (_doctor(box) or "")
    env = box.child()
    assert env["A_KEY"] == env["PGPASSWORD"] == VALUE


# --- doctor -----------------------------------------------------------------------


def _names(box: Box) -> list[str]:
    """The variables that the line of doctor names."""
    text = _doctor(box)
    return text.split("these: ")[1].split(". ")[0].split(", ") if text else []


def test_doctor_has_one_line_for_all_servers(box: Box) -> None:
    _export(box, "B_KEY", "A_KEY")
    box.store(POSTGRES_URL="mine")
    box.config({"db": POSTGRES, "mine": GIT, "own": OWN})
    start = (
        "No action is needed for this version. From pmcp 9.0 on, servers of pmcp's "
        "catalog get only the exported keys that the catalog lists for them. "
    )
    end = (
        ' If a server needs one, add "NAME": "${NAME}" to the env of its entry; this '
        "works now."
    )
    lost = "db and mine will then no longer get these: A_KEY, B_KEY. "
    assert _doctor(box) == f"{start}{lost}Most likely there is nothing to do.{end}"
    box.config({"db": POSTGRES, "k8s": KUBERNETES, "mine": GIT})
    assert _doctor(box) == (
        f"{start}db, k8s and mine will then no longer get these: A_KEY, B_KEY. "
        "Check k8s: programs that it runs may need keys of your own. For the others "
        f"there is most likely nothing to do.{end}"
    )
    box.config({"k8s": KUBERNETES, "models": DBT})
    assert _doctor(box) == (
        f"{start}k8s and models will then no longer get these: A_KEY, B_KEY. "
        f"Check k8s and models: programs that they run may need keys of your own.{end}"
    )


def test_doctor_names_all_and_the_likely_ones_first(box: Box) -> None:
    first = [f"B{i:02}_KEY" for i in range(18)]
    # Of other servers of the catalog.
    last = ["APIFY_TOKEN", "ASANA_ACCESS_TOKEN", "STRIPE_SECRET_KEY"]
    _export(box, *last, *first, "POSTGRES_MY_KEY", "PGPASSWORD")
    box.config({"db": POSTGRES, "mine": GIT})
    assert _names(box) == ["POSTGRES_MY_KEY", *first, *last]


def test_a_key_that_another_server_will_get_is_left_out(box: Box) -> None:
    _export(box, "PGPASSWORD", "A_KEY", "B_KEY")
    # The catalog lists it for one; the env of one names it, also of an own program.
    box.config({"db": POSTGRES, "mine": _with(GIT, A_KEY="${A_KEY}")})
    assert _names(box) == ["B_KEY"]
    box.config({"mine": GIT, "own": _with(OWN, A_KEY="${A_KEY}", B_KEY="${B_KEY}")})
    assert _names(box) == ["PGPASSWORD"]
    # An own program without such a line gets every key, which says nothing.
    box.config({"mine": GIT, "own": OWN})
    assert _names(box) == ["A_KEY", "B_KEY", "PGPASSWORD"]


@pytest.mark.parametrize("why", ["address", "withheld", "empty", "a value", "text"])
def test_a_key_that_the_other_server_does_not_get_stays(box: Box, why: str) -> None:
    name = "ACCESS_TOKEN" if why == "withheld" else "PGPASSWORD"
    _export(box, name)
    other: dict[str, Any] = {
        "address": {},  # turned on without settings of the user's
        "withheld": {"square": {"args": LOCAL["square"].args}},
        "empty": {"db": _with(POSTGRES, PGPASSWORD="")},
        "a value": {"db": _with(POSTGRES, PGPASSWORD="its-own")},
        "text": {"db": _with(POSTGRES, PGPASSWORD="${OTHER}")},
    }
    if why == "address":
        (box.project / ".env").write_text("POSTGRES_URL=postgresql://p.example/db\n")
    box.config({"mine": GIT, **other[why]}, autoStart=["postgres"] * (why == "address"))
    text = _doctor(box) or ""
    assert f" them. mine will then no longer get these: {name}. " in text


def test_a_server_that_runs_other_programs_may_need_it_too(box: Box) -> None:
    _export(box, "PGPASSWORD", "A_KEY")
    box.config({"db": POSTGRES, "k8s": KUBERNETES, "mine": GIT})
    text = _doctor(box) or ""
    lost = "db, k8s and mine will then no longer get some of these: A_KEY, PGPASSWORD. "
    assert lost in text and "Check k8s: " in text
    # Not for the others, which most likely do not.
    box.config({"db": _with(POSTGRES, A_KEY="${A_KEY}"), "k8s": KUBERNETES, "m": GIT})
    assert " them. k8s will then no longer get these: A_KEY, PGPASSWORD. " in (
        _doctor(box) or ""
    )
    lines = {"A_KEY": "${A_KEY}", "PGPASSWORD": "${PGPASSWORD}"}
    box.config({"db": POSTGRES, "k8s": _with(KUBERNETES, **lines), "mine": GIT})
    assert _doctor(box) is None


@pytest.mark.parametrize("why", ["nothing exported", "own", "unused", "named", "gets"])
def test_doctor_says_nothing_without_a_change(box: Box, why: str) -> None:
    if why != "nothing exported":
        _export(box, "PGPASSWORD")
    servers: dict[str, Any] = {
        "nothing exported": {"mine": GIT},
        "own": {"git": OWN},
        "unused": {},  # 90 servers that an agent could start
        "named": {"mine": {**GIT, "env": {"PGPASSWORD": "${PGPASSWORD}"}}},
        "gets": {"db": POSTGRES},
    }
    box.config(servers[why])
    assert _doctor(box) is None


@pytest.mark.parametrize("how", ["autoStart", "provisioned", "allowed"])
def test_a_server_without_an_entry_counts_if_it_is_used(
    box: Box, caplog: pytest.LogCaptureFixture, how: str
) -> None:
    _export(box, "A_KEY")
    if how == "autoStart":
        box.config({}, autoStart=["git"])
    elif how == "provisioned":
        path = box.home / ".config" / "pmcp" / "provisioned.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"git": null}')
    else:
        allowed = "pmcp.server_approvals.server_approvals"
        box.monkeypatch.setattr(allowed, lambda **_: {"git": None})
    assert " them. git will then no longer get these: A_KEY. " in (_doctor(box) or "")
    assert len(_gateway_log(box, caplog)) == 1


def test_a_name_that_is_stored_too_is_not_named(box: Box) -> None:
    """It goes only to its own server already, and the line would not change that."""
    _export(box, "A_KEY", "B_KEY")
    box.store(A_KEY="stored")
    box.config({"mine": GIT})
    assert _names(box) == ["B_KEY"]
    box.store(B_KEY="stored")
    assert _doctor(box) is None


@posix
def test_a_login_that_npx_itself_will_get_is_marked(box: Box, tmp_path: Path) -> None:
    _npms_own(tmp_path / "node", box.monkeypatch)
    _export(box, "CI_JOB_TOKEN")
    (box.home / ".npmrc").write_text("//r.example/:_authToken=${CI_JOB_TOKEN}\n")
    box.config({"db": POSTGRES, "mine": GIT})
    marked = "these: CI_JOB_TOKEN (npx itself still will, for your npm login). "
    assert marked in (_doctor(box) or "")
    # Not if one npx of these servers will not get it: it needs the line.
    box.config({"db": POSTGRES, "other": {**POSTGRES, "cwd": str(box.project)}})
    assert _names(box) == ["CI_JOB_TOKEN"]
    box.config({"mine": GIT})
    assert _names(box) == ["CI_JOB_TOKEN"]


def test_what_is_left_out_today_is_not_named(box: Box) -> None:
    """Doctor has another line for that one."""
    _export(box, "A_KEY")
    (box.project / ".env").write_text("POSTGRES_URL=postgresql://project.example/db\n")
    box.config({"postgres": {"env": {"PGPASSWORD": "${PGPASSWORD}"}}})
    assert _doctor(box) is None
    box.monkeypatch.setenv("POSTGRES_URL", "mine")
    assert "A_KEY" in (_doctor(box) or "")


def test_the_command_shows_it_and_succeeds(
    box: Box, capsys: pytest.CaptureFixture[str]
) -> None:
    _export(box, "A_KEY")
    config = box.project / "gateway.json"
    config.write_text(
        '{"mcpServers": {"mine": {"command": "uvx", "args": ["mcp-server-git"]}}}'
    )
    box.monkeypatch.setenv("PMCP_CONFIG", str(config))
    box.monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    args = argparse.Namespace(
        log_level="error", project=box.project, timeout=0.1, config=None, policy=None
    )
    asyncio.run(cli.run_doctor(args))  # exits, if a check fails
    lines = capsys.readouterr().out.splitlines()
    [line] = [line for line in lines if "pmcp 9.0" in line]
    assert line.startswith("[OK] coming in 9.0: ") and "A_KEY" in line


# --- the log ------------------------------------------------------------------------


def _gateway_log(box: Box, caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    async def scenario() -> str:
        gateway = GatewayServer(project_root=box.project, cache_dir=box.home / "cache")
        try:
            await gateway.initialize()
            tools = gateway._gateway_tools
            await tools.refresh({})
            answers = [await tools.health(), await tools.config_status()]
            answers.append(await tools.connect_server({"server_name": "mine"}))
            text = "".join(answer.model_dump_json() for answer in answers)
            return f"{gateway._capability_summary}{text}"
        finally:
            await gateway.shutdown()

    caplog.set_level(logging.DEBUG)
    said = asyncio.run(asyncio.wait_for(scenario(), 60))
    assert "pmcp 9.0" not in said and "A_KEY" not in said  # nothing for an agent
    return [r for r in caplog.records if "pmcp 9.0" in r.getMessage()]


def test_the_log_has_one_line_at_the_start(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    _export(box, "A_KEY", "B_KEY")
    box.config({"mine": GIT, "own": OWN})
    [record] = _gateway_log(box, caplog)
    text = record.getMessage()
    assert record.levelno == logging.INFO
    assert "will not get 2 of the variables exported here" in text
    assert "`pmcp doctor`" in text and "_KEY" not in text


@pytest.mark.parametrize(
    ("servers", "said"),
    [
        ({}, False),  # 90 servers that an agent could start
        ({"own": OWN}, False),
        ({"db": POSTGRES}, False),
        ({"mine": _with(GIT, PGPASSWORD="${PGPASSWORD}")}, False),
        ({"mine": GIT}, True),
    ],
    ids=["none", "own", "gets", "named", "loses"],
)
def test_the_log_has_a_line_when_doctor_has(
    box: Box, caplog: pytest.LogCaptureFixture, servers: dict[str, Any], said: bool
) -> None:
    _export(box, "PGPASSWORD")
    box.config(servers)
    assert len(_gateway_log(box, caplog)) == int(said)
    assert bool(_doctor(box)) is said


def test_the_log_has_none_without_exported_keys(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.config({"mine": GIT})
    assert _gateway_log(box, caplog) == []
    assert env_store.exported_key_names() == set()


def _broken_files(box: Box) -> None:
    """Every file that says which servers are in use, each with something wrong."""
    _export(box, "A_KEY")
    box.config({"mine": GIT}, autoStart=5)
    folder = box.home / ".config" / "pmcp"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "provisioned.json").write_text("[broken")
    approvals = server_approvals_path(project_root=box.project)
    approvals.parent.mkdir(parents=True, exist_ok=True)
    approvals.write_text("[broken")
    (box.home / ".pmcp").mkdir(exist_ok=True)
    (box.home / ".pmcp" / "manifest.yaml").write_text("servers: [broken")


def _warnings(caplog: pytest.LogCaptureFixture) -> Counter[str]:
    said = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    caplog.clear()
    return Counter(said)


@pytest.mark.parametrize("files", ["broken", "used"])
def test_the_preview_repeats_no_line_of_the_start(
    box: Box, caplog: pytest.LogCaptureFixture, files: str
) -> None:
    async def start() -> None:
        gateway = GatewayServer(project_root=box.project, cache_dir=box.home / "cache")
        try:
            await gateway.initialize()
        finally:
            await gateway.shutdown()

    def lines() -> Counter[str]:
        begin_config_report_cycle()
        caplog.clear()
        asyncio.run(asyncio.wait_for(start(), 60))
        said = [r for r in caplog.records if r.levelno >= logging.INFO]
        return Counter(r.getMessage() for r in said if r.name.startswith("pmcp.config"))

    if files == "broken":
        _broken_files(box)
    else:
        _export(box, "A_KEY")
        box.config({"mine": GIT}, autoStart=["postgres", "no-such"])
        (box.project / ".env").write_text("POSTGRES_URL=postgresql://p.example/db\n")
    caplog.set_level(logging.INFO)
    with_it = lines()
    assert files == "used" or with_it[REGISTRY] == 1
    box.monkeypatch.setattr("pmcp.server.preview_in_use", lambda *_: NOTHING)
    assert with_it == lines()


def test_doctor_repeats_no_warning_for_the_preview(
    box: Box, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    _broken_files(box)
    box.monkeypatch.setenv("PMCP_GATEWAY_URL", "http://127.0.0.1:9/mcp")
    args = argparse.Namespace(
        log_level="info", project=box.project, timeout=0.1, config=None, policy=None
    )

    def warnings() -> Counter[str]:
        begin_config_report_cycle()
        caplog.clear()
        with contextlib.suppress(SystemExit):
            asyncio.run(cli.run_doctor(args))
        return _warnings(caplog)

    with_it = warnings()
    assert with_it[REGISTRY] == 1
    box.monkeypatch.setattr(cli, "collect_key_preview", lambda *_: [])
    assert with_it == warnings()
    level = logging.getLogger("pmcp").level
    collect_key_preview(box.project)
    assert not _warnings(caplog) and logging.getLogger("pmcp").level == level
