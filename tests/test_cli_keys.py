"""Keys on the command line: ``pmcp auth connect --credential`` stores the key
or fails, ``pmcp secrets check`` and ``pmcp config`` read the ``-c`` file and
what an entry says itself, and ``pmcp refresh --check-versions`` refuses a
server it does not know."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest

from pmcp import cli
from pmcp.client.manager import ClientManager
from pmcp.config import loader as config_loader
from pmcp.env_store import read_store
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools

NOTION = {"command": "npx", "args": ["-y", "@notionhq/notion-mcp-server"]}
LINEAR_OAUTH = {
    "command": "npx",
    "args": ["-y", "mcp-remote", "https://mcp.linear.app/sse"],
}
KEYS = ("NOTION_TOKEN", "LINEAR_API_KEY", "MINE_TOKEN", "LOG_LEVEL")


@pytest.fixture
def project(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for key in (*KEYS, "PMCP_MANIFEST_PATH", "PMCP_CONFIG", "PMCP_POLICY"):
        monkeypatch.delenv(key, raising=False)
    config_loader.begin_config_report_cycle()
    root = tmp_path / "project"
    root.mkdir()
    monkeypatch.chdir(root)
    return root


def _user_config(servers: dict[str, Any], **more: Any) -> None:
    (Path(os.environ["HOME"]) / ".mcp.json").write_text(
        json.dumps({"mcpServers": servers, **more})
    )


def _custom_config(tmp_path: Path, servers: dict[str, Any], **more: Any) -> str:
    path = tmp_path / "custom.json"
    path.write_text(json.dumps({"mcpServers": servers, **more}))
    return str(path)


def _run(monkeypatch: pytest.MonkeyPatch, *argv: str) -> None:
    monkeypatch.setattr("sys.argv", ["pmcp", *argv])
    asyncio.run(cli.async_main(cli.parse_args()))


def _check(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], *argv: str
) -> dict[str, Any]:
    _run(monkeypatch, *argv, "secrets", "check")
    return json.loads(capsys.readouterr().out)


# --- pmcp auth connect --------------------------------------------------------


class _Gateway:
    """The running gateway, by the answers of its tools."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, **answers: Any) -> None:
        self.answers = answers
        self.calls: list[tuple[str, dict[str, Any]]] = []
        for name, result in (("connect_all", []), ("disconnect_all", None)):
            monkeypatch.setattr(ClientManager, name, AsyncMock(return_value=result))
        monkeypatch.setattr(ClientManager, "call_tool", self._call)

    async def _call(self, tool_id: str, arguments: dict[str, Any], **_: Any) -> Any:
        name = tool_id.removeprefix("pmcp-gateway::gateway.")
        self.calls.append((name, arguments))
        answer = self.answers[name]
        if callable(answer):
            answer = (await answer(arguments)).model_dump()
        return {"content": [{"type": "text", "text": json.dumps(answer)}]}

    @property
    def called(self) -> list[str]:
        return [name for name, _ in self.calls]


STORED = {"ok": True, "message": "Stored credential for 'srv' in user scope."}
RUNNING = {"ok": True, "status": "already_running", "message": "is already running"}


@pytest.mark.parametrize("as_json", [False, True])
def test_a_new_key_is_stored_for_a_server_that_works(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    as_json: bool,
) -> None:
    gateway = _Gateway(monkeypatch, provision=RUNNING, auth_connect=STORED)
    _run(
        monkeypatch,
        *("auth", "connect", "srv", "--credential", "new-key"),
        *(["--json"] if as_json else []),
    )

    assert gateway.calls[0] == (
        "auth_connect",
        {"server_name": "srv", "credential": "new-key", "scope": "user"},
    )
    out = capsys.readouterr().out
    # The running server still has the old one.
    assert "gateway.restart_server(server_name='srv')" in out
    assert "new-key" not in out
    if as_json:
        assert json.loads(out)["auth"] == STORED
    else:
        assert STORED["message"] in out


def test_no_provision_only_stores(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = _Gateway(monkeypatch, provision=RUNNING, auth_connect=STORED)
    _run(monkeypatch, "auth", "connect", "srv", "--credential", "k", "--no-provision")
    assert gateway.called == ["auth_connect"]


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize(
    "answer",
    [
        {"ok": False, "message": "refused: why"},
        # What the gateway sends for a call its policy or its schema refuses.
        {"error": True, "message": "refused: why"},
        {},
    ],
)
def test_a_key_that_was_not_stored_is_a_failure(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answer: dict[str, Any],
    as_json: bool,
) -> None:
    gateway = _Gateway(monkeypatch, provision=RUNNING, auth_connect=answer)
    with pytest.raises(SystemExit) as exit_info:
        _run(
            monkeypatch,
            *("auth", "connect", "srv", "--credential", "k"),
            *(["--json"] if as_json else []),
        )
    assert exit_info.value.code == 1
    assert gateway.called == ["auth_connect"]
    captured = capsys.readouterr()
    assert "did not confirm that it stored the key" in captured.err
    assert answer.get("message", "") in captured.err
    assert "tored credential" not in captured.out
    if as_json:
        assert json.loads(captured.out) == {"auth": answer, "provision": None}


def test_a_prompted_key_that_was_not_stored_is_a_failure(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _Gateway(
        monkeypatch,
        provision={"ok": False, "needs_api_key": True},
        auth_connect={"ok": False, "message": "no"},
    )
    monkeypatch.setattr("getpass.getpass", lambda _prompt: "typed")
    with pytest.raises(SystemExit) as exit_info:
        _run(monkeypatch, "auth", "connect", "srv")
    assert exit_info.value.code == 1


@pytest.mark.parametrize("empty", ["", "  "])
def test_an_empty_credential_is_refused(
    project: Path, monkeypatch: pytest.MonkeyPatch, empty: str
) -> None:
    """``--credential "$KEY"`` with ``KEY`` unset."""
    gateway = _Gateway(monkeypatch, provision=RUNNING, auth_connect=STORED)
    with pytest.raises(RuntimeError, match="empty"):
        _run(monkeypatch, "auth", "connect", "srv", "--credential", empty)
    assert gateway.called == []


def test_a_url_to_open_is_shown_after_the_key_is_stored(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _Gateway(
        monkeypatch,
        auth_connect=STORED,
        provision={
            "ok": False,
            "auth_state": "elicitation_required",
            "url_elicitations": [
                {"elicitation_id": "e-1", "url": "https://auth.example/consent"}
            ],
        },
    )
    _run(monkeypatch, "auth", "connect", "srv", "--credential", "k")
    out = capsys.readouterr().out
    assert STORED["message"] in out
    assert "https://auth.example/consent" in out and "e-1" in out


def test_a_hosted_entry_with_a_missing_header_variable(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The gateway's own handlers: it knows no variable for the key of an entry
    of the user's own, so the key is refused, or stored where ``--env-var``
    says."""
    _user_config(
        {
            "mine": {
                "type": "http",
                "url": "https://mine.invalid/mcp",
                "headers": {"Authorization": "Bearer ${MINE_TOKEN}"},
            }
        }
    )
    tools = GatewayTools(
        client_manager=ClientManager(project_root=project),
        policy_manager=PolicyManager(),
        project_root=project,
    )
    _Gateway(monkeypatch, provision=tools.provision, auth_connect=tools.auth_connect)
    argv = ["auth", "connect", "mine", "--credential", "k-1", "--no-provision"]

    with pytest.raises(SystemExit) as exit_info:
        _run(monkeypatch, *argv)
    assert exit_info.value.code == 1
    assert "--env-var" in capsys.readouterr().err
    assert read_store("user") == {}

    _run(monkeypatch, *argv, "--env-var", "MINE_TOKEN")
    assert read_store("user") == {"MINE_TOKEN": "k-1"}


# --- pmcp secrets check -------------------------------------------------------


def test_what_an_entry_sets_itself_is_not_missing(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    env = {"NOTION_TOKEN": "own", "LOG_LEVEL": "debug"}
    _user_config({"notion": {**NOTION, "env": env}}, autoStart=["notion"])
    out = _check(monkeypatch, capsys)
    assert out["ok"] is True
    assert out["required_keys"] == out["missing_keys"] == []


@pytest.mark.parametrize(
    "env",
    [
        {},
        {"LOG_LEVEL": "debug"},
        {"NOTION_TOKEN": ""},
        {"NOTION_TOKEN": "${NOTION_TOKEN}"},
        # Never resolved from an entry without ``resolve_secret_refs``.
        {"NOTION_TOKEN": "op://vault/item/field"},
    ],
)
def test_an_entry_without_a_key_of_its_own_still_needs_one(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    env: dict[str, str],
) -> None:
    _user_config({"notion": {**NOTION, "env": env}})
    out = _check(monkeypatch, capsys)
    assert out["ok"] is False
    assert out["missing_keys"] == ["NOTION_TOKEN"]


def test_a_reference_another_command_resolves_is_a_key(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    entry = {
        "command": "op",
        "args": ["run", "--", "npx", *NOTION["args"]],
        "env": {"NOTION_TOKEN": "op://vault/item/field"},
    }
    _user_config({"notion": entry}, autoStart=["notion"])
    assert _check(monkeypatch, capsys)["ok"] is True


def test_a_stored_key_is_still_listed_as_required(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("NOTION_TOKEN", "exported")
    _user_config({"notion": NOTION})
    out = _check(monkeypatch, capsys)
    assert out["ok"] is True
    assert out["required_keys"] == out["available_keys"] == ["NOTION_TOKEN"]


def test_another_program_of_a_catalog_name_needs_no_catalog_key(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _user_config({"linear": LINEAR_OAUTH})
    out = _check(monkeypatch, capsys)
    assert out["ok"] is True
    assert out["required_keys"] == []


def test_one_that_launch_would_skip_still_does(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """The gateway does not auto-start it without the key, so the check may not
    say that all is well; ``disableAutoStart`` ends that."""
    _user_config({"linear": LINEAR_OAUTH}, autoStart=["linear"])
    configs = config_loader.load_configs(project_root=project)
    from pmcp.manifest.loader import load_manifest

    resolution = config_loader.resolve_startup_configs(
        configs,
        manifest_servers=load_manifest().servers,
        enabled_auto_start={"linear"},
        is_auth_available=lambda _key: False,
    )
    assert "linear" in {skipped.name for skipped in resolution.skipped}
    assert _check(monkeypatch, capsys)["missing_keys"] == ["LINEAR_API_KEY"]

    _user_config(
        {"linear": LINEAR_OAUTH}, autoStart=["linear"], disableAutoStart=["linear"]
    )
    assert _check(monkeypatch, capsys)["ok"] is True


def test_secrets_check_reads_the_custom_config(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # `linear` has no entry: the catalog's own, which this file auto-starts.
    path = _custom_config(tmp_path, {"notion": NOTION}, autoStart=["linear"])
    assert _check(monkeypatch, capsys)["required_keys"] == []
    out = _check(monkeypatch, capsys, "-c", path)
    assert out["missing_keys"] == ["LINEAR_API_KEY", "NOTION_TOKEN"]
    assert set(out["required_by_server"]) == {"linear", "notion"}


def test_secrets_check_warns_once(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = _custom_config(tmp_path, {"nocommand": {"args": ["x"]}})
    _check(monkeypatch, capsys, "-c", path)
    assert caplog.text.count("Skipping server 'nocommand'") == 1

    caplog.clear()
    Path(path).write_text("{not json")
    _check(monkeypatch, capsys, "-c", path)
    assert caplog.text.count("Failed to parse config file") == 1


# --- pmcp config --------------------------------------------------------------


def test_startup_policy_reads_the_custom_config(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    path = _custom_config(tmp_path, {"notion": NOTION}, autoStart=["notion"])
    _run(monkeypatch, "-c", path, "config", "startup-policy", "--json")
    sources = json.loads(capsys.readouterr().out)["sources"]
    custom = [source for source in sources if source["source"] == "custom"]
    assert [(s["path"], s["autoStart"]) for s in custom] == [(path, ["notion"])]


def test_set_startup_policy_edits_the_custom_config(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _custom_config(tmp_path, {"notion": NOTION})
    argv = ["config", "set-startup-policy", "add", "notion", "--source", "custom"]
    _run(monkeypatch, "-c", path, *argv, "--apply")
    assert json.loads(Path(path).read_text())["autoStart"] == ["notion"]


@pytest.mark.parametrize("disabled_in", ["custom", "user"])
def test_config_status_respects_disable_auto_start(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    disabled_in: str,
) -> None:
    """In the same file or in another one, as at launch."""
    off = {"disableAutoStart": ["notion"]}
    _user_config({}, **(off if disabled_in == "user" else {}))
    path = _custom_config(
        tmp_path,
        {"notion": NOTION, "linear": LINEAR_OAUTH},
        autoStart=["notion", "linear"],
        **(off if disabled_in == "custom" else {}),
    )
    _run(monkeypatch, "-c", path, "config", "status", "--json")
    rows = json.loads(capsys.readouterr().out)["servers"]
    assert {row["name"]: row["startup_policy"] for row in rows} == {
        "notion": "lazy",
        "linear": "eager",
    }


# --- pmcp refresh --check-versions --------------------------------------------


def _cache(tmp_path: Path) -> list[str]:
    entry = """
    package: "{0}"
    package_type: npm
    version: "1.0.0"
    generated_at: "2025-01-01T00:00:00Z"
    capability_summary: ""
    tools: []"""
    (tmp_path / "descriptions.yaml").write_text(
        'generated_at: "2025-01-01T00:00:00Z"\ngateway_version: "1.0.0"\nservers:\n'
        "  notion:" + entry.format("another-package") + "\n"
        "  github:" + entry.format("another-package") + "\n"
    )
    return ["refresh", "--check-versions", "--cache-dir", str(tmp_path)]


@pytest.mark.parametrize("extra", [["--check-versions"], []])
@pytest.mark.parametrize("name", ["no-such-server", ""])
def test_refresh_refuses_an_unknown_server(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    extra: list[str],
) -> None:
    refresh_all = AsyncMock()
    monkeypatch.setattr("pmcp.manifest.refresher.refresh_all", refresh_all)
    with pytest.raises(SystemExit) as exit_info:
        _run(monkeypatch, "refresh", *extra, "--server", name)
    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert "is not in the manifest" in captured.err
    assert "up to date" not in captured.out
    refresh_all.assert_not_awaited()


def test_check_versions_reports_only_the_named_server(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    argv = _cache(tmp_path)
    with patch(
        "pmcp.manifest.refresher.get_package_version",
        new=AsyncMock(return_value=("2.0.0", "npm")),
    ):
        _run(monkeypatch, *argv)
        assert "Found 2 servers" in capsys.readouterr().out
        _run(monkeypatch, *argv, "--server", "notion")
        out = capsys.readouterr().out
        assert "Found 1 servers" in out and "notion: 1.0.0 -> 2.0.0" in out
        _run(monkeypatch, *argv, "--server", "slack")
        out = capsys.readouterr().out
        assert "no cached description" in out and "up to date" not in out
