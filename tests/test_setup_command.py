"""Tests for pmcp setup command."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from pmcp.cli import (
    SETUP_PROFILES,
    _build_setup_config,
    async_main,
    parse_args,
    run_setup,
)


def test_parse_args_setup_command() -> None:
    """parse_args should parse setup-specific flags."""
    with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
        with patch(
            "sys.argv",
            ["pmcp", "setup", "--mode", "sse", "--client", "opencode", "--write"],
        ):
            args = parse_args()

    assert args.command == "setup"
    assert args.mode == "sse"
    assert args.client == "opencode"
    assert args.write is True


def test_run_setup_renders_claude_sse_config(capsys) -> None:
    """run_setup should render Claude HTTP config to stdout (mode='sse' maps to http transport)."""
    args = argparse.Namespace(mode="sse", client="claude", write=False)

    run_setup(args)

    output = json.loads(capsys.readouterr().out)
    assert output == {
        "mcpServers": {
            "pmcp": {
                "type": "http",
                "url": "http://127.0.0.1:3344/mcp",
            }
        }
    }


def test_run_setup_writes_and_merges_opencode_config(tmp_path: Path) -> None:
    """run_setup should merge PMCP entry into OpenCode config file."""
    config_path = tmp_path / ".config" / "opencode" / "opencode.json"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(
        json.dumps(
            {
                "mcp": {
                    "existing": {
                        "type": "remote",
                        "url": "http://example.invalid/sse",
                        "enabled": False,
                    }
                },
                "theme": "light",
            }
        )
    )

    args = argparse.Namespace(mode="sse", client="opencode", write=True)

    with patch("pmcp.cli.Path.home", return_value=tmp_path):
        run_setup(args)

    merged = json.loads(config_path.read_text())
    assert merged["theme"] == "light"
    assert "existing" in merged["mcp"]
    assert merged["mcp"]["pmcp"] == {
        "type": "remote",
        "url": "http://127.0.0.1:3344/mcp",
        "enabled": True,
    }


def test_run_setup_renders_claude_stdio_config(capsys) -> None:
    """run_setup should render Claude stdio config when requested."""
    args = argparse.Namespace(mode="stdio", client="claude", write=False)

    run_setup(args)

    output = json.loads(capsys.readouterr().out)
    assert output == {
        "mcpServers": {
            "pmcp": {
                "command": "pmcp",
                "args": [],
            }
        }
    }


def test_run_setup_renders_named_profiles(capsys) -> None:
    """Named profiles should map to explicit setup snippets without writing."""
    args = argparse.Namespace(
        mode="http",
        client="claude",
        write=False,
        profile="authenticated-shared-http",
    )

    run_setup(args)

    output = json.loads(capsys.readouterr().out)
    server = output["mcpServers"]["pmcp"]
    assert server["type"] == "http"
    assert server["headers"] == {"Authorization": "Bearer ${PMCP_AUTH_TOKEN}"}


@pytest.mark.parametrize("profile", sorted(SETUP_PROFILES))
@pytest.mark.parametrize(
    ("client", "key"), [("claude", "mcpServers"), ("opencode", "mcp")]
)
def test_setup_does_not_write_always_load(profile, client, key, capsys) -> None:
    """Loading all of pmcp's tools in every session is the user's choice."""
    run_setup(
        argparse.Namespace(mode="http", client=client, write=False, profile=profile)
    )
    assert "alwaysLoad" not in json.loads(capsys.readouterr().out)[key]["pmcp"]


@pytest.mark.parametrize("mode", ["stdio", "http"])
@pytest.mark.parametrize(
    ("before", "kept"),
    [
        ({}, {}),
        ({"alwaysLoad": True}, {"alwaysLoad": True}),
        ({"alwaysLoad": False}, {"alwaysLoad": False}),
        # Claude Code drops a server with such a value: `--write` repairs it.
        ({"alwaysLoad": None}, {}),
        ({"alwaysLoad": "true"}, {}),
        ({"alwaysLoad": 1}, {}),
    ],
)
def test_claude_merge_keeps_only_a_boolean_always_load(
    tmp_path: Path, mode: str, before: dict, kept: dict
) -> None:
    config_path = tmp_path / ".mcp.json"
    other = {"command": "other", "alwaysLoad": None}
    config_path.write_text(
        json.dumps({"mcpServers": {"other": other, "pmcp": {"command": "x", **before}}})
    )

    with patch("pmcp.cli.Path.home", return_value=tmp_path):
        run_setup(argparse.Namespace(mode=mode, client="claude", write=True))

    generated = _build_setup_config(mode, "claude")["mcpServers"]["pmcp"]
    assert json.loads(config_path.read_text())["mcpServers"] == {
        "other": other,
        "pmcp": {**generated, **kept},
    }


@pytest.mark.asyncio
async def test_setup_command_dispatches_with_opencode_sse_write() -> None:
    """async_main should dispatch setup command with parsed OpenCode SSE args."""
    with patch("pmcp.cli.importlib.metadata.version", return_value="0.0.0"):
        with patch(
            "sys.argv",
            ["pmcp", "setup", "--client", "opencode", "--mode", "sse", "--write"],
        ):
            args = parse_args()

    assert args.command == "setup"
    assert args.client == "opencode"
    assert args.mode == "sse"
    assert args.write is True

    with patch("pmcp.cli.run_setup") as mock_run_setup:
        await async_main(args)

    mock_run_setup.assert_called_once_with(args)
