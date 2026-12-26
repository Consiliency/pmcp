"""Tests for the private/custom manifest overlay in load_manifest()."""

from __future__ import annotations

import logging
from pathlib import Path

import pytest

from pmcp.manifest.installer import build_install_child_env
from pmcp.manifest.loader import load_manifest
from pmcp.policy.policy import PolicyManager
from pmcp.tools.handlers import GatewayTools


@pytest.fixture(autouse=True)
def _isolate_overlay_env(monkeypatch, tmp_path):
    """Isolate overlay discovery: HOME → tmp, cwd → tmp, no env override.

    Each test opts back in by creating the specific overlay files it needs.
    Without this, tests could pick up a real ~/.pmcp/manifest.yaml or a
    PMCP_MANIFEST_PATH from the developer's environment.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("PMCP_MANIFEST_PATH", raising=False)
    # cwd defaults to a project-less dir so _find_project_manifest() returns None
    # unless a test explicitly chdir's somewhere with a .pmcp/manifest.yaml.
    workdir = tmp_path / "work"
    workdir.mkdir()
    monkeypatch.chdir(workdir)
    return tmp_path


class _StubClientManager:
    """Minimal ClientManager stub: no servers running."""

    def get_all_server_statuses(self) -> list:
        return []


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_user_overlay_adds_provisionable_server(monkeypatch, tmp_path):
    """A server defined only in ~/.pmcp/manifest.yaml surfaces in the manifest."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
servers:
  my-private:
    description: "My private internal server"
    keywords: [myprivatewidget, internalthing]
    command: "npx"
    args: ["-y", "@me/my-mcp"]
    requires_api_key: true
    env_var: MY_TOKEN
""",
    )

    manifest = load_manifest()

    assert "my-private" in manifest.servers
    server = manifest.servers["my-private"]
    assert server.command == "npx"
    assert server.requires_api_key is True
    assert server.env_var == "MY_TOKEN"

    # Surfaces via keyword search.
    _, matching_servers = manifest.search_by_keyword("myprivatewidget")
    assert any(s.name == "my-private" for s in matching_servers)

    # Surfaces as a provision candidate with a permissive policy.
    gateway_tools = GatewayTools(
        client_manager=_StubClientManager(),  # type: ignore[arg-type]
        policy_manager=PolicyManager(),
    )
    candidates = gateway_tools._manifest_candidates_for_query(
        "myprivatewidget",
        manifest=manifest,
        configured_servers={},
        exclude_servers=set(),
    )
    assert any(c.name == "my-private" for c in candidates)


def test_project_overrides_user_overrides_shipped(
    monkeypatch, tmp_path, approve_project_file
):
    """project > user > shipped for a same-named server (whole-entry replace).

    The project overlay is approved first (Consiliency/pmcp#230, SL-2): a
    repository-supplied overlay now needs the operator's consent before it
    applies, so precedence is only observable once consent exists. What this
    test asserts -- the *order* of the three sources -- is unchanged.
    """
    # Pick a real shipped server name so we override the base too.
    shipped = load_manifest()
    shipped_name = next(iter(shipped.servers))

    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {shipped_name}:
    description: "user override"
    keywords: [userkw]
    command: "user-command"
    args: []
""",
    )

    project_dir = tmp_path / "proj"
    _write(
        project_dir / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {shipped_name}:
    description: "project override"
    keywords: [projectkw]
    command: "project-command"
    args: []
""",
    )
    approve_project_file(project_dir / ".pmcp" / "manifest.yaml")
    monkeypatch.chdir(project_dir)

    manifest = load_manifest()
    assert manifest.servers[shipped_name].command == "project-command"

    # Without the project file, the user override should win over shipped.
    monkeypatch.chdir(tmp_path / "work")
    manifest_user = load_manifest()
    assert manifest_user.servers[shipped_name].command == "user-command"


def test_env_path_override_wins(monkeypatch, tmp_path, approve_project_file):
    """PMCP_MANIFEST_PATH wins over user and project overlays.

    The project overlay is approved (Consiliency/pmcp#230, SL-2) so that env
    still beats a project layer that is genuinely in play. Without the
    approval this test would pass for the wrong reason -- the project overlay
    would have been refused rather than outranked.
    """
    shipped = load_manifest()
    shipped_name = next(iter(shipped.servers))

    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {shipped_name}:
    description: "user"
    keywords: [u]
    command: "user-command"
    args: []
""",
    )

    project_dir = tmp_path / "proj"
    _write(
        project_dir / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {shipped_name}:
    description: "project"
    keywords: [p]
    command: "project-command"
    args: []
""",
    )
    approve_project_file(project_dir / ".pmcp" / "manifest.yaml")
    monkeypatch.chdir(project_dir)

    env_manifest = tmp_path / "env-manifest.yaml"
    _write(
        env_manifest,
        f"""
servers:
  {shipped_name}:
    description: "env"
    keywords: [e]
    command: "env-command"
    args: []
""",
    )
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(env_manifest))

    manifest = load_manifest()
    assert manifest.servers[shipped_name].command == "env-command"


def test_malformed_overlay_is_skipped(monkeypatch, tmp_path):
    """Malformed overlay YAML logs a warning and shipped manifest still loads."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        "servers: [this is not: valid: yaml: at all\n  - broken",
    )

    manifest = load_manifest()  # must not raise
    assert len(manifest.servers) > 0  # shipped servers still present


def test_malformed_entry_skipped_rest_loaded(monkeypatch, tmp_path):
    """One bad entry is skipped while a valid sibling in the same file loads."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
servers:
  bad-entry: "this should be a mapping, not a string"
  good-entry:
    description: "valid"
    keywords: [goodkw]
    command: "good-command"
    args: []
""",
    )

    manifest = load_manifest()  # must not raise
    assert "good-entry" in manifest.servers
    assert manifest.servers["good-entry"].command == "good-command"
    assert "bad-entry" not in manifest.servers


def test_overlay_override_logs_warning(monkeypatch, tmp_path, caplog):
    """Overriding an existing (shipped) server name logs a prominent warning."""
    shipped = load_manifest()
    shipped_name = next(iter(shipped.servers))

    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {shipped_name}:
    description: "user override"
    keywords: [userkw]
    command: "user-command"
    args: []
""",
    )

    with caplog.at_level(logging.WARNING, logger="pmcp.manifest.loader"):
        load_manifest()

    assert any(
        "overrides existing server" in record.message and shipped_name in record.message
        for record in caplog.records
        if record.levelno >= logging.WARNING
    )


def test_symlinked_overlay_outside_tree_is_ignored(monkeypatch, tmp_path):
    """A project .pmcp symlink pointing outside the tree is not followed."""
    project_dir = tmp_path / "proj"
    project_dir.mkdir()

    # Real overlay lives outside the project tree; a symlink inside the project
    # points at it. _find_project_manifest must refuse to follow it out of tree.
    outside = tmp_path / "outside"
    _write(
        outside / "manifest.yaml",
        """
servers:
  sneaky-server:
    description: "should not be picked up"
    keywords: [sneaky]
    command: "sneaky-command"
    args: []
""",
    )
    (project_dir / ".pmcp").symlink_to(outside, target_is_directory=True)
    monkeypatch.chdir(project_dir)

    manifest = load_manifest()

    assert "sneaky-server" not in manifest.servers
    assert len(manifest.servers) > 0  # shipped servers still load


def test_explicit_path_skips_overlays(monkeypatch, tmp_path):
    """load_manifest(<explicit path>) applies no overlays even when they exist."""
    # User overlay present — must be ignored for an explicit path.
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
servers:
  user-only:
    description: "user"
    keywords: [u]
    command: "user-command"
    args: []
""",
    )

    explicit = tmp_path / "explicit.yaml"
    _write(
        explicit,
        """
version: "1.0"
servers:
  explicit-only:
    description: "explicit"
    keywords: [x]
    command: "explicit-command"
    args: []
""",
    )

    manifest = load_manifest(explicit)
    assert "explicit-only" in manifest.servers
    assert "user-only" not in manifest.servers
    assert len(manifest.servers) == 1


# --- server_env: patch a shipped server without redeclaring it -----------------


def _a_shipped_server_name() -> str:
    """Name of an arbitrary shipped server, for patching without redeclaring."""
    return next(iter(load_manifest().servers))


def test_server_env_patches_shipped_server(monkeypatch, tmp_path):
    """A server_env patch sets extra_env while leaving the shipped entry intact.

    This is the whole point of the feature: an operator supplies only a URL and
    keeps inheriting the shipped command/args/install, so a later change to the
    shipped entry is not shadowed by a stale hand-copied duplicate.
    """
    name = _a_shipped_server_name()
    shipped = load_manifest().servers[name]

    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
server_env:
  {name}:
    SOME_BASE_URL: "http://self-hosted.internal:3002"
""",
    )

    patched = load_manifest().servers[name]
    assert patched.extra_env["SOME_BASE_URL"] == "http://self-hosted.internal:3002"
    # Everything else is byte-identical to the shipped entry.
    assert patched.command == shipped.command
    assert patched.args == shipped.args
    assert patched.install == shipped.install
    assert patched.env_var == shipped.env_var
    assert patched.requires_api_key == shipped.requires_api_key


def test_server_env_merges_with_existing_extra_env(monkeypatch, tmp_path):
    """A patch adds to extra_env per key rather than replacing the mapping."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
servers:
  patch-target:
    description: "base"
    keywords: [k]
    command: "base-command"
    args: []
    extra_env:
      KEEP_ME: "original"
      OVERRIDE_ME: "original"
server_env:
  patch-target:
    OVERRIDE_ME: "patched"
    ADDED: "new"
""",
    )

    entry = load_manifest().servers["patch-target"]
    assert entry.extra_env == {
        "KEEP_ME": "original",
        "OVERRIDE_ME": "patched",
        "ADDED": "new",
    }


def test_server_env_unknown_server_warns_and_skips(monkeypatch, tmp_path, caplog):
    """A patch must never conjure a server the manifest does not define."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
server_env:
  no-such-server:
    SOME_URL: "http://nowhere.internal"
""",
    )

    with caplog.at_level(logging.WARNING):
        manifest = load_manifest()

    assert "no-such-server" not in manifest.servers
    # The warning is owed, but an overlay's own key is never shown: it may be
    # anything an operator pasted (Consiliency/pmcp#342, D9).
    assert any(
        "server_env" in r.message and "(name not shown)" in r.message
        for r in caplog.records
    )
    assert not any("no-such-server" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    "server_env_block",
    [
        'server_env: "not-a-mapping"',
        'server_env:\n  some-server: "scalar-not-a-mapping"',
    ],
)
def test_server_env_malformed_is_skipped(monkeypatch, tmp_path, server_env_block):
    """A malformed server_env is ignored; the rest of the overlay still loads."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
servers:
  sibling-entry:
    description: "valid"
    keywords: [s]
    command: "sibling-command"
    args: []
{server_env_block}
""",
    )

    manifest = load_manifest()  # must not raise
    assert manifest.servers["sibling-entry"].command == "sibling-command"


def test_server_env_precedence_across_sources(
    monkeypatch, tmp_path, approve_project_file
):
    """Higher-precedence sources win per key; keys from both sources survive.

    The project overlay is approved (Consiliency/pmcp#230, SL-2); a
    ``server_env`` patch is gated exactly like a whole-entry replace.
    """
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
servers:
  multi-patched:
    description: "base"
    keywords: [k]
    command: "base-command"
    args: []
server_env:
  multi-patched:
    FROM_USER: "user"
    CONTESTED: "user"
""",
    )

    project = tmp_path / "proj"
    _write(
        project / ".pmcp" / "manifest.yaml",
        """
server_env:
  multi-patched:
    FROM_PROJECT: "project"
    CONTESTED: "project"
""",
    )
    approve_project_file(project / ".pmcp" / "manifest.yaml")
    monkeypatch.chdir(project)

    entry = load_manifest().servers["multi-patched"]
    assert entry.extra_env["FROM_USER"] == "user"
    assert entry.extra_env["FROM_PROJECT"] == "project"
    # project outranks user
    assert entry.extra_env["CONTESTED"] == "project"


def test_server_env_patch_applies_after_same_file_replace(monkeypatch, tmp_path):
    """Within one overlay, the whole-entry replace lands before its own patch."""
    name = _a_shipped_server_name()
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
servers:
  {name}:
    description: "replaced"
    keywords: [r]
    command: "replaced-command"
    args: []
    extra_env:
      FROM_REPLACE: "replace"
server_env:
  {name}:
    FROM_PATCH: "patch"
""",
    )

    entry = load_manifest().servers[name]
    assert entry.command == "replaced-command"
    assert entry.extra_env == {"FROM_REPLACE": "replace", "FROM_PATCH": "patch"}


def test_explicit_path_skips_server_env(monkeypatch, tmp_path):
    """An explicit manifest_path applies no overlays, server_env included."""
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        """
server_env:
  explicit-only:
    SHOULD_NOT_APPLY: "nope"
""",
    )

    explicit = tmp_path / "explicit.yaml"
    _write(
        explicit,
        """
version: "1.0"
servers:
  explicit-only:
    description: "explicit"
    keywords: [x]
    command: "explicit-command"
    args: []
""",
    )

    entry = load_manifest(explicit).servers["explicit-only"]
    assert entry.extra_env == {}


def test_server_env_empty_string_value_passes_through(monkeypatch, tmp_path):
    """An empty-string patch value must reach the server, not be dropped as falsy.

    Some servers treat "set but empty" differently from "unset", so silently
    discarding it would change behavior the operator asked for.
    """
    name = _a_shipped_server_name()
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
server_env:
  {name}:
    DELIBERATELY_EMPTY: ""
""",
    )

    entry = load_manifest().servers[name]
    assert entry.extra_env["DELIBERATELY_EMPTY"] == ""


def test_server_env_env_path_source_outranks_user(monkeypatch, tmp_path):
    """$PMCP_MANIFEST_PATH is the highest-precedence server_env source."""
    name = _a_shipped_server_name()
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
server_env:
  {name}:
    CONTESTED: "user"
    ONLY_USER: "user"
""",
    )

    env_overlay = tmp_path / "env-overlay.yaml"
    _write(
        env_overlay,
        f"""
server_env:
  {name}:
    CONTESTED: "env"
""",
    )
    monkeypatch.setenv("PMCP_MANIFEST_PATH", str(env_overlay))

    entry = load_manifest().servers[name]
    assert entry.extra_env["CONTESTED"] == "env"
    assert entry.extra_env["ONLY_USER"] == "user"


def test_server_env_malformed_patch_warning_names_server_env(
    monkeypatch, tmp_path, caplog
):
    """Warnings name server_env, not the extra_env shape it reuses internally."""
    name = _a_shipped_server_name()
    _write(
        Path.home() / ".pmcp" / "manifest.yaml",
        f"""
server_env:
  {name}:
    BAD_VALUE: {{nested: mapping}}
""",
    )

    with caplog.at_level(logging.WARNING):
        load_manifest()

    assert any("server_env" in r.message for r in caplog.records)
    assert not any("'extra_env'" in r.message for r in caplog.records)


@pytest.mark.parametrize(
    ("server", "variable"),
    [("sentry", "SENTRY_HOST"), ("excel", "EXCEL_FILES_PATH")],
)
@pytest.mark.parametrize("channel", ["exported", "server_env", "user_store"])
def test_the_ways_a_second_variable_reaches_a_shipped_server(
    monkeypatch: pytest.MonkeyPatch, server: str, variable: str, channel: str
) -> None:
    """The changelog and the entries name the two that work. The user store is
    loaded into pmcp's own environment, but no server is given what is in it."""
    monkeypatch.delenv(variable, raising=False)
    if channel == "server_env":
        _write(
            Path.home() / ".pmcp" / "manifest.yaml",
            f"server_env: {{{server}: {{{variable}: a-value}}}}\n",
        )
    else:
        monkeypatch.setenv(variable, "a-value")
    if channel == "user_store":
        _write(Path.home() / ".config" / "pmcp" / "pmcp.env", f"{variable}=a-value\n")

    env = build_install_child_env(load_manifest().servers[server])

    assert env.get(variable) == (None if channel == "user_store" else "a-value")
