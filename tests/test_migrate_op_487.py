"""``pmcp secrets migrate-op`` and ``pmcp doctor --resolve`` (plan 3.10, #487).

A fake ``op`` executable and a fake gateway only.
"""

from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import os
import re
import stat
import subprocess
import sys
import textwrap
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from pmcp import atomic_write, cli, env_store, secret_refs, store_lock
from pmcp.cli_commands import migrate_op, secrets
from pmcp.cli_commands.doctor import (
    collect_credential_diagnostics,
    collect_credential_sources,
    collect_gateway_secret_refs,
    collect_remote_header_diagnostics,
    collect_resolution_diagnostics,
)
from pmcp.store_lock import store_write_lock

from tests.test_secret_refs_487 import (  # noqa: F401 - host is a fixture
    LEGACY,
    NAMESPACED,
    REF,
    TOKEN,
    Host,
    _patch_health,
    _run,
    _start,
    host,
)
from tests.test_secret_refs_487 import _health as _gate_health
from tests.test_store_writer_lock_487 import (  # noqa: F401 - an autouse fixture
    NAMES,
    isolated_environment,
    lock_path,
)

pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="secret references are POSIX-only"
)

REF2 = "op://abcdefghijklmnopqrstuvwxyz/zyxwvutsrqponmlkjihgfedcba/credential"
PLAIN = "plain-current-value-1"
PLAIN2 = "plain current # value 2"
STORE = (
    "# my store\n"
    "\n"
    f"export {NAMESPACED}={PLAIN}  # brightdata\n"
    "UNRELATED='kept \"quoted\"'\r\n"
    f'  EXA_API_KEY = "{PLAIN2}"#note\n'
    "EMPTY_API_KEY=\n"
    "broken line here = = \n"
    "LAST=no-newline"
)
MIGRATED = (
    "# my store\n"
    "\n"
    f'export {NAMESPACED}="{REF}"  # brightdata\n'
    "UNRELATED='kept \"quoted\"'\r\n"
    f'  EXA_API_KEY = "{REF2}"#note\n'
    "EMPTY_API_KEY=\n"
    "broken line here = = \n"
    "LAST=no-newline"
)
MAPS = [f"{NAMESPACED}={REF}", f"EXA_API_KEY={REF2}"]
#: The real request, before any test stubs it.
_FETCH_GATEWAY_HEALTH = secrets.fetch_gateway_health
SECRETS = (PLAIN, PLAIN2, TOKEN, REF, REF2)


def _forget_names() -> None:
    for name in NAMES:
        os.environ.pop(name, None)


def _health(**report: Any) -> dict[str, Any]:
    return _gate_health(**{"remote_header_names": [], **report})


def _args(h: Host, maps: list[str], mode: str = "backup", **extra: Any) -> Any:
    return argparse.Namespace(
        **{
            "map": maps,
            "accept_mismatch": [],
            "check": mode == "check",
            "backup": mode == "backup",
            "scope": "user",
            "project": h.root,
            "config": None,
            **extra,
        }
    )


def _migrate(h: Host, maps: list[str], mode: str = "backup", **extra: Any) -> Any:
    return _run(migrate_op.run_secrets_migrate_op(_args(h, maps, mode, **extra)))


def _tree(directory: Path) -> dict[str, tuple[Any, ...]]:
    return {
        path.name: (
            path.read_bytes() if path.is_file() else None,
            path.lstat().st_mode,
            path.lstat().st_ino,
            path.lstat().st_mtime_ns,
            path.lstat().st_ctime_ns,
        )
        for path in directory.iterdir()
    }


def _results(out: dict[str, Any]) -> dict[str, str]:
    return {m["name"]: m["result"] for m in out["mappings"]}


def _reasons(out: dict[str, Any]) -> dict[str, str | None]:
    return {m["name"]: m.get("reason") for m in out["mappings"]}


def _value_free(text: str) -> None:
    for secret in SECRETS:
        assert secret not in text


@pytest.fixture
def ready(host: Host, monkeypatch: pytest.MonkeyPatch) -> Host:  # noqa: F811
    """A migratable host: token, capable gateway, store, matching references."""
    host.write_token()
    host.write_store(STORE)
    host.store.write_bytes(STORE.encode())
    host.store.chmod(0o600)
    host.op.table({REF: {"stdout": PLAIN}, REF2: {"stdout": PLAIN2}})
    _patch_health(monkeypatch, _health())
    _start(host)
    return host


def _unchanged(h: Host, before: dict[str, Any]) -> None:
    assert _tree(h.store.parent) == before


# --- success ---------------------------------------------------------------------


def test_backup_migrates_and_keeps_every_other_byte(ready: Host) -> None:
    out = _migrate(ready, MAPS)
    assert out["ok"] is True, out
    assert _results(out) == {NAMESPACED: "match", "EXA_API_KEY": "match"}
    assert ready.store.read_bytes() == MIGRATED.encode()
    assert stat.S_IMODE(ready.store.stat().st_mode) == 0o600
    copy = ready.store.parent / out["backup"]
    assert copy.read_bytes() == STORE.encode()
    assert stat.S_IMODE(copy.stat().st_mode) == 0o600
    _value_free(json.dumps(out))
    # The gateway's own lookup now sees the reference, from the user store.
    value = env_store.credential_value_sourced(NAMESPACED, root=ready.root)
    assert str(value) == REF and value is not None and value.source == "user_store"


def test_check_resolves_and_compares_but_writes_nothing(ready: Host) -> None:
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, "check")
    assert out["ok"] is True and out["written"] is False and "backup" not in out
    assert _results(out) == {NAMESPACED: "match", "EXA_API_KEY": "match"}
    assert len(ready.op.calls()) == 2
    _unchanged(ready, before)
    assert not lock_path(ready.store).exists()
    _value_free(json.dumps(out))


def test_check_leaves_an_existing_lock_file_alone(ready: Host) -> None:
    with store_write_lock(ready.store):
        before = _tree(ready.store.parent)
        assert _migrate(ready, MAPS, "check")["ok"] is True
        _unchanged(ready, before)


def test_a_symlinked_store_is_written_through_and_backed_up_beside_the_link(
    ready: Host,
) -> None:
    dotfiles = ready.home / "dotfiles"
    dotfiles.mkdir()
    target = dotfiles / "pmcp.env"
    ready.store.rename(target)
    ready.store.symlink_to(target)
    out = _migrate(ready, MAPS)
    assert out["ok"] is True, out
    assert ready.store.is_symlink()
    assert target.read_bytes() == MIGRATED.encode()
    # Only the empty lock file appears beside the target, never the backup.
    assert sorted(p.name for p in dotfiles.iterdir()) == ["pmcp.env", "pmcp.env.lock"]
    assert (dotfiles / "pmcp.env.lock").read_bytes() == b""
    assert (ready.store.parent / out["backup"]).read_bytes() == STORE.encode()


def test_notes_advise_ids_and_flag_a_second_key(ready: Host) -> None:
    ready.store.write_text(f"{NAMESPACED}={PLAIN}\n{LEGACY}={PLAIN}\n")
    out = _migrate(ready, MAPS[:1], "check")
    notes = " ".join(out["mappings"][0]["notes"])
    assert "name_based_reference" in notes
    assert f"second_key: {LEGACY}" in notes
    ready.store.write_text(f"EXA_API_KEY={PLAIN2!r}\n")
    out = _migrate(ready, MAPS[1:], "check")
    assert "notes" not in out["mappings"][0]


def test_a_note_names_a_tenant_store_too_large_to_check(ready: Host) -> None:
    """The size cap must not hide a second key: main named the tenant store."""
    path = ready.root / ".pmcp" / "tenants" / "t1" / "pmcp.env"
    path.parent.mkdir(parents=True)
    line = f"{LEGACY}={PLAIN}\n"
    path.write_text(line)
    out = _migrate(ready, MAPS[:1], "check")
    notes = " ".join(out["mappings"][0]["notes"])
    assert f"second_key: {LEGACY}" in notes and "tenant store" in notes
    assert "unchecked_store" not in notes
    path.write_text(line + "#" * env_store.TENANT_SCAN_MAX_BYTES)
    out = _migrate(ready, MAPS[:1], "check")
    assert out["ok"] is True, out
    (note,) = [
        n for n in out["mappings"][0]["notes"] if n.startswith("unchecked_store")
    ]
    assert ".pmcp/tenants/t1/pmcp.env" in note and LEGACY in note
    _value_free(json.dumps(out))
    # A name with no second key says nothing about it.
    out = _migrate(ready, MAPS[1:], "check")
    assert "unchecked_store" not in json.dumps(out)


# --- refusals: nothing is written, and nothing is resolved before them -------------


@pytest.mark.parametrize(
    ("maps", "reason"),
    [
        ([], "map_invalid"),
        (["no-equals-sign"], "map_invalid"),
        ([f"sk-secret value={REF}"], "map_invalid"),
        ([MAPS[0], f"{NAMESPACED}={REF2}"], "duplicate_name"),
        ([f"{NAMESPACED}=op://v/i"], "reference_unsupported"),
        ([f"{NAMESPACED}= {REF}"], "reference_unsupported"),
        ([f"{NAMESPACED}=plain"], "reference_unsupported"),
        ([f"{NAMESPACED}={REF}?attribute=otp"], "reference_unsupported"),
        ([f"OP_SERVICE_ACCOUNT_TOKEN={REF}"], "name_never_loaded"),
        ([f"OP_SESSION_x={REF}"], "name_never_loaded"),
        ([f"OP_ANYTHING_TOKEN={REF}"], "name_never_loaded"),
        ([f"HOME={REF}"], "name_never_loaded"),
        ([f"CREDENTIALS_DIRECTORY={REF}"], "name_never_loaded"),
        ([f"PMCP_AUTH_TOKEN={REF}"], "name_not_a_credential"),
        ([f"NODE_AUTH_TOKEN={REF}"], "name_not_a_credential"),
        ([f"UNRELATED={REF}"], "name_not_a_credential"),
        ([f"MISSING_API_KEY={REF}"], "absent_from_store"),
        # One bad name refuses the good one with it.
        ([MAPS[0], f"MISSING_API_KEY={REF2}"], "absent_from_store"),
    ],
)
@pytest.mark.parametrize("mode", ["check", "backup"])
def test_a_bad_mapping_refuses_everything(
    ready: Host, maps: list[str], reason: str, mode: str
) -> None:
    before = _tree(ready.store.parent)
    out = _migrate(ready, maps, mode)
    assert out["ok"] is False and out["reason"] == reason, out
    assert out["written"] is False
    assert ready.op.calls() == []
    _unchanged(ready, before)
    _value_free(json.dumps(out))
    assert "sk-secret" not in json.dumps(out)


@pytest.mark.parametrize(
    ("payload", "reason"),
    [
        (None, "gateway_not_capable"),
        ({}, "gateway_not_capable"),
        ({"gateway_diagnostics": ["hostile"]}, "gateway_not_capable"),
        (
            {"gateway_diagnostics": {"capabilities": "secret_refs"}},
            "gateway_not_capable",
        ),
        (_health(capable=False), "gateway_not_capable"),
        (_health(shadowed_names=None), "gateway_names_hidden"),
        (_gate_health(), "gateway_names_hidden"),
        (_health(remote_header_names=None), "gateway_names_hidden"),
        (_health(remote_header_names="EXA_API_KEY"), "gateway_names_hidden"),
        (_health(remote_header_names=[1]), "gateway_names_hidden"),
        (_health(remote_header_names=["EXA_API_KEY"]), "remote_reference_unsupported"),
        (_health(shadowed_names=[NAMESPACED]), "name_shadowed"),
        (_health(store_names_from_environment_names=["EXA_API_KEY"]), "name_shadowed"),
    ],
)
def test_the_serving_gateway_decides(
    ready: Host, monkeypatch: pytest.MonkeyPatch, payload: Any, reason: str
) -> None:
    _patch_health(monkeypatch, payload)
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS)
    assert out["ok"] is False and out["reason"] == reason
    if reason == "gateway_names_hidden":
        # Both causes: HTTP auth, and an address not served without a login.
        assert "HTTP auth is on" in str(out)
        assert "gateway without a login does not serve" in str(out)
    assert ready.op.calls() == []
    _unchanged(ready, before)


@pytest.mark.parametrize("text", [None, "not-a-token\n"])
def test_the_cli_must_find_the_token(ready: Host, text: str | None) -> None:
    token = ready.home / ".config" / "credstore" / secret_refs.TOKEN_FILE_NAME
    token.unlink()
    if text is not None:
        ready.write_token(text)
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS)
    assert out["reason"] == ("op_not_configured" if text is None else "token_invalid")
    assert ready.op.calls() == []
    _unchanged(ready, before)


@pytest.mark.parametrize("where", ["credstore", "pmcp_config"])
def test_the_token_is_found_at_path_two_or_three(ready: Host, where: str) -> None:
    token = ready.home / ".config" / "credstore" / secret_refs.TOKEN_FILE_NAME
    token.unlink()
    ready.write_token(where=where)
    assert _migrate(ready, MAPS, "check")["ok"] is True


def test_non_posix_is_typed(ready: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(secret_refs, "_platform_supported", lambda: False)
    before = _tree(ready.store.parent)
    assert _migrate(ready, MAPS)["reason"] == "platform_unsupported"
    _unchanged(ready, before)


@pytest.mark.parametrize("line", [REF, "'x-plain-value'"])
def test_a_name_home_dotenv_shadows_is_refused(ready: Host, line: str) -> None:
    """Also when ``~/.env`` changed after the gateway's start."""
    (ready.home / ".env").write_text(f"EXA_API_KEY={line}\n")
    os.environ.pop("EXA_API_KEY", None)
    env_store.reset_startup_load()
    _start(ready)
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS)
    assert out["reason"] == "name_shadowed"
    assert _reasons(out)["EXA_API_KEY"] == "name_shadowed"
    _unchanged(ready, before)


def test_home_dotenv_is_read_directly_not_through_the_environment(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An external value in THIS process hides what ``~/.env`` sets."""
    monkeypatch.setenv("EXA_API_KEY", "exported-in-this-shell")
    env_store.reset_startup_load()
    _start(ready)
    (ready.home / ".env").write_text("export EXA_API_KEY='from-dotenv'\n")
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS)
    assert _reasons(out)["EXA_API_KEY"] == "name_shadowed"
    _unchanged(ready, before)
    (ready.home / ".env").write_bytes(b"A=\xff\n")
    assert _migrate(ready, MAPS)["reason"] == "home_dotenv_unreadable"
    _unchanged(ready, before)


@pytest.mark.parametrize("shape", ["missing", "loop", "directory", "no-permission"])
@pytest.mark.parametrize("which", ["custom", "user"])
def test_a_config_that_cannot_be_judged_refuses(
    ready: Host, which: str, shape: str
) -> None:
    path = ready.home / ("c.json" if which == "custom" else ".mcp.json")
    if shape == "missing" and which == "user":
        pytest.skip("an absent user config is ordinary")
    if shape == "no-permission" and os.geteuid() == 0:
        pytest.skip("root ignores modes")
    if shape == "loop":
        path.symlink_to(path.name)
    elif shape == "directory":
        path.mkdir()
    elif shape == "no-permission":
        path.write_text('{"mcpServers": {}}')
        path.chmod(0)
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, config=path if which == "custom" else None)
    assert out["reason"] == "config_unreadable", out
    assert ready.op.calls() == []
    _unchanged(ready, before)


def test_a_config_in_a_directory_that_cannot_be_searched_refuses(ready: Host) -> None:
    if os.geteuid() == 0:
        pytest.skip("root ignores modes")
    directory = ready.home / "locked"
    directory.mkdir()
    (directory / "c.json").write_text('{"mcpServers": {}}')
    directory.chmod(0)
    try:
        out = _migrate(ready, MAPS, config=directory / "c.json")
    finally:
        directory.chmod(0o700)
    assert out["reason"] == "config_unreadable"


def test_a_manifest_that_cannot_be_loaded_is_typed_and_value_free(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[int] = []
    real = migrate_op.load_manifest

    def once(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) > 1:
            raise ValueError(f"overlay text {PLAIN}")
        return real(*args, **kwargs)

    monkeypatch.setattr(migrate_op, "load_manifest", once)
    assert _migrate(ready, MAPS, "check")["ok"] is True
    assert calls == [1]
    out = _migrate(ready, MAPS, "check")
    assert out["reason"] == "manifest_unreadable"
    _value_free(json.dumps(out))


@pytest.mark.parametrize(
    ("later", "reason"),
    [
        (None, "gateway_not_capable"),
        (_health(capable=False), "gateway_not_capable"),
        (_health(shadowed_names=["EXA_API_KEY"]), "name_shadowed"),
        (_health(remote_header_names=["EXA_API_KEY"]), "remote_reference_unsupported"),
    ],
)
def test_the_gateway_is_asked_again_immediately_before_the_write(
    ready: Host, monkeypatch: pytest.MonkeyPatch, later: Any, reason: str
) -> None:
    from pmcp.cli_commands import secrets

    answers = [_health(), later]

    async def fake(timeout_s: float = 5.0) -> Any:
        return answers.pop(0)

    monkeypatch.setattr(secrets, "fetch_gateway_health", fake)
    out = _migrate(ready, MAPS)
    assert out["ok"] is False and out["reason"] == reason
    assert out["written"] is False and answers == []
    assert ready.store.read_bytes() == STORE.encode()
    assert _backups(ready) == []


@pytest.mark.parametrize("where", ["user", "custom", "disabled-manifest-overlay"])
def test_a_name_a_remote_header_uses_is_refused(ready: Host, where: str) -> None:
    server = {
        "mcpServers": {
            "r": {
                "type": "http",
                "url": "https://example.invalid/mcp",
                "headers": {"Authorization": "Bearer ${EXA_API_KEY}"},
            }
        }
    }
    extra: dict[str, Any] = {}
    if where == "user":
        (ready.home / ".mcp.json").write_text(json.dumps(server))
    elif where == "custom":
        path = ready.home / "custom.json"
        path.write_text(json.dumps(server))
        extra["config"] = path
    else:
        overlay = ready.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        overlay.write_text(
            textwrap.dedent(
                """
                servers:
                  over:
                    description: d
                    keywords: [x]
                    transport: streamable-http
                    url: https://example.invalid/mcp
                    headers:
                      Authorization: Bearer ${EXA_API_KEY}
                """
            )
        )
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, **extra)
    assert out["reason"] == "remote_reference_unsupported", out
    assert _reasons(out) == {
        NAMESPACED: None,
        "EXA_API_KEY": "remote_reference_unsupported",
    }
    assert ready.op.calls() == []
    _unchanged(ready, before)


# --- catalog servers nobody uses -------------------------------------------------

GITHUB = "GITHUB_PERSONAL_ACCESS_TOKEN"
GITHUB_MAP = [f"{GITHUB}={REF}"]


@pytest.fixture
def github(ready: Host, monkeypatch: pytest.MonkeyPatch) -> Host:
    """The store also holds the key that ``github`` and ``github-remote`` share."""
    monkeypatch.setitem(os.environ, GITHUB, "")
    monkeypatch.delenv(GITHUB)
    ready.store.write_text(f"{GITHUB}={PLAIN}\n")
    env_store.reset_startup_load()
    _start(ready)
    return ready


def _user_config(h: Host, **document: Any) -> None:
    (h.home / ".mcp.json").write_text(json.dumps({"mcpServers": {}, **document}))


@pytest.mark.parametrize("mode", ["check", "backup"])
def test_a_key_only_an_unused_catalog_server_would_send_moves(
    github: Host, mode: str
) -> None:
    _user_config(github, mcpServers={"github": {}})
    out = _migrate(github, GITHUB_MAP, mode)
    assert out["ok"] is True, out
    assert out["written"] is (mode == "backup")
    (note,) = [
        n for n in out["mappings"][0]["notes"] if n.startswith("unused_catalog_servers")
    ]
    assert "github-remote" in note and GITHUB in note
    assert "linear" not in note
    _value_free(json.dumps(out))


@pytest.mark.parametrize(
    "use",
    ["auto-start", "provisioned", "configured", "custom-config", "overlay"],
)
def test_a_key_a_used_catalog_server_sends_is_refused(github: Host, use: str) -> None:
    extra: dict[str, Any] = {}
    if use == "auto-start":
        _user_config(github, autoStart=["github-remote"])
    elif use == "custom-config":
        extra["config"] = github.home / "custom.json"
        extra["config"].write_text(
            json.dumps({"mcpServers": {}, "autoStart": ["github-remote"]})
        )
    elif use == "configured":
        url = "https://api.githubcopilot.com/mcp/"
        entry = {"type": "http", "url": url}
        _user_config(github, mcpServers={"github-remote": entry})
    elif use == "overlay":
        # Added on this machine, so it counts without anything that starts it.
        overlay = github.home / ".pmcp" / "manifest.yaml"
        overlay.parent.mkdir()
        entry = {
            "description": "d",
            "keywords": ["x"],
            "transport": "streamable-http",
            "url": "https://hosted.example.invalid/mcp",
            "headers": {"Authorization": f"Bearer ${{{GITHUB}}}"},
        }
        overlay.write_text(json.dumps({"servers": {"mine": entry}}))
    else:
        registry = github.home / ".config" / "pmcp" / "provisioned.json"
        registry.write_text(json.dumps({"github-remote": GITHUB}))
    before = _tree(github.store.parent)
    out = _migrate(github, GITHUB_MAP, **extra)
    assert out["reason"] == "remote_reference_unsupported", out
    assert _reasons(out) == {GITHUB: "remote_reference_unsupported"}
    assert github.op.calls() == []
    _unchanged(github, before)


@pytest.mark.parametrize(
    "entry", [{"env": {"OTHER": PLAIN}}, {"type": "other", "env": {"OTHER": PLAIN}}]
)
def test_a_catalog_server_whose_entry_cannot_be_started_is_not_called_unused(
    github: Host, entry: dict[str, Any]
) -> None:
    _user_config(github, mcpServers={"github-remote": entry})
    out = _migrate(github, GITHUB_MAP)
    assert out["ok"] is True, out
    notes = [n for n in out["mappings"][0]["notes"] if "github-remote" in n]
    assert len(notes) == 1 and notes[0].startswith("blocked_catalog_servers: ")
    assert "cannot be started" in notes[0] and GITHUB in notes[0]
    _value_free(json.dumps(out))


@pytest.mark.parametrize(
    "content",
    ['{"github-remote": "GITHUB_PERS', '["github-remote"]', "null", '{"servers": []}'],
    ids=["cut-off", "list", "null", "other-values"],
)
def test_an_unusable_list_of_provisioned_servers_refuses(
    github: Host, content: str
) -> None:
    """Whether a catalog server that sends the key was provisioned is unknown."""
    registry = github.home / ".config" / "pmcp" / "provisioned.json"
    registry.write_text(content)
    before = _tree(github.store.parent)
    out = _migrate(github, GITHUB_MAP)
    assert out["ok"] is False and out["reason"] == "provisioned_unreadable", out
    assert "provisioned.json" in json.dumps(out)
    assert github.op.calls() == []
    _unchanged(github, before)


def test_a_list_of_provisioned_servers_that_cannot_be_opened_refuses(
    github: Host,
) -> None:
    (github.home / ".config" / "pmcp" / "provisioned.json").mkdir()
    out = _migrate(github, GITHUB_MAP)
    assert out["ok"] is False and out["reason"] == "provisioned_unreadable", out


@pytest.mark.parametrize("content", [None, "{}", '{"sqlite": null}'])
def test_a_list_that_names_no_such_server_refuses_nothing(
    github: Host, content: str | None
) -> None:
    registry = github.home / ".config" / "pmcp" / "provisioned.json"
    if content is not None:
        registry.write_text(content)
    assert registry.exists() is (content is not None)
    assert _migrate(github, GITHUB_MAP)["ok"] is True


def test_the_gateway_lists_a_catalog_servers_key_only_while_it_is_used(
    github: Host,
) -> None:
    """As a real start registers it: every catalog entry lazily."""
    from unittest.mock import MagicMock

    from pmcp.config.loader import manifest_server_to_config
    from pmcp.manifest.loader import load_manifest

    server = load_manifest().servers["github-remote"]
    config = manifest_server_to_config(server, github.root)
    manager, tools = _gateway_tools(github)
    _run(tools.refresh({}))
    assert "github-remote" in manager.lazy_configs()
    assert tools.remote_header_names() == []

    manager._clients["github-remote"] = MagicMock(config=config)
    assert tools.remote_header_names() == [GITHUB]
    del manager._clients["github-remote"]
    assert tools.remote_header_names() == []

    tools._register_provisioned_server("github-remote", GITHUB)
    assert tools.remote_header_names() == [GITHUB]


@pytest.mark.parametrize("disabled", [False, True])
def test_the_gateway_lists_the_key_of_an_auto_started_catalog_server(
    github: Host, disabled: bool
) -> None:
    held = ["github-remote"] if disabled else []
    _user_config(github, autoStart=["github-remote"], disableAutoStart=held)
    _manager, tools = _gateway_tools(github)
    tools.begin_config_generation()
    tools._read_manifest()
    tools._read_configs()
    assert tools.remote_header_names() == ([] if disabled else [GITHUB])


@pytest.mark.parametrize("how", ["provision", "connect", "restart", "invoke", "start"])
@pytest.mark.allow_servers("github-remote")
def test_a_catalog_server_started_with_a_reference_sends_nothing(
    github: Host, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """After the migration, the server the note names is started after all."""
    from pmcp.client import manager as manager_module
    from pmcp.config.loader import manifest_server_to_config
    from pmcp.manifest.loader import load_manifest

    assert _migrate(github, GITHUB_MAP)["ok"] is True
    env_store.reset_startup_load()
    os.environ.pop(GITHUB, None)
    _start(github)
    opened: list[Any] = []

    def record(*args: Any, **kwargs: Any) -> Any:
        opened.append((args, kwargs))
        raise AssertionError("a connection was opened")

    monkeypatch.setattr(manager_module, "streamable_http_client", record)
    monkeypatch.setattr(manager_module.httpx2, "AsyncClient", record)
    monkeypatch.setattr("pmcp.client.manager.RETRY_DELAYS", [0, 0, 0])

    async def scenario() -> tuple[Any, str]:
        manager, tools = _gateway_tools(github)
        await tools.refresh({})
        name = {"server_name": "github-remote"}
        if how == "start":
            # Past every check of the tools: the manager's own.
            server = load_manifest().servers["github-remote"]
            config = manifest_server_to_config(server, github.root)
            errors = await manager.connect_all([config])
            return None, " ".join(errors)
        if how == "invoke":
            out = await tools.invoke({"tool_id": "github-remote::x", "arguments": {}})
        else:
            method = how if how == "provision" else f"{how}_server"
            out = await getattr(tools, method)(name)
        return out, out.model_dump_json()

    out, text = _run(scenario())
    assert opened == []
    assert "remote_reference_unsupported" in text
    _value_free(text)
    if out is not None:
        assert out.ok is False
        assert out.auth_state == "credential_unavailable"
        assert "does not resolve one for a remote server" in text


def test_an_unreadable_config_refuses(ready: Host) -> None:
    (ready.home / ".mcp.json").write_text("{not json")
    before = _tree(ready.store.parent)
    assert _migrate(ready, MAPS)["reason"] == "config_unreadable"
    _unchanged(ready, before)


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (f"{NAMESPACED}={PLAIN}\n{NAMESPACED}={PLAIN}\n", "duplicate_in_store"),
        (f"{NAMESPACED}={REF2}\n", "already_a_reference"),
        (f"{NAMESPACED}\n", "absent_from_store"),
        (
            f"{NAMESPACED}={PLAIN}\nURL=https://x/${{{NAMESPACED}}}\n",
            "used_by_another_entry",
        ),
        (
            f"{NAMESPACED}={PLAIN}\nURL=${{{NAMESPACED}:-x}}\n",
            "used_by_another_entry",
        ),
    ],
)
def test_a_store_that_cannot_be_migrated_safely_is_refused(
    ready: Host, text: str, reason: str
) -> None:
    ready.store.write_text(text)
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS[:1])
    assert out["reason"] == reason, out
    assert ready.op.calls() == []
    _unchanged(ready, before)


@pytest.mark.parametrize("shape", ["absent", "directory", "not-utf8"])
def test_an_absent_or_unreadable_store_is_typed(ready: Host, shape: str) -> None:
    ready.store.unlink()
    if shape == "directory":
        ready.store.mkdir()
    elif shape == "not-utf8":
        ready.store.write_bytes(b"A=\xff\xfe\n")
    out = _migrate(ready, MAPS)
    assert out["reason"] == (
        "store_absent" if shape == "absent" else "store_unreadable"
    )


def test_exactly_one_mode_and_the_user_scope(ready: Host) -> None:
    before = _tree(ready.store.parent)
    assert _migrate(ready, MAPS, "neither")["reason"] == "mode_required"
    assert _migrate(ready, MAPS, check=True)["reason"] == "mode_required"
    assert _migrate(ready, MAPS, scope="project")["reason"] == "project_scope"
    _unchanged(ready, before)


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["--check", "--backup"],
    ],
)
def test_the_parser_requires_exactly_one_mode(
    monkeypatch: pytest.MonkeyPatch, argv: list[str]
) -> None:
    monkeypatch.setattr(
        sys, "argv", ["pmcp", "secrets", "migrate-op", "--map", MAPS[0], *argv]
    )
    with pytest.raises(SystemExit) as exited:
        cli.parse_args()
    assert exited.value.code == 2


# --- comparison ------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["check", "backup"])
def test_one_mismatch_refuses_everything(ready: Host, mode: str) -> None:
    ready.op.table({REF: {"stdout": PLAIN}, REF2: {"stdout": "another-value"}})
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, mode)
    assert out["ok"] is False and out["reason"] == "mismatch"
    assert _results(out) == {NAMESPACED: "match", "EXA_API_KEY": "mismatch"}
    _unchanged(ready, before)
    _value_free(json.dumps(out))
    assert "another-value" not in json.dumps(out)


def test_an_accepted_mismatch_migrates(ready: Host) -> None:
    ready.op.table({REF: {"stdout": PLAIN}, REF2: {"stdout": "another-value"}})
    out = _migrate(ready, MAPS, accept_mismatch=["EXA_API_KEY"])
    assert out["ok"] is True
    assert _results(out)["EXA_API_KEY"] == "mismatch_accepted"
    assert ready.store.read_bytes() == MIGRATED.encode()


def test_accepting_one_name_never_accepts_another(ready: Host) -> None:
    ready.op.table({REF: {"stdout": "different-1"}, REF2: {"stdout": "different-2"}})
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, accept_mismatch=["EXA_API_KEY"])
    assert out["ok"] is False and _results(out)[NAMESPACED] == "mismatch"
    _unchanged(ready, before)


def test_accept_mismatch_must_name_a_mapped_name(ready: Host) -> None:
    out = _migrate(ready, MAPS, accept_mismatch=["OTHER_API_KEY"])
    assert out["reason"] == "accept_mismatch_not_mapped"
    assert ready.op.calls() == []


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        ({"exit": 1, "stderr": "item not found"}, "not_found"),
        ({"exit": 1, "stderr": "too many requests"}, "rate_limited"),
        ({"exit": 1, "stderr": "401 unauthorized"}, "auth_failed"),
        ({"stdout": ""}, "output_invalid"),
        ({"stdout": "line\nline-two"}, "output_invalid"),
        ({"stdout": REF}, "output_invalid"),
    ],
)
def test_a_failed_lookup_is_never_accepted(
    ready: Host, entry: dict[str, Any], reason: str
) -> None:
    ready.op.table({REF: {"stdout": PLAIN}, REF2: entry})
    before = _tree(ready.store.parent)
    out = _migrate(ready, MAPS, accept_mismatch=["EXA_API_KEY"])
    assert out["ok"] is False and out["reason"] == reason
    assert _results(out)["EXA_API_KEY"] == "failed"
    _unchanged(ready, before)
    _value_free(json.dumps(out))


def test_the_comparison_is_constant_time_and_of_digests(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hmac

    seen: list[tuple[bytes, bytes]] = []
    real = hmac.compare_digest

    def spy(a: Any, b: Any) -> bool:
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(migrate_op.hmac, "compare_digest", spy)
    assert _migrate(ready, MAPS, "check")["ok"] is True
    assert len(seen) == 2
    assert all(len(a) == len(b) == 32 for a, b in seen)


def test_the_interpolated_value_is_what_is_compared(ready: Host) -> None:
    ready.store.write_text(f"BASE=plain-current\n{NAMESPACED}=${{BASE}}-value-1\n")
    assert _migrate(ready, MAPS[:1], "check")["ok"] is True


def test_nothing_reaches_the_child_but_the_reference(ready: Host) -> None:
    _migrate(ready, MAPS, "check")
    for call in ready.op.calls():
        assert PLAIN not in json.dumps(call["argv"])
        assert PLAIN not in json.dumps(call["env"])
        assert TOKEN not in json.dumps(call["argv"])


def test_logs_are_value_free(
    ready: Host, caplog: pytest.LogCaptureFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    import logging

    caplog.set_level(logging.DEBUG)
    _migrate(ready, MAPS)
    ready.op.table({"*": {"exit": 1, "stderr": f"leak {PLAIN}"}})
    ready.store.write_text(STORE)
    _migrate(ready, MAPS)
    captured = capsys.readouterr()
    _value_free(caplog.text + captured.out + captured.err)


# --- the write ---------------------------------------------------------------------


def _backups(h: Host) -> list[Path]:
    return [p for p in h.store.parent.iterdir() if ".backup-" in p.name]


def _temporaries(h: Host) -> list[str]:
    return [p.name for p in h.store.parent.iterdir() if p.name.endswith(".tmp")]


def test_an_edit_while_resolving_is_refused(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = migrate_op._compare
    edited = STORE.replace("LAST=no-newline", "LAST=edited-value")

    async def edit_then_compare(*args: Any) -> None:
        await real(*args)
        ready.store.write_bytes(edited.encode())

    monkeypatch.setattr(migrate_op, "_compare", edit_then_compare)
    out = _migrate(ready, MAPS)
    assert out["ok"] is False and out["reason"] == "store_changed"
    assert ready.store.read_bytes() == edited.encode()
    assert _backups(ready) == []


@pytest.mark.parametrize("how", ["content", "replaced-same-bytes", "lock-replaced"])
def test_a_change_after_the_backup_is_refused_before_the_rename(
    ready: Host, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    """The identity is checked again when the temporary is already durable."""
    real = env_store.backup_user_store

    def backup_then_change(snapshot: Any, *, held: Any) -> str:
        name = real(snapshot, held=held)
        if how == "content":
            ready.store.write_bytes(b"EDITED=1\n")
        elif how == "replaced-same-bytes":
            other = ready.store.with_name("other")
            other.write_bytes(STORE.encode())
            os.replace(other, ready.store)
        else:
            lock_path(ready.store).unlink()
            lock_path(ready.store).touch(mode=0o600)
        return name

    monkeypatch.setattr(migrate_op, "backup_user_store", backup_then_change)
    out = _migrate(ready, MAPS)
    assert out["ok"] is False and out["written"] is False
    assert out["reason"] == (
        "store_lock_refused" if how == "lock-replaced" else "store_changed"
    )
    assert REF2 not in ready.store.read_text()
    assert _temporaries(ready) == []
    assert (ready.store.parent / out["backup"]).read_bytes() == STORE.encode()


def test_a_busy_lock_is_typed_and_changes_nothing(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_lock, "LOCK_TIMEOUT_SECONDS", 0.2)
    with store_write_lock(ready.store):
        before = _tree(ready.store.parent)
        out = _migrate(ready, MAPS)
        assert out["ok"] is False and out["reason"] == "store_locked"
        assert out["store"] == "unchanged"
        _unchanged(ready, before)


def test_an_existing_backup_is_never_overwritten(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = ready.store.parent / "pmcp.env.backup-taken"
    taken.write_text("precious")
    monkeypatch.setattr(env_store, "_backup_name", lambda _name: taken.name)
    out = _migrate(ready, MAPS)
    assert out["ok"] is False and out["reason"] == "backup_exists"
    assert taken.read_text() == "precious"
    assert ready.store.read_bytes() == STORE.encode()
    # A dangling link at the name is not created through, either.
    taken.unlink()
    taken.symlink_to(ready.home / "elsewhere")
    assert _migrate(ready, MAPS)["reason"] == "backup_exists"
    assert not (ready.home / "elsewhere").exists()


class _Boom(OSError):
    pass


#: Each syscall of the write, in order: backup create, write (fchmod stands
#: for it), fsync, then the store's temporary, its fsync and the rename.
STEPS = ["open-1", "fchmod-1", "fsync-1", "open-2", "fchmod-2", "fsync-2", "replace"]


def _inject(monkeypatch: pytest.MonkeyPatch, step: str, act: Any) -> None:
    """Fail one step of the write, counted from the moment the lock is held."""
    name, _, nth = step.partition("-")
    counts = {"n": 0}
    real = getattr(os, name)

    def patched(*args: Any, **kwargs: Any) -> Any:
        if name == "open" and not (args[1] & os.O_CREAT):
            return real(*args, **kwargs)  # only the files the write creates
        if name == "fsync" and stat.S_ISDIR(os.fstat(args[0]).st_mode):
            return real(*args, **kwargs)
        counts["n"] += 1
        if counts["n"] == int(nth or 1):
            act()
        return real(*args, **kwargs)

    armed = {"done": False}
    real_check = migrate_op.require_unchanged

    def arm(snapshot: Any) -> None:
        real_check(snapshot)
        if not armed["done"]:
            armed["done"] = True
            monkeypatch.setattr(os, name, patched)

    monkeypatch.setattr(migrate_op, "require_unchanged", arm)


@pytest.mark.parametrize("step", STEPS)
def test_a_failure_at_any_step_leaves_the_old_store(
    ready: Host, monkeypatch: pytest.MonkeyPatch, step: str
) -> None:
    import errno

    def boom() -> None:
        raise OSError(errno.ENOSPC, f"no space for {PLAIN}")

    _inject(monkeypatch, step, boom)
    out = _migrate(ready, MAPS)
    monkeypatch.undo()
    in_backup = step.endswith("-1")
    assert out["ok"] is False, out
    assert out["reason"] == ("backup_failed" if in_backup else "write_failed")
    assert out["store"] == "unchanged" and out["written"] is False
    assert ready.store.read_bytes() == STORE.encode()
    assert _temporaries(ready) == []
    assert len(_backups(ready)) == (0 if in_backup else 1)
    if not in_backup:
        assert _backups(ready)[0].read_bytes() == STORE.encode()
        assert out["backup"] == _backups(ready)[0].name
    _value_free(json.dumps(out))


#: Runs one real write in a child and dies at a step with no cleanup at all.
CRASH = textwrap.dedent(
    """
    import os, stat, sys
    from pmcp import env_store
    from pmcp.env_store import (backup_user_store, replace_store_values,
        rewrite_user_store, scope_write_lock, user_store_snapshot)
    step, name, reference = sys.argv[1:4]
    snapshot = user_store_snapshot()
    data = replace_store_values(snapshot.data, {name: reference})
    syscall, _, nth = step.partition("-")
    count = 0
    real = getattr(os, syscall)
    def patched(*args, **kwargs):
        global count
        if syscall == "open" and not (args[1] & os.O_CREAT):
            return real(*args, **kwargs)
        if syscall == "fsync" and stat.S_ISDIR(os.fstat(args[0]).st_mode):
            return real(*args, **kwargs)
        count += 1
        if count == int(nth or 1):
            if step == "replace-after":
                real(*args, **kwargs)
            os._exit(77)
        return real(*args, **kwargs)
    with scope_write_lock("user", snapshot.path) as lock:
        if step == "replace-after":
            nth = "1"
        setattr(os, syscall, patched)
        backup_user_store(snapshot, held=lock)
        rewrite_user_store(snapshot, data, held=lock)
    """
)


@pytest.mark.parametrize("step", ["fsync-1", "open-2", "replace", "replace-after"])
def test_a_crash_leaves_one_complete_store_and_a_free_lock(
    ready: Host, step: str
) -> None:
    result = subprocess.run(
        [sys.executable, "-c", CRASH, step, "EXA_API_KEY", REF2],
        env={**os.environ, "HOME": str(ready.home)},
        cwd=ready.root,
        timeout=120,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 77, result.stderr
    old = STORE.encode()
    new = old.replace(f'"{PLAIN2}"'.encode(), f'"{REF2}"'.encode())
    assert ready.store.read_bytes() == (new if step == "replace-after" else old)
    if step != "fsync-1":
        assert [p.read_bytes() for p in _backups(ready)] == [old]
    with store_write_lock(ready.store, timeout=30):
        pass


def test_a_precommit_that_raises_leaves_the_destination(tmp_path: Path) -> None:
    target = tmp_path / "f"
    target.write_bytes(b"old")

    def refuse(_directory: int | str, _name: str) -> None:
        raise _Boom("no")

    for dir_fd in (True, False):
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                atomic_write,
                "_DIR_FD_SUPPORTED",
                dir_fd and atomic_write._DIR_FD_SUPPORTED,
            )
            for confine in (None, tmp_path):
                with pytest.raises(_Boom):
                    atomic_write.atomic_write(
                        target, b"new", confine_to=confine, precommit=refuse
                    )
    assert target.read_bytes() == b"old"
    assert [p.name for p in tmp_path.iterdir()] == ["f"]


# --- the byte-level rewrite -------------------------------------------------------


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("K=v\n", "K=op://a/b/c\n"),
        ("K=v", "K=op://a/b/c"),
        ("K=v\r\nL=x\r\n", "K=op://a/b/c\r\nL=x\r\n"),
        ("K='v'\n", "K='op://a/b/c'\n"),
        ('K="a\\"b"  # c\n', 'K="op://a/b/c"  # c\n'),
        ('K="two\nlines"\nL=1\n', 'K="op://a/b/c"\nL=1\n'),
        ("K=v # c\n", "K=op://a/b/c # c\n"),
        ("K=a b c   \n", "K=op://a/b/c   \n"),
        ("K=v#not-a-comment\n", "K=op://a/b/c\n"),
        ("K=\nL=1\n", "K=op://a/b/c\nL=1\n"),
        ("\n\n  export  K = v\n# K=v\n", "\n\n  export  K = op://a/b/c\n# K=v\n"),
        ("'K'=v\n", "'K'=op://a/b/c\n"),
        ("KK=v\nK=v\nK_=v\n", "KK=v\nK=op://a/b/c\nK_=v\n"),
        ("bad line\nK=v\n=oops\n", "bad line\nK=op://a/b/c\n=oops\n"),
        ("L=é # ü\nK=v\n", "L=é # ü\nK=op://a/b/c\n"),
    ],
)
def test_only_the_value_changes(before: str, after: str) -> None:
    new = env_store.replace_store_values(before.encode(), {"K": "op://a/b/c"})
    assert new == after.encode()


def test_a_reference_with_spaces_is_quoted() -> None:
    new = env_store.replace_store_values(b"K=v # c\n", {"K": "op://My Vault/i/f"})
    assert new == b'K="op://My Vault/i/f" # c\n'


@pytest.mark.parametrize(
    ("data", "reason"),
    [
        (b"", "absent_from_store"),
        (b"K\n", "absent_from_store"),
        (b"K=1\nK=2\n", "duplicate_in_store"),
        (b"K=1\nK\n", "absent_from_store"),
    ],
)
def test_the_rewrite_refuses(data: bytes, reason: str) -> None:
    with pytest.raises(env_store.StoreRewriteError) as refused:
        env_store.replace_store_values(data, {"K": "op://a/b/c"})
    assert refused.value.reason == reason


# --- the command line, against a real (fake) gateway over HTTP ------------------------


@pytest.fixture
def gateway(monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, Any]]:
    state: dict[str, Any] = {
        "payload": _health(),
        "status": 200,
        "paths": [],
        "headers": [],
    }

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            state["paths"].append(self.path)
            state["headers"].append(dict(self.headers))
            body = json.dumps(state["payload"]).encode()
            self.send_response(state["status"])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv(
        "PMCP_GATEWAY_URL", f"http://127.0.0.1:{server.server_address[1]}/mcp"
    )
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(30)


def _cli(monkeypatch: pytest.MonkeyPatch, *argv: str) -> int:
    monkeypatch.setattr(sys, "argv", ["pmcp", *argv])
    try:
        asyncio.run(cli.async_main(cli.parse_args()))
    except SystemExit as exited:
        return int(exited.code or 0)
    return 0


def test_the_command_end_to_end(
    host: Host,  # noqa: F811
    gateway: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    host.write_token()
    host.store.write_bytes(STORE.encode())
    host.op.table({REF: {"stdout": PLAIN}, REF2: {"stdout": PLAIN2}})
    _start(host)
    argv = ["secrets", "migrate-op", "--map", MAPS[0], "--map", MAPS[1]]
    gateway["payload"] = _health(capable=False)
    assert _cli(monkeypatch, *argv, "--backup") == 1
    out = json.loads(capsys.readouterr().out)
    assert out["reason"] == "gateway_not_capable"
    assert host.store.read_bytes() == STORE.encode()
    gateway["payload"] = _health()
    assert _cli(monkeypatch, *argv, "--check") == 0
    capsys.readouterr()
    assert host.store.read_bytes() == STORE.encode()
    assert _cli(monkeypatch, *argv, "--backup") == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["written"] is True
    _value_free(captured.out + captured.err)
    assert host.store.read_bytes() == MIGRATED.encode()
    assert set(gateway["paths"]) == {"/health"}
    assert not any("authorization" in str(h).lower() for h in gateway["headers"])


# --- which gateway answered (Consiliency/pmcp#501) ----------------------------------

#: Every part of a gateway URL that can carry a credential.
_URL_SECRETS = ("userpart", "passpart", "pathpart", "querypart", "fragpart")


def _credentialed_gateway(monkeypatch: pytest.MonkeyPatch) -> str:
    """Put a credential in every part of the gateway URL that can hold one;
    the URL pmcp asks, which holds none."""
    base = os.environ["PMCP_GATEWAY_URL"].removesuffix("/mcp")
    netloc = base.removeprefix("http://")
    monkeypatch.setenv(
        "PMCP_GATEWAY_URL",
        f"http://userpart:passpart@{netloc}/pathpart?token=querypart#fragpart",
    )
    return f"{base}/health"


def _names_only(out: dict[str, Any], url: str) -> None:
    text = json.dumps(out)
    assert out["gateway_url"] == url
    assert not [part for part in _URL_SECRETS if part in text], text
    if not out["ok"]:
        assert url in out["error"], out


def _set(h: Host, scope: str = "user", value: str = REF) -> dict[str, Any]:
    args = argparse.Namespace(key=NAMESPACED, value=value, scope=scope, project=h.root)
    return _run(secrets.run_secrets_set(args))


@pytest.mark.parametrize("command", ["set", "migrate-op"])
@pytest.mark.parametrize(
    ("report", "refused"),
    [
        ({}, False),
        ({"capable": False}, True),
        ({"shadowed_names": None}, True),
        ({"shadowed_names": [NAMESPACED]}, True),
    ],
)
def test_a_result_and_a_refusal_name_the_gateway_that_was_asked(
    ready: Host,
    gateway: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    report: dict[str, Any],
    refused: bool,
) -> None:
    monkeypatch.setattr(secrets, "fetch_gateway_health", _FETCH_GATEWAY_HEALTH)
    url = _credentialed_gateway(monkeypatch)
    gateway["payload"] = _health(**report)
    out = _set(ready) if command == "set" else _migrate(ready, MAPS)
    assert out["ok"] is not refused, out
    _names_only(out, url)
    # The gateway is not authenticated, so it is sent no credential -- also
    # not the URL's own userinfo, which httpx would send as Basic auth.
    assert set(gateway["paths"]) == {"/health"}
    assert not any("authorization" in str(h).lower() for h in gateway["headers"])


def test_migrate_op_names_the_gateway_in_its_own_refusals(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PMCP_GATEWAY_URL", "http://userpart:passpart@h.invalid:1/mcp")
    url = "http://h.invalid:1/health"
    for names in (None, ["EXA_API_KEY"]):
        _patch_health(monkeypatch, _health(remote_header_names=names))
        _names_only(_migrate(ready, MAPS), url)

    async def never(timeout_s: float = 5.0) -> Any:
        await asyncio.Event().wait()

    monkeypatch.setattr(secrets, "fetch_gateway_health", never)
    monkeypatch.setattr(migrate_op, "GATEWAY_DEADLINE_SECONDS", 0.01)
    out = _migrate(ready, MAPS)
    assert out["reason"] == "gateway_unreachable"
    _names_only(out, url)


@pytest.mark.parametrize(
    "configured",
    [
        "",
        "userpart:passpart@h.invalid/mcp",
        "http://userpart:pass/part@h.invalid/mcp",
        "http://[passpart/mcp",
        "ftp://userpart:passpart@h.invalid/mcp",
        "http:///passpart",
        # An unescaped "/", "#" or "?" in a login: what a parser takes for the
        # host and port is part of the credential.
        "http://ghp_tok/en@realhost:3344/mcp",
        "http://user:12#34@realhost:3344/mcp",
        "http://userpart:12?passpart@h.invalid/mcp",
        # The "@" before the host is encoded.
        "http://userpart%3Apasspart%40h.invalid/mcp",
        # No login: the "@" is in the query, and the hint says how to write it.
        "http://h.invalid/mcp?user=a@b.c",
    ],
)
@pytest.mark.parametrize("variable", ["PMCP_GATEWAY_URL", "PMCP_STATUS_SSE_URL"])
def test_a_gateway_url_that_cannot_be_asked_is_never_quoted_or_asked(
    ready: Host, monkeypatch: pytest.MonkeyPatch, variable: str, configured: str
) -> None:
    import httpx

    sent: list[str] = []

    async def send(_client: Any, request: Any, **_kwargs: Any) -> Any:
        sent.append(str(request.url))
        raise httpx.ConnectError("no")

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    monkeypatch.setattr(secrets, "fetch_gateway_health", _FETCH_GATEWAY_HEALTH)
    monkeypatch.delenv("PMCP_GATEWAY_URL", raising=False)
    monkeypatch.setenv(variable, configured)
    quotable = ("userpart", "pass", "h.invalid", "ghp_tok", "realhost", "user:12")
    for out in (_set(ready), _migrate(ready, MAPS)):
        assert out["ok"] is False and out["gateway_url"] is None, out
        assert f"{variable} is not a usable http(s) URL" in out["error"]
        assert "percent-encoded" in out["error"]
        text = json.dumps(out)
        assert not [part for part in quotable if part in text], text
    ok, detail, status = _run(cli._probe_http_health(1.0))  # `pmcp doctor`
    assert (ok, status) == (False, None) and variable in detail
    assert not [part for part in quotable if part in detail], detail
    assert "after the host, `@` must be written `%40`" in detail
    # Nothing was asked, so doctor must not say that nothing answered.
    text = _text(collect_gateway_secret_refs(None))
    assert "nothing answered" not in text and "no gateway was asked" in text
    assert not [part for part in quotable if part in text], text
    assert sent == []


@pytest.mark.parametrize(
    "configured",
    ["http://gateway:3344/mcp?user=a%40b.c", "http://gateway:3344/t/a%40b.c/mcp"],
)
def test_an_encoded_at_after_the_host_is_an_ordinary_url(
    ready: Host, monkeypatch: pytest.MonkeyPatch, configured: str
) -> None:
    import httpx

    sent: list[str] = []

    async def send(_client: Any, request: Any, **_kwargs: Any) -> Any:
        sent.append(str(request.url))
        raise httpx.ConnectError("no")

    monkeypatch.setenv("PMCP_GATEWAY_URL", configured)
    url = "http://gateway:3344/health"
    for out in (_migrate(ready, MAPS), _set(ready)):
        assert out["ok"] is True and out["gateway_url"] == url, out
    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    _run(cli._probe_http_health(1.0))  # `pmcp doctor`
    assert sent == [url]


def _real_doctor(h: Host, monkeypatch: pytest.MonkeyPatch) -> None:
    """`pmcp doctor` with its own two questions to /health."""
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    try:
        _run(
            cli.run_doctor(
                argparse.Namespace(
                    command="doctor",
                    project=h.root,
                    timeout=3.0,
                    log_level="warn",
                    config=None,
                )
            )
        )
    except SystemExit:
        pass


@pytest.mark.parametrize("status", [401, 403, 407, 302, 200])
def test_a_proxy_that_wants_a_login_is_named_and_sent_none(
    ready: Host,
    gateway: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    status: int,
) -> None:
    """A login in the gateway URL is not sent, so a proxy that wants it
    refuses: the diagnosis is that, not the gateway's version or token."""
    monkeypatch.setattr(secrets, "fetch_gateway_health", _FETCH_GATEWAY_HEALTH)
    url = _credentialed_gateway(monkeypatch)
    gateway["status"] = status
    gateway["payload"] = "please log in"
    for out in (_set(ready), _migrate(ready, MAPS)):
        assert out.get("reason", "gateway_not_capable") == "gateway_not_capable"
        _names_only(out, url)
        assert f"HTTP {status}" in out["error"]
        assert secrets.PROXY_LOGIN in out["error"]
        assert "service-account" not in out["error"]
    capsys.readouterr()
    _real_doctor(ready, monkeypatch)
    text = capsys.readouterr().out
    (line,) = [x for x in text.splitlines() if "gave no secret_refs report" in x]
    assert secrets.PROXY_LOGIN in line and "nothing answered" not in line
    if status in (401, 403, 407):
        (line,) = [x for x in text.splitlines() if "requires authentication" in x]
        assert secrets.PROXY_LOGIN in line and "PMCP_AUTH_TOKEN" not in line
    assert not [part for part in _URL_SECRETS if part in text], text
    assert not any("authorization" in str(h).lower() for h in gateway["headers"])


def test_a_refused_connection_says_that_nothing_answered(
    ready: Host, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import socket

    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
    monkeypatch.setattr(secrets, "fetch_gateway_health", _FETCH_GATEWAY_HEALTH)
    monkeypatch.setenv("PMCP_GATEWAY_URL", f"http://127.0.0.1:{port}/mcp")
    for out in (_set(ready), _migrate(ready, MAPS)):
        assert f"nothing answered at http://127.0.0.1:{port}/health" in out["error"]
        assert "service-account" not in out["error"]
    _real_doctor(ready, monkeypatch)
    assert "report (nothing answered there)" in capsys.readouterr().out


def test_a_command_that_asked_no_gateway_names_none(ready: Host) -> None:
    for out in (
        _set(ready, value="a-plain-value"),
        _set(ready, scope="project"),
        _migrate(ready, ["OP_CONNECT_TOKEN=" + REF]),
    ):
        assert "gateway_url" not in out, out


# --- doctor -------------------------------------------------------------------------


def _text(checks: list[tuple[str, str, str]]) -> str:
    return "\n".join(f"{c} {level} {message}" for c, level, message in checks)


def test_doctor_reports_refused_references_as_refused_not_ok(ready: Host) -> None:
    ready.store.write_text(f"{NAMESPACED}=op://v/i\n")
    _forget_names()
    (ready.root / ".env.pmcp").write_text(f"EXA_API_KEY={REF}\n")
    env_store.reset_startup_load()
    _start(ready)
    lines = [line for line in _text(collect_credential_sources(ready.root)).split("\n")]
    (grammar,) = [line for line in lines if NAMESPACED in line]
    (untrusted,) = [line for line in lines if "EXA_API_KEY" in line]
    assert grammar.startswith("credential-source fail ")
    assert "refused (credential_unavailable: reference_unsupported)" in grammar
    assert untrusted.startswith("credential-source fail ")
    assert (
        "refused there (credential_unavailable: reference_not_allowed_here)"
        in untrusted
    )
    assert "id-based" not in untrusted and "name-based" not in untrusted


def test_doctor_lists_source_and_class_per_server(ready: Host) -> None:
    text = _text(collect_credential_sources(ready.root))
    assert f"server 'brightdata': {NAMESPACED} from user store: a plain value." in text
    ready.store.write_text(f"{NAMESPACED}={REF2}\n")
    text = _text(collect_credential_sources(ready.root))
    assert "from user store: an op:// reference (id-based)." in text
    ready.store.write_text(f"{NAMESPACED}={REF}\n")
    text = _text(collect_credential_sources(ready.root))
    assert "name-based" in text
    ready.store.write_text(f"{NAMESPACED}=op://v/i\n")
    text = _text(collect_credential_sources(ready.root))
    assert "reference_unsupported" in text
    ready.store.write_bytes(b"A=\xff\n")
    assert "credential_unavailable (store_unreadable)" in _text(
        collect_credential_sources(ready.root)
    )
    _value_free(text)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        (None, "gave no secret_refs report"),
        ({"gateway_diagnostics": []}, "gave no secret_refs report"),
        (
            _health(token_source="credstore"),
            "reports secret_refs (token usable, source credstore)",
        ),
        (
            _health(capable=False, token_state="token_invalid", token_source=None),
            "does not report secret_refs",
        ),
        (_health(store_names_from_environment=2), "2 user-store name(s)"),
        (_health(token_state="\x1b[31mhostile", token_source=["x"]), "token unknown"),
    ],
)
def test_doctor_reports_the_gateways_capability_by_enum_only(
    payload: Any, expected: str
) -> None:
    text = _text(collect_gateway_secret_refs(payload))
    assert expected in text
    assert "hostile" not in text


def test_doctor_resolve_is_typed_value_free_and_capped(ready: Host) -> None:
    ready.store.write_text(
        f"{NAMESPACED}={REF}\nEXA_API_KEY={REF2}\nBRAVE_API_KEY={REF}\n"
        "TAVILY_API_KEY=op://v/i/third\nFIRECRAWL_API_KEY=op://v/i/fourth\n"
    )
    ready.op.table(
        {
            REF: {"stdout": PLAIN, "sleep": 0.2},
            REF2: {"exit": 1, "stderr": "not found"},
            "*": {"stdout": PLAIN2, "sleep": 0.2},
        }
    )
    checks = _run(collect_resolution_diagnostics(ready.root))
    text = _text(checks)
    assert "ok server 'brightdata': API_TOKEN: reference" in text
    assert "credential_unavailable: not_found" in text
    _value_free(text)
    calls = ready.op.calls()
    # Each distinct reference once, never more than two at a time.
    assert len(calls) == len({call["argv"][-1] for call in calls})
    for call in calls:
        overlapping = [
            c for c in calls if c["start"] <= call["start"] and c["end"] > call["start"]
        ]
        assert len(overlapping) <= secret_refs.MAX_CONCURRENT_OP


def test_doctor_resolve_without_a_token_calls_no_op(ready: Host) -> None:
    ready.store.write_text(f"{NAMESPACED}={REF}\n")
    (ready.home / ".config" / "credstore" / secret_refs.TOKEN_FILE_NAME).unlink()
    text = _text(_run(collect_resolution_diagnostics(ready.root)))
    assert "op_not_configured" in text and ready.op.calls() == []


def test_doctor_resolve_never_looks_up_a_refused_reference(ready: Host) -> None:
    ready.store.unlink()
    (ready.root / ".env.pmcp").write_text(f"EXA_API_KEY={REF}\n")
    env_store.reset_startup_load()
    _start(ready)
    text = _text(_run(collect_resolution_diagnostics(ready.root)))
    assert "No op:// reference" in text and ready.op.calls() == []


def test_doctor_resolves_an_opted_in_own_env(ready: Host) -> None:
    ready.store.unlink()
    entry = {"command": "true", "env": {"MY_KEY": REF}}
    (ready.home / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "opted": {**entry, "resolve_secret_refs": True},
                    "verbatim": {**entry, "env": {"MY_KEY": REF2}},
                }
            }
        )
    )
    text = _text(_run(collect_resolution_diagnostics(ready.root)))
    assert "opted: MY_KEY" in text and "verbatim" not in text
    assert [call["argv"][-1] for call in ready.op.calls()] == [REF]


def _doctor(h: Host, monkeypatch: pytest.MonkeyPatch, **extra: Any) -> None:
    async def probe(_timeout: float) -> tuple[bool, str, int]:
        return True, "reachable", 200

    async def health(_timeout: float = 5.0) -> dict[str, Any]:
        return _health(token_source="credstore")

    monkeypatch.setattr(cli, "_probe_http_health", probe)
    monkeypatch.setattr(cli, "fetch_gateway_health", health)
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    try:
        _run(
            cli.run_doctor(
                argparse.Namespace(
                    command="doctor",
                    project=h.root,
                    timeout=3.0,
                    log_level="warn",
                    config=None,
                    **extra,
                )
            )
        )
    except SystemExit:
        pass


def test_plain_doctor_makes_no_op_call_and_resolve_does(
    ready: Host,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ready.store.write_text(f"{NAMESPACED}={REF}\n")
    spawned: list[object] = []
    real = secret_refs.run_op_read

    async def spy(*args: Any) -> str:
        spawned.append(args)
        return await real(*args)

    monkeypatch.setattr(secret_refs, "run_op_read", spy)
    _doctor(ready, monkeypatch)
    text = capsys.readouterr().out
    assert spawned == [] and ready.op.calls() == []
    assert "[OK] resolve" not in text
    assert "Gateway: reports secret_refs" in text and "credential-source" in text
    _doctor(ready, monkeypatch, resolve=True)
    text = capsys.readouterr().out
    assert len(ready.op.calls()) == 1
    assert re.search(
        r"\[OK\] resolve: server 'brightdata': API_TOKEN: reference \w+ resolved", text
    )
    _value_free(text)


def test_doctor_reports_refused_remote_references(ready: Host) -> None:
    ready.store.write_text(f"EXA_API_KEY={REF}\n")
    config = {
        "mcpServers": {
            "lookup": {
                "type": "http",
                "url": "https://example.invalid/mcp",
                "headers": {"Authorization": "Bearer ${EXA_API_KEY}"},
            },
            "literal": {
                "type": "http",
                "url": "https://example.invalid/mcp",
                "headers": {"Authorization": f"Bearer {REF}"},
            },
        }
    }
    text = _text(collect_remote_header_diagnostics(config, ready.root))
    assert "lookup: header 'Authorization' uses EXA_API_KEY, which is refused" in text
    assert "literal: header 'Authorization' holds an op:// reference" in text
    assert "missing_auth" not in text
    _value_free(text)


def test_doctor_notes_an_own_env_value_that_could_not_opt_in(ready: Host) -> None:
    (ready.home / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "srv": {
                        "command": "true",
                        "env": {"A": "op://v/i", "B": REF},
                    }
                }
            }
        )
    )
    checks = [m for _c, _l, m in collect_credential_diagnostics(ready.root)]
    (bad,) = [m for m in checks if "env A is" in m]
    (good,) = [m for m in checks if "env B is" in m]
    assert "reference_unsupported" in bad and "reference_unsupported" not in good


# --- the gateway's own report of its remote header names (#510 r1, Y2) ----------------


def _remote(name: str, variable: str) -> Any:
    from pmcp.types import RemoteMcpServerConfig, ResolvedServerConfig

    return ResolvedServerConfig(
        name=name,
        source="custom",
        config=RemoteMcpServerConfig(
            type="http",
            url="https://example.invalid/mcp",
            headers={"Authorization": f"Bearer ${{{variable}}}"},
        ),
    )


def _gateway_tools(h: Host) -> tuple[Any, Any]:
    from pmcp.client.manager import ClientManager
    from pmcp.policy.policy import PolicyManager
    from pmcp.tools.handlers import GatewayTools

    manager = ClientManager(project_root=h.root)
    tools = GatewayTools(
        client_manager=manager, policy_manager=PolicyManager(), project_root=h.root
    )
    return manager, tools


def _server(variable: str, name: str = "m") -> Any:
    from pmcp.manifest.loader import ServerConfig

    return ServerConfig(
        name=name,
        description="d",
        keywords=[],
        install={},
        command="",
        args=[],
        transport="streamable-http",
        url="https://example.invalid/mcp",
        headers={"Authorization": f"Bearer ${{{variable}}}"},
    )


def _fake_manifest(*servers: Any, incomplete: bool = False) -> Any:
    from pmcp.manifest.loader import Manifest

    return Manifest(
        version="1",
        cli_alternatives={},
        servers={server.name: server for server in servers},
        discovery_queue_path="",
        incomplete=incomplete,
    )


def test_the_report_follows_the_live_configs(ready: Host) -> None:
    from unittest.mock import MagicMock

    manager, tools = _gateway_tools(ready)
    assert tools.remote_header_names() == []
    tools.note_configs([_remote("skipped", "SKIPPED_TOKEN")])
    manager.register_lazy_configs([_remote("lazy", "LAZY_TOKEN")])
    manager.publish_config(_remote("published", "PUBLISHED_TOKEN"))
    manager._clients["running"] = MagicMock(config=_remote("running", "RUNNING_TOKEN"))
    tools._discovered_server_configs["found"] = _server("FOUND_TOKEN")
    live = ["FOUND_TOKEN", "LAZY_TOKEN", "PUBLISHED_TOKEN", "RUNNING_TOKEN"]
    assert tools.remote_header_names() == [*live, "SKIPPED_TOKEN"]
    # A new generation forgets what no load finds any more -- never what the
    # manager still holds.
    tools.begin_config_generation()
    assert tools.remote_header_names() == live


def test_every_config_load_updates_the_report(ready: Host) -> None:
    """An entry added after startup counts from the first call that loads it,
    and the set never shrinks within a generation."""
    _manager, tools = _gateway_tools(ready)
    (ready.home / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "added": {
                        "type": "http",
                        "url": "https://example.invalid/mcp",
                        "headers": {"X": "${ADDED_TOKEN}"},
                    }
                }
            }
        )
    )
    assert tools.remote_header_names() == []
    tools._load_configured_servers()
    assert tools.remote_header_names() == ["ADDED_TOKEN"]
    (ready.home / ".mcp.json").unlink()
    tools._load_all_configured_servers()
    assert tools.remote_header_names() == ["ADDED_TOKEN"]
    tools.begin_config_generation()
    tools._load_all_configured_servers()
    assert tools.remote_header_names() == []


def _drive(tools: Any, entry: str) -> None:
    """One call of a tool that can publish a server; its own outcome is not
    the point (the fake manifest's server cannot be reached)."""
    call = {
        "provision": lambda: tools.provision({"server_name": "m"}),
        "connect": lambda: tools.connect_server({"server_name": "m"}),
        "restart": lambda: tools.restart_server({"server_name": "m"}),
        "update": lambda: tools.update_server({"server_name": "m"}),
        "refresh": lambda: tools.refresh({}),
        "config_status": lambda: tools.config_status(),
        "catalog": lambda: tools.catalog_search(
            {"query": "m", "include_offline": True}
        ),
    }[entry]
    try:
        _run(call())
    except Exception:  # noqa: BLE001
        pass


@pytest.mark.parametrize(
    "entry",
    [
        "provision",
        "connect",
        "restart",
        "update",
        "refresh",
        "config_status",
        "catalog",
    ],
)
def test_every_tool_that_reads_the_manifest_updates_the_report(
    ready: Host, monkeypatch: pytest.MonkeyPatch, entry: str
) -> None:
    from pmcp.tools import handlers

    _manager, tools = _gateway_tools(ready)
    monkeypatch.setattr(
        handlers, "load_manifest", lambda **_: _fake_manifest(_server("OVER_TOKEN"))
    )
    _drive(tools, entry)
    assert tools.remote_header_names() == ["OVER_TOKEN"]
    # The manifest entry goes away (an overlay edited): still listed, as a
    # disconnected provisioned server must be, until the next generation.
    monkeypatch.setattr(handlers, "load_manifest", lambda **_: _fake_manifest())
    tools._read_manifest()
    assert tools.remote_header_names() == ["OVER_TOKEN"]


def test_a_provisioned_server_stays_listed_after_its_disconnect(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pmcp.config.loader import manifest_server_to_config
    from pmcp.tools import handlers

    manager, tools = _gateway_tools(ready)
    server = _server("PROV_TOKEN")
    monkeypatch.setattr(handlers, "load_manifest", lambda **_: _fake_manifest(server))
    tools._read_manifest()
    manager.publish_config(manifest_server_to_config(server, ready.root))
    _run(manager.disconnect_server("m"))
    assert tools.remote_header_names() == ["PROV_TOKEN"]
    # Also in a generation whose manifest no longer has it.
    monkeypatch.setattr(handlers, "load_manifest", lambda **_: _fake_manifest())
    _run(tools.refresh({}))
    assert tools.remote_header_names() == ["PROV_TOKEN"]


def test_the_tools_read_configs_and_the_manifest_only_through_the_noting_reads() -> (
    None
):
    import ast
    import inspect

    from pmcp.tools import handlers

    tree = ast.parse(inspect.getsource(handlers.GatewayTools))
    readers = {
        fn.name
        for fn in ast.walk(tree)
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(node, ast.Call)
            and getattr(node.func, "id", "")
            in ("load_configs", "load_manifest", "_manifest_for")
            for node in ast.walk(fn)
        )
    }
    assert readers == {"_read_configs", "_read_manifest"}


@pytest.mark.parametrize("what", ["manifest-raises", "manifest-incomplete", "config"])
def test_a_failed_load_omits_the_field_with_one_warning(
    ready: Host,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    what: str,
) -> None:
    from pmcp.tools import handlers

    manager, tools = _gateway_tools(ready)
    manager.register_lazy_configs([_remote("lazy", "LAZY_TOKEN")])

    def broken(**_kwargs: Any) -> Any:
        if what == "manifest-raises":
            raise ValueError(f"overlay text {PLAIN}")
        return _fake_manifest(incomplete=True)

    if what == "config":
        (ready.home / ".mcp.json").write_text("{not json")
        # Not the shipped manifest: its remote entries' names would stay listed.
        monkeypatch.setattr(handlers, "load_manifest", lambda **_: _fake_manifest())
    else:
        monkeypatch.setattr(handlers, "load_manifest", broken)
    _run(tools.refresh({}))
    assert tools.remote_header_names() is None
    for _ in range(3):
        report = secret_refs.secret_refs_health(
            include_names=True, remote_header_names=tools.remote_header_names
        )
        assert "remote_header_names" not in report and "shadowed_names" in report
    if what == "config":
        _run(tools.refresh({}))  # the same failure again
    warnings = [r for r in caplog.records if "migrate-op" in r.getMessage()]
    assert len(warnings) == 1
    _value_free(caplog.text)
    # Repaired, the next generation reports again.
    (ready.home / ".mcp.json").unlink(missing_ok=True)
    monkeypatch.setattr(handlers, "load_manifest", lambda **_: _fake_manifest())
    _run(tools.refresh({}))
    assert tools.remote_header_names() == ["LAZY_TOKEN"]


def test_an_entry_that_cannot_be_judged_makes_the_names_unknown(ready: Host) -> None:
    from types import SimpleNamespace

    _manager, tools = _gateway_tools(ready)
    broken: Any = SimpleNamespace()  # no servers at all
    tools.note_manifest(broken)
    assert tools.remote_header_names() is None
    tools.note_manifest(_fake_manifest(_server("OK_TOKEN")))
    assert tools.remote_header_names() == ["OK_TOKEN"]
    tools.note_configs([broken])
    assert tools.remote_header_names() is None


def test_startup_collects_the_names_or_says_it_cannot(
    ready: Host, monkeypatch: pytest.MonkeyPatch
) -> None:
    """GatewayServer.initialize: the configured entries and the manifest."""
    import ast
    import inspect

    from pmcp.server import GatewayServer

    called = [
        node.func.attr
        for node in ast.walk(
            ast.parse(inspect.getsource(GatewayServer.initialize).lstrip())
        )
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
    ]
    for name in (
        "begin_config_generation",
        "note_configs",
        "note_manifest",
        "note_load_failed",
    ):
        assert called.count(name) == 1, name


def test_an_unparsable_overlay_marks_the_manifest_incomplete(ready: Host) -> None:
    from pmcp.manifest.loader import load_manifest

    assert load_manifest().incomplete is False
    overlay = ready.home / ".pmcp" / "manifest.yaml"
    overlay.parent.mkdir()
    overlay.write_text("servers: [unclosed")
    assert load_manifest().incomplete is True
    out = _migrate(ready, MAPS)
    assert out["reason"] == "manifest_unreadable" and ready.op.calls() == []


@pytest.mark.parametrize("auth", [False, True])
def test_health_lists_remote_names_only_while_names_are_visible(
    ready: Host, auth: bool
) -> None:
    from unittest.mock import MagicMock

    from starlette.testclient import TestClient

    from pmcp.transport.http import create_http_app

    names = ["FIRST_TOKEN"]
    app = create_http_app(
        MagicMock(),
        auth_token="x" * 32 if auth else None,
        remote_header_names=lambda: list(names),
    )
    with TestClient(app, base_url="http://127.0.0.1") as client:

        def report() -> dict[str, Any]:
            return client.get("/health").json()["gateway_diagnostics"]["secret_refs"]

        if auth:
            assert "remote_header_names" not in report()
            return
        assert report()["remote_header_names"] == ["FIRST_TOKEN"]
        names.append("SECOND_TOKEN")  # per request
        assert report()["remote_header_names"] == ["FIRST_TOKEN", "SECOND_TOKEN"]


def test_a_gateway_that_cannot_say_omits_the_field(
    caplog: pytest.LogCaptureFixture,
) -> None:
    def broken() -> list[str]:
        raise RuntimeError("no")

    for names in (broken, lambda: None, None):
        report = secret_refs.secret_refs_health(
            include_names=True, remote_header_names=names
        )
        assert "remote_header_names" not in report
    assert caplog.records == []  # per request: never a log line


@pytest.mark.parametrize("last", [False, True])
def test_a_trickling_gateway_is_bounded_in_total(
    ready: Host, monkeypatch: pytest.MonkeyPatch, last: bool
) -> None:
    """Each byte arrives within every per-read timeout; the whole never does."""
    import socket

    stop = threading.Event()
    answered: list[int] = []
    listener = socket.create_server(("127.0.0.1", 0))
    listener.settimeout(0.1)

    def serve() -> None:
        while not stop.is_set():
            try:
                conn, _peer = listener.accept()
            except OSError:
                continue
            with conn:
                conn.recv(65536)
                if last and not answered:
                    answered.append(1)
                    body = json.dumps(_health()).encode()
                    conn.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(body)
                        + body
                    )
                    continue
                try:
                    conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
                    while not stop.wait(0.05):
                        conn.sendall(b" ")
                except OSError:
                    pass

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    # Only the stubbed request is put back: undoing everything would also drop
    # the host fixture's isolation (XDG_CONFIG_HOME).
    monkeypatch.setattr(secrets, "fetch_gateway_health", _FETCH_GATEWAY_HEALTH)
    monkeypatch.setenv(
        "PMCP_GATEWAY_URL", f"http://127.0.0.1:{listener.getsockname()[1]}/mcp"
    )
    monkeypatch.setattr(migrate_op, "GATEWAY_DEADLINE_SECONDS", 1.0)
    try:
        out = _migrate(ready, MAPS)
    finally:
        stop.set()
        thread.join(30)
        listener.close()
    assert out["ok"] is False and out["reason"] == "gateway_unreachable", out
    assert out["written"] is False and _backups(ready) == []
    assert ready.store.read_bytes() == STORE.encode()
    assert len(ready.op.calls()) == (2 if last else 0)
    with store_write_lock(ready.store, timeout=30):  # released
        pass


def test_the_http_gateway_wires_the_report() -> None:
    import ast
    import inspect

    from pmcp import server

    calls = [
        node
        for node in ast.walk(ast.parse(inspect.getsource(server)))
        if isinstance(node, ast.Call)
        and getattr(node.func, "id", "") == "create_http_app"
    ]
    assert len(calls) == 1
    assert "remote_header_names" in {keyword.arg for keyword in calls[0].keywords}


def test_migrate_op_against_a_real_gateways_report(
    host: Host,  # noqa: F811
    gateway: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The gateway's -c config is not passed to the command: its own report
    still refuses the name."""
    host.write_token()
    host.store.write_bytes(STORE.encode())
    host.op.table({REF: {"stdout": PLAIN}, REF2: {"stdout": PLAIN2}})
    _start(host)
    manager, tools = _gateway_tools(host)
    manager.register_lazy_configs([_remote("only-in-dash-c", "EXA_API_KEY")])
    report = secret_refs.secret_refs_health(
        include_names=True, remote_header_names=tools.remote_header_names
    )
    gateway["payload"] = {
        "gateway_diagnostics": {
            "capabilities": ["secret_refs"],
            "secret_refs": {**report, "capable": True},
        }
    }
    argv = ["secrets", "migrate-op", "--map", MAPS[1], "--backup"]
    assert _cli(monkeypatch, *argv) == 1
    assert json.loads(capsys.readouterr().out)["reason"] == (
        "remote_reference_unsupported"
    )
    assert host.store.read_bytes() == STORE.encode()
