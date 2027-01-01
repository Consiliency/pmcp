"""Tests for pmcp secrets command handlers."""

from __future__ import annotations

import argparse
import io
import json
import os
import stat
from pathlib import Path
from unittest.mock import patch

import pytest

from pmcp.cli import parse_args
from pmcp.cli_commands.secrets import (
    _extract_required_keys,
    run_secrets_check,
    run_secrets_set,
    run_secrets_sync,
)
from pmcp.env_store import read_env_file, write_env_file
from pmcp.manifest.loader import Manifest, ServerConfig
from pmcp.types import LocalMcpServerConfig, ResolvedServerConfig


@pytest.mark.parametrize(
    "required,relaxed", [(False, False), (True, True), (True, False)]
)
@pytest.mark.parametrize("namespaced", [False, True])
def test_credential_values_are_not_scanned_for_required_keys(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    required: bool,
    relaxed: bool,
    namespaced: bool,
) -> None:
    extra_env = {"SERVICE_URL": "http://localhost:3002"} if relaxed else {}
    storage_key = "PRIVATE_API_TOKEN" if namespaced else "API_TOKEN"
    server = ServerConfig(
        name="credential-test",
        description="Credential diagnostic regression",
        keywords=[],
        install={},
        command="npx",
        args=[],
        env_var="API_TOKEN",
        secret_key=storage_key if namespaced else None,
        requires_api_key=required,
        api_key_optional_when=["SERVICE_URL"] if relaxed else [],
        extra_env=extra_env,
    )
    config = ResolvedServerConfig(
        name=server.name,
        source="user",
        config=LocalMcpServerConfig(
            command="npx",
            env={
                **extra_env,
                "API_TOKEN": "synthetic$SECRET_FRAGMENT",
                storage_key: "synthetic$SECRET_FRAGMENT",
                "CONFIG_PATH": "${CONFIG_ROOT}",
                "PASSWORD": "$ecretToken1",  # a value, and no name in it
            },
        ),
        # Looked up, not set by the entry: the key is still a requirement.
        credential_sources={"API_TOKEN": "user_store", storage_key: "user_store"},
    )
    manifest = Manifest(
        version="1.0",
        cli_alternatives={},
        servers={server.name: server},
        discovery_queue_path="",
    )
    monkeypatch.setattr("pmcp.cli_commands.secrets.load_configs", lambda **_: [config])
    monkeypatch.setattr(
        "pmcp.cli_commands.secrets._manifest_for",
        lambda _: manifest,
    )

    keys, per_server, _, fallbacks = _extract_required_keys(tmp_path)
    expected = {"CONFIG_PATH"}  # not the variable in its text: pmcp fills none in
    if required and not relaxed:
        expected.add(storage_key)
    assert set(keys) == expected
    assert set(per_server[server.name]) == expected
    assert fallbacks == (
        {storage_key: "API_TOKEN"} if required and not relaxed and namespaced else {}
    )


class TestSecretsParseArgs:
    """Secrets CLI argument parsing."""

    def test_parse_secrets_set(self) -> None:
        """Parses secrets set command and options."""
        with patch(
            "sys.argv",
            ["pmcp", "secrets", "set", "OPENAI_API_KEY", "abc", "--scope", "user"],
        ):
            with patch("importlib.metadata.version", return_value="0.0.0"):
                args = parse_args()

        assert args.command == "secrets"
        assert args.secrets_command == "set"
        assert args.key == "OPENAI_API_KEY"
        assert args.value == "abc"
        assert args.scope == "user"


class TestSecretsHandlers:
    """Secrets handler behavior."""

    @pytest.mark.asyncio
    async def test_run_secrets_set_writes_project_env_0600(
        self, tmp_path: Path
    ) -> None:
        """set writes project env file with strict permissions."""
        args = argparse.Namespace(
            scope="project",
            key="OPENAI_API_KEY",
            value="sk-test",
            project=tmp_path,
        )

        output = await run_secrets_set(args)
        env_path = tmp_path / ".env.pmcp"

        assert output["ok"] is True
        assert output["command"] == "secrets.set"
        assert output["path"] == str(env_path)
        assert output["key"] == "OPENAI_API_KEY"
        assert output["value"] == "*******"
        assert env_path.exists()
        assert read_env_file(env_path)["OPENAI_API_KEY"] == "sk-test"
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    def test_write_env_file_creates_atomically_at_mode_0600(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """write_env_file commits via an atomic rename and leaves the file 0600.

        The destination is never opened with ``O_TRUNC`` (which would truncate it
        in place, losing entries if the write failed partway); the bytes go to a
        temp file that is ``os.replace``-d over the destination
        (Consiliency/pmcp#248). The resulting file is mode 0600.
        """
        env_path = tmp_path / ".env.pmcp"
        opened: list[tuple[Path, int, int]] = []
        replaced: list[Path] = []
        real_open = os.open
        real_replace = os.replace

        def open_spy(
            path: os.PathLike[str] | str,
            flags: int,
            mode: int = 0o777,
            *args: object,
            **kwargs: object,
        ) -> int:
            opened.append((Path(path), flags, mode))
            return real_open(path, flags, mode, *args, **kwargs)

        def replace_spy(
            src: os.PathLike[str] | str,
            dst: os.PathLike[str] | str,
            *args: object,
            **kwargs: object,
        ) -> None:
            # The rename is relative to the walk's directory descriptor now
            # (dst_dir_fd), so record the directory it lands in, too.
            dst_dir_fd = kwargs.get("dst_dir_fd")
            if isinstance(dst_dir_fd, int):
                assert os.path.samestat(os.fstat(dst_dir_fd), os.stat(tmp_path))
                replaced.append(tmp_path / Path(dst))
            else:
                replaced.append(Path(dst))
            real_replace(src, dst, *args, **kwargs)

        monkeypatch.setattr("pmcp.env_store.os.open", open_spy)
        monkeypatch.setattr("pmcp.env_store.os.replace", replace_spy)

        write_env_file(env_path, {"OPENAI_API_KEY": "sk-test"}, confine_to=None)

        # Committed by renaming a temp onto the destination -- not truncated in place.
        assert replaced == [env_path]
        assert not any(p == env_path and (flags & os.O_TRUNC) for p, flags, _ in opened)
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    @pytest.mark.asyncio
    async def test_run_secrets_set_round_trips_shell_significant_values(
        self, tmp_path: Path
    ) -> None:
        """set preserves shell-significant credential characters."""
        credential = r'token with spaces # "quotes" and \ slash = value'
        args = argparse.Namespace(
            scope="project",
            key="OPENAI_API_KEY",
            value=credential,
            project=tmp_path,
        )

        output = await run_secrets_set(args)

        assert output["ok"] is True
        assert output["value"] == "********"
        assert read_env_file(tmp_path / ".env.pmcp")["OPENAI_API_KEY"] == credential

    @pytest.mark.asyncio
    async def test_run_secrets_set_rejects_injection_before_write(
        self, tmp_path: Path
    ) -> None:
        """set rejects invalid keys and multiline credentials before writes."""
        env_path = tmp_path / ".env.pmcp"

        # Reported as `ok: false` (round-4 N3), never raised and never written.
        bad_key = await run_secrets_set(
            argparse.Namespace(
                scope="project",
                key="GOOD=bad",
                value="secret",
                project=tmp_path,
            )
        )
        assert bad_key["ok"] is False
        assert str(bad_key["error"]).startswith("refusing to write .env.pmcp: ")
        multiline = await run_secrets_set(
            argparse.Namespace(
                scope="project",
                key="OPENAI_API_KEY",
                value="first\nINJECTED=second",
                project=tmp_path,
            )
        )
        assert multiline["ok"] is False
        assert multiline["error"] == (
            "refusing to write .env.pmcp: Credential values must not contain newlines"
        )
        assert "secret" not in str(bad_key["error"])
        assert "INJECTED" not in str(multiline["error"])

        assert not env_path.exists()

    @pytest.mark.asyncio
    async def test_run_secrets_sync_user_to_project(self, tmp_path: Path) -> None:
        """sync copies missing keys and skips existing by default."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text("A=1\nB=2\n")
        project_env.write_text("B=local\nC=3\n")

        with patch.dict("os.environ", {"HOME": str(home)}):
            args = argparse.Namespace(
                from_scope="user",
                to_scope="project",
                overwrite=False,
                project=project,
            )
            output = await run_secrets_sync(args)

        assert output["ok"] is True
        assert output["added"] == ["A"]
        assert output["updated"] == []
        assert "B" in output["skipped"]

        merged = project_env.read_text()
        assert "A=1" in merged
        assert "B=local" in merged
        assert "C=3" in merged
        assert stat.S_IMODE(project_env.stat().st_mode) == 0o600

    @pytest.mark.asyncio
    async def test_run_secrets_sync_rejects_injection_before_write(
        self, tmp_path: Path
    ) -> None:
        """sync rejects multiline values before writing merged output."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text('GOOD="first\nINJECTED=second"\n')
        project_env.write_text("LOCAL=ok\n")

        with patch.dict("os.environ", {"HOME": str(home)}):
            args = argparse.Namespace(
                from_scope="user",
                to_scope="project",
                overwrite=True,
                project=project,
            )
            output = await run_secrets_sync(args)

        assert output["ok"] is False
        assert output["error"] == (
            "refusing to write .env.pmcp: Credential values must not contain newlines"
        )
        assert project_env.read_text() == "LOCAL=ok\n"

    @pytest.mark.asyncio
    async def test_run_secrets_sync_rejects_invalid_keys_before_write(
        self, tmp_path: Path
    ) -> None:
        """sync validates source and target keys before writing merged output."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text("GOOD=first\n")
        project_env.write_text("BAD-NAME=local\n")

        with patch.dict("os.environ", {"HOME": str(home)}):
            args = argparse.Namespace(
                from_scope="user",
                to_scope="project",
                overwrite=True,
                project=project,
            )
            output = await run_secrets_sync(args)

        assert output["ok"] is False
        assert str(output["error"]).startswith("refusing to write .env.pmcp: ")
        assert project_env.read_text() == "BAD-NAME=local\n"

    @pytest.mark.asyncio
    @pytest.mark.parametrize("exported", [False, True])
    async def test_run_secrets_check_reports_missing_required(
        self, tmp_path: Path, approve_project_file, exported: bool
    ) -> None:
        """check reports missing keys from MCP config env refs. ``"A": "${A}"`` passes
        on what is exported, so a stored value does not count for it."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"
        config_path = project / ".mcp.json"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)

        user_env.write_text("" if exported else "OPENAI_API_KEY=sk-test\n")
        project_env.write_text("")

        config = {
            "mcpServers": {
                "github": {
                    "command": "npx",
                    "args": ["-y", "@modelcontextprotocol/server-github"],
                    "env": {
                        "OPENAI_API_KEY": "${OPENAI_API_KEY}",
                        "GITHUB_TOKEN": "$GITHUB_TOKEN",
                    },
                }
            }
        }
        config_path.write_text(json.dumps(config))

        # A project-scoped .mcp.json is read only once approved
        # (CONSENT, #230); approve it in the home this test drives.
        approve_project_file(project / ".mcp.json", home)
        environment = {"HOME": str(home)}
        if exported:
            environment["OPENAI_API_KEY"] = "sk-test"
        with patch.dict("os.environ", environment):
            args = argparse.Namespace(project=project)
            output = await run_secrets_check(args)

        assert output["command"] == "secrets.check"
        assert "OPENAI_API_KEY" in output["required_keys"]
        assert "GITHUB_TOKEN" in output["required_keys"]
        assert ("OPENAI_API_KEY" in output["missing_keys"]) is not exported
        assert ("OPENAI_API_KEY" in output["available_keys"]) is exported
        assert ("Export it" in str(output["env_notes"])) is not exported
        assert "GITHUB_TOKEN" in output["missing_keys"]

    @pytest.mark.asyncio
    async def test_run_secrets_check_accepts_namespaced_storage_key(
        self, tmp_path: Path, approve_project_file
    ) -> None:
        """A configured server matching a manifest api-key server with a
        secret_key is satisfied by the namespaced storage key — not falsely
        reported missing because the runtime env_var (API_TOKEN) is absent."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"
        config_path = project / ".mcp.json"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text("BRIGHTDATA_API_TOKEN=bd-secret\n")
        project_env.write_text("")
        # Configured entry with no env — resolution/requirements come from the
        # matching manifest server (brightdata declares secret_key).
        config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "brightdata": {
                            "command": "npx",
                            "args": ["-y", "@brightdata/mcp"],
                        }
                    }
                }
            )
        )

        # A project-scoped .mcp.json is read only once approved
        # (CONSENT, #230); approve it in the home this test drives.
        approve_project_file(project / ".mcp.json", home)
        with patch.dict(
            "os.environ",
            {"HOME": str(home), "BRIGHTDATA_API_TOKEN": "bd-secret"},
            clear=False,
        ):
            os.environ.pop("API_TOKEN", None)
            output = await run_secrets_check(argparse.Namespace(project=project))

        # Requirement is the namespaced storage key, and it is satisfied.
        assert "BRIGHTDATA_API_TOKEN" in output["required_keys"]
        assert "API_TOKEN" not in output["required_keys"]
        assert output["missing_keys"] == []
        assert output["ok"] is True

    @pytest.mark.asyncio
    async def test_run_secrets_check_reports_missing_namespaced_credential(
        self, tmp_path: Path, approve_project_file
    ) -> None:
        """The credential requirement is intrinsic to a configured api-key server
        and must be reported missing when nothing is stored — even though the
        configured entry has no env block (init no longer emits a placeholder)."""
        home = tmp_path / "home"
        project = tmp_path / "project"
        (home / ".config" / "pmcp").mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        (home / ".config" / "pmcp" / "pmcp.env").write_text("")
        (project / ".env.pmcp").write_text("")
        (project / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "brightdata": {
                            "command": "npx",
                            "args": ["-y", "@brightdata/mcp"],
                        }
                    }
                }
            )
        )

        # A project-scoped .mcp.json is read only once approved
        # (CONSENT, #230); approve it in the home this test drives.
        approve_project_file(project / ".mcp.json", home)
        with patch.dict("os.environ", {"HOME": str(home)}, clear=False):
            os.environ.pop("API_TOKEN", None)
            os.environ.pop("BRIGHTDATA_API_TOKEN", None)
            output = await run_secrets_check(argparse.Namespace(project=project))

        assert "BRIGHTDATA_API_TOKEN" in output["required_keys"]
        assert "BRIGHTDATA_API_TOKEN" in output["missing_keys"]
        assert output["ok"] is False

    @pytest.mark.asyncio
    async def test_run_secrets_check_includes_remote_header_placeholders(
        self, tmp_path: Path, approve_project_file
    ) -> None:
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        project_env = project / ".env.pmcp"
        config_path = project / ".mcp.json"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text("")
        project_env.write_text("")
        config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "remote-api": {
                            "type": "remote",
                            "url": "https://example.com/sse",
                            "headers": {"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
                        }
                    }
                }
            )
        )

        # A project-scoped .mcp.json is read only once approved
        # (CONSENT, #230); approve it in the home this test drives.
        approve_project_file(project / ".mcp.json", home)
        with patch.dict("os.environ", {"HOME": str(home)}):
            args = argparse.Namespace(project=project)
            output = await run_secrets_check(args)

        assert "REMOTE_API_TOKEN" in output["required_keys"]
        assert output["required_by_server"]["remote-api"] == ["REMOTE_API_TOKEN"]
        assert "REMOTE_API_TOKEN" in output["missing_keys"]

    @pytest.mark.asyncio
    async def test_run_secrets_check_combines_local_and_remote_auth_requirements(
        self, tmp_path: Path, approve_project_file
    ) -> None:
        home = tmp_path / "home"
        project = tmp_path / "project"
        user_env = home / ".config" / "pmcp" / "pmcp.env"
        config_path = project / ".mcp.json"

        user_env.parent.mkdir(parents=True, exist_ok=True)
        project.mkdir(parents=True, exist_ok=True)
        user_env.write_text("")
        config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "local-api": {
                            "command": "local-api",
                            "env": {"LOCAL_API_KEY": "${LOCAL_API_KEY}"},
                        },
                        "remote-api": {
                            "type": "streamable-http",
                            "url": "https://example.com/mcp",
                            "headers": {"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
                        },
                    }
                }
            )
        )

        # A project-scoped .mcp.json is read only once approved
        # (CONSENT, #230); approve it in the home this test drives.
        approve_project_file(project / ".mcp.json", home)
        environment = {"HOME": str(home), "LOCAL_API_KEY": "exported-local"}
        with patch.dict("os.environ", environment, clear=True):
            output = await run_secrets_check(argparse.Namespace(project=project))

        assert output["required_by_server"]["local-api"] == ["LOCAL_API_KEY"]
        assert output["required_by_server"]["remote-api"] == ["REMOTE_API_TOKEN"]
        assert output["required_keys"] == ["LOCAL_API_KEY", "REMOTE_API_TOKEN"]
        assert output["available_keys"] == ["LOCAL_API_KEY"]
        assert output["missing_keys"] == ["REMOTE_API_TOKEN"]
        assert "exported-local" not in json.dumps(output)


class TestSecretDirectoryPermissions:
    """write_env_file must create PMCP-owned secret dirs privately (0700)."""

    def test_write_env_file_creates_secret_dir_0700(self, tmp_path: Path) -> None:
        """A freshly created secret directory is locked to 0700, file to 0600."""
        secret_dir = tmp_path / ".config" / "pmcp"
        env_path = secret_dir / "pmcp.env"

        write_env_file(env_path, {"OPENAI_API_KEY": "sk-test"}, confine_to=None)

        assert stat.S_IMODE(secret_dir.stat().st_mode) == 0o700
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600

    def test_write_env_file_leaves_existing_parent_untouched(
        self, tmp_path: Path, approve_project_file
    ) -> None:
        """A pre-existing parent (e.g. a project root) is never chmod-ed."""
        os.chmod(tmp_path, 0o755)
        env_path = tmp_path / ".env.pmcp"

        write_env_file(env_path, {"OPENAI_API_KEY": "sk-test"}, confine_to=None)

        assert stat.S_IMODE(tmp_path.stat().st_mode) == 0o755
        assert stat.S_IMODE(env_path.stat().st_mode) == 0o600


class TestSecretsSetValueResolution:
    """`secrets set` must not require the value on argv."""

    def test_parse_secrets_set_value_optional(self) -> None:
        """The positional value is optional (no argv exposure required)."""
        with patch("sys.argv", ["pmcp", "secrets", "set", "OPENAI_API_KEY"]):
            with patch("importlib.metadata.version", return_value="0.0.0"):
                args = parse_args()

        assert args.value is None
        assert args.stdin is False

    def test_parse_secrets_set_stdin_flag(self) -> None:
        """--stdin parses and leaves the positional value unset."""
        with patch("sys.argv", ["pmcp", "secrets", "set", "OPENAI_API_KEY", "--stdin"]):
            with patch("importlib.metadata.version", return_value="0.0.0"):
                args = parse_args()

        assert args.stdin is True
        assert args.value is None

    def test_resolve_value_from_stdin(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """A value omitted from argv is read from stdin with --stdin."""
        from pmcp.cli import _resolve_secret_set_value

        monkeypatch.setattr("sys.stdin", io.StringIO("sk-piped\n"))
        args = argparse.Namespace(key="OPENAI_API_KEY", value=None, stdin=True)

        assert _resolve_secret_set_value(args) == "sk-piped"

    def test_resolve_value_from_getpass(self) -> None:
        """With no value and no --stdin, the value is read interactively."""
        from pmcp.cli import _resolve_secret_set_value

        args = argparse.Namespace(key="OPENAI_API_KEY", value=None, stdin=False)
        with patch("getpass.getpass", return_value="sk-prompted") as mock_getpass:
            assert _resolve_secret_set_value(args) == "sk-prompted"

        mock_getpass.assert_called_once()

    def test_resolve_positional_value_warns_to_stderr(
        self, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """Passing the value on argv still works but warns on stderr."""
        from pmcp.cli import _resolve_secret_set_value

        args = argparse.Namespace(key="OPENAI_API_KEY", value="sk-inline", stdin=False)

        assert _resolve_secret_set_value(args) == "sk-inline"

        captured = capsys.readouterr()
        assert captured.out == ""  # warning must not corrupt JSON stdout
        assert "visible in" in captured.err
