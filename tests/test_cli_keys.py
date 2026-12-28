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
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig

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
    assert "new-key" not in out
    if as_json:
        assert json.loads(out) == {
            "stored": True,
            "auth": STORED,
            "provision": RUNNING,
        }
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
        report = json.loads(captured.out)
        assert report["stored"] is False and report["auth"] == answer
        assert report["error"] in captured.err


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


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("fault", ["empty", "blank", "unreachable", "timeout"])
def test_every_failure_to_store_exits_1_and_prints_json(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fault: str,
    as_json: bool,
) -> None:
    async def slow(_arguments: dict[str, Any]) -> Any:
        raise TimeoutError("Request tools/call timed out")

    # ``--credential "$KEY"`` with ``KEY`` unset is empty.
    key = {"empty": "", "blank": "  "}.get(fault, "k")
    gateway = _Gateway(monkeypatch, provision=RUNNING, auth_connect=slow)
    if fault == "unreachable":
        monkeypatch.setattr(
            ClientManager, "connect_all", AsyncMock(return_value=["refused"])
        )
    argv = ["auth", "connect", "srv", "--credential", key]
    with pytest.raises(SystemExit) as exit_info:
        _run(monkeypatch, *argv, *(["--json"] if as_json else []))
    assert exit_info.value.code == 1
    assert "provision" not in gateway.called
    captured = capsys.readouterr()
    assert "Error: " in captured.err
    if as_json:
        assert json.loads(captured.out)["stored"] is False
    else:
        assert captured.out == ""


@pytest.mark.parametrize("as_json", [False, True])
@pytest.mark.parametrize("fault", ["refused", "timeout"])
def test_a_server_that_does_not_start_after_the_key_is_stored(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    fault: str,
    as_json: bool,
) -> None:
    """Exit status 0: it says whether the key is stored, and nothing else."""

    async def slow(_arguments: dict[str, Any]) -> Any:
        raise TimeoutError("timed out: why")

    provision = slow if fault == "timeout" else {"ok": False, "message": "no: why"}
    _Gateway(monkeypatch, provision=provision, auth_connect=STORED)
    argv = ["auth", "connect", "srv", "--credential", "k"]
    _run(monkeypatch, *argv, *(["--json"] if as_json else []))
    captured = capsys.readouterr()
    assert "The key is stored, but" in captured.err and "why" in captured.err
    if as_json:
        report = json.loads(captured.out)
        assert report["stored"] is True and report["auth"] == STORED
        assert report["provision"]["ok"] is False
    else:
        assert STORED["message"] in captured.out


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


def _hosted(*variables: str) -> dict[str, Any]:
    headers = {f"X-{name}": f"Bearer ${{{name}}}" for name in variables}
    return {"type": "http", "url": "https://mine.invalid/mcp", "headers": headers}


def _real_gateway(monkeypatch: pytest.MonkeyPatch, project: Path) -> GatewayTools:
    """The gateway's own handlers behind the command."""
    tools = GatewayTools(
        client_manager=ClientManager(project_root=project),
        policy_manager=PolicyManager(),
        project_root=project,
    )
    _Gateway(monkeypatch, provision=tools.provision, auth_connect=tools.auth_connect)
    return tools


def _connect(monkeypatch: pytest.MonkeyPatch, name: str, *more: str) -> None:
    argv = ["auth", "connect", name, "--credential", "k-1", "--no-provision"]
    _run(monkeypatch, *argv, *more)


@pytest.mark.parametrize("name", ["mine", "zapier"])
@pytest.mark.parametrize("variable", ["MINE_TOKEN", "WEB_BEARER"])
def test_a_hosted_entry_gets_the_key_its_header_names(
    project: Path, monkeypatch: pytest.MonkeyPatch, name: str, variable: str
) -> None:
    """Also one with the name of a catalog server, which reads another one."""
    _user_config({name: _hosted(variable)})
    _real_gateway(monkeypatch, project)
    _connect(monkeypatch, name)
    assert read_store("user") == {variable: "k-1"}
    _connect(monkeypatch, name, "--env-var", variable, "--credential", "k-2")
    assert read_store("user") == {variable: "k-2"}


def test_a_hosted_entry_asks_for_its_missing_key(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _user_config({"mine": _hosted("MINE_TOKEN")})
    _real_gateway(monkeypatch, project)
    monkeypatch.setattr("getpass.getpass", lambda _prompt: "typed")
    _run(monkeypatch, "auth", "connect", "mine", "--no-provision")
    assert read_store("user") == {"MINE_TOKEN": "typed"}


@pytest.mark.parametrize(
    ("entry", "more", "reason"),
    [
        (_hosted("A_TOKEN", "B_TOKEN"), [], "A_TOKEN, B_TOKEN"),
        (_hosted("A_TOKEN", "B_TOKEN"), ["--env-var", "C_TOKEN"], "A_TOKEN, B_TOKEN"),
        (_hosted("A_TOKEN"), ["--env-var", "C_TOKEN"], "A_TOKEN"),
        (_hosted(), ["--env-var", "C_TOKEN"], "name no variable"),
        (_hosted("LD_PRELOAD"), [], "not permitted"),
        (_hosted("PMCP_AUTH_TOKEN"), [], "not permitted"),
        # A local server of one's own never gets a stored key.
        ({"command": "mine"}, [], '"env" of its entry'),
        ({"command": "mine"}, ["--env-var", "C_TOKEN"], '"env" of its entry'),
    ],
)
def test_a_key_that_the_server_would_not_get_is_refused(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: dict[str, Any],
    more: list[str],
    reason: str,
) -> None:
    _user_config({"mine": entry})
    _real_gateway(monkeypatch, project)
    with pytest.raises(SystemExit) as exit_info:
        _connect(monkeypatch, "mine", *more)
    assert exit_info.value.code == 1
    err = capsys.readouterr().err
    assert reason in err and "C_TOKEN" not in err
    assert read_store("user") == {}


@pytest.mark.parametrize("running", [False, True])
@pytest.mark.parametrize("winner", ["entry", "environment", None])
def test_the_answer_says_whether_the_server_uses_the_new_key(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    winner: str | None,
    running: bool,
) -> None:
    own = {"env": {"NOTION_TOKEN": "own"}} if winner == "entry" else {}
    _user_config({"notion": {**NOTION, **own}})
    if winner == "environment":
        monkeypatch.setenv("NOTION_TOKEN", "exported")
        from pmcp.env_store import record_env_origin

        record_env_origin("NOTION_TOKEN", "external")
    tools = _real_gateway(monkeypatch, project)
    monkeypatch.setattr(
        tools._client_manager, "is_server_online", lambda _name: running
    )
    _connect(monkeypatch, "notion")
    out = capsys.readouterr().out
    assert read_store("user") == {"NOTION_TOKEN": "k-1"}
    assert ("does not use it: your MCP config entry" in out) is (winner == "entry")
    assert ("the gateway's own environment" in out) is (winner == "environment")
    assert ("gateway.restart_server" in out) is (winner is None and running)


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


GITHUB_KEY = "GITHUB_PERSONAL_ACCESS_TOKEN"
GITHUB_ARGS = ["-y", "@modelcontextprotocol/server-github"]


@pytest.mark.parametrize(
    ("name", "entry", "key"),
    [
        # Names the key without a value.
        *(
            ("github", {"command": "docker", "env": {GITHUB_KEY: value}}, GITHUB_KEY)
            for value in ("", "${OTHER}", "${" + GITHUB_KEY + "}")
        ),
        (
            "linear",
            {**LINEAR_OAUTH, "env": {"LINEAR_API_KEY": "${LINEAR_API_KEY}"}},
            "LINEAR_API_KEY",
        ),
        # Names it, or a header, only in the arguments.
        (
            "github",
            {"command": "docker", "args": ["run", "-e", GITHUB_KEY, "image"]},
            GITHUB_KEY,
        ),
        (
            "linear",
            {
                **LINEAR_OAUTH,
                "args": [*LINEAR_OAUTH["args"], "--header", "Authorization:${AUTH}"],
            },
            "LINEAR_API_KEY",
        ),
        # Runs the catalog's package another way, or another package.
        ("notion", {"args": ["--foo"]}, "NOTION_TOKEN"),
        ("github", {"command": "npx", "args": GITHUB_ARGS[1:]}, GITHUB_KEY),
        ("github", {"command": "/usr/bin/npx", "args": GITHUB_ARGS}, GITHUB_KEY),
        (
            "github",
            {"command": "cmd", "args": ["/c", "npx", *GITHUB_ARGS]},
            GITHUB_KEY,
        ),
        ("github", {"command": "npx", "args": ["-y", "@me/fork"]}, GITHUB_KEY),
        ("github", {"command": "my-github"}, GITHUB_KEY),
        # `op run` may resolve it, or not: the text itself is no key.
        (
            "notion",
            {"command": "op", "args": ["run"], "env": {"NOTION_TOKEN": "op://v/i/f"}},
            "NOTION_TOKEN",
        ),
        # The name in the store; the server reads API_TOKEN.
        (
            "brightdata",
            {
                "command": "npx",
                "args": ["-y", "@brightdata/mcp"],
                "env": {"BRIGHTDATA_API_TOKEN": "own"},
            },
            "BRIGHTDATA_API_TOKEN",
        ),
    ],
)
def test_a_key_that_may_be_needed_is_listed(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    name: str,
    entry: dict[str, Any],
    key: str,
) -> None:
    for variable in (GITHUB_KEY, "BRIGHTDATA_API_TOKEN", "API_TOKEN"):
        monkeypatch.delenv(variable, raising=False)
    _user_config({name: entry})
    out = _check(monkeypatch, capsys)
    assert out["ok"] is False
    assert key in out["missing_keys"]


def test_a_reference_in_a_server_of_ones_own_is_listed(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _user_config({"mine": {"command": "mine", "env": {"A": "op://v/i/f", "B": "b"}}})
    assert _check(monkeypatch, capsys)["missing_keys"] == ["A"]


@pytest.mark.parametrize(
    ("entry", "reason"),
    [
        (LINEAR_OAUTH, "store_unreadable"),
        (
            {
                **LINEAR_OAUTH,
                "resolve_secret_refs": True,
                "env": {"LINEAR_API_KEY": "op://vault/item/field", "LOG_LEVEL": "d"},
            },
            None,
        ),
    ],
)
def test_an_entry_whose_key_cannot_be_read_is_not_ok(
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    entry: dict[str, Any],
    reason: str | None,
) -> None:
    """The gateway does not start it, whatever it runs."""
    _user_config({"linear": entry})
    if reason:
        store = Path(os.environ["HOME"]) / ".config" / "pmcp" / "pmcp.env"
        store.mkdir(parents=True)  # a directory in its place
    out = _check(monkeypatch, capsys)
    assert out["ok"] is False
    found = out["unavailable_servers"]["linear"]["reason"]
    assert found == reason if reason else found
    assert "LINEAR_API_KEY" in {*out["missing_keys"], *out["unavailable_keys"]}
    # The other values of the entry are there.
    assert "LOG_LEVEL" not in out["required_keys"]


def test_a_reference_that_pmcp_resolves_is_a_key() -> None:
    from pmcp.manifest.loader import load_manifest

    server = load_manifest().servers["notion"]
    config = ResolvedServerConfig(
        name="notion",
        source="user",
        config=LocalMcpServerConfig(**NOTION, env={"NOTION_TOKEN": "op://v/i/f"}),
        credential_sources={"NOTION_TOKEN": "user_config"},
        resolve_secret_refs=True,
    )
    assert not config_loader.may_need_stored_key(server, config, auto_started=True)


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

    # Both of its auto-start lists count for an entry in it, too.
    lists: dict[str, Any] = {"autoStart": ["linear"]}
    path = _custom_config(tmp_path, {"linear": LINEAR_OAUTH}, **lists)
    out = _check(monkeypatch, capsys, "-c", path)
    assert out["missing_keys"] == ["LINEAR_API_KEY"]
    lists["disableAutoStart"] = ["linear"]
    path = _custom_config(tmp_path, {"linear": LINEAR_OAUTH}, **lists)
    assert _check(monkeypatch, capsys, "-c", path)["missing_keys"] == []


@pytest.mark.parametrize(
    "command",
    [["secrets", "check"], ["config", "status"], ["config", "startup-policy"]],
)
def test_a_missing_custom_config_is_named(
    project: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    path = str(tmp_path / "typo.json")
    _run(monkeypatch, "-c", path, *command)
    assert f"the -c file {path} does not exist" in capsys.readouterr().err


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

    # A project file that is not approved.
    caplog.clear()
    (project / ".mcp.json").write_text('{"mcpServers": {}}')
    _check(monkeypatch, capsys, "-c", path)
    assert caplog.text.count("pmcp trust approve") == 1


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


def test_set_startup_policy_edits_the_project_it_is_given(
    project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Through ``main``, which serves ``--project``: not the working directory's."""
    other = tmp_path / "other"
    other.mkdir()
    for root in (project, other):
        (root / ".mcp.json").write_text('{"mcpServers": {}}')
    monkeypatch.setattr(cli, "load_startup_env", lambda: None)
    argv = ["config", "set-startup-policy", "add", "notion", "--source", "project"]
    monkeypatch.setattr("sys.argv", ["pmcp", "-p", str(other), *argv, "--apply"])
    cli.main()
    assert json.loads((other / ".mcp.json").read_text())["autoStart"] == ["notion"]
    assert "autoStart" not in json.loads((project / ".mcp.json").read_text())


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
        assert "pmcp refresh --force --server notion" in out
        _run(monkeypatch, *argv, "--server", "slack")
        out = capsys.readouterr().out
        assert "no cached description" in out and "up to date" not in out
