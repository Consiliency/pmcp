"""The keys that the program of a catalog entry reads besides those pmcp looks up.

``also_reads`` lists them, for a coming limit on the exported keys that a server of the
catalog inherits. It changes nothing yet: what a process gets is in
``tests/test_exported_keys_and_project_addresses.py``.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from pmcp.env_store import _FOR_THE_DOWNLOAD, _PATHS
from pmcp.manifest import loader
from pmcp.manifest.loader import load_manifest, named_variables, shipped_servers
from pmcp.package_keys import looks_like_a_key
from tests.test_further_vars import SLACK, Box, box  # noqa: F401

LISTED = {n: s for n, s in shipped_servers().items() if s.also_reads}

#: Keys of another service, or a name that two services use: each is a decision. The
#: program's own code uses it for a feature.
SHARED = {
    "ANTHROPIC_API_KEY": {"sentry", "index-it-mcp"},
    "AZURE_TOKEN_CREDENTIALS": {"azure", "azure-devops"},
    "OPENAI_API_KEY": {"sentry", "index-it-mcp"},
    "OTEL_EXPORTER_OTLP_HEADERS": {"grafana", "mapbox"},
}


def _shipped(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, raw: Any):  # type: ignore[no-untyped-def]
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    document["servers"][name]["also_reads"] = raw
    path = tmp_path / "shipped.yaml"
    path.write_text(yaml.safe_dump(document))
    monkeypatch.setattr(loader, "_SHIPPED_MANIFEST_PATH", path)
    return load_manifest().servers[name]


@pytest.mark.parametrize("name", sorted(LISTED))
def test_the_list_of_an_entry(name: str) -> None:
    server = LISTED[name]
    names = server.also_reads
    assert not server.url and len({*names}) == len(names)
    # Listed above already, and then also passed beside a project's address.
    assert not {*names} & named_variables(server)
    for variable in names:
        # It is inherited anyway otherwise.
        assert looks_like_a_key(variable, ""), variable
        assert variable not in _PATHS and not _FOR_THE_DOWNLOAD.fullmatch(variable)
        assert not variable.startswith("PMCP_")
        if variable.endswith("*"):
            assert variable.split("_")[0] == (server.env_var or "").split("_")[0]


def test_the_shipped_lists() -> None:
    assert len(LISTED) == 36
    entries: dict[str, set[str]] = {}
    for name, server in LISTED.items():
        for variable in server.also_reads:
            entries.setdefault(variable, set()).add(name)
    assert {v: names for v, names in entries.items() if len(names) > 1} == SHARED
    assert [v for v in entries if v.endswith("*")] == ["DBT_ENV_SECRET_*"]


@pytest.mark.parametrize("where", ["servers", "whole"])
def test_only_pmcps_own_catalog_lists_them(
    box: Box,  # noqa: F811
    caplog: pytest.LogCaptureFixture,
    where: str,
) -> None:
    entry = {
        "description": "d",
        "keywords": ["k"],
        **SLACK,
        "requires_api_key": False,
        "also_reads": ["AWS_SECRET_ACCESS_KEY"],
    }
    name = "slack" if where == "servers" else "mine"
    box.overlay(servers={name: entry})
    assert load_manifest().servers[name].also_reads == []
    assert "Ignored the 'also_reads'" in caplog.text
    assert "AWS_SECRET_ACCESS_KEY" not in caplog.text


@pytest.mark.parametrize("raw", [["AWS_SECRET_ACCESS_KEY"], ["*"], "AWS_KEY"])
def test_a_base_manifest_of_the_users_own_lists_none(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, raw: Any
) -> None:
    """Loaded instead of pmcp's catalog, also for a server that the catalog has."""
    document = yaml.safe_load(loader._SHIPPED_MANIFEST_PATH.read_text())
    servers = {name: document["servers"][name] for name in ("postgres", "slack")}
    assert servers["postgres"]["also_reads"]
    servers["slack"]["also_reads"] = raw
    path = tmp_path / "base.yaml"
    path.write_text(yaml.safe_dump({**document, "servers": servers}))
    loaded = load_manifest(path).servers
    assert {n: s.also_reads for n, s in loaded.items()} == {"postgres": [], "slack": []}
    assert caplog.text.count("Ignored the 'also_reads'") == 2
    assert "AWS_" not in caplog.text


@pytest.mark.parametrize(
    "wrong",
    ["*", "A_*", "SLACK_*", "*_KEY", "SLACK_*_KEY", "SLACK_KEY*", "slack_key", "", 1],
)
def test_a_wrong_name_in_the_catalog_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrong: Any
) -> None:
    with pytest.raises(ValueError, match="also_reads"):
        _shipped(tmp_path, monkeypatch, "slack", [wrong])


@pytest.mark.parametrize(
    ("name", "raw"),
    [("slack", "SLACK_KEY"), ("slack", None), ("github-remote", ["GITHUB_TOKEN"])],
)
def test_a_wrong_list_in_the_catalog_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, raw: Any
) -> None:
    with pytest.raises(ValueError, match="also_reads"):
        _shipped(tmp_path, monkeypatch, name, raw)


def test_a_right_list_is_read(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = ["SLACKPASS", "SLACK_KEY", "SLACK_KEY_*"]
    assert _shipped(tmp_path, monkeypatch, "slack", raw).also_reads == raw
