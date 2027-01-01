# ruff: noqa: F811 - the imported fixture
"""What 9.0 will change for the servers of pmcp's catalog, and that nothing changes yet.

The programs are the fake ones of ``tests/test_generic_credential_names.py``.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from pathlib import Path
from typing import Any

import pytest

from pmcp import cli, env_store
from pmcp.cli_commands.doctor import collect_key_preview
from pmcp.config.loader import (
    keys_not_for_catalog_server,
    load_configs,
    manifest_server_to_config,
    withheld_at_start,
)
from pmcp.env_store import exported_key_names, sanitized_subprocess_env
from pmcp.manifest.loader import load_manifest, named_variables, reads_exported
from pmcp.server import GatewayServer
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig
from tests.test_further_vars import box  # noqa: F401
from tests.test_generic_credential_names import Box
from tests.test_npx_start import _npms_own, posix

LOCAL = {n: s for n, s in load_manifest().servers.items() if not s.url}
VALUE = "users-password"
POSTGRES = {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-postgres"]}
GIT = {"command": "uvx", "args": ["mcp-server-git", "--repository", "/work"]}
OWN = {"command": "own-program", "args": []}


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


def test_doctor_has_one_line_for_all_servers(box: Box) -> None:
    _export(box, "B_KEY", "A_KEY", "PGPASSWORD")
    box.store(POSTGRES_URL="mine")
    box.config({"db": POSTGRES, "mine": GIT, "own": OWN})
    assert _doctor(box) == (
        "Nothing changes now, and most people need to do nothing. From pmcp 9.0 on, a "
        "server of pmcp's catalog gets only the exported keys that the catalog lists "
        "for it. Of your servers, db, mine will not get these exported variables: "
        "A_KEY, B_KEY, PGPASSWORD (only db will). Only if a server needs one of them, "
        'name it in the env of the server\'s entry: "NAME": "${NAME}". You can do that '
        "now."
    )


def test_doctor_names_ten_and_the_likely_ones_first(box: Box) -> None:
    _export(box, *(f"B{i:02}_KEY" for i in range(8)), "POSTGRES_MY_KEY", "PGPASSWORD")
    # Of other servers of the catalog.
    _export(box, "APIFY_TOKEN", "ASANA_ACCESS_TOKEN", "STRIPE_SECRET_KEY")
    box.config({"db": POSTGRES, "mine": GIT})
    text = _doctor(box) or ""
    first = ", ".join(f"B{i:02}_KEY" for i in range(8))
    assert f"variables: POSTGRES_MY_KEY, {first}, APIFY_TOKEN and 3 more. Only" in text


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


@pytest.mark.parametrize("how", ["autoStart", "provisioned"])
def test_a_server_without_an_entry_counts_if_it_is_used(box: Box, how: str) -> None:
    _export(box, "A_KEY")
    if how == "autoStart":
        box.config({}, autoStart=["git"])
    else:
        path = box.home / ".config" / "pmcp" / "provisioned.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{"git": null}')
    assert "Of your servers, git will not get" in (_doctor(box) or "")


def test_a_name_that_is_stored_too_is_not_named(box: Box) -> None:
    """It goes only to its own server already, and the line would not change that."""
    _export(box, "A_KEY", "B_KEY")
    box.store(A_KEY="stored")
    box.config({"mine": GIT})
    assert "variables: B_KEY. Only" in (_doctor(box) or "")
    box.store(B_KEY="stored")
    assert _doctor(box) is None


@posix
def test_a_login_that_npx_itself_will_get_is_marked(box: Box, tmp_path: Path) -> None:
    _npms_own(tmp_path / "node", box.monkeypatch)
    _export(box, "CI_JOB_TOKEN")
    (box.home / ".npmrc").write_text("//r.example/:_authToken=${CI_JOB_TOKEN}\n")
    box.config({"db": POSTGRES, "mine": GIT})
    marked = "variables: CI_JOB_TOKEN (npx itself will, for your npm login). Only"
    assert marked in (_doctor(box) or "")
    # Not if one npx of these servers will not get it: it needs the line.
    box.config({"db": POSTGRES, "other": {**POSTGRES, "cwd": str(box.project)}})
    assert "variables: CI_JOB_TOKEN. Only" in (_doctor(box) or "")
    box.config({"mine": GIT})
    assert "variables: CI_JOB_TOKEN. Only" in (_doctor(box) or "")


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


def test_the_log_has_none_without_a_change(
    box: Box, caplog: pytest.LogCaptureFixture
) -> None:
    box.config({"mine": GIT})
    assert _gateway_log(box, caplog) == []
    assert env_store.exported_key_names() == set()
