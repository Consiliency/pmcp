"""A ``${NAME}`` that nobody filled in is no key, and starts no server.

The gateway, its client manager and the installer are the real ones. ``npx`` is
a script that logs its arguments and the keys it was given.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import stat
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pmcp import env_store
from pmcp.cli_commands.doctor import (
    collect_config_entry_diagnostics,
    collect_credential_sources,
)
from pmcp.cli_commands.secrets import run_secrets_check, run_secrets_set
from pmcp.client.manager import ClientManager
from pmcp.client.probe import probe_server
from pmcp.config.loader import (
    StartupSkipReason,
    load_configs,
    manifest_server_to_config,
    provisioned_registry_path,
    resolve_startup_configs,
)
from pmcp.manifest.installer import (
    MissingApiKeyError,
    install_server,
    spawn_argv,
)
from pmcp.manifest.loader import _pin_npx_args, load_manifest
from pmcp.manifest.refresher import refresh_server
from pmcp.policy.policy import PolicyManager
from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers
from pmcp.tools.handlers import GatewayTools

URL = "postgresql://user:SECRETzz@db.example/x"
PACKAGE = "@modelcontextprotocol/server-postgres"

NAMES = ("BRAVE_API_KEY", "POSTGRES_URL", "CONTEXT7_API_KEY", "API_TOKEN")

FAKE_NPX = """#!{python} -I
import json, os, sys
with open({log!r}, "a") as out:
    keys = [os.environ.get(name) for name in {names}]
    out.write(json.dumps([sys.argv[1:], *keys]) + "\\n")
print("Server running on stdio with", sys.argv[-1], file=sys.stderr, flush=True)
for line in sys.stdin:
    message = json.loads(line)
    if "id" not in message:
        continue
    result = {{"tools": [{{"name": "t", "inputSchema": {{"type": "object"}}}}]}}
    if message["method"] == "initialize":
        result = {{
            "protocolVersion": message["params"]["protocolVersion"],
            "capabilities": {{"tools": {{}}}},
            "serverInfo": {{"name": "fake", "version": "1"}},
        }}
    if message["method"] == "tools/call":
        result = {{"content": [{{"type": "text", "text": "ran " + sys.argv[-1]}}]}}
    print(json.dumps({{"jsonrpc": "2.0", "id": message["id"], "result": result}}), flush=True)
"""


@pytest.fixture
def started(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Callable[[], list[Any]]:
    """What the ``npx`` runs so far were given: arguments and keys."""
    script, log = tmp_path / "bin" / "npx", tmp_path / "started"
    script.parent.mkdir()
    script.write_text(FAKE_NPX.format(python=sys.executable, log=str(log), names=NAMES))
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(script.parent), prepend=os.pathsep)
    for name in (*NAMES, "BRIGHTDATA_API_TOKEN", "DATABRICKS_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return lambda: (
        [json.loads(line) for line in log.read_text().splitlines()]
        if log.exists()
        else []
    )


def _run(project: Path, scenario: Callable[[GatewayTools], Any]) -> Any:
    async def session() -> Any:
        manager = ClientManager(project_root=project)
        tools = GatewayTools(manager, PolicyManager(), project_root=project)
        try:
            return await scenario(tools)
        finally:
            await manager.disconnect_all()

    return asyncio.run(asyncio.wait_for(session(), 45))


def _connect(project: Path, name: str) -> Any:
    return _run(project, lambda tools: tools.connect_server({"server_name": name}))


async def _provision(tools: GatewayTools, name: str) -> Any:
    done = await tools.provision({"server_name": name})
    while done.job_id:  # `_run` has a time limit
        status = await tools.provision_status({"job_id": done.job_id})
        if status.status in ("complete", "failed", "timeout", "not_found"):
            return status
        await asyncio.sleep(0.02)
    return done


def _user_file(name: str, content: Any) -> None:
    path = Path(os.environ["HOME"]) / name
    path.parent.mkdir(exist_ok=True)
    path.write_text(json.dumps(content))


# --- a placeholder or a blank value is no key ----------------------------------

NO_KEY = ["${BRAVE_API_KEY}", "${OTHER}", "$BRAVE_API_KEY", "${BRAVE_API_KEY", "  "]


@pytest.mark.parametrize("value", NO_KEY)
def test_a_server_without_a_real_key_is_not_started(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: Callable[[], list[Any]],
    value: str,
) -> None:
    monkeypatch.setenv("BRAVE_API_KEY", value)
    connected = _connect(tmp_path, "brave-search")
    provisioned = _run(tmp_path, lambda tools: _provision(tools, "brave-search"))
    for answer in (connected, provisioned):
        assert not answer.ok
        assert answer.auth_state == "missing_auth"
        assert answer.missing_env_vars == ["BRAVE_API_KEY"]
        assert "BRAVE_API_KEY" in answer.message
    assert started() == []
    skipped = resolve_startup_configs(
        load_configs(project_root=tmp_path),
        load_manifest().servers,
        enabled_auto_start=["brave-search"],
        is_auth_available=lambda name: bool(env_store.credential_value(name)),
    ).skipped
    assert ("brave-search", StartupSkipReason.MISSING_AUTH) in [
        (skip.name, skip.reason) for skip in skipped
    ]


def test_a_real_key_starts_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    monkeypatch.setenv("BRAVE_API_KEY", "key-$with-{signs}")
    assert _connect(tmp_path, "brave-search").ok
    assert [run[1] for run in started()] == ["key-$with-{signs}"]


def test_a_placeholder_in_both_places_is_no_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    """A client that expands no ``env`` passes the text on, for pmcp too."""
    monkeypatch.setenv("BRAVE_API_KEY", "${BRAVE_API_KEY}")
    brave = load_manifest().servers["brave-search"]
    own = {
        "command": brave.command,
        "args": brave.args,
        "env": {"BRAVE_API_KEY": "${BRAVE_API_KEY}"},
    }
    _user_file(".mcp.json", {"mcpServers": {"brave-search": own}})
    answer = _connect(tmp_path, "brave-search")
    assert answer.auth_state == "missing_auth"
    assert answer.missing_env_vars == ["BRAVE_API_KEY"]
    assert started() == []


def test_the_answer_says_that_the_placeholder_hides_a_stored_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    monkeypatch.setenv("BRAVE_API_KEY", "${BRAVE_API_KEY}")
    store = Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env"
    store.parent.mkdir(parents=True, exist_ok=True)
    store.write_text("BRAVE_API_KEY=stored-key\n")
    store.chmod(0o600)
    connected = _connect(tmp_path, "brave-search")
    provisioned = _run(tmp_path, lambda tools: _provision(tools, "brave-search"))
    for answer in (connected, provisioned):
        assert "BRAVE_API_KEY is set in pmcp's own environment" in answer.message
        assert "hides the stored one" in answer.message
    assert started() == []
    [(_, level, line)] = [
        check for check in collect_credential_sources(tmp_path) if "brave" in check[2]
    ]
    assert level == "warn"
    assert "an unfilled placeholder, which is no key" in line


def test_a_tenants_key_is_not_named_as_hidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    """A local server never gets it, so removing the exported text would not help."""
    monkeypatch.setenv("BRAVE_API_KEY", "${BRAVE_API_KEY}")
    store = tmp_path / ".pmcp" / "tenants" / "one" / "pmcp.env"
    store.parent.mkdir(parents=True)
    store.write_text("BRAVE_API_KEY=tenant-key\n")
    answer = _connect(tmp_path, "brave-search")
    assert answer.auth_state == "missing_auth"
    assert "hides" not in answer.message


def test_the_next_name_is_asked_and_doctor_says_both(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "$API_TOKEN")  # the same key's name
    monkeypatch.setenv("API_TOKEN", "real")
    config = manifest_server_to_config(load_manifest().servers["brightdata"], tmp_path)
    assert (config.config.env or {})["API_TOKEN"] == "real"
    found = [
        check[1:]
        for check in collect_credential_sources(tmp_path)
        if "brightdata" in check[2]
    ]
    assert [level for level, _ in found] == ["warn", "ok"]


# --- any other text with a dollar sign may be a key ----------------------------

DOLLAR_KEYS = ["$ecretToken1", "$Password1", "$API_TOKEN"]


@pytest.mark.parametrize("value", DOLLAR_KEYS)
@pytest.mark.parametrize("where", ["exported", "user store", "project", "auth_connect"])
def test_a_key_that_starts_with_a_dollar_sign_works(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: Callable[[], list[Any]],
    value: str,
    where: str,
) -> None:
    line = f"BRAVE_API_KEY={value}\n"
    if where == "exported":
        monkeypatch.setenv("BRAVE_API_KEY", value)
    elif where == "user store":
        store = Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env"
        store.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(line)
        store.chmod(0o600)
    elif where == "project":
        (tmp_path / ".env").write_text(line)

    async def scenario(tools: GatewayTools) -> Any:
        if where == "auth_connect":
            given = {"server_name": "brave-search", "credential": value}
            assert (await tools.auth_connect(given)).ok
        return await tools.connect_server({"server_name": "brave-search"})

    answer = _run(tmp_path, scenario)
    assert answer.ok, answer
    assert [run[1] for run in started()] == [value]


@pytest.mark.parametrize("where", ["own entry", "overlay"])
@pytest.mark.parametrize("value", ["$MY_BRAVE", "$ecretToken1", "${MY_BRAVE}"])
def test_in_a_config_every_whole_name_is_a_placeholder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: Callable[[], list[Any]],
    value: str,
    where: str,
) -> None:
    """The stored key is used; without one, every reader says that it is missing."""
    names = {"brave-search": "BRAVE_API_KEY", "context7": "CONTEXT7_API_KEY"}
    own = {name: {"env": {key: value}} for name, key in names.items()}
    if where == "own entry":
        _user_file(".mcp.json", {"mcpServers": own})
    else:
        patch = {name: entry["env"] for name, entry in own.items()}
        _user_file(".pmcp/manifest.yaml", {"server_env": patch})
        _user_file(".mcp.json", {"mcpServers": {"brave-search": {"args": []}}})
    for connect in (_connect, lambda *a: _run(a[0], lambda t: _provision(t, a[1]))):
        answer = connect(tmp_path, "brave-search")
        assert answer.missing_env_vars == ["BRAVE_API_KEY"]
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=tmp_path)))
    assert report["missing_keys"] == ["BRAVE_API_KEY"]
    assert "MY_BRAVE" not in json.dumps(report)
    assert "ecretToken1" not in json.dumps(report)
    assert started() == []
    assert _connect(tmp_path, "context7").ok  # its key is optional
    assert [run[3] for run in started()] == [None]

    monkeypatch.setenv("BRAVE_API_KEY", "$tored1")
    assert _connect(tmp_path, "brave-search").ok
    assert started()[-1][1] == "$tored1"
    report = asyncio.run(run_secrets_check(argparse.Namespace(project=tmp_path)))
    assert report["missing_keys"] == []
    [line] = [c for c in collect_credential_sources(tmp_path) if "brave" in c[2]]
    assert line[1] == "ok"


def test_an_empty_value_clears_a_stored_key(tmp_path: Path) -> None:
    for value in ("real", ""):
        args = argparse.Namespace(scope="user", key="BRAVE_API_KEY", value=value)
        assert asyncio.run(run_secrets_set(args))["ok"]
        assert env_store.credential_value("BRAVE_API_KEY") == (value or None)


def test_a_header_gets_a_token_that_starts_with_a_dollar_sign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMOTE_TOKEN", "$ecretToken1")
    resolution = resolve_remote_headers(
        {"Authorization": "Bearer ${REMOTE_TOKEN}"},
        build_remote_header_env_lookup(tmp_path),
    )
    assert resolution.missing_env_vars == []
    assert resolution.resolved_headers == {"Authorization": "Bearer $ecretToken1"}


@pytest.mark.parametrize("value", NO_KEY)
def test_what_a_start_refuses_is_not_stored(tmp_path: Path, value: str) -> None:
    given = {"server_name": "brave-search", "credential": value}
    answer = _run(tmp_path, lambda tools: tools.auth_connect(given))
    assert not answer.ok
    assert "Refusing to store BRAVE_API_KEY" in answer.message
    if "${" not in value:  # a store may have one: it is expanded
        args = argparse.Namespace(scope="user", key="BRAVE_API_KEY", value=value)
        assert not asyncio.run(run_secrets_set(args))["ok"]
    assert not (Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env").exists()


@pytest.mark.parametrize("value", ["${CONTEXT7_API_KEY}", "$CONTEXT7_API_KEY", " "])
@pytest.mark.parametrize("where", ["exported", "own entry", "overlay", "provision"])
def test_a_server_with_an_optional_key_starts_without_the_placeholder(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    started: Callable[[], list[Any]],
    value: str,
    where: str,
) -> None:
    monkeypatch.setenv("CONTEXT7_API_KEY", value)
    if where == "own entry":
        own = {"env": {"CONTEXT7_API_KEY": value}}
        _user_file(".mcp.json", {"mcpServers": {"context7": own}})
    elif where == "overlay":
        patch = {"server_env": {"context7": {"CONTEXT7_API_KEY": value}}}
        _user_file(".pmcp/manifest.yaml", patch)
    if where == "provision":
        answer = _run(tmp_path, lambda tools: _provision(tools, "context7"))
    else:
        answer = _connect(tmp_path, "context7")
    assert getattr(answer, "ok", None) or answer.status == "complete", answer
    assert {run[3] for run in started()} == {None}


def test_a_header_gets_no_placeholder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("REMOTE_TOKEN", "${REMOTE_TOKEN}")
    resolution = resolve_remote_headers(
        {"Authorization": "Bearer ${REMOTE_TOKEN}"},
        build_remote_header_env_lookup(tmp_path),
    )
    assert resolution.missing_env_vars == ["REMOTE_TOKEN"]


# --- a server that takes its key as an argument --------------------------------


@pytest.mark.allow_servers("postgres")
@pytest.mark.parametrize("how", ["connect", "provision"])
@pytest.mark.parametrize("listed", ["catalog", "own entry", "own entry and key"])
def test_postgres_gets_its_address_and_nobody_else_sees_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    started: Callable[[], list[Any]],
    how: str,
    listed: str,
) -> None:
    caplog.set_level(logging.DEBUG)
    if listed != "own entry and key":
        monkeypatch.setenv("POSTGRES_URL", URL)
    if listed != "catalog":
        own: dict[str, Any] = {
            "command": "npx",
            "args": ["-y", PACKAGE, "${POSTGRES_URL}"],
        }
        if listed == "own entry and key":
            own["env"] = {"POSTGRES_URL": URL}
        _user_file(".mcp.json", {"mcpServers": {"postgres": own}})
    seen: list[str] = []

    async def scenario(tools: GatewayTools) -> None:
        if how == "connect":
            answer = await tools.connect_server({"server_name": "postgres"})
        else:
            await tools.refresh({})  # reads the own entry, as a start does
            answer = await _provision(tools, "postgres")
        seen.append(answer.model_dump_json())
        called = await tools.invoke({"tool_id": "postgres::t", "arguments": {}})
        assert called.ok, called
        seen.append(called.model_dump_json())
        seen.append((await tools.health()).model_dump_json())
        kept = tools._client_manager._clients["postgres"].config.config
        assert kept.args == ["-y", PACKAGE, "${POSTGRES_URL}"]

    _run(tmp_path, scenario)
    assert started() == [[["-y", PACKAGE, URL], None, URL, None, None]]
    assert "ran " in seen[1]
    assert "SECRETzz" not in "".join(seen) + caplog.text


@pytest.mark.allow_servers("postgres")
def test_postgres_without_an_address_is_not_started(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    monkeypatch.setenv("POSTGRES_URL", "${POSTGRES_URL}")
    answer = _connect(tmp_path, "postgres")
    assert answer.missing_env_vars == ["POSTGRES_URL"]
    postgres = load_manifest().servers["postgres"]
    # A refresh gives a server no key.
    assert asyncio.run(refresh_server(postgres, force=True)) is None
    assert started() == []


def test_an_optional_key_that_is_an_argument_has_to_be_there(
    tmp_path: Path, started: Callable[[], list[Any]]
) -> None:
    entry = {
        "description": "A stand-in",
        "keywords": ["mine"],
        "install": {"linux": ["npx", "mine", "${MY_KEY}"]},
        "command": "npx",
        "args": ["mine", "${MY_KEY}"],
        "env_var": "MY_KEY",
    }
    _user_file(".pmcp/manifest.yaml", {"servers": {"mine": entry}})
    answer = _connect(tmp_path, "mine")
    assert not answer.ok
    assert started() == []


def test_the_spawn_names_the_missing_variable(tmp_path: Path) -> None:
    argv = ["npx", "mine", "${MY_KEY}"]
    with pytest.raises(MissingApiKeyError, match="MY_KEY"):
        spawn_argv(argv, "MY_KEY", {"MY_KEY": "${MY_KEY}"}, tmp_path)
    # Any other argument is the server's own.
    assert spawn_argv(argv, None, {"MY_KEY": "x"}) == argv


@pytest.mark.allow_servers("postgres")
def test_an_install_gives_the_address_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    monkeypatch.setenv("POSTGRES_URL", URL)
    postgres = load_manifest().servers["postgres"]
    asyncio.run(install_server(postgres, "linux", project_root=tmp_path))
    assert [run[0][-1] for run in started()] == [URL]


def test_a_probe_gives_the_address_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, started: Callable[[], list[Any]]
) -> None:
    monkeypatch.setenv("POSTGRES_URL", URL)
    config = manifest_server_to_config(load_manifest().servers["postgres"], tmp_path)
    asyncio.run(probe_server(config, timeout=10, project_root=tmp_path))
    assert {tuple(run[0]) for run in started()} == {("-y", PACKAGE, URL)}


# --- a server whose address is a placeholder -----------------------------------


@pytest.mark.allow_servers("databricks")
@pytest.mark.parametrize("listed", ["catalog", "own entry"])
@pytest.mark.parametrize("how", ["connect", "provision", "config"])
@pytest.mark.parametrize("token", ["dapi-SECRETzz", None])
def test_databricks_says_what_to_set(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    listed: str,
    how: str,
    token: str | None,
) -> None:
    if token:
        monkeypatch.setenv("DATABRICKS_TOKEN", token)
    else:  # the address first: a token alone does not help
        monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    monkeypatch.setenv("DATABRICKS_MCP_URL", "https://databricks.invalid/mcp")
    if listed == "own entry":
        entry = load_manifest().servers["databricks"]
        own = {"type": "http", "url": entry.url, "headers": entry.headers}
        _user_file(".mcp.json", {"mcpServers": {"databricks": own}})

    async def scenario(tools: GatewayTools) -> Any:
        if how == "provision":
            return await _provision(tools, "databricks")
        if how == "connect":
            return await tools.connect_server({"server_name": "databricks"})
        config = {c.name: c for c in load_configs(project_root=tmp_path)}.get(
            "databricks"
        ) or manifest_server_to_config(load_manifest().servers["databricks"])
        assert config.credential_unavailable == "url_not_set"
        return None

    answer = _run(tmp_path, scenario)
    if answer is not None:
        assert not answer.ok
        assert answer.credential_reason == "url_not_set"
        assert 'Write the full "url"' in answer.message
    assert "attempt 1" not in caplog.text  # nothing was tried


@pytest.mark.parametrize(
    ("auto_start", "reasons"), [([], []), (["databricks"], ["url_not_set"])]
)
def test_a_start_reports_an_address_only_where_it_is_wanted(
    tmp_path: Path, auto_start: list[str], reasons: list[str]
) -> None:
    resolution = resolve_startup_configs(
        load_configs(project_root=tmp_path),
        load_manifest().servers,
        enabled_auto_start=auto_start,
    )
    assert [skip.credential_reason for skip in resolution.skipped] == reasons


@pytest.mark.parametrize("use", [None, "autoStart", "set up", "token"])
def test_doctor_says_it_to_those_who_use_the_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, use: str | None
) -> None:
    monkeypatch.delenv("DATABRICKS_TOKEN", raising=False)
    if use == "autoStart":
        _user_file(".mcp.json", {"mcpServers": {}, "autoStart": ["databricks"]})
    elif use == "set up":
        registry = {"databricks": "DATABRICKS_TOKEN"}
        path = provisioned_registry_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(registry))
    elif use == "token":
        monkeypatch.setenv("DATABRICKS_TOKEN", "dapi")
    said = [
        text
        for _, level, text in collect_config_entry_diagnostics(tmp_path)
        if level == "fail" and "url_not_set" in text
    ]
    assert len(said) == (use is not None)
    assert all("databricks'" in text and "Write the full" in text for text in said)


# --- a pin for a package that `-p` names ---------------------------------------


def test_todoist_can_be_pinned(started: Callable[[], list[Any]]) -> None:
    _user_file(".pmcp/manifest.yaml", {"server_version": {"todoist": "1.2.3"}})
    todoist = load_manifest().servers["todoist"]
    pinned = ["-y", "-p", "@todoist/mcp@1.2.3", "todoist-mcp"]
    assert todoist.version == "1.2.3"
    assert todoist.args == pinned
    assert {tuple(argv) for argv in todoist.install.values()} == {("npx", *pinned)}


@pytest.mark.parametrize(
    ("args", "pinned"),
    [
        (["-p", "pkg", "cmd"], ["-p", "pkg@1.2.3", "cmd"]),
        (["--package", "pkg@latest", "cmd"], ["--package", "pkg@1.2.3", "cmd"]),
        (["-y", "--package=@a/b", "cmd"], ["-y", "--package=@a/b@1.2.3", "cmd"]),
        (["-y", "pkg", "-p", "80"], ["-y", "pkg@1.2.3", "-p", "80"]),
        # Two packages, no package, or one that starts another package.
        (["-p", "pkg", "-p", "other", "cmd"], None),
        (["-p"], None),
        (["-p", "pkg", "npx", "other"], None),
        (["-p", "pkg", "--call=other", "cmd"], None),
        (["-p", "alias@npm:pkg", "cmd"], None),
        (["-p", "./pkg", "cmd"], None),
    ],
)
def test_the_package_of_an_option_is_pinned(
    args: list[str], pinned: list[str] | None
) -> None:
    found = _pin_npx_args(args, "1.2.3")
    assert (found and found[0]) == pinned
