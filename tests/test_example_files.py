"""Every example file loads with pmcp's own parsers and names only things that exist.

The files are what a new operator copies, and no other test read most of them:
one policy example did not parse, and a config example started a module that is
not in the package.
"""

from __future__ import annotations

import importlib.util
import json
import re
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

import pmcp
from pmcp.cli import parse_args
from pmcp.config.loader import load_configs, parse_config_bytes
from pmcp.env_store import repo_credential_names
from pmcp.manifest.loader import is_usable_credential_value, load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import get_gateway_tool_definitions
from pmcp.types import LocalMcpServerConfig

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = sorted(path for path in (ROOT / "examples").rglob("*") if path.is_file())
MCP_CONFIGS = [
    *(path for path in EXAMPLES if path.name.endswith(".mcp.json")),
    ROOT / ".mcp.json.example",
    ROOT / "config" / ".mcp.json.example",
]
POLICIES = [path for path in EXAMPLES if path.name.endswith("-policy.yaml")]
ENV_EXAMPLE = ROOT / ".env.example"

#: Lines of `.env.example` that are still active. Remove the name when the line
#: is commented out; add none.
ACTIVE_PLACEHOLDERS = {"SENTRY_AUTH_TOKEN"}


def _name(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def _source() -> str:
    package = Path(pmcp.__file__).parent
    return "\n".join(
        path.read_text(encoding="utf-8") for path in sorted(package.rglob("*.py"))
    )


def _pmcp_arguments(server: LocalMcpServerConfig) -> list[str] | None:
    """What ``server`` passes to pmcp, or None when it starts something else."""
    command = Path(server.command).name
    args = list(server.args)
    if command == "uv":
        # `uv run --project DIR COMMAND ...`, the one form the examples use.
        assert args[:2] == ["run", "--project"], args
        command, args = args[3], args[4:]
    if command == "pmcp":
        return args
    if command.startswith("python") and args[:1] == ["-m"]:
        assert importlib.util.find_spec(args[1]), f"no module named {args[1]}"
        return args[2:] if args[1] == "pmcp" else None
    return None


def test_every_example_file_is_checked() -> None:
    assert set(EXAMPLES) == set(MCP_CONFIGS + POLICIES) & set(EXAMPLES)
    assert POLICIES
    assert len(MCP_CONFIGS) > 2


@pytest.mark.parametrize("path", MCP_CONFIGS, ids=_name)
def test_mcp_config_example_loads(
    path: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = json.loads(path.read_text(encoding="utf-8"))["mcpServers"]
    parsed = parse_config_bytes(path.read_bytes(), path)
    assert parsed is not None
    assert set(parsed.mcpServers) == set(raw), "pmcp dropped an entry"
    loaded = load_configs(
        project_root=tmp_path, user_config_paths=[], custom_config_path=path
    )
    source = _source()
    for name, server in parsed.mcpServers.items():
        if not isinstance(server, LocalMcpServerConfig):
            assert {config.name for config in loaded} >= {name}
            continue
        for variable, value in (server.env or {}).items():
            assert is_usable_credential_value(value), (
                f"{name}: {variable} is passed as the literal text {value}"
            )
        arguments = _pmcp_arguments(server)
        if arguments is None:
            entry = load_manifest().get_server(name)
            assert entry is not None, f"{name} is not in the manifest"
            assert server.command == entry.command
            package = next(arg for arg in server.args if not arg.startswith("-"))
            assert package in entry.args, f"{name}: the manifest runs {entry.args}"
            continue
        for variable in server.env or {}:
            assert f'"{variable}"' in source, f"pmcp does not read {variable}"
        monkeypatch.setattr(sys, "argv", ["pmcp", *arguments])
        parse_args()  # exits on an option pmcp does not have


@pytest.mark.parametrize("path", POLICIES, ids=_name)
def test_policy_example_loads(path: Path) -> None:
    manager = PolicyManager(path)  # raises for a file that is not a policy
    policy = manager._policy
    for pattern in policy.redaction.patterns:
        re.compile(pattern)
    tools = {tool.name for tool in get_gateway_tool_definitions()}
    assert set(policy.gateway_tools.allowlist) <= tools
    servers = load_manifest().servers
    assert set(policy.servers.allowlist) <= set(servers)
    for pattern in policy.tools.allowlist:
        assert pattern.partition("::")[0] in servers


def test_gateway_policy_example_applies() -> None:
    policy = PolicyManager(ROOT / "examples" / "gateway-policy.yaml")
    assert not policy.is_server_allowed("test-a")
    assert not policy.is_tool_allowed("files::delete_all")
    assert policy.is_server_allowed("github")
    assert policy.is_tool_allowed("github::list_issues")


#: Text that each of the example policy's patterns, in order, has to withhold.
WITHHELD_SAMPLES = (
    "api_key=Zq7Lm2Xw9Rt4",
    "password: Zq7Lm2Xw9Rt4",
    "bearer Zq7Lm2Xw9Rt4",
    "aws_secret=Zq7Lm2Xw9Rt4",
    "sk-Zq7Lm2Xw9Rt4",
    "ghp_Zq7Lm2Xw9Rt4",
    "github_pat_Zq7Lm2Xw9Rt4",
    "-----BEGIN RSA PRIVATE KEY-----",
)


def test_gateway_policy_example_redacts() -> None:
    policy = PolicyManager(ROOT / "examples" / "gateway-policy.yaml")
    patterns = policy._policy.redaction.patterns
    for pattern, sample in zip(patterns, WITHHELD_SAMPLES, strict=True):
        assert re.search(pattern, sample), pattern
        # Without this flag pmcp's built-in rules redact the sample too.
        shown = policy.process_output(
            {"text": f"value {sample} end"},
            redact=True,
            configured_patterns_only=True,
        )
        text = json.dumps(shown["result"])
        assert "[REDACTED]" in text
        assert "Zq7Lm2Xw9Rt4" not in text
        assert "PRIVATE KEY" not in text


def test_scoped_advisor_example_is_the_profile() -> None:
    """`--audit-jsonl` starts with no other policy."""
    policy = PolicyManager(ROOT / "examples" / "scoped-advisor-policy.yaml")
    assert policy.is_scoped_advisor_policy()


def _described_variables() -> Iterator[str]:
    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        match = re.fullmatch(r"(?:# ?)?([A-Z][A-Z0-9_]*)=\S+", line)
        if match:
            yield match[1]


def test_env_example_names_variables_pmcp_uses() -> None:
    names = list(_described_variables())
    assert len(names) > 10
    assert len(names) == len(set(names))
    known = {server.env_var for server in load_manifest().servers.values()}
    assert set(names) <= known, f"unused by pmcp: {sorted(set(names) - known)}"


def test_env_example_sets_no_placeholder(tmp_path: Path) -> None:
    """A placeholder in a copied file counts as a real key."""
    (tmp_path / ".env").write_bytes(ENV_EXAMPLE.read_bytes())
    assert repo_credential_names(tmp_path) == ACTIVE_PLACEHOLDERS


@pytest.mark.parametrize(
    "path", [*POLICIES, ENV_EXAMPLE, ROOT / "docker-compose.yml"], ids=_name
)
def test_example_comments_name_real_options(path: Path) -> None:
    comments = "\n".join(
        line.partition("#")[2]
        for line in path.read_text(encoding="utf-8").splitlines()
        if "#" in line
    )
    source = _source()
    for option in set(re.findall(r"(?<![\w-])--[a-z][a-z-]*", comments)):
        assert f'"{option}"' in source, f"pmcp has no option {option}"
