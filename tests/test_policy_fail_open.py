"""An auto-discovered policy that parses must not fail open (Consiliency/pmcp#202).

`PolicyManager` starts from `GatewayPolicy()`, and that default is **allow-all**:
every field is a `default_factory`, so a discarded policy is not a partial policy
-- it is no policy. Discarding a policy file therefore silently unrestricts the
gateway.

These tests pin the split the fix introduces, by *failure mode* rather than by
file shape:

* the file does not exist          -> no policy, silent (unchanged)
* the parser **raises**, project   -> warn and continue (unchanged, deliberate;
  `tests/test_scoped_advisor_audit.py` pins that case from the other side)
* it **parses** but is not a valid policy -> refuse to start

A list root, a scalar root and an empty YAML file are the third case, not the
second: `yaml.safe_load` returns `list`, `str` and `None` for them *without
raising*. They are the shapes an accidental policy file most often takes, and
they are exactly what an earlier revision of the fix would have let through.

**Every discovered file here is project-scoped**, so since CONSENT
(`IF-0-CONSENT-2`, Consiliency/pmcp#230) each one must be approved before it is read at all.
The approvals below are what keep this module testing what it was written to
test: without them every case would pass for the wrong reason -- the consent
gate refusing the file before the #202 logic ever ran. Consent decides whether a
project file is *read*; #202 decides what happens to one that is read and turns
out to be wrong, and this file still pins the second question.

The one case consent genuinely takes over is an unreadable file: the gate now
fronts the read, so a permissions failure is a consent refusal rather than a
parse warning.

**The operator's own file is held to more.** A user-scoped policy that is there
but cannot be read or parsed refuses to start too: only a missing one means "no
policy". Those tests use the real default locations under a HOME of their own.
"""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from pmcp.policy.policy import DEFAULT_REDACTION_PATTERNS, PolicyManager

# A policy whose effect is observable: `deny-me` must actually be denied. Without
# asserting enforcement, a change that refuses *everything* would pass this file.
_VALID_POLICY = {
    "servers": {"denylist": ["deny-me"]},
    "limits": {"max_tools_per_server": 7},
}


def _discovery_paths(monkeypatch: pytest.MonkeyPatch, *paths: Path) -> None:
    """Point auto-discovery at `paths` and nothing else.

    `USER_POLICY_PATHS` is left alone, so none of these paths is recognised as
    operator-supplied and all of them are project-scoped -- which is what this
    module has always been exercising, now named explicitly.
    """
    monkeypatch.setattr("pmcp.policy.policy.DEFAULT_POLICY_PATHS", list(paths))


def _is_readable(path: Path) -> bool:
    try:
        path.read_text()
    except OSError:
        return False
    return True


# === parses, but is not a valid policy -> fatal ===


def test_schema_invalid_discovered_policy_refuses_to_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The bug itself: valid JSON, invalid policy, previously -> allow-all."""
    policy_file = tmp_path / ".mcp-gateway-policy.json"
    policy_file.write_text(json.dumps({"gateway_tools": {"unknown": []}}))
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with pytest.raises(ValueError, match="Invalid policy file") as excinfo:
        PolicyManager()

    # The error must name the offending path, and must not be mistaken for the
    # explicit-`--policy` failure, which is a different event with its own text.
    assert str(policy_file) in str(excinfo.value)
    assert "explicit policy" not in str(excinfo.value)


@pytest.mark.parametrize("limit", [0, -1])
def test_discovered_policy_with_an_unusable_tool_limit_refuses_to_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limit: int,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The #207 x #202 interaction, end to end.

    #207 bounded `LimitsPolicy.max_tools_per_server` at `ge=1`. On its own that
    is a schema fact; what makes it a *behaviour* change is #202, which turned a
    discovered policy that parses-but-fails-validation into a startup refusal.
    Neither issue's own tests cover the pair -- #207's are schema-level and
    #202's use a different invalid key -- so a regression in either half (the
    bound reverted, or discovered-policy validation made non-fatal again) would
    show up here and nowhere else.

    `PolicyManager` wraps the pydantic error in `ValueError`, so this is the
    `Invalid policy file` path, not a raw `ValidationError`.
    """
    policy_file = tmp_path / ".mcp-gateway-policy.json"
    policy_file.write_text(json.dumps({"limits": {"max_tools_per_server": limit}}))
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with pytest.raises(ValueError, match="Invalid policy file") as excinfo:
        PolicyManager()

    assert str(policy_file) in str(excinfo.value)
    assert "max_tools_per_server" in str(excinfo.value)
    assert "explicit policy" not in str(excinfo.value)


def test_discovered_policy_with_empty_limits_still_loads(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The bound must reject only the stated values, not an absent field.

    `limits: {}` is the shape most likely to be caught by an over-broad bound:
    it names the section without setting anything, and must keep the default.
    """
    policy_file = tmp_path / ".mcp-gateway-policy.yaml"
    policy_file.write_text("servers:\n  denylist:\n    - deny-me\nlimits: {}\n")
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    manager = PolicyManager()

    assert manager.get_max_tools_per_server() == 100
    assert manager.is_server_allowed("deny-me") is False


def test_explicit_policy_with_an_unusable_tool_limit_is_fatal_too(
    tmp_path: Path,
) -> None:
    """Same value, different path, different message.

    An explicit `--policy` was already fatal for every failure mode, but it
    reports as `explicit policy` rather than `Invalid policy file`, so an
    operator grepping for one string would not find the other.
    """
    policy_file = tmp_path / "explicit.json"
    policy_file.write_text(json.dumps({"limits": {"max_tools_per_server": 0}}))

    with pytest.raises(ValueError, match="explicit policy") as excinfo:
        PolicyManager(policy_file)

    assert "max_tools_per_server" in str(excinfo.value)


@pytest.mark.parametrize(
    ("label", "content"),
    [
        # `yaml.safe_load` returns list / str / None for these -- no exception.
        ("list root", "- gateway.health\n- gateway.invoke\n"),
        ("scalar root", "gateway.health\n"),
        ("empty file", ""),
    ],
)
def test_non_mapping_discovered_policy_refuses_to_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    label: str,
    content: str,
    approve_project_file: Callable[[Path], None],
) -> None:
    reason = "policy root must be an object" if content else "the file is empty"
    policy_file = tmp_path / ".mcp-gateway-policy.yaml"
    policy_file.write_text(content)
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with pytest.raises(ValueError, match=reason) as excinfo:
        PolicyManager()
    assert str(policy_file) in str(excinfo.value), label


def test_json_non_mapping_root_refuses_to_start(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """`json.loads("[]")` parses; only the schema rejects it."""
    policy_file = tmp_path / ".mcp-gateway-policy.json"
    policy_file.write_text("[]")
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with pytest.raises(ValueError, match="policy root must be an object"):
        PolicyManager()


def test_higher_priority_invalid_policy_does_not_fall_through(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """Discovery `break`s at the first *existing* path -- and stays that way.

    An invalid file at the higher-priority path must fail closed rather than
    silently hand control to a lower-priority policy.
    """
    first = tmp_path / ".mcp-gateway-policy.yaml"
    first.write_text("servers:\n  denylist: not-a-list\n")
    second = tmp_path / ".mcp-gateway-policy.json"
    second.write_text(json.dumps(_VALID_POLICY))
    approve_project_file(first)
    approve_project_file(second)
    _discovery_paths(monkeypatch, first, second)

    with pytest.raises(ValueError, match="Invalid policy file") as excinfo:
        PolicyManager()
    assert str(first) in str(excinfo.value)


# === the parser raises on a project file -> warn and continue (unchanged) ===


def test_unparseable_discovered_policy_warns_and_continues(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    approve_project_file: Callable[[Path], None],
) -> None:
    policy_file = tmp_path / ".mcp-gateway-policy.json"
    policy_file.write_text("{")
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        manager = PolicyManager()

    assert manager.is_gateway_tool_allowed("gateway.provision") is True
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any(str(policy_file) in message for message in warnings)
    # Asserted on the emitted text, not on the level: a reader of the old line
    # could not tell that the gateway had just become unrestricted.
    assert any("No policy is in effect" in message for message in warnings)


def test_empty_json_is_a_parse_failure_unlike_empty_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The split is drawn by the parser, so it lands differently per format.

    `yaml.safe_load("")` returns `None` -- it parses, so it is fatal (covered by
    `test_non_mapping_discovered_policy_refuses_to_start`). `json.loads("")`
    *raises*, so an empty `.json` takes the warn path instead. README documents
    this asymmetry; without this test that documented claim is unpinned, and a
    reader who tests the fix with an empty `.json` and sees only a warning would
    conclude it does not work.
    """
    policy_file = tmp_path / ".mcp-gateway-policy.json"
    policy_file.write_text("")
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        manager = PolicyManager()

    assert manager.is_server_allowed("deny-me") is True
    assert any(
        "No policy is in effect" in r.getMessage()
        for r in caplog.records
        if r.levelno >= logging.WARNING
    )


def test_unreadable_project_policy_is_a_consent_refusal_and_continues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """A permissions failure now reports as a consent refusal, not a parse warning.

    This is the one case in this module CONSENT genuinely takes over, and the
    change is not avoidable by recording an approval: approving reads the file,
    so a file that cannot be read cannot be approved either. The gate reads
    before the parser ever runs, so `unreadable` is decided there.

    What must not change is the consequence -- an unreadable project policy is
    still not fatal, and the gateway still comes up. That half is asserted
    exactly as before; only the wording of the warning moved, and it moved
    towards naming a fix the operator can run.
    """
    locked = tmp_path / ".mcp-gateway-policy.yaml"
    locked.write_text(json.dumps(_VALID_POLICY))
    locked.chmod(0o000)
    if _is_readable(locked):
        locked.chmod(0o644)
        pytest.skip("running as a user that ignores file permissions (e.g. root)")
    _discovery_paths(monkeypatch, locked)

    try:
        with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
            manager = PolicyManager()
    finally:
        locked.chmod(0o644)

    assert manager.is_server_allowed("deny-me") is True
    warnings = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("could not be read" in message for message in warnings), warnings
    assert any(
        f"pmcp trust approve {locked.resolve()}" in message for message in warnings
    ), warnings


# === the operator's own file: read and parsed, or no start ===


def _home(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: Any) -> Path:
    """HOME, with the real default locations: nothing about discovery patched."""
    home = tmp_path_factory.mktemp("operator-home")
    (home / ".claude").mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))
    return home


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("yaml", b"servers:\n  denylist: [deny-me\nlimits: {}\n", "at line 3, column"),
        ("yaml", b"servers:\n\tdenylist: [deny-me]\n", "at line 2, column 1"),
        ("yaml", b"servers: {}\n# \x07\n", "at line 2, column 3"),
        ("yaml", b"servers: {}\n\n# \xff\n", "not UTF-8 text at line 3"),
        ("json", b'{\n  "servers": {},\n  x\n}\n', "at line 3, column 3"),
        ("json", b"", "at line 1, column 1"),
    ],
)
def test_a_user_policy_that_does_not_parse_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    name: str,
    content: bytes,
    reason: str,
) -> None:
    if b"\xff" in content:
        monkeypatch.setattr("locale.getpreferredencoding", lambda _=True: "utf-8")
    policy = _home(monkeypatch, tmp_path_factory) / f".claude/gateway-policy.{name}"
    policy.write_bytes(content)

    with pytest.raises(ValueError) as refused:
        PolicyManager()

    text = str(refused.value)
    assert text.startswith(f"Could not load policy file {policy}: ")
    assert reason in text
    assert "Refusing to start" in text and "move it away" in text


@pytest.mark.parametrize("named", [False, True], ids=["default file", "named file"])
def test_a_package_entry_with_a_version_is_named_by_its_position(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    named: bool,
) -> None:
    """The refusal leads to the entry, and does not repeat what it says."""
    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    policy.write_text(
        "packages:\n  allowlist: ['@acme/*', 'ok-1@2.0']\n"
        "  denylist:\n    - left-pad\n    - deny-me==1.0\n    - deny-me>=2\n"
    )

    with pytest.raises(ValueError) as refused:
        PolicyManager(policy if named else None)

    text = str(refused.value)
    assert str(policy) in text
    assert (
        "package patterns match the package name only (entry 2 of packages.allowlist, "
        "entry 2 of packages.denylist, entry 3 of packages.denylist: write the name "
        "without the version)" in text
    )
    assert "deny-me" not in text and "ok-1" not in text


@pytest.mark.parametrize("named", [False, True], ids=["default file", "named file"])
@pytest.mark.parametrize("content", ["", "# servers: {}\n"], ids=["empty", "comments"])
def test_an_empty_user_policy_says_so(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    content: str,
    named: bool,
) -> None:
    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    policy.write_text(content)
    with pytest.raises(ValueError) as refused:
        PolicyManager(policy if named else None)
    text = str(refused.value)
    assert f"{policy}: the file is empty, or has only comments" in text
    assert named or "move it away" in text


@pytest.mark.parametrize("named", [False, True], ids=["default file", "named file"])
def test_a_user_pattern_that_is_no_regular_expression_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    named: bool,
) -> None:
    """Named by its place: the text of a pattern can say what it protects."""
    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    policy.write_text(
        "redaction:\n  patterns: ['ok-[a-z]+', 'PIN[', 'PIN(?<x)', 'PINa{99999999999}']\n"
    )
    with pytest.raises(ValueError) as refused:
        PolicyManager(policy if named else None)
    text = str(refused.value)
    assert str(policy) in text
    assert (
        "not a valid regular expression: entry 2 of redaction.patterns "
        "(at character 4), entry 3 of redaction.patterns (at character "
    ) in text
    assert "entry 4 of redaction.patterns" in text and "entry 1 " not in text
    assert "PIN" not in text
    assert named or "move it away" in text


@pytest.mark.parametrize("user_patterns", [[], ["PIN-[0-9]+"]], ids=["none", "own"])
def test_a_projects_invalid_pattern_warns_and_keeps_the_defaults(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
    approve_project_file: Callable[[Path], None],
    user_patterns: list[str],
) -> None:
    """The same patterns are in force as with a project file that lists none."""
    user = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    user.write_text(json.dumps({"redaction": {"patterns": user_patterns}}))
    overlay = tmp_path / ".mcp-gateway-policy.json"
    monkeypatch.chdir(tmp_path)

    def in_force(patterns: list[str]) -> list[str]:
        overlay.write_text(json.dumps({"redaction": {"patterns": patterns}}))
        approve_project_file(overlay)
        manager = PolicyManager()
        assert manager.loaded_files == [user, overlay]
        return [regex.pattern for regex in manager._redaction_regexes]

    without = in_force([])
    assert set(without) == {*DEFAULT_REDACTION_PATTERNS, *user_patterns}
    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        assert in_force(["SENTINEL["]) == without
    assert "entry 1 of redaction.patterns (at character 9)" in caplog.text
    assert "SENTINEL" not in caplog.text
    # A good pattern beside a bad one counts as it would alone.
    assert in_force(["SENTINEL[", "ok-[a-z]+"]) == in_force(["ok-[a-z]+"])


_BROKEN_LINKS = {
    "home link": "gone is a link to a missing folder",
    "dangling link": "it is a link to a missing file",
    "folder link": ".claude is a link to a missing folder",
    "link above": "elsewhere is a link to a missing folder",
}


@pytest.mark.parametrize("kind", ["no permission", "directory", *_BROKEN_LINKS])
def test_a_user_policy_that_cannot_be_read_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    kind: str,
) -> None:
    home = _home(monkeypatch, tmp_path_factory)
    policy = home / ".claude/gateway-policy.yaml"
    if kind == "directory":
        policy.mkdir()
    elif kind == "dangling link":
        policy.symlink_to(policy.parent / "moved-away.yaml")
    elif kind == "folder link":
        policy.parent.rmdir()
        policy.parent.symlink_to(home / "not-mounted")
    elif kind == "home link":
        (home / "gone").symlink_to(home / "not-mounted")
        monkeypatch.setenv("HOME", str(home / "gone"))
        monkeypatch.setenv("USERPROFILE", str(home / "gone"))
        policy = home / "gone/.claude/gateway-policy.yaml"
    elif kind == "link above":
        (home / "elsewhere").symlink_to(home / "not-mounted")
        monkeypatch.setenv("HOME", str(home / "elsewhere/me"))
        monkeypatch.setenv("USERPROFILE", str(home / "elsewhere/me"))
        policy = home / "elsewhere/me/.claude/gateway-policy.yaml"
    else:
        policy.write_text(json.dumps(_VALID_POLICY))
        policy.chmod(0o000)
        if _is_readable(policy):
            pytest.skip("running as a user that ignores file permissions (e.g. root)")

    with pytest.raises(ValueError, match="Could not load policy file") as refused:
        PolicyManager()
    text = str(refused.value)
    assert str(policy) in text
    if kind in _BROKEN_LINKS:
        assert _BROKEN_LINKS[kind] in text and "Correct the link" in text


def test_a_policy_behind_good_links_loads(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder = _home(monkeypatch, tmp_path_factory) / ".claude"
    real = folder.rename(folder.parent / "dotfiles")
    folder.symlink_to(real)
    assert PolicyManager().loaded_files == []  # a good link, and no policy in it
    (real / "kept.yaml").write_text(json.dumps(_VALID_POLICY))
    (real / "gateway-policy.yaml").symlink_to("kept.yaml")
    assert PolicyManager().is_server_allowed("deny-me") is False


def test_a_user_policy_folder_that_may_not_be_searched_refuses_to_start(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Whether a policy is there cannot be told, so it is not taken for absent."""
    folder = _home(monkeypatch, tmp_path_factory) / ".claude"
    (folder / "gateway-policy.yaml").write_text(json.dumps(_VALID_POLICY))
    folder.chmod(0o000)
    try:
        if _is_readable(folder / "gateway-policy.yaml"):
            pytest.skip("running as a user that ignores file permissions (e.g. root)")
        with pytest.raises(ValueError, match="Could not load policy file"):
            PolicyManager()
    finally:
        folder.chmod(0o755)


def test_a_broken_user_policy_does_not_fall_through_to_the_other_name(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    folder = _home(monkeypatch, tmp_path_factory) / ".claude"
    (folder / "gateway-policy.yaml").write_text("servers: [\n")
    (folder / "gateway-policy.json").write_text(json.dumps(_VALID_POLICY))
    with pytest.raises(ValueError, match="gateway-policy.yaml"):
        PolicyManager()


@pytest.mark.parametrize("folder_there", [True, False])
def test_a_missing_default_policy_is_no_policy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
    folder_there: bool,
) -> None:
    home = _home(monkeypatch, tmp_path_factory)
    if not folder_there:
        (home / ".claude").rmdir()
    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        assert PolicyManager().is_server_allowed("deny-me") is True
    assert caplog.records == []


@pytest.mark.parametrize("encoding", ["utf-8-sig", "utf-8", "cp1252"])
def test_a_user_policy_applies_whatever_the_locale(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path_factory: pytest.TempPathFactory,
    encoding: str,
) -> None:
    """A Windows code page cannot read every UTF-8 file, which is no reason to
    refuse one; a file in that code page loads as it did."""
    monkeypatch.setattr("locale.getpreferredencoding", lambda _=True: "cp1252")
    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    comment = "caf\u00e9" if encoding == "cp1252" else "caf\u00e9 \u274c"
    policy.write_bytes(
        f"# {comment}\nservers: {{denylist: [deny-me]}}\n".encode(encoding)
    )
    assert PolicyManager().is_server_allowed("deny-me") is False


@pytest.mark.parametrize("project", ["{", '{"servers": {"allowlist": ["deny-me"]}}'])
def test_a_project_policy_never_weakens_the_users(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    caplog: pytest.LogCaptureFixture,
    approve_project_file: Callable[[Path], None],
    project: str,
) -> None:
    """Broken or wider, approved or not: what the user denies stays denied, and
    a broken user policy is refused whatever the project ships."""
    home = _home(monkeypatch, tmp_path_factory)
    user = home / ".claude/gateway-policy.yaml"
    user.write_text(json.dumps(_VALID_POLICY))
    overlay = tmp_path / ".mcp-gateway-policy.json"
    overlay.write_text(project)
    monkeypatch.chdir(tmp_path)

    assert PolicyManager().is_server_allowed("deny-me") is False
    approve_project_file(overlay)
    caplog.clear()
    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        assert PolicyManager().is_server_allowed("deny-me") is False
    if project == "{":
        assert "Continuing with the user-scoped policy only." in caplog.text

    user.write_text("servers: [\n")
    with pytest.raises(ValueError, match="gateway-policy.yaml"):
        PolicyManager()


async def test_a_running_gateway_keeps_its_policy_when_the_file_breaks(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """The policy is read at the start only: a refresh neither drops it nor
    fails, and the next start refuses."""
    from pmcp.server import GatewayServer

    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    policy.write_text(json.dumps(_VALID_POLICY))
    gateway = GatewayServer()
    policy.write_text("servers: [\n")
    monkeypatch.setattr("pmcp.tools.handlers.load_configs", lambda *a, **k: [])
    await gateway._gateway_tools.refresh({})
    assert gateway._policy_manager.is_server_allowed("deny-me") is False
    assert gateway._gateway_tools._policy_manager is gateway._policy_manager
    with pytest.raises(ValueError, match="Could not load policy file"):
        GatewayServer()


@pytest.mark.parametrize(
    "command",
    [
        [],
        ["--transport", "http"],
        ["status"],
        ["refresh"],
        ["update", "--all"],
        ["auth", "connect", "github"],
        ["doctor", "--probe", "github"],
    ],
    ids=lambda command: " ".join(command) or "gateway",
)
def test_every_command_that_uses_the_policy_stops_and_names_the_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
) -> None:
    from pmcp import cli

    policy = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    policy.write_text("servers:\n  denylist: [deny-me\nlimits: {}\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["pmcp", *command])
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    error = capsys.readouterr().err
    assert f"Fatal error: Could not load policy file {policy}: " in error
    assert "at line 3" in error
    if command in ([], ["--transport", "http"]):
        # A service often keeps nothing but this file.
        log = (tmp_path / ".pmcp/logs/gateway.log").read_text()
        assert f"Fatal error: Could not load policy file {policy}: " in log
        assert "at line 3" in log and "deny-me" not in log


@pytest.mark.parametrize(
    "command", [["update", "--all"], ["auth", "connect", "github"], ["doctor"]]
)
@pytest.mark.parametrize("exported", [True, False])
def test_an_exported_policy_is_used_instead_of_a_broken_default_file(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
    command: list[str],
    exported: bool,
) -> None:
    """As the gateway does: a named policy only counts when the operator
    exported the variable, not when a project's `.env` set it."""
    from pmcp import cli

    default = _home(monkeypatch, tmp_path_factory) / ".claude/gateway-policy.yaml"
    default.write_text("servers: [\n")
    named = tmp_path / "named.yaml"
    named.write_text(json.dumps(_VALID_POLICY))
    monkeypatch.setenv("PMCP_POLICY", str(named))
    for module in ("pmcp.cli", "pmcp.env_store"):
        monkeypatch.setattr(
            f"{module}.env_key_is_operator_supplied", lambda key: exported
        )

    async def no_gateway(*args: object, **kwargs: object) -> tuple[bool, str, None]:
        return False, "not asked", None

    async def not_connected(*args: object, **kwargs: object) -> list[str]:
        return ["not asked"]

    monkeypatch.setattr(cli, "_probe_http_health", no_gateway)
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    monkeypatch.setattr("pmcp.client.manager.ClientManager.connect_all", not_connected)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("sys.argv", ["pmcp", *command])
    with contextlib.suppress(SystemExit):
        cli.main()
    shown = capsys.readouterr()
    assert (f"policy file {default}" in shown.out + shown.err) is not exported
    if command == ["doctor"] and exported:
        assert f"Policy in effect: {named}" in shown.out


@pytest.mark.parametrize(
    ("user", "project", "expected", "exit_code"),
    [
        ("servers: [\n", None, "[FAIL] policy: pmcp does not start: Could not", 1),
        ("servers: 5\n", None, "[FAIL] policy: pmcp does not start: Invalid", 1),
        ("servers: {}\n", None, "[OK] policy: Policy in effect: ", 0),
        ("servers: {}\n", "{", ".mcp-gateway-policy.json is ignored: ", 0),
        (
            "gateway_tools: {denylist: ['*_provision']}\n",
            None,
            "deny nothing: '*_provision'",
            0,
        ),
        (
            "servers: {}\n",
            '{"redaction": {"patterns": ["PIN["]}}',
            "not a valid regular expression: entry 1 of redaction.patterns",
            0,
        ),
        (None, None, "[OK] policy: No policy file is in effect", 0),
    ],
)
def test_doctor_reports_the_policy_a_gateway_would_start_with(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    tmp_path_factory: pytest.TempPathFactory,
    capsys: pytest.CaptureFixture[str],
    approve_project_file: Callable[[Path], None],
    user: str | None,
    project: str | None,
    expected: str,
    exit_code: int,
) -> None:
    import asyncio

    from pmcp import cli

    home = _home(monkeypatch, tmp_path_factory)
    if user is not None:
        (home / ".claude/gateway-policy.yaml").write_text(user)
    if project is not None:
        overlay = tmp_path / ".mcp-gateway-policy.json"
        overlay.write_text(project)
        approve_project_file(overlay)
    monkeypatch.chdir(tmp_path)

    async def no_gateway(*args: object, **kwargs: object) -> tuple[bool, str, None]:
        return False, "not asked", None

    monkeypatch.setattr(cli, "_probe_http_health", no_gateway)
    monkeypatch.setattr(cli, "_is_pmcp_system_service_active", lambda: False)
    monkeypatch.setattr("sys.argv", ["pmcp", "doctor"])
    code = 0
    try:
        asyncio.run(cli.run_doctor(cli.parse_args()))
    except SystemExit as stopped:
        code = int(stopped.code or 0)
    out = capsys.readouterr().out
    assert expected in out, out
    assert "[OK] install" in out or "[WARN] install" in out  # it went on to the end
    assert code == exit_code


# === a valid policy still loads AND enforces ===


def test_valid_discovered_policy_loads_and_enforces(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The criterion that guards the opposite failure: refusing too much."""
    policy_file = tmp_path / ".mcp-gateway-policy.yaml"
    policy_file.write_text(json.dumps(_VALID_POLICY))  # JSON is valid YAML
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)

    manager = PolicyManager()

    assert manager.is_server_allowed("deny-me") is False
    assert manager.is_server_allowed("allow-me") is True
    assert manager.get_max_tools_per_server() == 7


def test_no_policy_file_anywhere_is_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    _discovery_paths(
        monkeypatch,
        tmp_path / ".mcp-gateway-policy.yaml",
        tmp_path / ".mcp-gateway-policy.json",
    )

    with caplog.at_level(logging.WARNING, logger="pmcp.policy.policy"):
        manager = PolicyManager()

    assert manager.is_gateway_tool_allowed("gateway.provision") is True
    assert [
        r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING
    ] == []


# === Path.cwd() is read at construction, not at import ===


def test_default_paths_follow_the_cwd_at_construction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """`DEFAULT_POLICY_PATHS` must not freeze `Path.cwd()` at import time.

    Deliberately does **not** monkeypatch `DEFAULT_POLICY_PATHS`: patching in a
    relative path would make this pass against `main` too, since `main`'s loop
    would resolve that relative path against the post-`chdir` cwd. The module's
    real state is the subject here. `pmcp.policy.policy` is imported at collection
    time, long before this `chdir`.
    """
    project = tmp_path / "project"
    project.mkdir()
    policy_file = project / ".mcp-gateway-policy.yaml"
    policy_file.write_text(json.dumps(_VALID_POLICY))
    approve_project_file(policy_file)
    monkeypatch.chdir(project)

    manager = PolicyManager()

    assert manager.is_server_allowed("deny-me") is False
    assert manager.get_max_tools_per_server() == 7


def test_default_policy_paths_stays_a_patchable_module_attribute(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    approve_project_file: Callable[[Path], None],
) -> None:
    """The seam `tests/test_scoped_advisor_audit.py` relies on.

    Absolute entries must pass through path resolution unchanged, so a patched
    list is honoured verbatim regardless of the working directory.
    """
    policy_file = tmp_path / "elsewhere.yaml"
    policy_file.write_text(json.dumps(_VALID_POLICY))
    approve_project_file(policy_file)
    _discovery_paths(monkeypatch, policy_file)
    monkeypatch.chdir(tmp_path)

    assert PolicyManager().is_server_allowed("deny-me") is False


# === Path.home() is read at construction, not at import (Consiliency/pmcp#262) ===


def _home_with_policy(
    tmp_path_factory: pytest.TempPathFactory, name: str, policy: dict
) -> Path:
    """A fake home holding `.claude/gateway-policy.yaml`.

    `mktemp` siblings, never under `tmp_path`: `tests/conftest.py` records the
    measured reason a fake home must not nest inside the per-test tmp dir.
    """
    home = tmp_path_factory.mktemp(name)
    claude = home / ".claude"
    claude.mkdir()
    (claude / "gateway-policy.yaml").write_text(json.dumps(policy))
    return home


def test_user_policy_paths_follow_home_at_construction(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """`USER_POLICY_PATHS` must not freeze `Path.home()` at import time.

    Deliberately patches **neither** module list: the module's real state is the
    subject, exactly as `test_default_paths_follow_the_cwd_at_construction`
    treats the cwd. `pmcp.policy.policy` is imported at collection time, long
    before these `setenv`s, so on unfixed code both managers read whichever home
    was live at import and neither fake policy is found.

    Two constructions in one process is the re-homed-process case #262 names.
    """
    first = _home_with_policy(
        tmp_path_factory, "home-a", {"servers": {"denylist": ["deny-in-a"]}}
    )
    second = _home_with_policy(tmp_path_factory, "home-b", _VALID_POLICY)

    with caplog.at_level(logging.WARNING):
        monkeypatch.setenv("HOME", str(first))
        under_first = PolicyManager()
        monkeypatch.setenv("HOME", str(second))
        under_second = PolicyManager()

    assert under_first.is_server_allowed("deny-in-a") is False

    assert under_second.is_server_allowed("deny-me") is False
    assert under_second.get_max_tools_per_server() == 7
    # The first home's policy must not linger once HOME moved.
    assert under_second.is_server_allowed("deny-in-a") is True

    # Both files are USER-scoped, so neither may be consent-refused. A warning
    # here means the file was discovered but classed project-scoped.
    assert [r.message for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_patched_user_policy_list_is_honoured_over_the_live_home(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A patched allowlist wins over the live home -- the anti-naive-fix test.

    The file IS in the search list but is NOT in the patched (empty) allowlist,
    so it must be treated as project-scoped and refused by the consent gate.
    A fix that resolved `Path.home()` unconditionally would class the operator's
    real policy as ungated *inside the tests that guard S-11*.

    `DEFAULT_POLICY_PATHS` is patched to the file rather than to `[]` on
    purpose: with an empty search list nothing is discovered under ANY
    implementation and this test could not fail.
    """
    home = _home_with_policy(tmp_path_factory, "home-patched", _VALID_POLICY)
    policy_file = home / ".claude" / "gateway-policy.yaml"
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pmcp.policy.policy.USER_POLICY_PATHS", [])
    monkeypatch.setattr("pmcp.policy.policy.DEFAULT_POLICY_PATHS", [policy_file])

    with caplog.at_level(logging.WARNING):
        manager = PolicyManager()

    assert manager.is_server_allowed("deny-me") is True
    assert manager.get_max_tools_per_server() != 7

    warnings = [r.message for r in caplog.records if r.levelno >= logging.WARNING]
    assert len(warnings) == 1, warnings
    assert str(policy_file) in warnings[0]


def test_the_search_list_derives_from_the_patched_user_list(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An unpatched search list is built from the allowlist IN FORCE.

    Only `USER_POLICY_PATHS` is patched, to `[]`. The live home's policy must be
    neither loaded nor refused: if the unpatched `DEFAULT_POLICY_PATHS` spliced
    the live home instead of the effective (empty) user list, the file would be
    searched and then consent-refused, and a warning would appear.
    """
    home = _home_with_policy(tmp_path_factory, "home-derived", _VALID_POLICY)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pmcp.policy.policy.USER_POLICY_PATHS", [])

    with caplog.at_level(logging.WARNING):
        manager = PolicyManager()

    assert manager.is_server_allowed("deny-me") is True
    assert [r.message for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_a_copy_of_the_frozen_default_counts_as_patched(
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A caller that normalises the attribute must not lose its pin.

    The sentinel is object identity, and CPython returns the SAME object from
    `tuple(t)` when `t` is already a plain tuple -- so with a plain-tuple
    default, `USER_POLICY_PATHS = tuple(USER_POLICY_PATHS)` would still satisfy
    the identity check and be silently resolved against the LIVE home instead
    of the caller's pinned value. The default is a `tuple` SUBCLASS precisely so
    every copy compares as replaced. Revert that subclass and this test fails.
    """
    from pmcp.policy import policy as policy_module

    frozen = policy_module._FROZEN_USER_POLICY_PATHS
    copied = tuple(frozen)
    assert copied is not frozen, (
        "a copy of the default is identical to it -- the identity sentinel "
        "cannot distinguish a pin from the default"
    )

    home = _home_with_policy(tmp_path_factory, "home-copy", _VALID_POLICY)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr("pmcp.policy.policy.USER_POLICY_PATHS", copied)

    # The pin holds: the effective allowlist is the caller's copy, which names
    # the OLD home, not the live one.
    effective = set(policy_module._effective_user_policy_paths())
    assert effective == set(copied)
    assert not any(str(home) in str(entry) for entry in effective)


# === explicit --policy is unchanged: all three modes remain fatal ===


def test_explicit_policy_remains_fatal_for_every_mode(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"
    with pytest.raises(ValueError, match="explicit policy"):
        PolicyManager(missing)

    unparseable = tmp_path / "unparseable.json"
    unparseable.write_text("{")
    with pytest.raises(ValueError, match="explicit policy"):
        PolicyManager(unparseable)

    schema_invalid = tmp_path / "schema-invalid.json"
    schema_invalid.write_text(json.dumps({"gateway_tools": {"unknown": []}}))
    with pytest.raises(ValueError, match="explicit policy"):
        PolicyManager(schema_invalid)

    non_mapping = tmp_path / "non-mapping.yaml"
    non_mapping.write_text("- gateway.health\n")
    with pytest.raises(ValueError, match="explicit policy"):
        PolicyManager(non_mapping)
