"""Tests for config loader.

READ THIS IF A FIXTURE HERE WRITES A PROJECT ``.mcp.json``
=========================================================

Since CONSENT (Consiliency/pmcp#230) a *project-scoped* ``.mcp.json`` is applied only when
the operator has approved its exact bytes, so a fixture that writes one and
expects it to load must record that approval first -- ``approve_project_file``
does precisely what ``pmcp trust approve`` does. Without it the file is refused
and the test's real subject (precedence, path normalisation, manifest merging)
is never reached.

The asymmetry is deliberate and is itself evidence: the same bytes passed as
``custom_config_path`` or as a ``user_config_paths`` entry need **no** approval,
because those are the operator naming a file, not a repository shipping one.
Tests below that pass ``tmp_path / "custom.mcp.json"`` record nothing on
purpose. Two further cases deliberately record nothing:
``test_startup_policy_preview_and_apply_preserves_unrelated_keys`` drives
``set_startup_policy``, an operator-initiated *write* that is ungated by design,
and ``test_load_configs_honors_runtime_home`` reads its file as user scope.

If a test here starts failing with a "has not been approved" WARNING, the fix is
an approval in its fixture -- never a weakening of the gate.
"""

from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest


from pmcp.config.loader import (
    _gate_project_config,
    _load_project_source,
    _manifest_server_to_config,
    _credential_value_for,
    _merge_manifest_defaults,
    _pin_and_read_policy_target,
    build_startup_observation_snapshot,
    config_source_unusable,
    find_project_root,
    get_startup_policy,
    load_disabled_auto_start,
    load_enabled_auto_start,
    load_config_sources,
    load_configs,
    make_tool_id,
    manifest_server_to_config,
    parse_tool_id,
    registry_allow_private_from_config,
    resolve_startup_configs,
    set_startup_policy,
)
from pmcp.manifest.loader import (
    ServerConfig,
    credential_lookup_keys,
    credential_storage_key,
)
from pmcp.types import (
    LocalMcpServerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    StartupPolicyOperation,
)

#: ``approve_project_file`` from `tests/conftest.py`, named for the signatures below.
ApproveProjectFile = Callable[[Path], None]


class TestConfiguredEntryCredentialInheritance:
    """A configured .mcp.json entry that matches a manifest api-key server must
    inherit the namespaced credential resolved into its runtime env_var, or it
    would start the downstream server unauthenticated post-migration (os.environ
    holds only the storage key)."""

    def _manifest(self, **overrides: object) -> dict[str, ServerConfig]:
        base: dict[str, object] = dict(
            name="brightdata",
            description="Bright Data",
            keywords=["brightdata"],
            install={},
            command="npx",
            args=["-y", "@brightdata/mcp"],
            requires_api_key=True,
            env_var="API_TOKEN",
            secret_key="BRIGHTDATA_API_TOKEN",
        )
        base.update(overrides)
        return {"brightdata": ServerConfig(**base)}  # type: ignore[arg-type]

    def test_configured_entry_inherits_namespaced_credential(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("API_TOKEN", raising=False)
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(command="npx", args=["-y", "@brightdata/mcp"])

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert merged.env == {"API_TOKEN": "bd-secret"}

    def test_configured_entry_legacy_fallback(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
        monkeypatch.setenv("API_TOKEN", "legacy-secret")
        config = LocalMcpServerConfig(command="npx", args=["-y", "@brightdata/mcp"])

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert merged.env == {"API_TOKEN": "legacy-secret"}

    def test_configured_entry_user_env_override_preserved(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(
            command="npx",
            args=["-y", "@brightdata/mcp"],
            env={"API_TOKEN": "user-set"},
        )

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert merged.env == {"API_TOKEN": "user-set"}

    def test_configured_entry_inherits_manifest_extra_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A .mcp.json entry duplicating a manifest server still gets extra_env.

        Otherwise listing a server in .mcp.json silently discards a self-hosted
        endpoint declared in the manifest or patched by an overlay.
        """
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(command="npx", args=["-y", "@brightdata/mcp"])

        merged = _merge_manifest_defaults(
            "brightdata",
            config,
            self._manifest(extra_env={"BASE_URL": "http://self-hosted.internal"}),
            _credential_value_for(None),
        )

        assert merged is not None
        assert merged.env == {
            "BASE_URL": "http://self-hosted.internal",
            "API_TOKEN": "bd-secret",
        }

    def test_configured_entry_extra_env_user_override_preserved(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An explicit .mcp.json value outranks the manifest's extra_env."""
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(
            command="npx",
            args=["-y", "@brightdata/mcp"],
            env={"BASE_URL": "http://user-choice.internal"},
        )

        merged = _merge_manifest_defaults(
            "brightdata",
            config,
            self._manifest(extra_env={"BASE_URL": "http://self-hosted.internal"}),
            _credential_value_for(None),
        )

        assert merged is not None
        assert merged.env["BASE_URL"] == "http://user-choice.internal"

    def test_configured_entry_no_credential_available_leaves_env(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("API_TOKEN", raising=False)
        monkeypatch.delenv("BRIGHTDATA_API_TOKEN", raising=False)
        config = LocalMcpServerConfig(command="npx", args=["-y", "@brightdata/mcp"])

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert not (merged.env or {}).get("API_TOKEN")

    def test_configured_entry_resolves_unexpanded_placeholder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """pmcp init writes {"API_TOKEN": "${API_TOKEN}"}, but local stdio env is
        passed verbatim (no ${VAR} expansion), so the placeholder is a dead
        literal. It must be resolved to the real (namespaced) credential, not
        preserved as an override."""
        monkeypatch.delenv("API_TOKEN", raising=False)
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(
            command="npx",
            args=["-y", "@brightdata/mcp"],
            env={"API_TOKEN": "${API_TOKEN}"},
        )

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert merged.env == {"API_TOKEN": "bd-secret"}

    def test_configured_entry_resolves_braceless_placeholder(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A bare $VAR reference (no braces) is also a dead literal for local
        stdio env and must be resolved, matching PMCP's ENV_REF_PATTERN which
        recognizes both ${VAR} and $VAR forms."""
        monkeypatch.delenv("API_TOKEN", raising=False)
        monkeypatch.setenv("BRIGHTDATA_API_TOKEN", "bd-secret")
        config = LocalMcpServerConfig(
            command="npx",
            args=["-y", "@brightdata/mcp"],
            env={"API_TOKEN": "$API_TOKEN"},
        )

        merged = _merge_manifest_defaults(
            "brightdata", config, self._manifest(), _credential_value_for(None)
        )

        assert merged is not None
        assert merged.env == {"API_TOKEN": "bd-secret"}


class TestMakeToolId:
    """Tests for make_tool_id."""

    def test_creates_tool_id(self) -> None:
        assert make_tool_id("github", "create_issue") == "github::create_issue"
        assert make_tool_id("my-server", "my-tool") == "my-server::my-tool"


class TestParseToolId:
    """Tests for parse_tool_id."""

    def test_parses_valid_tool_ids(self) -> None:
        result = parse_tool_id("github::create_issue")
        assert result == ("github", "create_issue")

    def test_returns_none_for_invalid(self) -> None:
        assert parse_tool_id("invalid") is None
        assert parse_tool_id("too::many::parts") is None
        assert parse_tool_id("") is None


class TestLoadConfigs:
    """Tests for load_configs."""

    def test_find_project_root_finds_nested_project_marker(
        self, tmp_path: Path
    ) -> None:
        project = tmp_path / "project"
        nested = project / "a" / "b"
        nested.mkdir(parents=True)
        (project / "pyproject.toml").write_text("[project]\nname = 'example'\n")

        assert find_project_root(nested) == project

    def test_find_project_root_ignores_unrelated_temp_ancestor_marker(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        parent = tmp_path / "ancestor"
        project = parent / "project"
        nested = project / "child"
        nested.mkdir(parents=True)
        (parent / ".git").mkdir()
        monkeypatch.setattr(
            "pmcp.config.loader.tempfile.gettempdir", lambda: str(parent)
        )

        assert find_project_root(nested) is None

    def test_loads_project_config(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        # Create project config
        project_config = {
            "mcpServers": {
                "test-server": {
                    "command": "node",
                    "args": ["server.js"],
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],  # No user configs
        )

        assert len(configs) == 1
        assert configs[0].name == "test-server"
        assert configs[0].source == "project"
        cfg = configs[0].config
        assert cfg.type == "local"
        assert cfg.command == "node"
        assert cfg.args == ["server.js"]

    def test_load_configs_honors_runtime_home(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Default user config paths must resolve HOME at call time, not import
        time — so a patched/changed HOME is honored and a test never leaks the
        developer's real ~/.mcp.json into the loaded config set."""
        from pmcp.config.loader import default_user_config_paths

        fake_home = tmp_path / "home"
        (fake_home).mkdir()
        (fake_home / ".mcp.json").write_text(
            json.dumps({"mcpServers": {"home-server": {"command": "home-cmd"}}})
        )
        monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

        # The call-time helper reflects the patched HOME...
        assert default_user_config_paths()[0] == fake_home / ".mcp.json"
        # ...and load_configs (no explicit user_config_paths) picks up ONLY that
        # user config, not any real ~/.mcp.json.
        empty_project = tmp_path / "proj"
        empty_project.mkdir()
        names = {c.name for c in load_configs(project_root=empty_project)}
        assert names == {"home-server"}

    def test_merges_configs_with_precedence(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        # Create project config
        project_config = {
            "mcpServers": {
                "shared-server": {"command": "project-cmd"},
                "project-only": {"command": "project-only-cmd"},
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        # Create user config
        user_dir = tmp_path / "user"
        user_dir.mkdir()
        user_config = {
            "mcpServers": {
                "shared-server": {"command": "user-cmd"},  # Should be overridden
                "user-only": {"command": "user-only-cmd"},
            }
        }
        user_config_path = user_dir / "user.mcp.json"
        user_config_path.write_text(json.dumps(user_config))

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[user_config_path],
        )

        assert len(configs) == 3

        # Project 'shared-server' should take precedence
        shared = next(c for c in configs if c.name == "shared-server")
        assert shared.source == "project"
        assert shared.config.type == "local"
        assert shared.config.command == "project-cmd"

        # Both unique servers should be present
        assert any(c.name == "project-only" for c in configs)
        assert any(c.name == "user-only" for c in configs)

    def test_handles_missing_files(self, tmp_path: Path) -> None:
        configs = load_configs(
            project_root=tmp_path / "nonexistent",
            user_config_paths=[tmp_path / "nonexistent.json"],
        )
        assert len(configs) == 0

    def test_handles_invalid_json(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        (tmp_path / ".mcp.json").write_text("invalid json {{{")
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )
        # It may hold the operator's own entry for a hosted server.
        assert {c.credential_unavailable for c in configs} == {"config_unreadable"}

    def test_malformed_config_is_surfaced_but_startup_proceeds(
        self,
        tmp_path: Path,
        approve_project_file: ApproveProjectFile,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Malformed project config: its servers are silently dropped today.
        (tmp_path / ".mcp.json").write_text("invalid json {{{")
        approve_project_file(tmp_path / ".mcp.json")
        # A valid user config that must still load despite the broken project file.
        user_path = tmp_path / "user.mcp.json"
        user_path.write_text(
            json.dumps({"mcpServers": {"good": {"command": "echo", "args": ["hi"]}}})
        )

        with caplog.at_level(logging.WARNING, logger="pmcp.config.loader"):
            configs = load_configs(
                project_root=tmp_path,
                user_config_paths=[user_path],
            )

        # Startup still proceeds: the valid user server loads.
        assert [c.name for c in configs if not c.credential_unavailable] == ["good"]
        # The malformed file's failure is surfaced (path + disabled note).
        assert any(
            "malformed config" in record.message.lower()
            and str(tmp_path / ".mcp.json") in record.message
            for record in caplog.records
            if record.levelno >= logging.WARNING
        )

    def test_normalizes_relative_paths(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "test-server": {
                    "command": "./bin/server",
                    "cwd": "./data",
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )

        cfg = configs[0].config
        assert cfg.type == "local"
        assert cfg.command == str(tmp_path / "bin" / "server")
        assert cfg.cwd == str(tmp_path / "data")

    def test_keeps_remote_entries(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "gateway": {
                    "type": "sse",
                    "url": "http://127.0.0.1:3344/sse",
                },
                "local": {
                    "command": "node",
                    "args": ["server.js"],
                },
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )

        assert len(configs) == 2
        gateway = next(c for c in configs if c.name == "gateway")
        assert gateway.config.type == "sse"
        assert gateway.config.url == "http://127.0.0.1:3344/sse"

        local = next(c for c in configs if c.name == "local")
        assert local.config.type == "local"
        assert local.config.command == "node"

    def test_remote_entries_preserve_optional_auth_metadata(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "remote-auth": {
                    "type": "remote",
                    "url": "https://mcp.example/mcp",
                    "protected_resource_metadata_url": "https://mcp.example/.well-known/oauth-protected-resource",
                    "authorization_server_metadata_url": "https://auth.example/.well-known/oauth-authorization-server",
                    "oidc_issuer_url": "https://issuer.example",
                    "declared_scopes": ["read"],
                    "supports_url_elicitation": True,
                    "future_field": "ignored",
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(project_root=tmp_path, user_config_paths=[])

        cfg = configs[0].config
        assert cfg.type == "remote"
        assert (
            cfg.protected_resource_metadata_url
            == "https://mcp.example/.well-known/oauth-protected-resource"
        )
        assert cfg.declared_scopes == ["read"]
        assert cfg.supports_url_elicitation is True

    def test_coerces_legacy_url_entry_to_remote(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "gateway": {
                    "url": "https://example.com/mcp",
                    "headers": {"Authorization": "Bearer test"},
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )

        assert len(configs) == 1
        assert configs[0].name == "gateway"
        assert configs[0].config.type == "remote"
        assert configs[0].config.url == "https://example.com/mcp"

    def test_converts_remote_manifest_server_to_remote_config(self) -> None:
        server = ServerConfig(
            name="excalidraw",
            description="Excalidraw whiteboard",
            keywords=["excalidraw"],
            install={},
            command="",
            args=[],
            transport="streamable-http",
            url="https://mcp.excalidraw.com",
        )

        resolved = manifest_server_to_config(server)

        assert resolved.name == "excalidraw"
        assert resolved.source == "manifest"
        assert resolved.config.type == "streamable-http"
        assert resolved.config.url == "https://mcp.excalidraw.com"

    def _local_server(self, **overrides: object) -> ServerConfig:
        base: dict[str, object] = dict(
            name="brightdata",
            description="Bright Data",
            keywords=["brightdata"],
            install={},
            command="npx",
            args=["-y", "@brightdata/mcp"],
            requires_api_key=True,
            env_var="API_TOKEN",
        )
        base.update(overrides)
        return ServerConfig(**base)  # type: ignore[arg-type]

    def test_credential_keys_prefer_namespaced_secret_key(self) -> None:
        server = self._local_server(secret_key="BRIGHTDATA_API_TOKEN")
        assert credential_storage_key(server) == "BRIGHTDATA_API_TOKEN"
        # storage key first, then the runtime env_var as a legacy fallback
        assert credential_lookup_keys(server) == ["BRIGHTDATA_API_TOKEN", "API_TOKEN"]

    def test_credential_keys_default_to_env_var(self) -> None:
        server = self._local_server()
        assert credential_storage_key(server) == "API_TOKEN"
        assert credential_lookup_keys(server) == ["API_TOKEN"]

    def test_injects_credential_from_namespaced_storage_key(self) -> None:
        server = self._local_server(secret_key="BRIGHTDATA_API_TOKEN")
        store = {"BRIGHTDATA_API_TOKEN": "tok-namespaced"}

        resolved = _manifest_server_to_config(server, store.get)

        # Resolved from the namespaced key but injected under the runtime env_var
        # the downstream @brightdata/mcp process actually reads.
        assert resolved.config.env == {"API_TOKEN": "tok-namespaced"}

    def test_injects_credential_falls_back_to_legacy_env_var(self) -> None:
        server = self._local_server(secret_key="BRIGHTDATA_API_TOKEN")
        # Pre-upgrade install: credential still stored under the legacy env_var.
        store = {"API_TOKEN": "tok-legacy"}

        resolved = _manifest_server_to_config(server, store.get)

        assert resolved.config.env == {"API_TOKEN": "tok-legacy"}

    def test_namespaced_key_wins_over_legacy_when_both_present(self) -> None:
        server = self._local_server(secret_key="BRIGHTDATA_API_TOKEN")
        store = {"BRIGHTDATA_API_TOKEN": "tok-new", "API_TOKEN": "tok-old"}

        resolved = _manifest_server_to_config(server, store.get)

        assert resolved.config.env == {"API_TOKEN": "tok-new"}

    def test_resolved_config_carries_extra_env(self) -> None:
        """extra_env must survive manifest→runtime-config resolution.

        Regression: install-and-run built its own child env and got extra_env,
        but restart / refresh / lazy reconnect resolve through here instead. When
        this path dropped it, a self-hosted endpoint worked on first provision
        and then silently fell back to the vendor default on every later spawn.
        """
        server = self._local_server(
            extra_env={"FIRECRAWL_API_URL": "http://self-hosted.internal:3002"}
        )
        store = {"API_TOKEN": "tok"}

        resolved = _manifest_server_to_config(server, store.get)

        assert resolved.config.env == {
            "FIRECRAWL_API_URL": "http://self-hosted.internal:3002",
            "API_TOKEN": "tok",
        }

    def test_resolved_config_credential_wins_over_extra_env(self) -> None:
        """A colliding extra_env key must never replace the resolved credential."""
        server = self._local_server(extra_env={"API_TOKEN": "placeholder-from-yaml"})
        store = {"API_TOKEN": "real-secret"}

        resolved = _manifest_server_to_config(server, store.get)

        assert resolved.config.env == {"API_TOKEN": "real-secret"}

    def test_resolved_config_extra_env_without_credential(self) -> None:
        """A no-auth self-hosted endpoint still resolves its URL."""
        server = self._local_server(
            extra_env={"FIRECRAWL_API_URL": "http://self-hosted.internal:3002"}
        )

        resolved = _manifest_server_to_config(server, {}.get)

        assert resolved.config.env == {
            "FIRECRAWL_API_URL": "http://self-hosted.internal:3002"
        }

    def test_resolved_config_env_is_none_when_nothing_to_inject(self) -> None:
        """No extra_env and no credential keeps the historical None shape."""
        server = self._local_server()

        resolved = _manifest_server_to_config(server, {}.get)

        assert resolved.config.env is None

    def test_merges_manifest_defaults_for_partial_server_config(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "playwright": {
                    "args": ["--cdp-endpoint", "http://localhost:9222"],
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )

        assert len(configs) == 1
        assert configs[0].name == "playwright"
        cfg = configs[0].config
        assert cfg.type == "local"
        assert cfg.command == "npx"
        assert cfg.args == [
            "-y",
            "@playwright/mcp@latest",
            "--cdp-endpoint",
            "http://localhost:9222",
        ]

    def test_skips_partial_server_without_manifest_default(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        project_config = {
            "mcpServers": {
                "custom-server": {
                    "args": ["--debug"],
                }
            }
        }
        (tmp_path / ".mcp.json").write_text(json.dumps(project_config))
        approve_project_file(tmp_path / ".mcp.json")

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[],
        )

        assert configs == []


class TestLoadAutoStartPolicy:
    """Tests for startup policy aggregation from config files."""

    def test_eager_remote_with_missing_header_placeholder_is_skipped(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("REMOTE_API_TOKEN", raising=False)
        config = ResolvedServerConfig(
            name="remote-api",
            source="project",
            config=RemoteMcpServerConfig(
                type="remote",
                url="https://example.com/sse",
                headers={"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
            ),
        )

        resolution = resolve_startup_configs(
            [config],
            enabled_auto_start={"remote-api"},
        )
        observation = build_startup_observation_snapshot(resolution)["remote-api"]

        assert resolution.eager_configs == []
        assert resolution.skipped[0].reason.value == "missing_auth"
        assert resolution.skipped[0].env_var == "REMOTE_API_TOKEN"
        assert resolution.skipped[0].missing_env_vars == ["REMOTE_API_TOKEN"]
        assert observation.startup_env_var == "REMOTE_API_TOKEN"
        assert observation.missing_env_vars == ["REMOTE_API_TOKEN"]

    @pytest.mark.parametrize("remote_type", ["sse", "http", "streamable-http"])
    def test_eager_remote_header_detection_covers_remote_types(
        self, remote_type: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("REMOTE_API_TOKEN", raising=False)
        config = ResolvedServerConfig(
            name=f"remote-{remote_type}",
            source="project",
            config=RemoteMcpServerConfig(
                type=remote_type,  # type: ignore[arg-type]
                url="https://example.com/mcp",
                headers={"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
            ),
        )

        resolution = resolve_startup_configs(
            [config],
            enabled_auto_start={config.name},
        )

        assert resolution.skipped[0].missing_env_vars == ["REMOTE_API_TOKEN"]

    def test_literal_and_present_remote_headers_remain_eager(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("REMOTE_API_TOKEN", "secret-token")
        literal = ResolvedServerConfig(
            name="literal",
            source="project",
            config=RemoteMcpServerConfig(
                url="https://example.com/sse",
                headers={"X-Static": "literal"},
            ),
        )
        present = ResolvedServerConfig(
            name="present",
            source="project",
            config=RemoteMcpServerConfig(
                url="https://example.com/sse",
                headers={"Authorization": "Bearer ${REMOTE_API_TOKEN}"},
            ),
        )

        resolution = resolve_startup_configs(
            [literal, present],
            enabled_auto_start={"literal", "present"},
        )

        assert [config.name for config in resolution.eager_configs] == [
            "literal",
            "present",
        ]
        assert resolution.skipped == []

    def test_loads_enabled_auto_start_from_all_config_sources(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        (tmp_path / ".mcp.json").write_text(
            json.dumps({"autoStart": ["project-server", "shared-server"]})
        )
        approve_project_file(tmp_path / ".mcp.json")

        user_config_path = tmp_path / "user.mcp.json"
        user_config_path.write_text(
            json.dumps({"autoStart": ["user-server", "shared-server"]})
        )

        custom_config_path = tmp_path / "custom.mcp.json"
        custom_config_path.write_text(
            json.dumps({"autoStart": ["custom-server", "shared-server"]})
        )

        enabled = load_enabled_auto_start(
            project_root=tmp_path,
            user_config_paths=[user_config_path],
            custom_config_path=custom_config_path,
        )

        assert enabled == {
            "project-server",
            "user-server",
            "custom-server",
            "shared-server",
        }

    def test_auto_start_policy_lists_are_unioned_not_overridden(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        (tmp_path / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "shared-server": {"command": "project-cmd"},
                    },
                    "autoStart": ["project-server"],
                }
            )
        )
        approve_project_file(tmp_path / ".mcp.json")

        user_config_path = tmp_path / "user.mcp.json"
        user_config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {
                        "shared-server": {"command": "user-cmd"},
                    },
                    "autoStart": ["shared-server", "user-server"],
                }
            )
        )

        configs = load_configs(
            project_root=tmp_path,
            user_config_paths=[user_config_path],
        )
        enabled = load_enabled_auto_start(
            project_root=tmp_path,
            user_config_paths=[user_config_path],
        )

        shared = next(c for c in configs if c.name == "shared-server")
        assert shared.source == "project"
        assert shared.config.type == "local"
        assert shared.config.command == "project-cmd"
        assert enabled == {"project-server", "shared-server", "user-server"}

    def test_loads_disabled_auto_start_from_all_config_sources(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        (tmp_path / ".mcp.json").write_text(
            json.dumps({"disableAutoStart": ["project-server", "shared-server"]})
        )
        approve_project_file(tmp_path / ".mcp.json")

        user_config_path = tmp_path / "user.mcp.json"
        user_config_path.write_text(
            json.dumps({"disableAutoStart": ["user-server", "shared-server"]})
        )

        custom_config_path = tmp_path / "custom.mcp.json"
        custom_config_path.write_text(
            json.dumps({"disableAutoStart": ["custom-server", "shared-server"]})
        )

        disabled = load_disabled_auto_start(
            project_root=tmp_path,
            user_config_paths=[user_config_path],
            custom_config_path=custom_config_path,
        )

        assert disabled == {
            "project-server",
            "user-server",
            "custom-server",
            "shared-server",
        }

    def test_source_aware_policy_reports_paths_and_conflicts(
        self, tmp_path: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        (tmp_path / ".mcp.json").write_text(
            json.dumps(
                {
                    "mcpServers": {"known": {"command": "node"}},
                    "autoStart": ["known", "stale", "conflict"],
                    "disableAutoStart": ["conflict"],
                }
            )
        )
        approve_project_file(tmp_path / ".mcp.json")

        sources = load_config_sources(project_root=tmp_path, user_config_paths=[])
        policy = get_startup_policy(
            project_root=tmp_path,
            user_config_paths=[],
            known_server_names={"known"},
        )

        assert sources[0].source == "project"
        assert sources[0].path == tmp_path / ".mcp.json"
        assert policy.sources[0].autoStart == ["known", "stale", "conflict"]
        assert {diagnostic.code for diagnostic in policy.diagnostics} == {
            "auto_start_disabled_conflict",
            "stale_auto_start",
            "stale_disable_auto_start",
        }

    def test_startup_policy_preview_and_apply_preserves_unrelated_keys(
        self, tmp_path: Path
    ) -> None:
        config_path = tmp_path / ".mcp.json"
        config_path.write_text(
            json.dumps(
                {
                    "mcpServers": {"existing": {"command": "node"}},
                    "autoStart": ["existing"],
                    "unrelated": {"keep": True},
                }
            )
        )

        preview = set_startup_policy(
            StartupPolicyOperation(
                operation="add",
                names=["new", "existing"],
                source="project",
            ),
            project_root=tmp_path,
            user_config_paths=[],
        )
        assert preview.changed is True
        assert preview.after_autoStart == ["existing", "new"]
        assert json.loads(config_path.read_text())["autoStart"] == ["existing"]

        applied = set_startup_policy(
            StartupPolicyOperation(
                operation="add",
                names=["new", "existing"],
                source="project",
                dry_run=False,
                apply=True,
            ),
            project_root=tmp_path,
            user_config_paths=[],
        )

        written = json.loads(config_path.read_text())
        assert applied.changed is True
        assert written["autoStart"] == ["existing", "new"]
        assert written["unrelated"] == {"keep": True}


#: Root searches any folder, and Windows has no search bit to take away.
_needs_search_bit = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a folder that this user may not search",
)


@_needs_search_bit
class TestUnsearchableConfigFolder:
    """A config path that may not be looked up is reported. It never raises and
    it never counts as an absent file."""

    @pytest.fixture
    def locked(self, tmp_path: Path) -> Iterator[Path]:
        """A folder for the test to fill and then ``chmod(0)``."""
        folder = tmp_path / "locked"
        folder.mkdir()
        yield folder
        folder.chmod(0o700)

    @pytest.mark.parametrize("scope", ["user", "custom"])
    def test_an_operator_config_is_reported_as_unreadable(
        self, tmp_path: Path, locked: Path, scope: str
    ) -> None:
        path = locked / "servers.json"
        path.write_text(json.dumps({"mcpServers": {"s": {"command": "node"}}}))
        locked.chmod(0)
        user = [path] if scope == "user" else []
        custom = path if scope == "custom" else None

        sources = load_config_sources(tmp_path, user, custom)
        policy = get_startup_policy(tmp_path, user, custom)

        (row,) = [source for source in sources if source.source == scope]
        assert row.config is None and row.raw_data is None
        assert row.error is not None and row.error.startswith("unreadable: ")
        assert config_source_unusable(row)
        assert [(item.code, item.path) for item in policy.diagnostics] == [
            ("invalid_source", str(path))
        ]

    def test_a_project_config_is_refused_not_absent(
        self, locked: Path, approve_project_file: ApproveProjectFile
    ) -> None:
        path = locked / ".mcp.json"
        path.write_text(json.dumps({"mcpServers": {"s": {"command": "node"}}}))
        # Even approved content is refused while it cannot be read.
        approve_project_file(path)
        locked.chmod(0)

        content, decision = _gate_project_config(path)
        row = _load_project_source(path)

        assert content is None
        assert decision is not None and not decision.allowed
        assert decision.reason == "unreadable"
        assert row.config is None and row.raw_data is None
        assert row.error is not None and row.error.startswith("unreadable: ")
        assert config_source_unusable(row)

    def test_private_registries_stay_off(self, tmp_path: Path, locked: Path) -> None:
        """The user config may say ``false``; the next one must not answer for it."""
        user, custom = locked / "user.json", tmp_path / "custom.json"
        user.write_text(json.dumps({"allowPrivateRegistry": False}))
        custom.write_text(json.dumps({"allowPrivateRegistry": True}))
        locked.chmod(0)

        assert registry_allow_private_from_config(None, [user], custom) is False

    def test_a_startup_policy_change_does_not_pick_the_other_file(
        self, tmp_path: Path, locked: Path
    ) -> None:
        hidden, other = locked / "hidden.json", tmp_path / "other.json"
        for path in (hidden, other):
            path.write_text("{}")
        locked.chmod(0)

        def change(**target: str) -> list[str]:
            preview = set_startup_policy(
                StartupPolicyOperation(
                    operation="add", names=["s"], dry_run=False, apply=True, **target
                ),
                project_root=tmp_path,
                user_config_paths=[hidden, other],
            )
            assert not preview.ok
            return [item.code for item in preview.diagnostics]

        assert change(source="user") == ["ambiguous_source"]
        assert change(path=str(hidden)) == ["invalid_source"]
        assert change(path=str(locked / "unlisted.json")) == ["invalid_source"]
        assert other.read_text() == "{}"

    def test_a_missing_file_is_still_just_absent(self, tmp_path: Path) -> None:
        (tmp_path / "file").write_text("")
        # No such file; and a "folder" that is a file.
        for path in (tmp_path / "none.json", tmp_path / "file" / "none.json"):
            (_project, row) = load_config_sources(tmp_path, [path])
            assert not row.exists and row.error is None
            assert _gate_project_config(path) == (None, None)

    def test_a_link_loop_is_reported(self, tmp_path: Path) -> None:
        path = tmp_path / "loop.json"
        path.symlink_to(path)
        (_project, row) = load_config_sources(tmp_path, [path])
        assert row.error is not None and row.error.startswith("unreadable: ")

    @pytest.mark.parametrize("target", ["source", "path"])
    def test_a_startup_policy_change_refuses_a_link_loop(
        self, tmp_path: Path, target: str
    ) -> None:
        """``Path.resolve`` raises for a loop before Python 3.13."""
        loop, absent = tmp_path / "loop.json", tmp_path / "absent.json"
        loop.symlink_to(loop)
        named = {"source": "user"} if target == "source" else {"path": str(loop)}

        preview = set_startup_policy(
            StartupPolicyOperation(
                operation="add", names=["s"], dry_run=False, apply=True, **named
            ),
            project_root=tmp_path,
            user_config_paths=[loop, absent],
        )

        assert not preview.ok and not preview.changed
        assert [item.code for item in preview.diagnostics] == ["invalid_source"]
        assert loop.is_symlink() and not absent.exists()

    def test_a_file_swapped_for_a_link_loop_is_refused(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Never bound to an unresolved key, which could be approved or written."""
        path = tmp_path / "servers.json"
        path.write_text("{}")
        real_read = os.read

        def read_then_swap(fd: int, size: int) -> bytes:
            data = real_read(fd, size)
            if not path.is_symlink():
                path.unlink()
                path.symlink_to(path)
            return data

        with monkeypatch.context() as patched:
            patched.setattr(os, "read", read_then_swap)
            _key, content, code, _message = _pin_and_read_policy_target(path)
        assert (content, code) == (None, "unpinnable_config")

    def test_the_key_of_a_readable_file_is_its_resolved_path(
        self, tmp_path: Path
    ) -> None:
        real, link = tmp_path / "real", tmp_path / "link"
        real.mkdir()
        link.symlink_to(real)
        (real / "servers.json").write_text("{}")
        key = (real / "servers.json").resolve()
        assert _pin_and_read_policy_target(link / "servers.json") == (
            key,
            b"{}",
            None,
            None,
        )
