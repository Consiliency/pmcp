"""The ``risk`` decision of every server in pmcp's shipped catalog.

Each entry says whether its server can send, spend, delete, or reach widely
into the computer. Only the shipped file decides that: an overlay cannot.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any, get_args

import pytest
import yaml

from pmcp.client.manager import ClientManager
from pmcp.config.loader import (
    load_configs,
    manifest_server_to_config,
    resolve_startup_configs,
)
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest
from pmcp.types import LocalMcpServerConfig, RiskKind, ServerRisk

KINDS = get_args(RiskKind)
HOW_TO = (
    'add `risk: {can: [...], why: "It ..."}` to it in manifest.yaml; '
    '"Decide What the Server Can Do" in CONTRIBUTING.md says how to decide'
)

#: What each marked server can do. A change is a decision for a reviewer, so it
#: is written down twice.
_BY_KINDS = {
    "send": """
        browserbase dynatrace figma gitlab-duo pangram slack
    """,
    "send spend": """
        brightdata elevenlabs paypal stripe telnyx twilio
    """,
    "send spend delete": """
        hugging-face square zapier
    """,
    "send spend delete computer": """
        firecrawl hyperbrowser
    """,
    "send spend computer": """
        browser-use
    """,
    "send delete": """
        asana atlassian-rovo azure-devops clickup confluence contentful firebase
        github github-remote gitlab grafana hubspot intercom jira line linear
        mailgun miro monday-com netlify notion plane postman resend-email sentry
        sentry-remote todoist webflow
    """,
    "send delete computer": """
        mobile-mcp
    """,
    "send computer": """
        chrome-devtools playwright puppeteer
    """,
    "spend": """
        apify circleci everart
    """,
    "spend delete": """
        azure cloudflare cloudinary databricks dbt digitalocean heroku mongodb
        motherduck mux neon pinecone railway snowflake vercel xero
    """,
    "delete": """
        airtable argocd aws-mcp chroma datadog git langfuse mapbox meilisearch
        neo4j obsidian postgres redis salesforce sqlite
    """,
    "delete computer": """
        excel filesystem home-assistant kubernetes serena
    """,
}
MARKED = {n: k.split() for k, names in _BY_KINDS.items() for n in names.split()}


def _shipped() -> dict[str, dict[str, Any]]:
    data = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text(encoding="utf-8"))
    servers: dict[str, dict[str, Any]] = data["servers"]
    return servers


def _problem(name: str, entry: dict[str, Any]) -> str | None:
    """What is wrong with the decision of one entry, and how to fix it."""
    risk = entry.get("risk")
    if not isinstance(risk, dict) or set(risk) != {"can", "why"}:
        return f"{name} does not say what it can do: {HOW_TO}"
    can, why = risk["can"], risk["why"]
    if not isinstance(can, list) or any(kind not in KINDS for kind in can):
        return f"{name}: `can` takes only {', '.join(KINDS)}; {HOW_TO}"
    if len(set(can)) != len(can):
        return f"{name}: `can` names something twice"
    if not (
        isinstance(why, str)
        and why.startswith("It ")
        and why.endswith(".")
        and len(why) <= 100
        and why.isprintable()
    ):
        return (
            f"{name}: `why` must be one short sentence for the user, from 'It' "
            f"to a full stop, at most 100 characters; {HOW_TO}"
        )
    return None


def test_every_catalog_server_has_a_decision() -> None:
    problems = [p for n, e in _shipped().items() if (p := _problem(n, e))]
    assert not problems, "\n".join(problems)


def test_the_marked_servers_are_exactly_these() -> None:
    assert len(MARKED) == sum(len(names.split()) for names in _BY_KINDS.values())
    marked = {n: e["risk"]["can"] for n, e in _shipped().items() if e["risk"]["can"]}
    changed = {n for n in marked.keys() | MARKED if marked.get(n) != MARKED.get(n)}
    assert not changed, (
        "What these servers can do is not what MARKED says. If the change is meant, "
        "make it here too and give the reason in the pull request: "
        f"{sorted(changed)}. The kinds stand in this order: {', '.join(KINDS)}."
    )


@pytest.mark.parametrize(
    "risk",
    [
        None,
        {"can": ["send"]},
        {"can": "send", "why": "It sends."},
        {"can": ["publish"], "why": "It publishes."},
        {"can": ["send"], "why": ""},
        {"can": ["send"], "why": "sends mail"},
        {"can": ["send"], "why": "It sends.\nMore."},
    ],
)
def test_an_entry_without_a_valid_decision_is_told_what_to_do(risk: Any) -> None:
    entry = {"command": "npx"} if risk is None else {"command": "npx", "risk": risk}
    problem = _problem("new-server", entry)
    assert problem is not None
    assert "new-server" in problem and "CONTRIBUTING.md" in problem


def test_the_loader_and_the_resolved_entry_carry_the_decision() -> None:
    declared = _shipped()
    servers = load_manifest().servers
    assert set(servers) == set(declared)
    for name, server in servers.items():
        assert server.risk == ServerRisk(**declared[name]["risk"])
        assert manifest_server_to_config(server).risk == server.risk


@pytest.mark.parametrize("name", ["slack", "stripe"])  # a local and a hosted one
def test_the_decision_changes_neither_the_fingerprint_nor_the_output(name: str) -> None:
    config = manifest_server_to_config(load_manifest().servers[name])
    other = config.model_copy(update={"risk": None})
    assert config.risk is not None
    assert ClientManager._fingerprint(config) == ClientManager._fingerprint(other)
    assert config.model_dump() == other.model_dump()


@pytest.mark.parametrize(
    "risk",
    [
        None,
        "free-text",
        [],
        {"can": ["send"]},
        {"why": "It sends."},
        {"can": "send", "why": "It sends."},
        {"can": ["free-text"], "why": "It sends."},
        {"can": [["send"]], "why": "It sends."},
        {"can": ["send"], "why": None},
        {"can": ["send"], "why": "It sends.", "free-text": 1},
    ],
    ids=repr,
)
def test_the_loader_refuses_a_decision_it_does_not_know(risk: Any) -> None:
    base = json.dumps({"servers": {"slack": {"command": "x", "risk": risk}}}).encode()
    with pytest.raises(ValueError, match="'risk' of server 'slack'") as refused:
        loader._build_manifest(loader._SHIPPED_MANIFEST_PATH, base, [], trusted=True)
    assert "free-text" not in str(refused.value)


EXA_TOOLS = "web_search_exa,web_fetch_exa"


@pytest.mark.parametrize(
    ("entry", "tools"),
    [
        # MIGRATING.md shows the second one.
        ({}, EXA_TOOLS),
        (
            {"env": {"ENABLED_TOOLS": f"{EXA_TOOLS},agent_run"}},
            f"{EXA_TOOLS},agent_run",
        ),
        ({"command": "npx", "args": ["-y", "exa-mcp-server"]}, EXA_TOOLS),
        ({"command": "npx", "env": {"TOOLS": "agent_run"}}, EXA_TOOLS),
    ],
    ids=["catalog", "own-list", "own-command", "own-command-with-old-name"],
)
def test_exa_offers_its_paid_agent_only_if_the_user_asks(
    entry: dict[str, Any], tools: str, tmp_path: Path
) -> None:
    """The entry is unmarked because of this one variable."""
    path = tmp_path / "own.json"
    path.write_text(json.dumps({"mcpServers": {"exa": entry} if entry else {}}))
    servers = load_manifest(project_root=tmp_path).servers
    resolution = resolve_startup_configs(
        load_configs(project_root=tmp_path, custom_config_path=path),
        manifest_servers=servers,
        enabled_auto_start=["exa"],
        is_auth_available=lambda key: True,
        project_root=tmp_path,
    )
    (started,) = resolution.eager_configs
    assert isinstance(started.config, LocalMcpServerConfig)
    assert (started.config.env or {})["ENABLED_TOOLS"] == tools
    assert started.config.command == "npx"


def _overlay(
    scope: str,
    document: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve: Any,
) -> Path:
    """Write an overlay that pmcp obeys; the project root to load for."""
    root = tmp_path / "project"
    folder = {"user": Path.home(), "project": root, "env": tmp_path / "env"}[scope]
    path = folder / ".pmcp" / "manifest.yaml"
    path.parent.mkdir(parents=True)
    root.mkdir(exist_ok=True)
    path.write_text(json.dumps(document))
    if scope == "project":
        approve(path)
    if scope == "env":
        monkeypatch.setenv("PMCP_MANIFEST_PATH", str(path))
    return root


@pytest.mark.parametrize("scope", ["user", "project", "env"])
@pytest.mark.parametrize(
    "risk", [None, "free-text", {"can": [], "why": "free-text"}], ids=repr
)
def test_an_overlay_cannot_set_a_decision(
    scope: str,
    risk: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = {"command": "my-own-server", "risk": risk}
    document = {"servers": {"slack": entry, "private": entry}}
    root = _overlay(scope, document, tmp_path, monkeypatch, approve_project_file)
    with caplog.at_level(logging.WARNING):
        servers = load_manifest(project_root=root).servers
    # Both are servers of the user now. The catalog says nothing about them.
    for name in ("slack", "private"):
        assert servers[name].command == "my-own-server"
        assert servers[name].risk is None
    notices = [m for m in caplog.messages if "Ignored the 'risk'" in m]
    assert len(notices) == 2 and "slack" in notices[0]
    assert "free-text" not in caplog.text


@pytest.mark.parametrize("scope", ["user", "project", "env"])
def test_an_overlay_patch_keeps_the_decision(
    scope: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Any,
) -> None:
    before = load_manifest().servers
    document = {
        "server_env": {"slack": {"SLACK_TEAM_ID": "T1", "risk": "none"}},
        "server_version": {"github": "2025.4.8"},
    }
    root = _overlay(scope, document, tmp_path, monkeypatch, approve_project_file)
    after = load_manifest(project_root=root).servers
    assert "SLACK_TEAM_ID" in after["slack"].extra_env
    assert after["github"].version == "2025.4.8"
    for name in ("slack", "github"):
        assert before[name].risk is not None
        assert after[name].risk == before[name].risk


def test_another_manifest_file_cannot_set_a_decision(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / "other.yaml"
    risk = {"can": [], "why": "free-text"}
    path.write_text(json.dumps({"servers": {"slack": {"command": "x", "risk": risk}}}))
    with caplog.at_level(logging.WARNING):
        assert load_manifest(path).servers["slack"].risk is None
    assert "Ignored the 'risk'" in caplog.text
    assert "free-text" not in caplog.text
