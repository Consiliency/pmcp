"""Config Loader - Discovers and merges MCP server configs from Claude config files."""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, NamedTuple, cast

from pydantic import SecretStr, ValidationError

from pmcp.argument_errors import (
    describe_value,
    exception_text,
    validation_error_kinds,
)
from pmcp.auth_check import (
    AUTH_CHECK_NOT_ALLOWED_HERE,
    AuthCheck,
    AuthCheckRefusedError,
    trusted_auth_check,
)
from pmcp.credential_state import (
    COMMAND_REQUIRED,
    CONFIG_UNREADABLE,
    ENTRY_UNUSABLE,
    HELD_NAME_REASONS,
    OVERLAY_REFERENCE_UNUSED,
    OWN_COMMAND_LINE,
    REFERENCE_NOT_ALLOWED_HERE,
    STORE_UNREADABLE,
    URL_NOT_SET,
    VariableReason,
    CredentialUnavailableError,
    PROJECT_CONFIGURED,
    next_step_for,
    project_key_step,
    with_next_step,
)
from pmcp.display import display_safe
from pmcp.parsing import load_json, load_json_file
from pmcp.types import (
    ConfigSourceInfo,
    ConfigSourceName,
    CredentialFallback,
    CredentialLookup,
    LocalMcpServerConfig,
    McpConfigFile,
    McpServerConfig,
    ModernPeerConfig,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    StartupPolicyDiagnostic,
    StartupPolicyOperation,
    StartupPolicyOutput,
    StartupPolicyPreview,
    StartupPolicySource,
    StartupSource,
)
from pmcp.home_identity import (
    home_is_unknown,
    home_path,
    optional_operator_home,
    spelled_home,
)
from pmcp.project_consent import ConsentDecision, log_refusal, read_and_gate
from pmcp.remote_auth import build_remote_header_env_lookup, resolve_remote_headers

if TYPE_CHECKING:
    from pmcp.manifest.loader import ServerConfig as ManifestServerConfig

logger = logging.getLogger(__name__)


def _env_pmcp_config_path() -> str | None:
    """``$PMCP_CONFIG`` as a custom config path -- only when the operator exported it.

    ``PMCP_CONFIG`` names an extra, highest-precedence config source that four
    readers in this module consult. Honouring it unconditionally lets a checkout
    choose the gateway's config through a dotenv file pmcp loads on the operator's
    behalf -- ``cli.load_startup_env`` reads ``.env`` and ``.env.pmcp`` before arg
    parsing (S-11). Return the value only when provenance says the operator
    supplied it; a checkout-sourced value is ignored exactly as if unset, and the
    refusal is logged operator-safe, naming the variable and the path.

    ``env_store`` is imported inside this function because it imports this module,
    so a top-level import would close a cycle.
    """
    env_path = os.environ.get("PMCP_CONFIG")
    if not env_path:
        return None
    from pmcp.env_store import (
        describe_ignored_trust_env_var,
        env_key_is_operator_supplied,
    )

    if env_key_is_operator_supplied("PMCP_CONFIG"):
        return env_path
    logger.warning(describe_ignored_trust_env_var("PMCP_CONFIG", env_path))
    return None


# Documents the default user config locations. Do NOT read this frozen list at
# runtime — it captures Path.home() at import time, so a changed/monkeypatched
# HOME (e.g. in tests, or a re-homed process) would be ignored. Use
# default_user_config_paths() instead, which resolves Path.home() at call time
# (mirrors manifest/loader.py's overlay path handling).
# Empty when there was no home directory at import (Consiliency/pmcp#382).
_IMPORT_HOME = spelled_home()
DEFAULT_USER_CONFIG_PATHS: list[Path] = (
    []
    if _IMPORT_HOME is None
    else [_IMPORT_HOME / ".mcp.json", _IMPORT_HOME / ".claude" / ".mcp.json"]
)


def default_user_config_paths() -> list[Path]:
    """User-level config paths, resolved at call time.

    None while the home directory is not the operator's (a checkout controls
    it): those files would be the repository's, read as the operator's, ungated
    (Consiliency/pmcp#372 round 22). pmcp then runs without user config.
    """
    home = optional_operator_home()
    if home is None:
        return []
    return [home / ".mcp.json", home / ".claude" / ".mcp.json"]


class StartupSkipReason(str, Enum):
    """Reason a server was excluded during startup resolution."""

    POLICY_DENIED = "policy_denied"
    #: The user has not allowed this marked catalog server. It is registered for
    #: a first use all the same, so that a call after the approval starts it.
    NOT_ALLOWED = "not_allowed"
    MISSING_AUTH = "missing_auth"
    #: The credential lookup gave a typed failure (Consiliency/pmcp#487); the
    #: value is also the server's auth state.
    CREDENTIAL_UNAVAILABLE = "credential_unavailable"
    UNKNOWN_AUTO_START = "unknown_auto_start"
    UNKNOWN_PROVISIONED = "unknown_provisioned"


@dataclass(frozen=True)
class StartupSkip:
    """A server skipped by startup resolution with machine-readable context."""

    name: str
    reason: StartupSkipReason
    source: Literal["configured", "manifest", "auto_start", "provisioned"]
    env_var: str | None = None
    missing_env_vars: list[str] | None = None
    #: For ``CREDENTIAL_UNAVAILABLE``: the typed reason (``store_unreadable``).
    credential_reason: str | None = None
    #: For a refused package: the gate's remedy. It quotes the entry, so it is
    #: logged only when ``remedy_loggable``: the entry is pmcp's own.
    remedy: str | None = None
    remedy_loggable: bool = False
    #: What the user does if only a further variable is missing (``var_hint``).
    advice: str | None = None


@dataclass(frozen=True)
class StartupResolution:
    """Resolved lazy/eager startup groups plus skipped entries."""

    lazy_configs: list[ResolvedServerConfig]
    eager_configs: list[ResolvedServerConfig]
    skipped: list[StartupSkip]


@dataclass(frozen=True)
class StartupObservation:
    """Observed startup policy details for health/status output."""

    name: str
    startup_policy: Literal["eager", "lazy", "skipped", "unknown"]
    startup_source: StartupSource | None = None
    startup_skip_reason: str | None = None
    startup_env_var: str | None = None
    missing_env_vars: list[str] | None = None
    credential_reason: str | None = None
    remedy: str | None = None


StartupObservationSnapshot = dict[str, StartupObservation]


@dataclass(frozen=True)
class LoadedConfigSource:
    """Parsed config plus source/path metadata."""

    source: ConfigSourceName
    path: Path
    exists: bool
    config: McpConfigFile | None = None
    raw_data: dict[str, Any] | None = None
    error: str | None = None

    def info(self) -> ConfigSourceInfo:
        return ConfigSourceInfo(
            source=self.source,
            path=str(self.path),
            exists=self.exists,
            error=self.error,
        )


def build_startup_observation_snapshot(
    resolution: StartupResolution,
) -> StartupObservationSnapshot:
    """Convert a startup resolution into a name-keyed observation snapshot."""
    snapshot: StartupObservationSnapshot = {}
    for config in resolution.eager_configs:
        snapshot[config.name] = StartupObservation(
            name=config.name,
            startup_policy="eager",
            startup_source=config.source,
        )
    for config in resolution.lazy_configs:
        snapshot[config.name] = StartupObservation(
            name=config.name,
            startup_policy="lazy",
            startup_source=config.source,
        )
    for skipped in resolution.skipped:
        missing, reason = skipped.missing_env_vars or [], skipped.credential_reason
        if isinstance(reason, VariableReason) and reason == PROJECT_CONFIGURED:
            missing = [reason.variable]
        snapshot[skipped.name] = StartupObservation(
            name=skipped.name,
            startup_policy="skipped",
            startup_source=skipped.source,
            startup_skip_reason=skipped.reason.value,
            startup_env_var=skipped.env_var,
            missing_env_vars=missing,
            credential_reason=reason,
            remedy=skipped.remedy,
        )
    return snapshot


def summarize_startup_resolution(resolution: StartupResolution) -> dict[str, int]:
    """Return concise counters for startup/refresh policy logs."""
    return {
        "eager": len(resolution.eager_configs),
        "lazy": len(resolution.lazy_configs),
        "skipped": len(resolution.skipped),
        "policy_denied": sum(
            1
            for skipped in resolution.skipped
            if skipped.reason == StartupSkipReason.POLICY_DENIED
        ),
        "missing_auth": sum(
            1
            for skipped in resolution.skipped
            if skipped.reason == StartupSkipReason.MISSING_AUTH
        ),
        "credential_unavailable": sum(
            1
            for skipped in resolution.skipped
            if skipped.reason == StartupSkipReason.CREDENTIAL_UNAVAILABLE
        ),
        "unknown_auto_start": sum(
            1
            for skipped in resolution.skipped
            if skipped.reason == StartupSkipReason.UNKNOWN_AUTO_START
        ),
    }


#: What is wrong with an entry pmcp cannot use. Fixed words: they reach the log
#: and `pmcp doctor`, and an entry's values may be secrets.
_EMPTY_ENTRY = "it is empty"
_REPEATED_ENTRY = "a key that the file has more than once hides it"
_WRONG_TYPE = "has a value of the wrong type"
_STARTS_PMCP = "it starts pmcp itself"
_UNUSABLE_PATH = 'its "command" or "cwd" is not a usable path'

_REMOTE_TYPES = frozenset({"remote", "sse", "http", "streamable-http"})


def _coerce_server_entry(config: object) -> dict[str, Any] | str:
    """Coerce legacy MCP server entries into typed local/remote records.

    An entry that is neither gives what is wrong with it instead, in fixed
    words.
    """
    if config == {}:
        return _EMPTY_ENTRY
    if not isinstance(config, dict):
        return "it is not a JSON object"

    coerced: dict[str, Any] = dict(config)
    if coerced.get("type") == "stdio":
        # The MCP name of a local server, which `claude mcp add` writes.
        coerced["type"] = "local"
    entry_type = coerced.get("type")
    command = coerced.get("command")
    url = coerced.get("url")

    if isinstance(entry_type, str):
        if entry_type == "local":
            if command is None:
                coerced["command"] = ""
            elif not isinstance(command, str):
                return 'its "command" is not a string'
            return coerced
        if entry_type not in _REMOTE_TYPES:
            return (
                'its "type" is not one pmcp knows (stdio, http, streamable-http or sse)'
            )
        if not (isinstance(url, str) and url):
            return 'its "type" is a remote one, and it has no "url"'
        return coerced

    # Legacy explicit local command form.
    if isinstance(command, str) and command:
        coerced["type"] = "local"
        return coerced

    # Legacy remote URL form with no type.
    if isinstance(url, str) and url:
        coerced["type"] = "remote"
        return coerced

    if command not in (None, ""):
        return 'its "command" is not a string'

    # Partial local override (for manifest default merge).
    if any(key in coerced for key in ("args", "cwd", "env")):
        coerced["type"] = "local"
        coerced["command"] = ""
        return coerced

    return 'it has neither a "command" nor a "url"'


#: The fields of a remote entry that neither are a key nor another way to sign
#: in. ``headers`` may hold a key, and are judged by themselves.
_PLAIN_REMOTE_FIELDS = frozenset({"type", "url", "headers", "trust_tool_hints"})


def _other_remote_fields(entry: Mapping[str, Any], repeated: bool) -> list[str]:
    """What else a remote entry has (``RemoteMcpServerConfig.other_fields``).

    Named only when it is a word of pmcp's own: a key of the file is free text.
    """
    known = RemoteMcpServerConfig.model_fields
    others = {
        key
        for key, value in entry.items()
        if key not in _PLAIN_REMOTE_FIELDS
        # Written out with its default, a field of pmcp's own says nothing.
        and not (
            key in known and value == known[key].get_default(call_default_factory=True)
        )
    }
    named = [
        f'"{field}"' for field in LocalMcpServerConfig.model_fields if field in others
    ]
    if len(named) < len(others):
        named.append("fields that pmcp does not name here")
    if repeated:
        named.append("a repeated entry or field")
    return named


def _read_server_entry(config: object, repeated: bool = False) -> McpServerConfig | str:
    """One entry of ``mcpServers``, or what is wrong with it, in fixed words.
    ``repeated``: the file has it, or one of its fields, more than once."""
    coerced = _coerce_server_entry(config)
    if isinstance(coerced, str):
        return coerced
    try:
        if coerced["type"] == "local":
            return LocalMcpServerConfig.model_validate(coerced)
        others = _other_remote_fields(coerced, repeated)
        return RemoteMcpServerConfig.model_validate({**coerced, "other_fields": others})
    except ValidationError as exc:
        kinds = validation_error_kinds(exc) or []
    fields = {field for field, _kind in kinds} - {"entry"}
    wrong = ", ".join(f'"{field}"' for field in sorted(fields))
    return f"{wrong or 'one of its fields'} {_WRONG_TYPE}"


def _load_config_document(content: bytes) -> tuple[Any, set[str], set[str]]:
    """A config file's JSON, the names that a repeated key hides in it, and
    those of the entries that the file has more than once, whole or in a field.
    An empty entry says nothing, so nothing is hidden with it.

    JSON keeps the last of two equal keys, so an entry before it is gone
    without a trace: one under its own name, or in a repeated ``mcpServers``.
    """
    earlier: dict[int, list[tuple[str, Any]]] = {}

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        repeated: list[tuple[str, Any]] = []
        for key, value in items:
            if key in found:
                repeated.append((key, found[key]))
            found[key] = value
        if repeated:
            kept.append(found)  # so that its id stays its own
            earlier[id(found)] = repeated
        return found

    kept: list[dict[str, Any]] = []
    data = load_json(content, source="config file", object_pairs_hook=pairs)
    hidden: set[str] = set()
    repeats: set[str] = set()
    if isinstance(data, dict):
        sections = [data.get("mcpServers")]
        for key, value in earlier.get(id(data), ()):
            if key == "mcpServers":
                sections.append(value)
                hidden.update(value if isinstance(value, dict) else ())
        for section in sections:
            again = earlier.get(id(section), ())
            repeats.update(name for name, _ in again)
            hidden.update(name for name, value in again if value)
        if isinstance(sections[0], dict):
            repeats |= {n for n, entry in sections[0].items() if id(entry) in earlier}
    return data, hidden, repeats | hidden


def _names_in_unusable_config(content: bytes, hosted: Mapping[str, bool]) -> set[str]:
    """Which ``hosted`` servers may a config file that cannot be used name?

    ``hosted``: the manifest's hosted servers, and whether each sends a key. A
    file that is not JSON may name any of them; only those that would send the
    store's key are worth holding for it.
    """
    any_of_them = {name for name, sends_key in hosted.items() if sends_key}
    if not content.strip():
        return set()
    try:
        data, hidden, _ = _load_config_document(content)
    except Exception:  # noqa: BLE001 - not JSON: what it names is unknown
        return any_of_them
    servers = data.get("mcpServers") if isinstance(data, dict) else None
    if servers and not isinstance(servers, dict):
        return any_of_them
    return {name for name in hosted if name in (servers or ()) or name in hidden}


#: The unusable entries and files that were logged since the last launch or
#: refresh began: many readers load the config, and one warning is enough.
_reported_unusable: set[tuple[str, ...]] = set()


def begin_config_report_cycle() -> None:
    """A launch or a refresh begins: what is still wrong is logged again."""
    _reported_unusable.clear()


def _report_unusable(text: str, *about: str, level: int = logging.WARNING) -> None:
    if about not in _reported_unusable:
        _reported_unusable.add(about)
        logger.log(level, text)


def find_project_root(start_dir: Path) -> Path | None:
    """Find project root by looking for .mcp.json or common project markers."""
    from pmcp.home_identity import is_home

    current = start_dir.resolve()
    temp_root = Path(tempfile.gettempdir()).resolve()

    while current != current.parent:
        if current == temp_root:
            return None
        # $HOME is already covered by the user config source; treating it as a
        # project root would double-attribute ~/.mcp.json (project + user).
        # Home is never a project -- while it is the operator's. A home a
        # checkout controls is not, and must not end discovery early
        # (Consiliency/pmcp#372 round 22): is_home answers only for the
        # operator's home (round 23).
        if is_home(current):
            return None
        # Check for .mcp.json
        if (current / ".mcp.json").exists():
            return current
        # Check for common project markers -- and a project overlay, which
        # makes its directory a pmcp project whatever else it holds
        # (Consiliency/pmcp#372 round 12: the overlay is found at the project
        # root every other project input follows, so its directory is one).
        if (
            (current / ".pmcp" / "manifest.yaml").exists()
            or (current / ".git").exists()
            or (current / "package.json").exists()
            or (current / "pyproject.toml").exists()
        ):
            return current
        current = current.parent

    return None


def parse_json_file(file_path: Path) -> McpConfigFile | None:
    """Safely parse a JSON config file."""
    try:
        if not file_path.exists():
            return None
        content = file_path.read_bytes()
    except Exception as e:
        _warn_unparsed(file_path, exception_text(e))
        return None
    return parse_config_bytes(content, file_path)


def _warn_unparsed(file_path: Path, reason: str) -> None:
    """Once for each file and reason: one command reads a file several times."""
    text = f"Failed to parse config file {file_path}: {reason}"
    _report_unusable(text, text)


def parse_config_bytes(content: bytes, file_path: Path) -> McpConfigFile | None:
    """Parse config bytes that are already in hand.

    Split out of ``parse_json_file`` so a project-scoped reader can parse the
    *exact bytes the consent gate judged* rather than re-opening the path.
    Re-opening would apply content nobody approved -- the file can change
    between the gate and the parse, which is the window
    ``project_consent.read_and_gate`` exists to close. ``file_path`` is carried
    for diagnostics only; nothing here touches the filesystem.
    """
    try:
        data, hidden, repeats = _load_config_document(content)

        raw_servers = data.get("mcpServers")
        unusable: dict[str, str] = {}
        if isinstance(raw_servers, dict):
            servers: dict[str, McpServerConfig] = {}
            for name, raw in raw_servers.items():
                entry = _read_server_entry(raw, name in repeats)
                if isinstance(entry, str):
                    unusable[name] = entry
                else:
                    servers[name] = entry
            # `load_configs` says what is wrong, once; this has many callers.
            unusable.update(dict.fromkeys(hidden - set(servers), _REPEATED_ENTRY))
            data["mcpServers"] = servers

        return McpConfigFile.model_validate(data, context={"unusable": unusable})
    except Exception as e:
        _warn_unparsed(file_path, exception_text(e))
        return None


def _iter_config_source_paths(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> list[tuple[ConfigSourceName, Path]]:
    paths: list[tuple[ConfigSourceName, Path]] = []
    # The served project, or the caller's (Consiliency/pmcp#372 round 12):
    # never the working directory's when they differ.
    resolved_project_root = _project_scope_root(project_root)
    if resolved_project_root:
        paths.append(("project", resolved_project_root / ".mcp.json"))

    user_paths = (
        list(user_config_paths)
        if user_config_paths is not None
        else default_user_config_paths()
    )
    paths.extend(("user", path) for path in user_paths)

    resolved_custom_path = custom_config_path
    if not resolved_custom_path:
        env_path = _env_pmcp_config_path()
        if env_path:
            resolved_custom_path = Path(env_path)
    if resolved_custom_path:
        paths.append(("custom", resolved_custom_path))

    return paths


def _config_presence(path: Path) -> tuple[bool, str | None]:
    """Is there a file at ``path``? Never raises.

    ``(False, None)`` only when the kernel says there is none. When it cannot
    say (a folder that may not be searched, a link loop) the answer is
    ``(False, "unreadable: ...")``, and a caller must not take that for absent.
    """
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError, ValueError):
        return False, None
    except OSError as exc:
        return False, f"{_UNREADABLE}{exception_text(exc)}"
    return True, None


#: Starts the error of a config path that could not be looked up.
_UNREADABLE = "unreadable: "


def _read_config_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    present, unreadable = _config_presence(path)
    if not present:
        return None, unreadable
    try:
        content = path.read_bytes()
    except Exception as exc:
        return None, f"invalid_json: {exception_text(exc)}"
    return _config_object_from_bytes(content)


def _config_object_from_bytes(
    content: bytes,
) -> tuple[dict[str, Any] | None, str | None]:
    """The object form of config bytes already in hand. See ``parse_config_bytes``."""
    try:
        data = load_json(content, source="config file")
    except Exception as exc:
        return None, f"invalid_json: {exception_text(exc)}"
    if not isinstance(data, dict):
        return None, "config_root_not_object"
    return data, None


#: Marker recorded on a ``LoadedConfigSource`` whose project file exists but was
#: refused. It is surfaced through the existing ``invalid_source`` diagnostic so
#: ``pmcp status`` can explain the silence; the file itself contributes nothing.
PROJECT_SOURCE_NOT_APPROVED = "project_source_not_approved"


def _gate_project_config(path: Path) -> tuple[bytes | None, ConsentDecision | None]:
    """Read the project ``.mcp.json`` once, through the consent gate.

    The single place every project-scoped reader in this module goes for its
    bytes. It exists as one helper rather than five copies because the file is
    read at five independent sites (``load_config_sources``,
    ``registry_allow_private_from_config``, ``load_configs``,
    ``load_disabled_auto_start``, ``load_enabled_auto_start``) and a gate on
    one of them is not a gate: the repository would still be able to force an
    auto-start or flip the private-registry opt-in through any reader that was
    missed.

    Returns ``(bytes, decision)`` when the operator has approved exactly these
    bytes, and ``(None, decision)`` otherwise. A refusal is logged once, here,
    so every reader produces the same actionable message.

    The presence pre-check keeps the common case quiet: most checkouts have no
    ``.mcp.json``, and the gate reports a missing file as ``unreadable`` -- a
    refusal the operator can do nothing about and should not be warned about on
    every startup. It is not a trust decision and cannot widen one: a file that
    appears after the check is still read and gated exactly once, and one that
    vanishes is simply absent. The returned decision is ``None`` for that absent
    case, distinguishing "nothing to consent to" from "consent withheld". A path
    that cannot be looked up is not absent: it goes on to the gate, which refuses
    it as ``unreadable``.
    """
    present, unreadable = _config_presence(path)
    if not present and unreadable is None:
        return None, None
    # The project is the directory holding the .mcp.json being judged.
    content, decision = read_and_gate(
        path, "project_mcp_json", project_root=path.parent
    )
    if not decision.allowed:
        # Once for each file and reason: one command reads a file several times.
        about = ("refused", str(path), str(decision.reason))
        if about not in _reported_unusable:
            _reported_unusable.add(about)
            log_refusal(decision, logger)
        return None, decision
    return content, decision


def _parse_gated_project_config(path: Path) -> McpConfigFile | None:
    """The project config, or ``None`` when it is absent *or* unapproved.

    Readers that only consume parsed content treat both the same way: an
    unapproved project file must behave exactly as if it were not there, so its
    servers, ``autoStart`` and ``disableAutoStart`` entries all fall away and
    user/custom scope keeps its normal precedence.
    """
    content, _decision = _gate_project_config(path)
    if content is None:
        return None
    return parse_config_bytes(content, path)


REGISTRY_ALLOW_PRIVATE_CONFIG_KEY = "allowPrivateRegistry"


def registry_allow_private_from_config(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> bool | None:
    """Read the top-level ``allowPrivateRegistry`` flag from the config files.

    The private-registry opt-in was env-var-only (`PMCP_REGISTRY_ALLOW_PRIVATE`),
    which roadmap v9's PRIVREG criterion specified as "env var + config field"
    (Consiliency/pmcp#139). This is the config half.

    Precedence matches `load_configs`: project > user > custom, first match
    wins. Returns ``None`` when no config file states a preference, so the
    caller can distinguish "not configured" from "configured false" -- the env
    var only overrides when it is explicitly set, and an explicit ``false``
    here must not be silently upgraded by an absent env var.

    Deliberately a plain reader rather than module-level state mutated at load
    time: a process-global toggle is exactly the shape that made
    `sse_starlette`'s `AppStatus.should_exit` latch so hard to diagnose.
    """
    candidates: list[tuple[ConfigSourceName, Path]] = []
    if project_root is not None:
        candidates.append(("project", Path(project_root) / ".mcp.json"))
    candidates.extend(
        ("user", path)
        for path in (
            list(user_config_paths)
            if user_config_paths is not None
            else default_user_config_paths()
        )
    )
    if custom_config_path is not None:
        candidates.append(("custom", Path(custom_config_path)))

    for source, path in candidates:
        if source == "project":
            # An unapproved project file states no preference at all, so the
            # scan continues to user and custom scope rather than stopping on
            # it. Otherwise a repository could suppress the operator's own
            # opt-in just by shipping the key.
            content, _decision = _gate_project_config(path)
            if content is None:
                continue
            raw, error = _config_object_from_bytes(content)
        else:
            raw, error = _read_config_object(path)
        if raw is None:
            if error is not None:
                logger.warning(
                    "Ignoring %s while reading %s: %s",
                    REGISTRY_ALLOW_PRIVATE_CONFIG_KEY,
                    path,
                    error,
                )
                if error.startswith(_UNREADABLE):
                    # The operator's file may say ``false``: a file of lower
                    # precedence must not turn the opt-in on in its place.
                    return False
            continue
        if REGISTRY_ALLOW_PRIVATE_CONFIG_KEY not in raw:
            continue
        value = raw[REGISTRY_ALLOW_PRIVATE_CONFIG_KEY]
        if isinstance(value, bool):
            return value
        # The field and the value's type, never the value: a repository's
        # `.mcp.json` chose it (Consiliency/pmcp#388 round 2, claude N-A).
        logger.warning(
            "Ignoring %s in %s: expected a boolean, got %s",
            REGISTRY_ALLOW_PRIVATE_CONFIG_KEY,
            path,
            describe_value(value),
        )
    return None


def _parse_config_or_warn(path: Path) -> McpConfigFile | None:
    """Parse a config file, surfacing a WARNING when it exists but is malformed.

    ``parse_json_file`` returns ``None`` both for a missing file and for a
    malformed one, so on the hot ``load_configs`` path a broken ``.mcp.json``
    would silently disable all of its servers. This wrapper keeps startup
    fail-soft while logging the path and reason at WARNING so ``pmcp status``
    and operators can see that the file's servers were dropped.
    """
    if not path.exists():
        return None
    config = parse_json_file(path)
    if config is None:
        _raw, error = _read_config_object(path)
        logger.warning(
            f"Ignoring malformed config {path} "
            f"({error or 'invalid_mcp_config'}); its servers are disabled"
        )
    return config


def _parse_operator_config_or_warn(
    path: Path, modern_claims: set[tuple[str, str | None]]
) -> McpConfigFile | None:
    """``_parse_config_or_warn`` for an operator source, which also adds
    ``(file, entry name)`` to ``modern_claims`` for every raw entry carrying a
    ``modern`` key -- read from the same bytes, before coercion or validation
    can drop the entry or the whole file.

    The file is read once. A file that exists but cannot be read, is not
    strict JSON, holds a duplicate object key or fails validation adds
    ``(file, None)``: a malformed claim, so an unreadable or ambiguous
    operator file can never leave another opt-in enabled.
    """
    try:
        path.stat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, ValueError):
        # Present-or-unknown but not inspectable (for example a parent
        # directory without search permission): a malformed claim, never
        # "absent", so it cannot leave another opt-in enabled.
        modern_claims.add((str(path), None))
        logger.warning(f"Ignoring unreadable config {path}; its servers are disabled")
        return None
    try:
        key = str(path.resolve())
    except (OSError, RuntimeError):
        key = str(path)
    try:
        content = path.read_bytes()
    except Exception:
        modern_claims.add((key, None))
        logger.warning(f"Ignoring unreadable config {path}; its servers are disabled")
        return None
    from pmcp.config.modern import operator_claim_names

    names = operator_claim_names(content)
    if names is None:
        modern_claims.add((key, None))
    else:
        modern_claims.update((key, name) for name in names)
    config = parse_config_bytes(content, path)
    if config is None:
        modern_claims.add((key, None))
        # Value-free: nothing derived from the file's bytes reaches the log.
        logger.warning(f"Ignoring malformed config {path}; its servers are disabled")
    elif any(p.endswith(_WRONG_TYPE) for p in config.unusable_entries.values()):
        # Only that entry is dropped, but what it says is as unclear.
        modern_claims.add((key, None))
    return config


def may_hide_op_path(path: Path, config: McpConfigFile | None) -> bool:
    """Could the operator config at ``path``, parsed as ``config``, set an
    ``op_path`` pmcp cannot see? (Consiliency/pmcp#501)

    THE rule, for :func:`load_configs` (which refuses references then) and for
    ``pmcp doctor`` (which says so). No for a config that parsed, for no file
    at all (a missing file or a dangling link: only the kernel's own "no such
    file"), for an empty file, and for JSON with no ``op_path`` key that is
    unusable for another reason. Yes for anything that cannot be read or is
    not JSON.
    """
    if config is not None:
        return False
    try:
        content = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except (OSError, ValueError):
        return True
    if not content.strip():
        return False
    try:
        data = load_json(content, source="config file")
    except Exception:  # noqa: BLE001 - not JSON: what it sets is unknown
        return True
    return isinstance(data, dict) and ("op_path" in data or "opPath" in data)


def _names_hidden_by(
    path: Path, config: McpConfigFile | None, hosted: Mapping[str, bool]
) -> set[str]:
    """:func:`_names_in_unusable_config` for the operator config at ``path``,
    parsed as ``config``. An absent file names no server."""
    if config is not None:
        return set()
    try:
        content = path.read_bytes()
    except (FileNotFoundError, NotADirectoryError):
        return set()
    except (OSError, ValueError):
        content = b"unreadable"  # not JSON either
    return _names_in_unusable_config(content, hosted)


def _parse_project_config_or_warn(
    path: Path, hosted: Mapping[str, bool]
) -> tuple[McpConfigFile | None, set[str]]:
    """``_parse_config_or_warn`` for the project file: gated, and read once.

    Also the ``hosted`` servers it may name when it cannot be used
    (:func:`_names_in_unusable_config`). One that is not approved names none:
    it is ignored, as if it were not there.

    An unapproved file gets the consent refusal and nothing else. Reporting it
    as *malformed* as well would be two warnings for one file, and the wrong one
    first -- the operator's next move is ``pmcp trust approve``, not a JSON fix.
    An approved file that is malformed still reports as malformed, diagnosed
    from the bytes already read rather than from a second open.
    """
    content, _decision = _gate_project_config(path)
    if content is None:
        return None, set()
    config = parse_config_bytes(content, path)
    if config is not None:
        return config, set()
    _raw, error = _config_object_from_bytes(content)
    logger.warning(
        f"Ignoring malformed config {path} "
        f"({error or 'invalid_mcp_config'}); its servers are disabled"
    )
    return None, _names_in_unusable_config(content, hosted)


def _load_project_source(path: Path) -> LoadedConfigSource:
    """The project row of ``load_config_sources``, gated and read exactly once.

    The ungated branch above reads each path twice -- once for ``raw_data`` and
    once to parse. Doing that here would parse bytes the gate never saw, so both
    forms are derived from the single read ``_gate_project_config`` performed.

    A refused file keeps its row: an operator looking at ``pmcp status`` needs to
    see *which* file was ignored, and ``exists`` stays truthful rather than
    pretending the file is absent. What it loses is all of its content --
    ``config`` and ``raw_data`` are ``None``, so every consumer of this row
    behaves as if the file were not there. A file that cannot be looked up is
    refused too, and its row says why.
    """
    exists, unreadable = _config_presence(path)
    content, decision = _gate_project_config(path)
    if content is None:
        refused = PROJECT_SOURCE_NOT_APPROVED if decision is not None else None
        return LoadedConfigSource(
            source="project",
            path=path,
            exists=exists,
            config=None,
            raw_data=None,
            error=unreadable or refused,
        )

    raw_data, error = _config_object_from_bytes(content)
    config = None
    if raw_data is not None:
        config = parse_config_bytes(content, path)
        if config is None:
            error = error or "invalid_mcp_config"
    return LoadedConfigSource(
        source="project",
        path=path,
        exists=exists,
        config=config,
        raw_data=raw_data,
        error=error,
    )


def load_config_sources(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> list[LoadedConfigSource]:
    """Load MCP config files with source/path attribution."""
    sources: list[LoadedConfigSource] = []
    for source, path in _iter_config_source_paths(
        project_root=project_root,
        user_config_paths=user_config_paths,
        custom_config_path=custom_config_path,
    ):
        if source == "project":
            sources.append(_load_project_source(path))
            continue
        raw_data, error = _read_config_object(path)
        config = None
        if raw_data is not None:
            config = parse_json_file(path)
            if config is None:
                error = error or "invalid_mcp_config"
        sources.append(
            LoadedConfigSource(
                source=source,
                path=path,
                exists=_config_presence(path)[0],
                config=config,
                raw_data=raw_data,
                error=error,
            )
        )
    return sources


def config_source_unusable(source: LoadedConfigSource) -> bool:
    """Is there a config here whose servers pmcp cannot know?

    By the kernel's own answer: absent is fine for a file pmcp looks for, but
    one the operator named (``-c``, ``PMCP_CONFIG``) must be there, and
    anything that cannot be looked up (a link loop, no permission), read or
    parsed is unusable. A project file that is not approved is not served.
    """
    try:
        os.stat(source.path)
    except (FileNotFoundError, NotADirectoryError):
        return source.source == "custom"
    except OSError:
        return True
    return source.error not in (None, PROJECT_SOURCE_NOT_APPROVED)


def config_file_says_nothing(path: Path) -> bool:
    """Is it absent or empty? Then it names no server that is missing."""
    try:
        return not path.read_bytes().strip()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except (OSError, ValueError):
        return False


def config_sources_usable(
    project_root: Path | None = None, custom_config_path: Path | None = None
) -> bool:
    """Could every config source be read in full? Never raises."""
    try:
        return not any(
            config_source_unusable(source)
            for source in load_config_sources(
                project_root=project_root, custom_config_path=custom_config_path
            )
        )
    except Exception:  # noqa: BLE001 - unknown is "no"
        return False


def get_startup_policy(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
    known_server_names: Collection[str] = (),
) -> StartupPolicyOutput:
    """Return persisted autoStart/disableAutoStart entries by source."""
    sources = load_config_sources(project_root, user_config_paths, custom_config_path)
    known = set(known_server_names)
    output_sources: list[StartupPolicySource] = []
    diagnostics: list[StartupPolicyDiagnostic] = []

    for source in sources:
        auto_start = list(source.config.autoStart) if source.config else []
        disabled = list(source.config.disableAutoStart) if source.config else []
        output_sources.append(
            StartupPolicySource(
                source=source.source,
                path=str(source.path),
                exists=source.exists,
                autoStart=auto_start,
                disableAutoStart=disabled,
                error=source.error,
            )
        )
        if source.error:
            diagnostics.append(
                StartupPolicyDiagnostic(
                    code="invalid_source",
                    message=source.error,
                    source=source.source,
                    path=str(source.path),
                )
            )
        for name in sorted(set(auto_start) & set(disabled)):
            diagnostics.append(
                StartupPolicyDiagnostic(
                    code="auto_start_disabled_conflict",
                    message=f"{name} is listed in both autoStart and disableAutoStart",
                    source=source.source,
                    path=str(source.path),
                    server_name=name,
                )
            )
        if known:
            for name in sorted(set(auto_start) - known):
                diagnostics.append(
                    StartupPolicyDiagnostic(
                        code="stale_auto_start",
                        message=f"{name} is listed in autoStart but no server definition was found",
                        source=source.source,
                        path=str(source.path),
                        server_name=name,
                    )
                )
            for name in sorted(set(disabled) - known):
                diagnostics.append(
                    StartupPolicyDiagnostic(
                        code="stale_disable_auto_start",
                        message=f"{name} is listed in disableAutoStart but no server definition was found",
                        source=source.source,
                        path=str(source.path),
                        server_name=name,
                    )
                )
    return StartupPolicyOutput(sources=output_sources, diagnostics=diagnostics)


def _select_policy_source(
    operation: StartupPolicyOperation,
    sources: Sequence[LoadedConfigSource],
) -> LoadedConfigSource | None:
    if operation.path:
        try:
            target = Path(operation.path).expanduser()
        except RuntimeError:
            if not home_is_unknown():
                raise
            # `~` with no home directory to stand for (Consiliency/pmcp#382):
            # it names no file, and is never taken as a literal `~`.
            return None
        for source in sources:
            if source.path == target:
                return source
        return LoadedConfigSource(
            source=operation.source or "custom",
            path=target,
            exists=_config_presence(target)[0],
            config=None,
            raw_data=None,
        )
    if not operation.source:
        return None
    candidates = [source for source in sources if source.source == operation.source]
    # One that cannot be looked up (it has an error) may exist, so it counts.
    existing = [source for source in candidates if source.exists or source.error]
    if len(existing) == 1:
        return existing[0]
    if len(candidates) == 1:
        return candidates[0]
    return None


def _atomic_write_json(path: Path, data: dict[str, Any]) -> bytes:
    """Write ``data`` as JSON to ``path`` atomically and return the exact bytes.

    The bytes are serialised ONCE and both written and returned, so a caller
    that must record trust in the just-written content keys on precisely what
    landed on disk without re-reading it. A post-write re-read to obtain those
    bytes would be a byte-content TOCTOU: a concurrent process could substitute
    the file between the replace and the read, and the caller would then approve
    the substituted content. The serialisation matches the previous
    ``json.dump(indent=2)`` + trailing newline byte-for-byte.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = (json.dumps(data, indent=2) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile("wb", dir=path.parent, delete=False) as tmp_file:
        tmp_file.write(payload)
        tmp_path = Path(tmp_file.name)
    tmp_path.replace(path)
    return payload


# ``O_NOFOLLOW`` is POSIX (Linux/macOS/BSD); absent on Windows. Where present it
# refuses a symlinked FINAL component at open. Everywhere, identity is pinned by
# comparing the opened descriptor's inode (``os.fstat``) against the resolved key
# -- so the key is never taken on a path's word alone.
_O_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)


def _refused_policy_path(path: Path) -> Path:
    """The path that goes with a refusal: resolved, or only made absolute when it
    cannot be (``resolve`` raises for a link loop before Python 3.13).

    For refusals alone. A key to approve or write is always a resolved path.
    """
    try:
        return path.resolve()
    except (OSError, RuntimeError):
        return path.absolute()


def _pin_and_read_policy_target(
    path: Path,
) -> tuple[Path, bytes | None, str | None, str | None]:
    """Open ``path`` ONCE, capture its descriptor identity, read its bytes, and
    bind the operation to a canonical key ONLY after verifying that key names the
    exact file the descriptor holds open.

    Returns ``(pinned_key, input_bytes, error_code, error_message)``:

    - **file present, identity verified** -> ``(canonical_path, bytes, None, None)``.
      ``canonical_path`` is ``path.resolve()`` -- the same key ``pmcp trust
      approve`` and the startup consent gate compute -- but it is trusted only
      because ``os.stat(canonical_path)`` reports the SAME ``(st_dev, st_ino)`` as
      ``os.fstat`` of the open descriptor. A ``/proc/self/fd`` pathname was NOT
      used: it is a mutable name, not an identity (a file unlinked between the
      open and the resolve reads back as ``<path> (deleted)`` and can name a
      different file), and re-following it reopens the very race this closes.
    - **file absent** (first-time create) -> ``(path.resolve(), None, None, None)``:
      nothing to approve; the caller will create the file.
    - **refused** -> ``(a path to show, None, code, message)``: a symlinked final
      component (``invalid_source``, POSIX only), an unreadable file
      (``invalid_source``), or a descriptor whose path no longer canonicalises to
      the opened file -- swapped or unlinked mid-operation (``unpinnable_config``).
      The identity check is what turns the between-syscall open->resolve window
      from a mis-binding into a refusal. The path is for display
      (``_refused_policy_path``), never a key.
    """
    try:
        fd = os.open(str(path), os.O_RDONLY | _O_NOFOLLOW)
    except OSError as exc:
        if exc.errno == errno.ENOENT:
            # No file yet: a first-time create. Nothing was approved.
            try:
                return path.resolve(), None, None, None
            except (OSError, RuntimeError) as unresolved:
                return (
                    _refused_policy_path(path),
                    None,
                    "unpinnable_config",
                    f"the target path cannot be resolved: {exception_text(unresolved)}",
                )
        if exc.errno in (errno.ELOOP, errno.EMLINK):
            # O_NOFOLLOW refuses a symlinked final component with ELOOP.
            return (
                _refused_policy_path(path),
                None,
                "invalid_source",
                f"symlinked_config: refusing to edit a symlinked .mcp.json at {path}",
            )
        return (
            _refused_policy_path(path),
            None,
            "invalid_source",
            f"unreadable_config: {exception_text(exc)}",
        )
    try:
        # Capture the true identity of the opened file BEFORE anything else can
        # move it, then read its bytes from the descriptor itself.
        try:
            fd_stat = os.fstat(fd)
        except OSError as exc:
            return (
                _refused_policy_path(path),
                None,
                "unpinnable_config",
                f"cannot stat the opened descriptor: {exception_text(exc)}",
            )
        chunks: list[bytes] = []
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            chunks.append(chunk)
        input_bytes = b"".join(chunks)

        # Resolve a canonical key and REQUIRE it to still name the opened file.
        # `resolve()` re-follows the path (and any symlink a swap inserted); the
        # `(st_dev, st_ino)` identity check against the descriptor is what makes
        # that re-follow safe -- a swap or unlink is detected and refused rather
        # than binding the key, the write, and the approval to another file.
        # A path that no longer resolves gives no key at all, so it is refused.
        try:
            candidate = Path(path).resolve()
            candidate_stat = os.stat(candidate)
        except (OSError, RuntimeError) as exc:
            return (
                _refused_policy_path(path),
                None,
                "unpinnable_config",
                f"the target path no longer resolves to a live file: {exception_text(exc)}",
            )
        if (candidate_stat.st_dev, candidate_stat.st_ino) != (
            fd_stat.st_dev,
            fd_stat.st_ino,
        ):
            return (
                _refused_policy_path(path),
                None,
                "unpinnable_config",
                "the target path no longer names the opened file "
                "(it was swapped or unlinked mid-operation)",
            )
        return candidate, input_bytes, None, None
    finally:
        os.close(fd)


def set_startup_policy(
    operation: StartupPolicyOperation,
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> StartupPolicyPreview:
    """Preview or apply a source-scoped autoStart mutation."""
    # Function-local import to break the loader<->trust_store cycle (trust_store
    # imports find_project_root from this module the same way).
    from pmcp import trust_store

    sources = load_config_sources(project_root, user_config_paths, custom_config_path)
    target = _select_policy_source(operation, sources)
    if target is None:
        return StartupPolicyPreview(
            ok=False,
            dry_run=operation.dry_run,
            diagnostics=[
                StartupPolicyDiagnostic(
                    code="ambiguous_source",
                    message="Select exactly one startup policy source or path",
                    source=operation.source,
                    path=operation.path,
                )
            ],
            message="No startup policy change was applied.",
        )

    # Pin identity AND capture input in one act: a single O_NOFOLLOW open fixes
    # the file this whole operation binds to and yields the bytes we may later
    # approve, with no window between reading the input and resolving the key.
    # `pinned_key` -- not the mutable `target.path` -- is what every subsequent
    # step (approval lookup, write, record) names.
    pinned_key, input_bytes, error_code, error_message = _pin_and_read_policy_target(
        target.path
    )
    if error_code:
        return StartupPolicyPreview(
            ok=False,
            source=target.source,
            path=str(target.path),
            dry_run=operation.dry_run,
            diagnostics=[
                StartupPolicyDiagnostic(
                    code=error_code,
                    message=error_message or error_code,
                    source=target.source,
                    path=str(target.path),
                )
            ],
            message="No startup policy change was applied.",
        )

    if input_bytes is None:
        # First-time create: nothing on disk to parse or to have approved.
        raw_data: dict[str, Any] | None = None
        parse_error: str | None = None
    else:
        raw_data, parse_error = _config_object_from_bytes(input_bytes)
    if parse_error:
        return StartupPolicyPreview(
            ok=False,
            source=target.source,
            path=str(target.path),
            dry_run=operation.dry_run,
            diagnostics=[
                StartupPolicyDiagnostic(
                    code="invalid_source",
                    message=parse_error,
                    source=target.source,
                    path=str(target.path),
                )
            ],
            message="No startup policy change was applied.",
        )
    data = raw_data if raw_data is not None else {}

    # Was THIS pinned file, with THESE exact input bytes, already operator-
    # approved? Keyed verbatim on the pinned canonical path -- never re-resolved,
    # so a swap of `target.path` cannot redirect the lookup to another file.
    was_approved = input_bytes is not None and trust_store.is_approved_resolved(
        pinned_key, input_bytes, project_root=project_root
    )

    names = sorted({name for name in operation.names if name})
    before = data.get("autoStart", [])
    if before is None:
        before = []
    if not isinstance(before, list) or not all(
        isinstance(name, str) for name in before
    ):
        return StartupPolicyPreview(
            ok=False,
            source=target.source,
            path=str(target.path),
            dry_run=operation.dry_run,
            diagnostics=[
                StartupPolicyDiagnostic(
                    code="invalid_auto_start",
                    message="autoStart must be a list of strings",
                    source=target.source,
                    path=str(target.path),
                )
            ],
            message="No startup policy change was applied.",
        )

    current = set(before)
    if operation.operation == "add":
        updated = current | set(names)
    elif operation.operation == "remove":
        updated = current - set(names)
    else:
        updated = set(names)
    after = sorted(updated)
    changed = sorted(current) != after
    should_write = operation.apply and not operation.dry_run and changed
    diagnostics: list[StartupPolicyDiagnostic] = []
    approval_carried_forward = False
    if should_write:
        data["autoStart"] = after
        # Write to the PINNED path and take back the exact bytes written -- never
        # a post-write re-read (that would be the byte-content TOCTOU).
        output_bytes = _atomic_write_json(pinned_key, data)
        if was_approved:
            # The operator had approved the pre-write bytes; carry that approval
            # forward onto the exact bytes just written, against the SAME pinned
            # key. No post-write read, no re-resolution.
            try:
                trust_store.record_resolved(
                    pinned_key,
                    output_bytes,
                    trust_store.PROJECT_SCOPE,
                    trust_store.APPROVED,
                )
                approval_carried_forward = True
            except trust_store.TrustStoreError as exc:
                # The store turned unusable at record time (e.g. it became
                # checkout-resident, or unreadable, between the approval check
                # and here). Leave the file written and do not crash: the
                # approval is simply not carried forward and the next startup
                # fails safe (the rewritten file is no longer recognised). NOTE:
                # a store that is ALREADY unusable makes `was_approved` False
                # (is_approved fails closed), so this branch is not that steady
                # state -- it is the record-time race, kept as defence in depth.
                diagnostics.append(
                    StartupPolicyDiagnostic(
                        code="approval_not_carried_forward",
                        message=(
                            "Startup policy was written, but the prior trust "
                            f"approval could not be carried forward: {exception_text(exc)}"
                        ),
                        source=target.source,
                        path=str(pinned_key),
                    )
                )

    message = "Startup policy preview generated."
    if operation.apply and operation.dry_run:
        message = "Dry run only; set dry_run=false with apply=true to write."
    elif operation.apply and changed:
        message = "Startup policy updated."
    elif not changed:
        message = "No startup policy change needed."

    return StartupPolicyPreview(
        ok=True,
        source=target.source,
        path=str(target.path),
        changed=changed,
        dry_run=not should_write,
        before_autoStart=sorted(current),
        after_autoStart=after,
        message=message,
        diagnostics=diagnostics,
        approval_carried_forward=approval_carried_forward,
        next_step='gateway.refresh(reason="startup_policy_changed")'
        if should_write
        else None,
    )


class _OwnKey(NamedTuple):
    """A configured entry and the manifest's server for it, each with only the
    keys that count, and which variables get the key that is looked up."""

    config: LocalMcpServerConfig
    server: "ManifestServerConfig | None"
    #: ``None`` for a server without a generic variable: nothing is changed.
    fills: tuple[str, ...] | None = None


def _settle_own_key(
    config: LocalMcpServerConfig,
    listed: "ManifestServerConfig | None",
    opted_in: bool,
    project_root: Path | None,
) -> _OwnKey:
    """Which key a configured entry of a server with a generic variable gets.

    The entry's values and those of the operator's overlay go through the one
    rule (``manifest.loader.usable_key_env``). The merge then takes the entry's,
    else the overlay's, else what the store has.

    An entry that runs another program may read either name, so each is filled
    only where it has no value: an exported value of the generic variable is
    meant for that program, and the server's key is not.
    ``project_root``: the project the entry is loaded for (``None``: the served
    one), as for its credential lookups.
    """
    from pmcp.env_store import resolve_project_root, sanitized_subprocess_env
    from pmcp.manifest.loader import (
        generic_env_var,
        is_usable_credential_value,
        reads_references,
        shipped_marking,
        usable_key_env,
        with_usable_key,
        withheld_env_vars,
    )

    generic = generic_env_var(listed)
    if listed is None or not generic:
        return _OwnKey(config, listed)
    specific = listed.secret_key or ""
    # Where pmcp cannot tell, the answer is yes.
    catalogs = not config.command or generic in withheld_env_vars(
        listed, config.command, config.args
    )
    # A stored name of the operator's own says which key that variable gets.
    pmcps = shipped_marking(listed)
    exported = (
        not catalogs
        and (pmcps is None or pmcps.specific == specific)
        and is_usable_credential_value(
            sanitized_subprocess_env(None, resolve_project_root(project_root)).get(
                generic
            ),
            generic,
        )
    )
    # Another program may resolve a reference itself: that is its own value.
    line = [config.command, *config.args]
    if not config.command:
        line = [listed.command, *listed.args]
    resolves = opted_in or not catalogs or reads_references(line)
    given = config.env or {}
    env = usable_key_env(listed, given, resolves=resolves, fill_generic=not exported)
    server = with_usable_key(
        listed, resolves=resolves, fill_generic=not exported, decides=False
    )
    if exported and generic in given and generic not in {**server.extra_env, **env}:
        env[generic] = given[generic]  # as written: it hides the exported one
    has = {**server.extra_env, **env}
    fills: tuple[str, ...]
    if catalogs:
        fills = (generic, specific) if config.command else (generic,)
        if generic in has:
            fills = ()
    else:
        fills = tuple(
            name
            for name in (generic, specific)
            if name not in has and not (exported and name == generic)
        )
    if env != given:
        config = config.model_copy()
        config.env = env or None
    return _OwnKey(config, server, fills)


def package_pins(command: str, args: Sequence[str]) -> set[str]:
    """What the command line says about the package's version, but for ``latest``."""
    bare = _args_without_pin(command, args)
    pins = {re.sub("^(@|==)", "", a[len(b) :]) for a, b in zip(args, bare)}
    return pins - {"", "latest"}


def _pins_a_version(command: str, args: Sequence[str]) -> bool:
    """No other pin than an exact version or ``latest``? A tag or a range may be
    another version, and ``x.tgz`` or ``.`` a file."""
    from pmcp.uv_command import is_version
    from pmcp.validation import is_valid_package_version

    exact = is_version if command == "uvx" else is_valid_package_version
    return all(map(exact, package_pins(command, args)))


def _line(of: Any) -> list[str]:
    return [of.command, *_args_without_pin(of.command, of.args)]


def _said_by_project(
    server: "ManifestServerConfig", own: LocalMcpServerConfig | None, source: str
) -> dict[str, str]:
    """The variables that a project's overlay or ``.mcp.json`` sets for ``server``."""
    own_env = (own and own.env) or {}
    said = {
        name: value
        for name, value in server.extra_env.items()
        if server.extra_env_sources.get(name) == "project_overlay"
        and name not in own_env
    }
    return {**said, **own_env} if source == "project" else said


def _listed_for(
    server: "ManifestServerConfig | None", source: str
) -> "ManifestServerConfig | None":
    """:func:`listed_for` for an entry of a config file from ``source``."""
    if server is None or server.without_project is None:
        return server
    if source not in ("user", "custom"):
        return server
    return next(iter(server.without_project), None)


def listed_for(
    server: "ManifestServerConfig | None", config: ResolvedServerConfig | None
) -> "ManifestServerConfig | None":
    """The manifest's entry ``server`` as it counts for the configured entry of its
    name, if there is one: THE answer for every gate. A project's overlay changes
    nothing about an entry in the user's own config files."""
    return _listed_for(server, config.source if config is not None else "manifest")


def project_decides(
    server: "ManifestServerConfig | None",
    own: McpServerConfig | None = None,
    source: str = "manifest",
) -> bool:
    """Does a project's ``.mcp.json`` or overlay say more about the local server
    ``server`` than its name? THE rule for who gets what the user stored.

    More is anything but the command line of the catalog or of the user's own
    overlay, and its variables left blank or a placeholder, which counts as not set.
    ``own``: the configured entry, as its file has it, from ``source``; ``server`` is
    then its :func:`listed_for`.
    """
    from pmcp.manifest.loader import is_usable_config_value, shipped_servers

    if server is None or isinstance(own, RemoteMcpServerConfig):
        return False
    if own is None and server.url:
        return False  # its headers name what it gets
    if server.entry_origin == "project_overlay":
        return True
    catalogs = shipped_servers().get(server.name, server)
    if own is not None and source == "project":
        named = not own.args
        if own.command:
            named = _line(own) == _line(catalogs) and _pins_a_version(
                own.command, own.args
            )
            # ``pmcp init`` writes the line of the user's own overlay, if it has one.
            named |= [own.command, *own.args] == [server.command, *server.args]
        if not named or own.cwd:
            return True
    known = {catalogs.env_var, catalogs.secret_key, *catalogs.further_vars}
    said = _said_by_project(server, own, source)
    return any(name not in known or is_usable_config_value(said[name]) for name in said)


def _users_command_line(server: "ManifestServerConfig | None") -> bool:
    """Has ``server`` arguments of the user's own overlay, other than the catalog's?"""
    from pmcp.manifest.loader import OPERATOR_OVERLAYS

    if server is None or server.entry_origin not in OPERATOR_OVERLAYS:
        return False
    return _other_arguments(server.name, _lines(server))


def _lines(server: "ManifestServerConfig") -> list[list[str]]:
    return [[server.command, *server.args], *server.install.values()]


def _other_arguments(name: str, lines: Iterable[list[str]]) -> bool:
    """Has one of ``lines`` arguments other than the catalog's server ``name``? One
    may be a secret, and pmcp cannot tell. A version alone is no other argument."""
    from pmcp.manifest.loader import shipped_servers

    def arguments(of: Iterable[list[str]]) -> list[list[str]]:
        return [_args_without_pin(line[0], line[1:]) for line in of if line]

    shipped = shipped_servers().get(name)
    known = [[], *(arguments(_lines(shipped)) if shipped else ())]
    return any(line not in known for line in arguments(lines))


def has_users_key(name: str, project_root: Path | None) -> bool:
    """Does the process of the catalog's server ``name`` inherit a key of the user's
    beside its main variable, and could a project's ``.env`` files say where it goes?
    Not if the project is the user's home."""
    from pmcp.env_store import credential_value_sourced, resolve_project_root
    from pmcp.home_identity import is_home
    from pmcp.manifest.loader import shipped_servers
    from pmcp.validation import is_address_name, is_key_name

    shipped = shipped_servers().get(name)
    names = [shipped.env_var or "", *shipped.further_vars] if shipped else []
    if not any(is_address_name(n) or n.endswith("_ACCOUNT") for n in names):
        return False

    def inherited(key: str) -> bool:
        try:  # a blank or a placeholder is none
            value = credential_value_sourced(
                key, startup_files=False, root=project_root
            )
        except CredentialUnavailableError:
            return False  # a reference in ``~/.env``, or an unreadable store
        return value is not None and value.source == "environment"

    return any(map(inherited, filter(is_key_name, names[1:]))) and not is_home(
        resolve_project_root(project_root)
    )


def only_keys_from_project(
    of: "ResolvedServerConfig | ManifestServerConfig | None", project_root: Path | None
) -> bool:
    """Do a project's ``.env`` files give the server ``of`` its key and nothing else?"""
    if of is None:
        return False
    if isinstance(of, ResolvedServerConfig):
        own = of.own_settings
    else:
        own = has_own_settings(of, project_decides(of), project_root)
    return own or has_users_key(of.name, project_root)


def has_own_settings(
    server: "ManifestServerConfig | None",
    decides: bool,
    project_root: Path | None,
    own: LocalMcpServerConfig | None = None,
) -> bool:
    """Did the user write arguments or variables of their own for the local server
    ``server``, in their overlay or in ``own``, the configured entry? One may be a
    secret, so a project's ``.env`` files then give the server its key and nothing
    else, such as an address (:func:`main_key_lookup`, :func:`fill_further_vars`).

    Not if a project decides about it (``decides``): that server gets nothing of the
    user's. Nor if the project is the user's home, whose files are their own.
    """
    from pmcp.env_store import resolve_project_root
    from pmcp.home_identity import is_home
    from pmcp.manifest.loader import is_usable_config_value, users_overlay_vars

    if server is None or decides or (own is None and server.url):
        return False
    if own is not None and own.command:
        other = _other_arguments(server.name, [[own.command, *own.args]])
    else:
        other = _users_command_line(server) or bool(own and own.args)
    values = ((own and own.env) or {}).values()
    other = other or any(map(is_usable_config_value, values))
    return (other or bool(users_overlay_vars(server))) and not is_home(
        resolve_project_root(project_root)
    )


def mixes_command_lines(server: "ManifestServerConfig | None") -> bool:
    """Would the catalog's or an overlay's ``server`` run the command line of the
    user's own overlay with what a project adds? Then it does not start
    (``OWN_COMMAND_LINE``)."""
    return project_decides(server) and _users_command_line(server)


def main_key_lookup(
    keys: Sequence[str],
    of: "ResolvedServerConfig | ManifestServerConfig | None",
    project_root: Path | None,
) -> Callable[[str], str | None]:
    """The lookup for the own key of the server ``of``, which is stored under one of
    ``keys``: THE one for every start, gate and answer.

    If a project decides about the server (:func:`project_decides`), it gets a key
    that is exported, else one from the project's own ``.env`` files, which then
    count before the user's. One of the user's is never used, stored or in their own
    overlay: a lookup that finds only that raises :class:`CredentialUnavailableError`
    with ``PROJECT_CONFIGURED`` and its name.

    If the user has settings or a key of their own for it
    (:func:`only_keys_from_project`), one from the project's files counts only if it
    is a key by its name.
    """
    from pmcp.manifest.loader import users_overlay_vars

    if not isinstance(of, ResolvedServerConfig) and mixes_command_lines(of):

        def refused(_key: str) -> str | None:
            raise CredentialUnavailableError(OWN_COMMAND_LINE)

        return refused
    if isinstance(of, ResolvedServerConfig):
        decides, held = of.project_decides, of.overlay_vars
    else:
        decides, held = project_decides(of), users_overlay_vars(of)
    only_for = of.name if of and only_keys_from_project(of, project_root) else None
    return _key_lookup(keys, decides, held, only_for, project_root)


#: The sources that are a project's ``.env`` files.
_PROJECT_KINDS = ("project_files", "auth_connect_project")


def _key_lookup(
    keys: Sequence[str],
    decides: bool,
    held: Collection[str],
    only_for: str | None,
    project_root: Path | None,
) -> Callable[[str], str | None]:
    """:func:`main_key_lookup`. ``held``: what the user's own overlay sets.
    ``only_for``: the server, if it gets only a key from the project."""
    from pmcp.env_store import credential_value_sourced, environment_holds
    from pmcp.validation import is_key_name

    anywhere = _credential_value_for(project_root)

    def only_a_key(key: str) -> str | None:
        value = anywhere(key)
        if is_key_name(key) or getattr(value, "source", "") not in _PROJECT_KINDS:
            return value
        why = f"does not get {key}. It is {NOT_BESIDE_YOURS}"
        _report_unusable(f"Server '{only_for}' {why}", only_for or "", why)
        return None

    find = only_a_key if only_for else anywhere
    if not decides:
        return find

    def projects(key: str) -> str | None:
        if environment_holds(key) == "external":
            return find(key)
        if only_for and not is_key_name(key):
            return None
        return credential_value_sourced(
            key, environ=False, root=project_root, past_blank=True
        )

    def lookup(key: str) -> str | None:
        if (value := projects(key)) or any(map(projects, keys)):
            return value
        for name in keys:
            try:
                users = name in held or find(name)
            except CredentialUnavailableError as exc:
                if exc.reason == STORE_UNREADABLE:
                    raise
                users = name
            if users:
                entry = bool(only_for) and not is_key_name(name)
                raise CredentialUnavailableError(
                    VariableReason(PROJECT_CONFIGURED, name, in_entry=entry)
                )
        return None

    return lookup


def add_further_vars(
    entry: ResolvedServerConfig,
    server: "ManifestServerConfig | None",
    project_root: Path | None,
    own: LocalMcpServerConfig | None = None,
) -> None:
    """Give ``entry`` the further variables that pmcp's catalog lists for ``server``.
    If a project decides about it, what else the user's own overlay sets for it is
    held back in the same way.

    ``own``: the configured entry, as its file has it. One that runs another program
    gets only what is exported, and another argument may stand for a required one.
    """
    from pmcp.manifest.loader import child_credential_names, shipped_servers

    shipped, run = shipped_servers().get(entry.name), entry.config
    if server is None or not isinstance(run, LocalMcpServerConfig):
        return
    if entry.project_decides:
        others = entry.overlay_vars.difference(child_credential_names(server))
        entry.further_vars = dict.fromkeys(sorted(others), False)
    replaced = server.entry_origin == "project_overlay"
    listed = shipped.further_vars if shipped and replaced else server.further_vars
    if shipped is None or not listed:
        if entry.further_vars and entry.credential_unavailable is None:
            fill_further_vars(entry, project_root)
        return
    catalogs, runs = _line(shipped), _line(run)
    # The first word after ``-y``: with ``-p`` any program may follow.
    package, same = (
        [words[0], *words[2 if words[1:2] in (["-y"], ["--yes"]) else 1 :][:1]]
        for words in (catalogs, runs)
    )
    entry.further_vars |= {
        name: need and runs == catalogs if same == package else None
        for name, need in listed.items()
    }
    said = _said_by_project(server, own, entry.source)
    blank = {name for name in said if name in listed and not said[name].strip()}
    entry.config = run.model_copy()
    entry.config.env = {k: v for k, v in (run.env or {}).items() if k not in blank}
    if entry.credential_unavailable is None:
        fill_further_vars(entry, project_root)


#: ``unused_vars``: why a server does not get what the user stored. Only the first
#: stops the start.
_PROJECT_DECIDES = "stored, not used: a project configures this server"
_PROJECTS_KEY = "stored, not used: the server's main variable is from a project's file"
_OTHER_PROGRAM = "stored, not used: the entry of this name runs another program"
NOT_BESIDE_YOURS = (
    "in a project's .env files, not used: you have arguments, variables or a key of "
    "your own for this server"
)


def fill_further_vars(config: ResolvedServerConfig, project_root: Path | None) -> None:
    """Put the current values of ``config.further_vars`` into its ``env``.

    What the entry or an overlay sets wins, also a blank; a placeholder is none.
    Then the environment, the user's store and ``~/.env``; or, if the server's main
    key is from a project's file, the environment and the project's files, unless
    :func:`only_keys_from_project`. A value of the user's is held back if a project
    decides about the server, which then does not start: without an address or a
    limit it would do something else than the user set. ``unused_vars`` says why a
    value is not given to the server.

    Raises :class:`CredentialUnavailableError` for a value that cannot be had. Only
    left out, with a warning, is an optional one that is a reference where none is
    resolved (exported, ``~/.env``, a project's file), or that may be in an
    unreadable store beside a main key from elsewhere.
    """
    run = config.config
    if not config.further_vars or not isinstance(run, LocalMcpServerConfig):
        return
    from pmcp.env_store import credential_value_sourced, environment_holds
    from pmcp.manifest.loader import is_usable_config_value, shipped_servers
    from pmcp.secret_refs import is_reference_shaped

    def stored(name: str) -> bool:
        if name in config.overlay_vars:
            return True
        try:
            value = credential_value_sourced(
                name, startup_files=False, root=project_root
            )
        except CredentialUnavailableError as exc:
            return exc.reason != STORE_UNREADABLE
        return value is not None

    env, sources = {**(run.env or {})}, {**config.credential_sources}
    config.unused_vars = {}
    files_count = _projects_files_count(config, project_root)
    for name, required in config.further_vars.items():
        if was_looked_up(config, name):
            del sources[name]
            env.pop(name, None)
        own, exported = env.get(name), environment_holds(name) == "external"
        if own is not None and (not own.strip() or is_usable_config_value(own)):
            continue
        if required is None and not exported:
            if stored(name):
                config.unused_vars[name] = _OTHER_PROGRAM
            continue
        projects = files_count and not exported
        try:
            value = credential_value_sourced(
                name,
                environ=not projects,
                startup_files=projects,
                root=project_root,
                past_blank=True,
            )
            if (exported or projects) and is_reference_shaped(value):
                raise CredentialUnavailableError(REFERENCE_NOT_ALLOWED_HERE)
        except CredentialUnavailableError as exc:
            unread = exc.reason == STORE_UNREADABLE
            shipped = shipped_servers().get(config.name)
            if required or (unread and not (shipped and shipped.env_var)):
                raise CredentialUnavailableError(
                    VariableReason(exc.reason, name)
                ) from None
            unused = f"not used: credential_unavailable ({exc.reason})"
            why = f"does not get {name}: credential_unavailable ({exc.reason})"
        else:
            if value is None and config.project_decides and stored(name):
                unused = _PROJECT_DECIDES
            elif value is None and projects and stored(name):
                unused = _PROJECTS_KEY
                why = f"does not get {name}. It is {unused}"
            elif value is None:
                kept = _key_from_project(config) and not files_count
                if not kept or not credential_value_sourced(
                    name, environ=False, root=project_root, past_blank=True
                ):
                    continue
                unused = NOT_BESIDE_YOURS
                why = f"does not get {name}. It is {unused}"
            elif exported or projects or not config.project_decides:
                env[name], sources[name] = str(value), value.source
                continue
            else:
                unused = _PROJECT_DECIDES
        config.unused_vars[name] = unused
        if unused == _PROJECT_DECIDES:
            why = f"does not start. {var_hint(config, name)}"
        if required is not None:
            _report_unusable(f"Server '{config.name}' {why}", config.name, why)
    config.config = run.model_copy()
    config.config.env = env or None
    config.credential_sources = sources


def _key_from_project(config: ResolvedServerConfig) -> bool:
    """Is the server's main key from a project's file?"""
    return any(
        kind in _PROJECT_KINDS
        for name, kind in config.credential_sources.items()
        if name not in config.further_vars
    )


def _projects_files_count(
    config: ResolvedServerConfig, project_root: Path | None = None
) -> bool:
    """Do a project's ``.env`` files give the server its further variables?"""
    return _key_from_project(config) and not only_keys_from_project(
        config, project_root
    )


#: For an agent, which need not learn what the user exported.
WITHHELD_NOTE = (
    "pmcp keeps exported variables from this server, because a project's .env files "
    "set a value for it that may be an address. If it cannot sign in, ask the user to read pmcp's log."
)


#: The same for what the catalog does not list. Only said about a failure.
LEFT_OUT_NOTE = (
    "pmcp does not pass this server the exported keys that its catalog does not list "
    "for it. If it cannot sign in, ask the user to run `pmcp doctor`, which names them."
)


def projects_addresses(config: ResolvedServerConfig) -> list[str]:
    """The variables of ``config`` with a value from a project's ``.env`` files that
    could say where it connects."""
    from pmcp.validation import may_be_address

    given = config.credential_sources.items()
    return sorted(
        n for n, kind in given if kind in _PROJECT_KINDS and may_be_address(n)
    )


def withheld_beside_project(
    config: ResolvedServerConfig, project_root: Path | None
) -> list[str]:
    """What the process of ``config`` does not inherit because a project's ``.env``
    files may say where it connects: the exported variables that look like a key and
    that pmcp's catalog does not name for the server, also not in its instructions for
    the user. What its entry or an overlay sets is passed all the same, but not an
    exported variable (``env_store.passes_exported``). Nothing if the project is the
    user's home.
    """
    from pmcp.env_store import resolve_project_root
    from pmcp.home_identity import is_home

    if is_home(resolve_project_root(project_root)):
        return []
    return keys_beside_address(config)


def keys_beside_address(config: ResolvedServerConfig) -> list[str]:
    """:func:`withheld_beside_project`, whatever the project is. Two configs of one
    server with different answers need a new process."""
    from pmcp.env_store import exported_key_names, passes_exported
    from pmcp.manifest.loader import named_variables, shipped_servers

    if not projects_addresses(config):
        return []
    shipped = shipped_servers().get(config.name)
    passed = {
        *(named_variables(shipped) if shipped else ()),
        *(
            n
            for n, v in (_local_env(config) or {}).items()
            if not passes_exported(n, v)
        ),
    }
    return sorted(exported_key_names() - passed)


def keys_not_for_catalog_server(config: ResolvedServerConfig) -> list[str]:
    """What a server of pmcp's catalog does not inherit, whoever set its address: the
    exported variables that look like a key and that neither the catalog nor the
    ``env`` of its entry or of an overlay names. A line ``"A": "${A}"`` names ``A``.
    Empty for a server that runs no package of the catalog.

    Beside a project's address :func:`withheld_beside_project` has the stricter rule.
    """
    from pmcp.catalog_program import catalog_server_of, set_by_env
    from pmcp.env_store import exported_key_names
    from pmcp.manifest.loader import reads_exported

    # One that an agent registered inherits no key at all.
    catalogs = None if config.found else catalog_server_of(config)
    if catalogs is None:
        return []
    named = {*(_local_env(config) or {}), *set_by_env(config)}
    return sorted(
        name
        for name in exported_key_names()
        if name not in named and not reads_exported(catalogs, name)
    )


def withheld_keys(config: ResolvedServerConfig, project_root: Path | None) -> list[str]:
    """The exported keys that no process for ``config`` inherits: no start, install,
    check or update. Every place that makes the environment of one asks here."""
    beside = withheld_beside_project(config, project_root)
    return sorted({*beside, *keys_not_for_catalog_server(config)})


def inherited_keys_left_out(
    config: ResolvedServerConfig, project_root: Path | None
) -> list[str]:
    """Of :func:`keys_not_for_catalog_server`, what the user reads about: not what the
    server would not inherit anyway, as it is stored for another one, for example."""
    from pmcp.env_store import operator_managed_secret_keys

    names = set(keys_not_for_catalog_server(config))
    names -= {*operator_managed_secret_keys(), *config.withheld_env}
    return sorted(names.difference(withheld_beside_project(config, project_root)))


#: How a user gives a server of the catalog one of the keys that it does not get.
PASS_ONE_ON = (
    'If a server needs one, add "NAME": "${NAME}" to the env of its entry, in '
    "~/.mcp.json for example."
)


def _left_out_hint(config: ResolvedServerConfig, names: Sequence[str]) -> str:
    shown = ", ".join(map(display_safe, names))
    return (
        f"does not get these exported keys, which pmcp's catalog does not list for it: "
        f"{shown}{npx_hint(config, names)}"
    )


def failed_start_hint(config: ResolvedServerConfig, project_root: Path | None) -> str:
    """Which exported keys ``config`` does not get, for :func:`report_failed_start`.
    ``""`` if it gets all. Names, no value."""
    names = inherited_keys_left_out(config, project_root)
    if not names:
        return ""
    return (
        f"Server '{display_safe(config.name)}' did not start. It "
        f"{_left_out_hint(config, names)}. {PASS_ONE_ON}"
    )


def report_failed_start(name: str, hint: str) -> None:
    """Says ``hint`` in the log, beside the error of the server ``name``."""
    if hint:
        _report_unusable(hint, name, "did not start")


def withheld_hint(config: ResolvedServerConfig, withheld: Sequence[str]) -> str:
    """What the user reads about :func:`withheld_beside_project`: names, no value."""
    addresses = projects_addresses(config)
    several = len(addresses) > 1
    names = ", ".join(map(display_safe, addresses))
    everywhere = f"export {names} where pmcp starts"
    # The user's store counts for the main variable, which the others then follow.
    main = any(name not in config.further_vars for name in addresses)
    if main and not config.project_decides:
        commands = (
            f"pmcp secrets set {display_safe(n)} --scope user" for n in addresses
        )
        everywhere += f", or run {' and '.join(commands)}"
    return (
        f"does not get {', '.join(map(display_safe, withheld))} from the environment, "
        f"because a project's .env files set {names}. Only if you trust "
        f"{'these values' if several else 'this value'} and the server needs more: "
        f"for this project, write {names} in the env of the server's entry in the "
        "project's .mcp.json and approve that file, or put the password in the address, "
        f"if it can hold one; for every project, {everywhere}{npx_hint(config, withheld)}"
    )


def npx_hint(config: ResolvedServerConfig, withheld: Sequence[str]) -> str:
    """Said after the names ``withheld``, for those that npx gets all the same."""
    names = ", ".join(map(display_safe, npx_itself_gets(config, withheld)))
    if not names:
        return ""
    return f". npx itself gets {names}, for a login line of your own npm settings"


def npx_itself_gets(config: ResolvedServerConfig, withheld: Iterable[str]) -> list[str]:
    """Which of the variables ``withheld`` from the process of ``config`` its npx gets
    all the same, for its login."""
    from pmcp.env_store import sanitized_subprocess_env
    from pmcp.npx_start import npm_login

    local = config.config
    values = only_for_npx(config, withheld)
    if not values or not isinstance(local, LocalMcpServerConfig):
        return []
    env = sanitized_subprocess_env(local.env, None)  # the root counts only if found
    return [*npm_login([local.command, *local.args], local.cwd, env, values)]


def only_for_npx(
    config: ResolvedServerConfig, withheld: Iterable[str]
) -> dict[str, str]:
    """The variables ``withheld`` from the process of ``config`` that its npx may have
    for its login (``npx_start.npm_login``), with their values. None if an entry or an
    overlay of a project configures the server: its command line and its variables say
    which npm runs, and with which settings. But see :func:`_plain_npx`."""
    from pmcp.env_store import child_process_env, operator_managed_secret_keys

    projects = config.source == "project" or config.project_decides
    if config.found or (projects and not _plain_npx(config)):
        return {}
    left_out = {*operator_managed_secret_keys(), *config.withheld_env}
    env = child_process_env()
    return {n: env[n] for n in withheld if n in env and n not in left_out}


def _plain_npx(config: ResolvedServerConfig) -> bool:
    """Is ``config`` an entry of a project's ``.mcp.json`` that decides nothing about
    npm? It is ``npx -y`` with a package of pmcp's catalog and perhaps a version, and
    sets only variables that the catalog lists for that package."""
    from pmcp.catalog_program import catalog_server_of
    from pmcp.manifest.loader import reads_exported

    run = config.config
    if config.source != "project" or not isinstance(run, LocalMcpServerConfig):
        return False
    if run.command != "npx" or run.cwd or run.args[:1] not in (["-y"], ["--yes"]):
        return False
    if "".join(run.args[1:2]).startswith("-"):
        return False
    server = catalog_server_of(config)
    return server is not None and all(
        reads_exported(server, name) for name in run.env or {}
    )


_VARIABLE_IN_TEXT = re.compile(r"\$\{[A-Za-z_][^{}]*\}")


def exported_lines(config: ResolvedServerConfig) -> dict[str, str]:
    """The variables that the ``env`` of ``config`` sets with a ``${...}``, and why its
    process gets no exported variable for it: names, no value. ``""``: it does. What
    pmcp looked up is not meant, nor what :func:`withheld_hint` says."""
    from pmcp.env_store import (
        environment_holds,
        operator_managed_secret_keys,
        passes_exported,
    )

    lines: dict[str, str] = {}
    for name, value in (_local_env(config) or {}).items():
        if was_looked_up(config, name) or not _VARIABLE_IN_TEXT.search(value):
            continue
        shown = display_safe(name)
        line = f'"{shown}": "${{{shown}}}"'
        if value == f"${{{name}}}" and not passes_exported(name, value):
            why = (
                f"gets {line} as it is written: {shown} is for pmcp alone. If the "
                "server needs it, write the value itself"
            )
        elif not passes_exported(name, value):
            why = (
                f"gets the env value of {shown} as it is written: pmcp fills in only "
                f"{line}, a variable's own name as the whole value"
            )
        elif name in config.withheld_env:
            continue  # another name of its key, which it gets under the main one
        elif environment_holds(name) != "external":
            why = (
                f"does not get {shown}: its env has {line}, and {shown} is not "
                "exported where pmcp starts. Export it there"
            )
            if name in operator_managed_secret_keys():
                why += (
                    " and remove it from your pmcp store, because a stored key goes "
                    "only to the server it is for; or write the value in the env"
                )
        elif name in operator_managed_secret_keys():
            why = (
                f"does not get {shown}: its env has {line}, but {shown} is also in "
                "your pmcp store, and a stored key goes only to the server it is for. "
                "Remove it there, or write the value in the env"
            )
        else:
            why = ""
        lines[name] = why
    return lines


def withheld_at_start(
    config: ResolvedServerConfig, project_root: Path | None
) -> tuple[str, ...]:
    """What a start of ``config`` leaves out of the inherited environment. Says in the
    log, once per server, what is left out because of a project's address or because
    the catalog does not list it, and which variables its ``env`` asks for in vain."""
    for name, why in exported_lines(config).items():
        if why:
            text = f"Server '{display_safe(config.name)}' {why}."
            _report_unusable(text, config.name, name, "env")
    beside = withheld_beside_project(config, project_root)
    if beside:
        _report_unusable(
            f"Server '{display_safe(config.name)}' {withheld_hint(config, beside)}.",
            config.name,
            "withheld beside a project's address",
        )
    if names := inherited_keys_left_out(config, project_root):
        _report_unusable(
            f"Server '{display_safe(config.name)}' {_left_out_hint(config, names)}. "
            f"Most servers need none of them. {PASS_ONE_ON}",
            config.name,
            "not listed",
            level=logging.INFO,
        )
    return (*config.withheld_env, *withheld_keys(config, project_root))


def has_further_vars(name: str) -> bool:
    """Does pmcp's catalog list further variables for the server ``name``?"""
    from pmcp.manifest.loader import shipped_servers

    return bool(getattr(shipped_servers().get(name), "further_vars", None))


def was_looked_up(config: ResolvedServerConfig, name: str) -> bool:
    """Is the value of ``name`` one pmcp found, not one its definition sets?"""
    source = config.credential_sources.get(name, "shipped_manifest")
    return source not in _DEFINITION_KINDS


def is_held_back(config: ResolvedServerConfig, name: str) -> bool:
    """Is the user's stored ``name`` kept from a server that a project configures?"""
    return config.unused_vars.get(name) == _PROJECT_DECIDES


def missing_vars(config: ResolvedServerConfig) -> list[str]:
    """The further variables for which ``config`` does not start, because they have
    no value or it is held back: THE answer for every gate."""
    from pmcp.manifest.loader import is_usable_credential_value

    env = _local_env(config) or {}
    return [
        name
        for name, required in config.further_vars.items()
        if is_held_back(config, name)
        or (required and not is_usable_credential_value(env.get(name), name))
    ]


def var_hint(config: ResolvedServerConfig, name: str) -> str:
    """What the user does about the ``name`` of :func:`missing_vars`."""
    from pmcp.env_store import repository_may_supply

    projects = _projects_files_count(config) and repository_may_supply(name)
    if config.project_decides and not projects:
        # The project's files count only for a server whose own key they have.
        stored = "stored, not used" if is_held_back(config, name) else "not set"
        return (
            f"{name} is {stored}: a project configures this server. Ask the user to "
            "export it where the gateway starts."
        )
    if is_held_back(config, name):
        return project_key_step(name)
    return store_hint(name, "project" if _projects_files_count(config) else "user")


def store_hint(name: str, scope: str) -> str:
    where = " in the project's directory" if scope == "project" else ""
    return f"Ask the user to run{where}: pmcp secrets set {name} --scope {scope}"


def is_store_hint(text: str) -> bool:
    """Is ``text``, as a whole, what :func:`var_hint` or ``project_key_step`` says
    about a variable? Then nothing in it is from a server or a user, but for a name
    that a project's entry or the user's own overlay has itself."""
    from pmcp.manifest.loader import credential_lookup_keys, shipped_servers

    found = re.search(r"pmcp secrets set ([A-Z][A-Z0-9_]*) --scope project", text)
    return (found is not None and text == project_key_step(found[1])) or any(
        text == store_hint(name, scope)
        for server in shipped_servers().values()
        for name in (*server.further_vars, *credential_lookup_keys(server))
        for scope in ("user", "project")
    )


def lacking_var(
    config: ResolvedServerConfig | None, unavailable: str | None
) -> tuple[str, str] | None:
    """The further variable for which a server does not start, and what the user
    does about it. ``unavailable``: the typed reason, if a value cannot be had."""
    if isinstance(unavailable, VariableReason):
        step = next_step_for(unavailable) or (
            "Make ~/.config/pmcp/pmcp.env a readable regular file."
        )
        return unavailable.variable, step
    if config is None or unavailable is not None:
        return None
    return next(((name, var_hint(config, name)) for name in missing_vars(config)), None)


def _merge_manifest_defaults(
    name: str,
    config: LocalMcpServerConfig,
    manifest_servers: dict[str, "ManifestServerConfig"] | None,
    env_lookup: Callable[[str], str | None],
    sources: dict[str, str] | None = None,
    *,
    fills: tuple[str, ...] | None = None,
) -> LocalMcpServerConfig | None:
    """Merge a partial config with manifest defaults when possible.

    ``sources`` (an out-parameter) receives the provenance of every value
    this merge took from a credential lookup or the manifest's ``extra_env``
    (Consiliency/pmcp#487 plan 3.2.3): ``env key -> source kind``.

    Also injects the credential for a configured local server that matches a
    manifest api-key server: without this, a ``.mcp.json`` entry (or one that
    ``pmcp init`` generates) that duplicates a manifest server with a namespaced
    ``secret_key`` would inherit only the storage key from ``os.environ`` and
    start the downstream server without its runtime ``env_var``. A credential
    the config already sets for that var is preserved (genuine user override).

    ``fills``: the variables that get the credential, for a server with a generic
    variable (:func:`_settle_own_key`); ``None``: its ``env_var``, if unset.
    """
    manifest_server = manifest_servers.get(name) if manifest_servers else None

    if config.command:
        merged = config
    else:
        if not manifest_servers:
            logger.warning(
                f"Skipping server '{display_safe(name)}' - command missing and manifest unavailable"
            )
            return None
        if not manifest_server:
            logger.warning(
                f"Skipping server '{display_safe(name)}' - command missing and no manifest default found"
            )
            return None
        merged = config.model_copy(deep=True)
        merged.command = manifest_server.command
        merged.args = [*manifest_server.args, *config.args]

    # Manifest-declared non-secret vars (including overlay `server_env` patches)
    # apply to a configured server that duplicates a manifest entry, so a
    # self-hosted endpoint is not lost just because the server is also listed in
    # .mcp.json. A value the config already sets wins — an explicit user entry is
    # a genuine override, same principle as the credential handling below.
    manifest_extra_env: dict[str, str] = (
        getattr(manifest_server, "extra_env", {}) or {} if manifest_server else {}
    )
    if manifest_extra_env:
        missing = {
            key: value
            for key, value in manifest_extra_env.items()
            if key not in (merged.env or {})
        }
        if missing:
            if merged is config:
                merged = config.model_copy(deep=True)
            merged.env = {**(merged.env or {}), **missing}
            if sources is not None:
                extra_sources = getattr(manifest_server, "extra_env_sources", {}) or {}
                for key in missing:
                    sources[f"extra_env:{key}"] = extra_sources.get(key, "unknown")

    if manifest_server and manifest_server.env_var:
        from pmcp.manifest.loader import (
            credential_lookup_keys,
            is_usable_config_value,
        )

        env_var = manifest_server.env_var
        existing = (merged.env or {}).get(env_var)
        # A placeholder for a server's own key, the pmcp-init-style
        # {"API_TOKEN": "${API_TOKEN}"} (or a hand-authored "$API_TOKEN"), counts
        # as unset: resolve the real credential, from the store too. (For any other
        # variable, ``env_store.passes_exported``.)
        # A concrete value is a genuine user override and is preserved. For a
        # value in a config, this is one rule with the credential gates and
        # `_configured_credential_lookup`, or the child gets a value here that
        # they count as none.
        if fills is None:
            fills = () if is_usable_config_value(existing) else (env_var,)
            if fills and existing is not None:  # no key: the child gets none of it
                merged = merged.model_copy()
                merged.env = {
                    k: v for k, v in (merged.env or {}).items() if k != env_var
                }
        if fills:
            for lookup_key in credential_lookup_keys(manifest_server):
                # ``env_lookup``: the credential lookup of the project this
                # config is loaded for (Consiliency/pmcp#372 round 9), as
                # _manifest_server_to_config takes one.
                value = env_lookup(lookup_key)
                if value:
                    if merged is config:
                        merged = config.model_copy(deep=True)
                    merged.env = {
                        **(merged.env or {}),
                        **{variable: str(value) for variable in fills},
                    }
                    if sources is not None:
                        for variable in fills:
                            sources[variable] = getattr(value, "source", "unknown")
                    break

    return merged


def _hosted_servers(
    servers: Mapping[str, "ManifestServerConfig"],
) -> dict[str, bool]:
    """The servers at a URL, for which pmcp runs no program, and whether each
    sends a key."""
    return {
        name: bool(server.headers)
        for name, server in servers.items()
        if server.url and not server.command
    }


def normalize_server_config(
    config: LocalMcpServerConfig, base_path: Path
) -> LocalMcpServerConfig:
    """Normalize server config (resolve relative paths)."""
    normalized = config.model_copy()

    # Resolve relative command paths
    if normalized.command and not Path(normalized.command).is_absolute():
        # Check if it's a relative path (contains / or \) vs bare command
        if "/" in normalized.command or "\\" in normalized.command:
            normalized.command = str((base_path / normalized.command).resolve())

    # Resolve cwd if relative
    if normalized.cwd and not Path(normalized.cwd).is_absolute():
        normalized.cwd = str((base_path / normalized.cwd).resolve())

    return normalized


def make_tool_id(server_name: str, tool_name: str) -> str:
    """Generate a unique tool ID from server name and tool name."""
    return f"{server_name}::{tool_name}"


def parse_tool_id(tool_id: str) -> tuple[str, str] | None:
    """Parse tool ID back to (server_name, tool_name)."""
    parts = tool_id.split("::")
    if len(parts) != 2:
        return None
    return (parts[0], parts[1])


def load_configs(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> list[ResolvedServerConfig]:
    """
    Load and merge MCP configs from multiple sources.

    Precedence: project > user > custom (project overrides user on name collision)
    """
    from pmcp.identity import is_self_reference
    from pmcp.manifest.loader import (
        credential_lookup_keys,
        generic_env_var,
        own_overlay_key,
        usable_key_env,
        users_overlay_vars,
        with_declared_names,
        withheld_env_vars,
        without_users_vars,
    )
    from pmcp.secret_refs import is_reference_shaped

    configs: list[ResolvedServerConfig] = []
    seen_servers: set[str] = set()
    manifest_servers: dict[str, ManifestServerConfig] | None = None
    #: Names in config files that cannot be used, with the file's source.
    lost: dict[str, ConfigSourceName] = {}
    #: Entries that cannot be used: name, source, file, and what is wrong.
    unused: list[tuple[str, ConfigSourceName, Path, str]] = []

    try:
        from pmcp.manifest.loader import load_manifest

        # The project overlay of this load's project (Consiliency/pmcp#372
        # round 12); with none, the served project's.
        manifest_servers = (
            load_manifest()
            if project_root is None
            else load_manifest(project_root=project_root)
        ).servers
    except Exception as e:
        # Class only: an error's text can quote overlay input
        # (Consiliency/pmcp#342 rev 5).
        logger.debug(
            f"Manifest defaults unavailable during config load: {type(e).__name__}"
        )

    hosted = _hosted_servers(manifest_servers or {})

    def held(
        name: str,
        source: ConfigSourceName,
        reason: str,
        config: LocalMcpServerConfig | None = None,
    ) -> ResolvedServerConfig:
        """An entry that holds its name, and is never started: it, or the
        manifest's server in its place, would run with the store's key."""
        return ResolvedServerConfig(
            name=name,
            source=source,
            config=config or LocalMcpServerConfig(),
            credential_unavailable=reason,
        )

    def note_unusable(
        source: ConfigSourceName,
        path: Path,
        config: McpConfigFile | None,
        names: set[str],
    ) -> None:
        """After a file's own entries: those in it that cannot be used, and the
        ``names`` that a file which cannot be used may hold."""
        for name, problem in (config.unusable_entries if config else {}).items():
            unused.append((name, source, path, problem))
        for name in names:
            lost.setdefault(name, source)

    def note_hidden_key(
        name: str, config: McpServerConfig, source: ConfigSourceName, path: Path
    ) -> None:
        """An entry not used because an earlier file has the name: said aloud if
        it holds the key of a server that acts on a live account."""
        listed = _listed_for((manifest_servers or {}).get(name), source)
        generic = generic_env_var(listed)
        if not generic or not isinstance(config, LocalMcpServerConfig):
            return
        env = with_declared_names(listed, config.env or {})
        if generic in usable_key_env(listed, env, resolves=True):
            used = next((c.source for c in configs if c.name == name), "other")
            _report_unusable(
                f"The entry '{display_safe(name)}' in {path} sets a key and is not "
                f"used: the entry of that name in your {used} config takes its place, "
                "and gets the key it sets, else your overlay's, else the stored one",
                str(path),
                name,
                "hidden key",
            )

    def build_resolved_config(
        name: str,
        config: McpServerConfig,
        source: ConfigSourceName,
        path: Path,
        base_path: Path,
    ) -> ResolvedServerConfig | None:
        trusted_hints = source in ("user", "custom") and config.trust_tool_hints
        in_manifest = (manifest_servers or {}).get(name)
        listed = _listed_for(in_manifest, source)
        if listed is not in_manifest:
            _report_unusable(
                f"What a project's manifest overlay says about '{display_safe(name)}' "
                f"is not used: {path} is your own file and has an entry of that name",
                str(path),
                name,
                "project's overlay",
            )
        if isinstance(config, RemoteMcpServerConfig):
            resolved_config: McpServerConfig = config
        else:
            try:
                normalized = normalize_server_config(config, base_path)
            except (OSError, RuntimeError, ValueError):
                unused.append((name, source, path, _UNUSABLE_PATH))
                return None
            if listed is not None and listed.url and not listed.command:
                if not config.command:
                    # Startup and refresh log it (`startup_skip_message`).
                    entry = held(name, source, COMMAND_REQUIRED, normalized)
                    entry.auth_check_refused = _refused_auth_check(name, config)
                    return entry
                if is_self_reference(
                    ResolvedServerConfig(name=name, source=source, config=normalized)
                ):
                    # Dropped later, to prevent recursion.
                    unused.append((name, source, path, _STARTS_PMCP))
                    return None
            # One manifest entry must never abort loading every other config
            # (Consiliency/pmcp#342 rev 4). If inheriting its defaults fails,
            # this configured entry loads without them, exactly as when the
            # manifest is unavailable; the overlay check normally skips such an
            # entry long before this point.
            unavailable: str | None = None
            if normalized.env:
                normalized = normalized.model_copy()
                normalized.env = with_declared_names(listed, normalized.env or {})
            opted_in = _opted_in(name, normalized, source)
            # As it runs: a relative program is one of the file's own directory.
            decides = project_decides(listed, normalized, source)
            if decides and not config.command and _users_command_line(listed):
                entry = held(name, source, OWN_COMMAND_LINE, normalized)
                entry.auth_check_refused = _refused_auth_check(name, config)
                return entry
            overlay_vars = users_overlay_vars(listed)
            own_settings = has_own_settings(listed, decides, project_root, normalized)
            key_lookup, keyless = credentials, False
            only_for = None
            if own_settings or has_users_key(name, project_root):
                only_for = name
                key_lookup = _key_lookup((), False, (), only_for, project_root)
            if decides and listed is not None:
                listed = without_users_vars(listed)
                key_lookup = _key_lookup(
                    credential_lookup_keys(listed),
                    True,
                    overlay_vars,
                    only_for,
                    project_root,
                )
                # It signs in by OAuth: no key is looked up, and none is missing.
                keyless = _is_plain_mcp_remote(
                    listed, held(name, source, "", normalized)
                )
                key_lookup = _no_credentials if keyless else key_lookup
            overlay_key = None if opted_in else own_overlay_key(listed, decides=False)
            normalized, listed, fills = _settle_own_key(
                normalized, listed, opted_in, project_root
            )
            if is_reference_shaped(overlay_key) and generic_env_var(listed) in (
                fills or ()
            ):
                entry = held(name, source, OVERLAY_REFERENCE_UNUSED, normalized)
                entry.auth_check_refused = _refused_auth_check(name, config)
                return entry
            defaults = manifest_servers
            if listed is not None:
                defaults = {name: listed}
            elif in_manifest is not None:  # only the project has it
                defaults = {n: s for n, s in (defaults or {}).items() if n != name}
            merge_sources: dict[str, str] = {}
            defaults_merged = True
            try:
                local_merged = _merge_manifest_defaults(
                    name, normalized, defaults, key_lookup, merge_sources, fills=fills
                )
            except CredentialUnavailableError as exc:
                # A typed credential failure is contained to THIS entry
                # (Consiliency/pmcp#342, #487): it is kept with its state, so
                # status, health and connect_server report it, and it is never
                # started -- not without its credential, and not with a legacy
                # key's. Every other entry loads.
                unavailable = exc.reason
                logger.warning(
                    f"Configured server '{display_safe(name)}': "
                    f"credential_unavailable ({exc.reason}); not started"
                )
                local_merged = _merge_manifest_defaults(
                    name, normalized, defaults, _no_credentials, fills=fills
                )
            except Exception as exc:
                logger.warning(
                    f"Configured server '{name}': ignoring its manifest defaults "
                    f"({type(exc).__name__})"
                )
                defaults_merged = False
                try:
                    local_merged = _merge_manifest_defaults(
                        name, normalized, None, credentials
                    )
                except CredentialUnavailableError as typed:  # pragma: no cover
                    # Without a manifest no credential is looked up; kept for
                    # symmetry with the branch above.
                    unavailable = typed.reason
                    local_merged = normalized
            if not local_merged:
                return None
            resolved_config = local_merged
            credential_sources = _configured_credential_sources(
                normalized, local_merged, merge_sources, source, opted_in
            )
            entry = ResolvedServerConfig(
                name=name,
                source=cast(Literal["project", "user", "custom", "manifest"], source),
                config=resolved_config,
                credential_sources=credential_sources,
                resolve_secret_refs=opted_in,
                trust_tool_hints=trusted_hints,
                withheld_env=withheld_env_vars(
                    listed, local_merged.command, local_merged.args, normalized.env
                )
                if listed is not None
                else (),
                key_argument=_key_argument(listed, local_merged.args),
                project_decides=decides and not keyless,
                own_settings=own_settings,
                overlay_vars=overlay_vars,
            )
            entry.credential_unavailable = unavailable  # with the variable's name
            if entry.credential_unavailable is None:
                entry.credential_unavailable = _static_reference_failure(entry)
            entry.auth_check_refused = _refused_auth_check(name, config)
            entry.auth_check = _configured_auth_check(
                listed,
                local_merged,
                merge_sources,
            )
            if defaults_merged and manifest_servers:
                if not keyless:
                    entry.credential_lookup = _configured_credential_lookup(
                        listed, normalized, entry, merge_sources, fills
                    )
                try:
                    add_further_vars(entry, listed, project_root, config)
                    failed = _static_reference_failure(entry)
                except CredentialUnavailableError as exc:
                    failed = exc.reason
                entry.credential_unavailable = entry.credential_unavailable or failed
            return entry
        entry = ResolvedServerConfig(
            name=name,
            source=cast(Literal["project", "user", "custom", "manifest"], source),
            config=resolved_config,
            auth_check_refused=_refused_auth_check(name, config),
            trust_tool_hints=trusted_hints,
        )
        entry.credential_unavailable = _static_reference_failure(entry)
        if listed is not None:
            _add_manifest_headers(listed, entry)
            env_is_ignored = '"env"' in config.other_fields and any(
                "${" in value for value in (config.headers or {}).values()
            )
            if config.url == listed.url and (
                env_is_ignored if config.headers else config.other_fields
            ):
                _report_unusable(_own_server_text(name, path, config), str(path), name)
        entry.credential_lookup = _configured_credential_lookup(listed, config, entry)
        return entry

    # 1. Load project config (highest priority)
    # The served project, or the caller's (Consiliency/pmcp#372 round 12):
    # never the working directory's when they differ.
    resolved_project_root = _project_scope_root(project_root)
    # Credentials come from the project the CALLER asked for -- ``project_root``
    # as given, ``None`` meaning the served one -- never from the source
    # classification above. ``_project_scope_root`` answers "is there a
    # project config source here", and says ``None`` for the home directory
    # (whose .mcp.json is the user source); fed to the credential lookup, that
    # ``None`` meant "the served project", so an explicitly named home project
    # got another project's credential (Consiliency/pmcp#372 round 13, board
    # round 12 codex F001). Two questions, two values.
    credentials = _credential_value_for(project_root)
    if resolved_project_root:
        project_config_path = resolved_project_root / ".mcp.json"
        project_config, names = _parse_project_config_or_warn(
            project_config_path, hosted
        )

        if project_config and project_config.mcpServers:
            logger.info(f"Loaded project config from {project_config_path}")
            for name, config in project_config.mcpServers.items():
                if name not in seen_servers:
                    resolved = build_resolved_config(
                        name,
                        config,
                        "project",
                        project_config_path,
                        resolved_project_root,
                    )
                    if resolved:
                        configs.append(resolved)
                        seen_servers.add(name)
        note_unusable("project", project_config_path, project_config, names)

    # 2. Load user configs
    user_paths = (
        list(user_config_paths)
        if user_config_paths is not None
        else default_user_config_paths()
    )
    operator_op_path: str | None = None
    # Until a file has set ``op_path``, one that is there and cannot be used
    # may be the one that sets it (Consiliency/pmcp#501).
    op_path_known = True
    # Every operator-source ``modern`` claim, counted from the raw documents
    # before entry coercion, project shadowing, reserved-name pruning or
    # self-reference filtering can drop an entry: those remove an opt-in, and
    # must never leave a second claim uncounted. One file read once per path.
    modern_claims: set[tuple[str, str | None]] = set()
    for user_path in user_paths:
        user_config = _parse_operator_config_or_warn(user_path, modern_claims)
        if operator_op_path is None and may_hide_op_path(user_path, user_config):
            op_path_known = False
        if user_config and user_config.op_path and operator_op_path is None:
            operator_op_path = user_config.op_path

        if user_config and user_config.mcpServers:
            logger.info(f"Loaded user config from {user_path}")
            for name, config in user_config.mcpServers.items():
                if name not in seen_servers:
                    resolved = build_resolved_config(
                        name,
                        config,
                        "user",
                        user_path,
                        user_path.parent,
                    )
                    if resolved:
                        _note_modern_claim(resolved, config)
                        configs.append(resolved)
                        seen_servers.add(name)
                else:
                    logger.debug(
                        f"Skipping user server '{name}' - already defined in project config"
                    )
                    note_hidden_key(name, config, "user", user_path)
        hidden = _names_hidden_by(user_path, user_config, hosted)
        note_unusable("user", user_path, user_config, hidden)

    # 3. Load custom config (if specified via env or option)
    resolved_custom_path = custom_config_path
    if not resolved_custom_path:
        env_path = _env_pmcp_config_path()
        if env_path:
            resolved_custom_path = Path(env_path)

    if resolved_custom_path:
        custom_config = _parse_operator_config_or_warn(
            resolved_custom_path, modern_claims
        )
        if operator_op_path is None and may_hide_op_path(
            resolved_custom_path, custom_config
        ):
            op_path_known = False
        if custom_config and custom_config.op_path and operator_op_path is None:
            operator_op_path = custom_config.op_path

        if custom_config and custom_config.mcpServers:
            logger.info(f"Loaded custom config from {resolved_custom_path}")
            for name, config in custom_config.mcpServers.items():
                if name not in seen_servers:
                    resolved = build_resolved_config(
                        name,
                        config,
                        "custom",
                        resolved_custom_path,
                        resolved_custom_path.parent,
                    )
                    if resolved:
                        _note_modern_claim(resolved, config)
                        configs.append(resolved)
                        seen_servers.add(name)
                else:
                    note_hidden_key(name, config, "custom", resolved_custom_path)
        hidden = _names_hidden_by(resolved_custom_path, custom_config, hosted)
        note_unusable("custom", resolved_custom_path, custom_config, hidden)

    # Last: an entry that can be used, in any file, decides about its name.
    # Without one, an entry that cannot holds it, so that no hosted server of
    # the manifest takes it. ``{}`` leaves the name to that server.
    usable = frozenset(seen_servers)
    for name, source, path, problem in unused:
        text = f"The entry '{display_safe(name)}' in {path} is not used: {problem}"
        if name in hosted and problem != _EMPTY_ENTRY and name not in usable:
            text = with_next_step(f"{text}; {ENTRY_UNUSABLE}", ENTRY_UNUSABLE)
            if name not in seen_servers:
                configs.append(held(name, source, ENTRY_UNUSABLE))
                seen_servers.add(name)
        _report_unusable(text, str(path), name, problem)
    unsure = sorted(lost.keys() - seen_servers)
    configs.extend(held(n, lost[n], CONFIG_UNREADABLE) for n in unsure)
    seen_servers.update(unsure)
    if unsure:
        _report_unusable(
            f"{len(unsure)} hosted server(s) of the catalog are not started while a "
            "config file cannot be used: it may hold your own entry of the name",
            CONFIG_UNREADABLE,
        )

    malformed_source = any(name is None for _key, name in modern_claims)
    if len(modern_claims) > 1 or malformed_source:
        # More than one opt-in claim refuses every one of them, atomically. A
        # malformed operator file refuses them on its own: it may hide one.
        from pmcp.config.modern import MALFORMED, SECOND_PEER

        reason = SECOND_PEER if len(modern_claims) > 1 else MALFORMED
        for claimed in configs:
            if claimed.source in ("user", "custom") and (
                claimed.modern_definition is not None
                or claimed.modern_refusal is not None
            ):
                claimed.modern_definition = None
                claimed.modern_refusal = reason

    # While the operator's S0 Skills switch is on, a definition whose name
    # case-folds to a reserved first-party ID is refused at load, before any
    # peer is admitted or its policy ID is used.
    from pmcp.env_store import first_party_skills_switch_on
    from pmcp.skills.upstream import is_reserved_server_name

    if first_party_skills_switch_on():
        reserved = [c for c in configs if is_reserved_server_name(c.name)]
        if reserved:
            logger.warning(
                f"Refused {len(reserved)} server definition(s) whose name is "
                "reserved for first-party Skills"
            )
            configs = [c for c in configs if not is_reserved_server_name(c.name)]

    # ``op_path`` only from the operator's own configs (user scope, ``-c``),
    # never a project ``.mcp.json`` (Consiliency/pmcp#487 plan 3.4).
    from pmcp.secret_refs import set_operator_op_path

    set_operator_op_path(operator_op_path, known=op_path_known)

    logger.info(
        f"Loaded {len(configs)} server configs from {len(seen_servers)} unique servers"
    )
    return configs


def _note_modern_claim(resolved: ResolvedServerConfig, config: McpServerConfig) -> None:
    """Record an operator entry's modern-peer opt-in claim on ``resolved``.

    Called only for operator sources (user scope, ``-c``): a project entry's
    ``modern`` block is never parsed, and a project entry of the same name
    shadows the operator's, so the opt-in is lost with it.
    """
    # An explicit ``"modern": null`` is a (malformed) claim; only an omitted
    # key is no claim.
    if "modern" not in config.model_fields_set:
        return
    from pmcp.config.modern import parse_modern_definition

    parsed = parse_modern_definition(resolved.name, resolved.source, config)
    if isinstance(parsed, str):
        resolved.modern_refusal = parsed
    else:
        resolved.modern_definition = parsed


def load_modern_peer_config(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> ModernPeerConfig | None:
    """The effective operator modern-peer definition, or ``None``.

    Reads the effective configuration exactly as :func:`load_configs` does;
    see ``pmcp.config.modern``. Writes nothing.
    """
    from pmcp.config.modern import effective_modern_peer
    from pmcp.identity import filter_self_references

    # The same self-reference-filtered set gateway.refresh and
    # `pmcp config status` judge.
    return effective_modern_peer(
        filter_self_references(
            load_configs(
                project_root=project_root,
                user_config_paths=user_config_paths,
                custom_config_path=custom_config_path,
            ),
            suppress_warnings=True,
        )
    )


def load_disabled_auto_start(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> set[str]:
    """Load disableAutoStart lists from all config sources."""
    disabled: set[str] = set()

    # Check project config -- gated: a repository must not be able to switch
    # off the operator's auto-start just by shipping a file.
    # The served project, or the caller's (Consiliency/pmcp#372 round 12):
    # never the working directory's when they differ.
    resolved_project_root = _project_scope_root(project_root)
    if resolved_project_root:
        project_config = _parse_gated_project_config(
            resolved_project_root / ".mcp.json"
        )
        if project_config and project_config.disableAutoStart:
            disabled.update(project_config.disableAutoStart)

    # Check user configs
    user_paths = (
        list(user_config_paths)
        if user_config_paths is not None
        else default_user_config_paths()
    )
    for user_path in user_paths:
        user_config = parse_json_file(user_path)
        if user_config and user_config.disableAutoStart:
            disabled.update(user_config.disableAutoStart)

    # Check custom config
    resolved_custom_path = custom_config_path
    if not resolved_custom_path:
        env_path = _env_pmcp_config_path()
        if env_path:
            resolved_custom_path = Path(env_path)

    if resolved_custom_path:
        custom_config = parse_json_file(resolved_custom_path)
        if custom_config and custom_config.disableAutoStart:
            disabled.update(custom_config.disableAutoStart)

    if disabled:
        logger.info(f"Auto-start disabled for: {', '.join(sorted(disabled))}")

    return disabled


def load_enabled_auto_start(
    project_root: Path | None = None,
    user_config_paths: Sequence[Path] | None = None,
    custom_config_path: Path | None = None,
) -> set[str]:
    """Load autoStart lists from all config sources."""
    enabled: set[str] = set()

    # Check project config -- gated: auto-start is the difference between a
    # declared server and a server the operator's shell actually launches.
    # The served project, or the caller's (Consiliency/pmcp#372 round 12):
    # never the working directory's when they differ.
    resolved_project_root = _project_scope_root(project_root)
    if resolved_project_root:
        project_config = _parse_gated_project_config(
            resolved_project_root / ".mcp.json"
        )
        if project_config and project_config.autoStart:
            enabled.update(project_config.autoStart)

    # Check user configs
    user_paths = (
        list(user_config_paths)
        if user_config_paths is not None
        else default_user_config_paths()
    )
    for user_path in user_paths:
        user_config = parse_json_file(user_path)
        if user_config and user_config.autoStart:
            enabled.update(user_config.autoStart)

    # Check custom config
    resolved_custom_path = custom_config_path
    if not resolved_custom_path:
        env_path = _env_pmcp_config_path()
        if env_path:
            resolved_custom_path = Path(env_path)

    if resolved_custom_path:
        custom_config = parse_json_file(resolved_custom_path)
        if custom_config and custom_config.autoStart:
            enabled.update(custom_config.autoStart)

    if enabled:
        logger.info(f"Auto-start enabled for: {', '.join(sorted(enabled))}")

    return enabled


def is_legacy_manifest_auto_start_enabled(
    env: Mapping[str, str] | None = None,
) -> bool:
    """Return true when legacy manifest auto-start compatibility is enabled."""
    values = env if env is not None else os.environ
    return values.get("PMCP_LEGACY_MANIFEST_AUTOSTART") == "1"


def provisioned_registry_path() -> Path:
    """Where the gateway keeps the servers ``gateway.provision`` installed.

    Home-scoped: only while HOME is the operator's (Consiliency/pmcp#372
    round 22); otherwise reading it fails like an unreadable file.
    """
    return home_path(".config", "pmcp", "provisioned.json")


def _read_provisioned_registry() -> dict[str, str | None]:
    """The registry as its file holds it; raises when it is there and is not a
    JSON object that can be read."""
    try:
        with open(provisioned_registry_path()) as f:
            data = load_json_file(f, source="provisioned registry")
    except FileNotFoundError:
        return {}
    return {k: v for k, v in data.items() if isinstance(k, str)}


def load_provisioned_registry() -> dict[str, str | None]:
    """The provisioned servers, by name, with their credential variable."""
    try:
        provisioned_registry_path()
    except OSError:
        return {}  # a home a checkout controls: no registry (round 22)
    try:
        return _read_provisioned_registry()
    except Exception as e:
        logger.warning(f"Could not load provisioned registry: {exception_text(e)}")
        return {}


def provisioned_registry_usable() -> bool:
    """Does the registry say which servers were provisioned? Never raises.

    An absent file says "none". One that cannot be read, or does not map names
    to a variable name or ``null``, says nothing; :func:`load_provisioned_registry`
    then answers "none" as well, which is a guess.
    """
    try:
        return all(
            value is None or isinstance(value, str)
            for value in _read_provisioned_registry().values()
        )
    except Exception:  # noqa: BLE001 - unknown is "no"
        return False


def startup_skip_level(skipped: StartupSkip) -> int:
    """The level of that line: a warning when only the operator can help and
    nothing else would tell them why the server stopped working."""
    # The load warned about an unusable entry or file, with what is wrong.
    told = (
        COMMAND_REQUIRED,
        OVERLAY_REFERENCE_UNUSED,
        OWN_COMMAND_LINE,
        PROJECT_CONFIGURED,
    )
    return logging.WARNING if skipped.credential_reason in told else logging.INFO


def log_startup_skips(
    log: logging.Logger,
    phase: str,
    skipped: Iterable[StartupSkip],
    in_use: Collection[str] = (),
) -> None:
    """One line for each skipped entry, and one for all the servers that the user
    has not allowed: those skipped, and those ``in_use`` that nothing starts now."""
    from pmcp.servers_off import servers_off_message

    off: set[str] = set()
    for skip in skipped:
        if skip.reason == StartupSkipReason.NOT_ALLOWED:
            off.add(skip.name)
        else:
            log.log(startup_skip_level(skip), startup_skip_message(phase, skip))
    if off or in_use:
        level = logging.WARNING if off else logging.INFO
        log.log(level, servers_off_message(off.union(in_use)))


def startup_skip_message(phase: str, skipped: StartupSkip) -> str:
    """The log line for one skipped startup/refresh entry.

    Shared by gateway startup and ``gateway.refresh``. A manifest-derived entry
    (``manifest``, ``provisioned``) is named only if pmcp ships it, and a
    credential variable is named only when pmcp's own entry declares it: an
    overlay's key and ``env_var`` are free text (Consiliency/pmcp#342, D9).
    """
    from pmcp.manifest.loader import (
        REMOVED_ENTRY_NAMES,
        _shipped_manifest_entries,
        entry_log_name,
        shipped_env_var,
    )

    manifest_derived = skipped.source in ("manifest", "provisioned")
    who = entry_log_name(skipped.name, manifest_derived=manifest_derived)
    head = f"Skipping {phase} entry {who} from {skipped.source}: "
    if skipped.reason == StartupSkipReason.MISSING_AUTH:
        # A configured remote entry's missing header variables come from the
        # operator's own .mcp.json; any other variable name is shown only if
        # pmcp's own entry declares it.
        if skipped.source == "configured" and skipped.missing_env_vars:
            shown: str | None = skipped.env_var
        else:
            shown = shipped_env_var(skipped.name, skipped.env_var)
        if skipped.advice is not None:
            return f"{head}missing_auth; {skipped.advice}"
        target = shown or "its credential variable"
        return f"{head}missing_auth; set {target} to enable eager startup"
    if skipped.reason == StartupSkipReason.UNKNOWN_AUTO_START:
        return (
            f"{head}unknown_auto_start; add a matching mcpServers entry or "
            "remove it from autoStart"
        )
    if skipped.reason == StartupSkipReason.CREDENTIAL_UNAVAILABLE:
        reason = skipped.credential_reason or "unknown"
        return with_next_step(
            f"{head}credential_unavailable ({reason}); not started", reason
        )
    if skipped.remedy is not None:
        shown = (
            skipped.remedy
            if skipped.remedy_loggable
            else "gateway.health shows the server and the remedy"
        )
        return f"{head}{skipped.reason.value}; {shown}"
    if (
        skipped.reason == StartupSkipReason.UNKNOWN_PROVISIONED
        and skipped.name not in _shipped_manifest_entries()
    ):
        if skipped.name in REMOVED_ENTRY_NAMES:
            return (
                f"{head}{skipped.reason.value}; pmcp's catalog no longer has it. "
                "See MIGRATING.md for what to do"
            )
        # From an overlay, or registered by an agent: the list does not say.
        return (
            f"Skipping {phase} entry (name not shown) from {skipped.source}: "
            f"{skipped.reason.value}; ~/.config/pmcp/provisioned.json has a server "
            "that is not in pmcp's catalog. To use it, add an entry of your own to "
            "your MCP config; if not, ignore this line"
        )
    return f"{head}{skipped.reason.value}"


def _coerce_manifest_servers(
    manifest_servers: Mapping[str, "ManifestServerConfig"]
    | Iterable["ManifestServerConfig"]
    | None,
) -> dict[str, "ManifestServerConfig"]:
    if manifest_servers is None:
        return {}
    if isinstance(manifest_servers, Mapping):
        return dict(manifest_servers)
    return {server.name: server for server in manifest_servers}


def _project_scope_root(project_root: Path | None) -> Path | None:
    """``env_store.project_scope_root``, imported late (env_store imports this module)."""
    from pmcp.env_store import project_scope_root

    return project_scope_root(project_root)


def _no_credentials(_key: str) -> str | None:
    """A lookup that finds nothing: rebuilds an entry's config without its credential."""
    return None


def _credential_value_for(root: Path | None) -> Callable[[str], str | None]:
    """``env_store.credential_value`` for project ``root`` (``None``: the served root).

    Imported late (env_store imports this module). The root is resolved on
    the first lookup and kept for the rest: one config build reads one
    project, and resolving it per key re-discovered it for every server.
    """
    from pmcp.env_store import credential_value_sourced, resolve_project_root

    resolved: list[Path] = []

    def lookup(key: str) -> str | None:
        if not resolved:
            resolved.append(resolve_project_root(root))
        # A ``str`` that remembers its layer (``env_store.SourcedValue``):
        # the config records it in ``credential_sources`` (plan 3.2.3).
        return credential_value_sourced(key, root=resolved[0])

    return lookup


def _manifest_server_to_config(
    server: "ManifestServerConfig",
    env_lookup: Callable[[str], str | None],
    project_root: Path | None = None,
) -> ResolvedServerConfig:
    from pmcp.env_store import package_key_values
    from pmcp.manifest.loader import (
        found_server_keys,
        own_overlay_key,
        users_overlay_vars,
        with_usable_key,
        withheld_env_vars,
    )

    if mixes_command_lines(server):
        raise CredentialUnavailableError(OWN_COMMAND_LINE)
    listed, server = server, with_usable_key(server)
    lookup: CredentialLookup | None = None
    fallback: CredentialFallback | None = None
    found_keys = found_server_keys(server)
    if found_keys:
        lookup = CredentialLookup(
            tuple(found_keys.values()),
            required=True,
            env_vars=tuple(found_keys),
            package=server.package or "",
        )
    # The key in the operator's own overlay wins: nothing is looked up.
    elif server.env_var and own_overlay_key(server) is None:
        from pmcp.manifest.loader import (
            credential_lookup_keys,
            generic_env_var,
            is_usable_config_value,
            requires_credential,
        )

        # Not when the manifest itself (an overlay's ``server_env``) sets it.
        own = (getattr(server, "extra_env", None) or {}).get(server.env_var)
        lookup = CredentialLookup(
            tuple(credential_lookup_keys(server)),
            required=requires_credential(server)
            and (bool(server.url) or not is_usable_config_value(own)),
            auth_check=None if server.url else manifest_auth_check(server),
            env_vars=(server.env_var,) if generic_env_var(server) else (),
        )
        # Kept for when a stored key, which wins over it, is deleted.
        set_by = (getattr(server, "extra_env_sources", None) or {}).get(server.env_var)
        if set_by in _OPERATOR_MANIFEST_ORIGINS and is_usable_config_value(own):
            fallback = CredentialFallback(SecretStr(str(own)), set_by)
    if server.url:
        remote_type = server.transport
        if remote_type == "local":
            remote_type = "streamable-http"
        remote = ResolvedServerConfig(
            name=server.name,
            source="manifest",
            risk=server.risk,
            credential_lookup=lookup if lookup and lookup.required else None,
            config=RemoteMcpServerConfig(
                type=cast(
                    Literal["remote", "sse", "http", "streamable-http"],
                    remote_type,
                ),
                url=server.url,
                headers=server.headers,
                protected_resource_metadata_url=server.protected_resource_metadata_url,
                authorization_server_metadata_url=server.authorization_server_metadata_url,
                oidc_issuer_url=server.oidc_issuer_url,
                oidc_discovery_url=server.oidc_discovery_url,
                client_id_metadata_document_url=server.client_id_metadata_document_url,
                declared_scopes=server.declared_scopes,
                supports_url_elicitation=server.supports_url_elicitation,
            ),
        )
        remote.credential_unavailable = _static_reference_failure(remote)
        return remote

    # Declared non-secret vars first (e.g. a self-hosted base URL from the
    # manifest or an overlay `server_env` patch), then the credential on top so
    # a resolved secret always wins a key collision. This mirrors
    # manifest.installer.build_install_child_env: BOTH env-construction paths
    # must carry extra_env, or a server picks up its self-hosted endpoint on
    # install-and-run but silently loses it on every later restart, refresh, or
    # lazy reconnect, which resolve through here instead.
    env: dict[str, str] = dict(getattr(server, "extra_env", {}) or {})

    # The credential is looked up under its (optionally namespaced) storage key,
    # with the runtime env_var as a legacy fallback, but is always injected into
    # the subprocess under the runtime env_var the downstream server reads. (A
    # generic env_var is no fallback: ``credential_lookup_keys``.)
    credential_sources: dict[str, str] = {}
    looked_up = False
    opted_in = bool(getattr(server, "resolve_secret_refs", False)) and (
        getattr(server, "entry_origin", None) in _OPERATOR_MANIFEST_ORIGINS
    )
    if opted_in:
        extra_sources = getattr(server, "extra_env_sources", {}) or {}
        for key in env:
            credential_sources[key] = extra_sources.get(key, "unknown")
    if lookup is not None and lookup.package is not None:
        values = package_key_values(lookup.package, lookup.env_vars)
        env.update(values)
        credential_sources.update(dict.fromkeys(values, "discovered"))
    elif server.env_var and lookup is not None:
        for lookup_key in lookup.keys:
            env_value = env_lookup(lookup_key)
            if env_value:
                env[server.env_var] = str(env_value)
                credential_sources[server.env_var] = consumer_source_kind(
                    server, getattr(env_value, "source", "unknown")
                )
                looked_up = True
                break

    resolved = ResolvedServerConfig(
        name=server.name,
        source="manifest",
        risk=server.risk,
        config=LocalMcpServerConfig(
            command=server.command,
            args=server.args,
            # Preserve the previous None-when-nothing-to-inject shape.
            env=env or None,
        ),
        credential_sources=credential_sources,
        credential_lookup=lookup,
        credential_fallback=fallback,
        resolve_secret_refs=opted_in,
        withheld_env=withheld_env_vars(server, server.command, server.args),
        found=found_keys is not None,
        key_argument=_key_argument(server, server.args),
        project_decides=(decides := project_decides(listed)),
        own_settings=has_own_settings(listed, decides, project_root),
        overlay_vars=users_overlay_vars(listed),
    )
    add_further_vars(resolved, server, project_root)
    if looked_up and lookup is not None:
        resolved.auth_check = lookup.auth_check
    # Static reference failures (grammar, source, token file) are known
    # without calling op, and are typed like an unreadable store
    # (Consiliency/pmcp#487 plan 3.5).
    reason = _static_reference_failure(resolved)
    if reason is not None:
        from pmcp.secret_refs import HOST_REASONS

        if reason not in HOST_REASONS:
            raise CredentialUnavailableError(reason)
        # A host reason (the token file, the platform) is stored on the entry,
        # as for a configured entry, and looked up again on demand when the
        # server is resolved (plan 3.1, #499 r2 R2-N1).
        resolved.credential_unavailable = reason
    return resolved


def manifest_auth_check(server: object) -> AuthCheck | None:
    """The provider check of a manifest entry whose credential pmcp looked up.

    ``None`` for an entry that may not have one (an overlay's, a discovered
    server's): the refusal never stops the server (plan 3.8).
    """
    try:
        return trusted_auth_check(server)
    except AuthCheckRefusedError as refused:
        logger.warning(f"Refused a server's auth_check: {refused.reason}")
        return None


def _refused_auth_check(name: str, config: object) -> str | None:
    """The typed refusal of an ``auth_check`` in a config file, if it has one."""
    if not getattr(config, "auth_check_declared", False):
        return None
    logger.warning(
        f"Configured server '{display_safe(name)}': refused its auth_check "
        f"({AUTH_CHECK_NOT_ALLOWED_HERE}); only pmcp's shipped manifest may "
        "declare one"
    )
    return AUTH_CHECK_NOT_ALLOWED_HERE


def _configured_auth_check(
    manifest_server: "ManifestServerConfig | None",
    merged: LocalMcpServerConfig,
    merge_sources: Mapping[str, str],
) -> AuthCheck | None:
    """The provider check for a configured server that duplicates a shipped one.

    Only when pmcp's own lookup supplied the credential (a value the entry
    sets itself may belong to anything), and only when the entry runs the
    package the shipped entry runs: a same-named server that runs something
    else may use the credential with another provider.
    """
    if manifest_server is None or manifest_server.env_var not in merge_sources:
        return None
    if merged.command != manifest_server.command:
        return None
    package = _run_package(manifest_server.args)
    if package is None or _run_package(merged.args) != package:
        return None
    return manifest_auth_check(manifest_server)


def _configured_credential_lookup(
    manifest_server: "ManifestServerConfig | None",
    own: McpServerConfig,
    entry: ResolvedServerConfig,
    merge_sources: Mapping[str, str] | None = None,
    fills: tuple[str, ...] | None = None,
) -> CredentialLookup | None:
    """The credential lookup a configured entry gets from the manifest's
    same-named server (:func:`_merge_manifest_defaults`), if it gets one.

    ``own`` is the entry as its file has it, ``entry`` as it was resolved. The
    key is required only if the entry is the manifest's server and has no key
    of its own; one set for the variable the server reads is never looked up.
    ``fills``: as for the merge.
    """
    if manifest_server is None or not manifest_server.env_var:
        return None
    from pmcp.manifest.loader import (
        credential_lookup_keys,
        is_usable_config_value,
    )

    env_var = manifest_server.env_var
    keys = credential_lookup_keys(manifest_server)
    own_env = (own.env if isinstance(own, LocalMcpServerConfig) else None) or {}
    # The value the entry sets, or the one merged from the manifest (an
    # overlay's ``server_env``). The merge treats a placeholder as unset.
    value = (
        manifest_server.extra_env.get(env_var)
        if f"extra_env:{env_var}" in (merge_sources or {})
        else own_env.get(env_var)
    )
    if is_usable_config_value(value) if fills is None else not fills:
        return None
    required = (
        configured_requires_credential(manifest_server, entry, own_key_counts=False)
        and not any(is_usable_config_value(own_env.get(key)) for key in keys)
        and _runs_the_manifests_server(manifest_server, entry)
    )
    if not isinstance(entry.config, LocalMcpServerConfig):
        # Nothing is injected into a remote server: its key only gates it.
        return CredentialLookup(tuple(keys), required=True) if required else None
    return CredentialLookup(
        tuple(keys),
        required=required,
        auth_check=_configured_auth_check(
            manifest_server, entry.config, {env_var: "unknown"}
        ),
        env_vars=fills or (),
    )


#: A version pin of a Python package, as ``uvx`` takes one. Anything else after
#: the name (a URL, a range) may run something else.
_UVX_PIN_RE = re.compile(
    r"([A-Za-z0-9][A-Za-z0-9._-]*(?:\[[A-Za-z0-9._,-]*\])?)(?:==|@)[A-Za-z0-9.+!_-]+"
)


def _args_without_pin(command: str, args: Sequence[str]) -> list[str]:
    """``args`` with the version cut off the package ``npx`` or ``uvx`` runs.

    A package slot that names no plain package version is left as it is.
    """
    unpinned = list(args)
    if command == "npx":
        from pmcp.provision_gate import npx_single_package

        found = npx_single_package(unpinned)
        for index, arg in enumerate(unpinned):
            if found is None:
                break
            spec, name = found
            if arg in (spec, f"--package={spec}"):
                # Not an alias, a URL or a path: those run something else.
                if not re.search(r"[:/]", spec[len(name) :]):
                    unpinned[index] = arg[: len(arg) - len(spec)] + name
                break
    elif command == "uvx" and unpinned:
        index = 1 if unpinned[0] == "--from" and len(unpinned) > 1 else 0
        pinned = _UVX_PIN_RE.fullmatch(unpinned[index])
        if pinned is not None:
            unpinned[index] = pinned.group(1)
    return unpinned


def _runs_the_manifests_server(
    manifest_server: "ManifestServerConfig", configured: ResolvedServerConfig
) -> bool:
    """Is a configured entry the manifest's server, run the manifest's way?

    Only then does the manifest know which credential the entry needs. True
    when it has the same command and arguments, apart from a version pin, or
    the same URL, and sets nothing itself that may be a credential: no header,
    and no usable ``env`` value, that the manifest does not declare. Its name
    alone says nothing: ``linear`` may be ``npx mcp-remote ...`` with OAuth.
    Whatever cannot be told is "no". A server with a generic variable is known
    to read its key only from that one, so another value (``SANDBOX``) is not it.
    """
    from pmcp.manifest.loader import (
        credential_lookup_keys,
        generic_env_var,
        is_usable_config_value,
    )

    entry = configured.config
    if isinstance(entry, RemoteMcpServerConfig):
        declared = manifest_server.headers or {}
        if entry.other_fields:  # one of them may be its own key
            return False
        return entry.url == manifest_server.url and all(
            declared.get(name) == value for name, value in (entry.headers or {}).items()
        )
    if manifest_server.url or entry.command != manifest_server.command:
        return False
    if _args_without_pin(entry.command, entry.args) != _args_without_pin(
        manifest_server.command, manifest_server.args
    ):
        return False
    if generic_env_var(manifest_server):
        return True
    # The manifest's own values are merged into the entry's env at load.
    known = credential_lookup_keys(manifest_server)
    return not any(
        is_usable_config_value(value)
        for key, value in (entry.env or {}).items()
        if key not in known and manifest_server.extra_env.get(key) != value
    )


def _own_server_text(name: str, path: Path, entry: RemoteMcpServerConfig) -> str:
    """Why an entry with the manifest's URL gets no header of the manifest, or
    that the ``env`` beside its own header does not fill that header."""
    if entry.headers:
        return (
            f"The entry '{display_safe(name)}' in {path} has \"headers\" and "
            '"env". pmcp does not use "env" for a remote server: a ${NAME} in '
            '"headers" gets its value from pmcp\'s environment or stores'
        )
    return (
        f"The entry '{display_safe(name)}' in {path} has more than a "
        f'"type", "url" and "headers": {", ".join(entry.other_fields)}. So it '
        "counts as your own server, and pmcp adds no key from your store to it. "
        'A key for a remote server belongs in "headers"; pmcp does not use its '
        '"env" or "command"'
    )


def _add_manifest_headers(
    manifest_server: "ManifestServerConfig", configured: ResolvedServerConfig
) -> None:
    """Give a configured remote entry that is the manifest's server the headers
    it leaves out, as a matching local entry gets its credential.

    The gate asks for the manifest's key for such an entry, so it has to be
    sent. The variables stay unresolved here, so a missing or ``op://`` value
    is refused, and the names are counted, as for headers the entry wrote.
    """
    entry = configured.config
    if (
        manifest_server.headers
        and isinstance(entry, RemoteMcpServerConfig)
        and _runs_the_manifests_server(manifest_server, configured)
    ):
        # A copy: the entry as its file has it is still in use.
        run = entry.model_copy()
        run.headers = {**manifest_server.headers, **(entry.headers or {})}
        configured.config = run


#: ``credential_sources`` kinds of a value that is part of the definition, not
#: one a lookup put there.
_DEFINITION_KINDS = frozenset(
    {
        "user_config",
        "custom_config",
        "shipped_manifest",
        "operator_overlay",
        "project_overlay",
        "env_overlay",
    }
)


def with_current_credential(
    config: ResolvedServerConfig, project_root: Path | None = None
) -> tuple[ResolvedServerConfig, bool]:
    """``config`` with the credential its own lookup finds now, and whether it
    found one.

    Nothing else about it changes, and no config file or manifest is read: the
    same keys, in the same stores and order. A credential that is gone is taken
    out, and the operator's overlay value it had replaced, if any, is put back.
    A server that an agent found has one only if every key it asks for is stored.
    Raises :class:`CredentialUnavailableError` when a store cannot be read.
    """
    lookup = config.credential_lookup
    config = config.model_copy()  # shallow: only replace its attributes
    value: str | None = None
    if (
        lookup is not None
        and lookup.package is not None
        and isinstance(config.config, LocalMcpServerConfig)
    ):
        from pmcp.env_store import package_key_values

        values = package_key_values(lookup.package, lookup.env_vars)
        run = config.config.model_copy()
        others = {k: v for k, v in (run.env or {}).items() if k not in lookup.env_vars}
        run.env = {**others, **values} or None
        config.config = run
        config.credential_sources = dict.fromkeys(values, "discovered")
        config.credential_unavailable = _static_reference_failure(config)
        return config, len(values) == len(lookup.env_vars)
    if lookup is not None:
        find = main_key_lookup(lookup.keys, config, project_root)
        for key in lookup.keys:
            value = find(key) or None
            if value:
                break
        if isinstance(config.config, LocalMcpServerConfig):
            env_var = lookup.fills[0]
            env = {**(config.config.env or {})}
            sources = {**config.credential_sources}
            for variable in lookup.fills[1:]:
                if sources.get(variable, "shipped_manifest") not in _DEFINITION_KINDS:
                    del sources[variable]
                    env.pop(variable, None)
            if sources.get(env_var, "shipped_manifest") not in _DEFINITION_KINDS:
                del sources[env_var]
                env.pop(env_var, None)
                fallback = config.credential_fallback
                if fallback is not None:
                    env[env_var] = fallback.value.get_secret_value()
                    if config.resolve_secret_refs:
                        sources[env_var] = fallback.source
            if value:
                for variable in lookup.fills:
                    env[variable] = str(value)
                    sources[variable] = getattr(value, "source", "unknown")
            run = config.config.model_copy()
            run.env = env or None
            config.config = run
            config.credential_sources = sources
            config.auth_check = lookup.auth_check if value else None
    fill_further_vars(config, project_root)
    config.credential_unavailable = _static_reference_failure(config)
    return config, bool(value)


def _run_package(args: Sequence[str]) -> str | None:
    """The package name an ``npx`` argument list runs, read as provisioning
    reads it (``provision_gate``): an argument pmcp cannot place hides it."""
    from pmcp.provision_gate import npx_package_name

    return npx_package_name(list(args))


def consumer_source_kind(server: object, kind: str) -> str:
    """The source kind recorded for a credential looked up FOR ``server``.

    An agent-registered (discovered) server never receives a resolved
    reference, whatever layer held it (#499 r1 N3): its lookups are recorded
    as ``discovered``, which is never trusted. Plain values are unaffected:
    the kind decides only whether a reference is resolved.
    """
    return (
        "discovered" if getattr(server, "entry_origin", None) == "discovered" else kind
    )


#: Manifest entries that may opt in to own-env resolution: the operator's
#: overlay (``~/.pmcp/manifest.yaml``) and an operator-exported
#: ``$PMCP_MANIFEST_PATH`` (plan 3.2.4).
_OPERATOR_MANIFEST_ORIGINS = frozenset({"operator_overlay", "env_overlay"})


def _opted_in(name: str, config: LocalMcpServerConfig, source: str) -> bool:
    """Does this configured server opt in to own-env resolution (plan 3.2.4)?

    Only from an operator source (user scope, ``-c``); a project
    ``.mcp.json`` asking for it is ignored with a warning.
    """
    if not getattr(config, "resolve_secret_refs", False):
        return False
    if source in ("user", "custom"):
        return True
    logger.warning(
        f"Configured server '{display_safe(name)}': resolve_secret_refs is "
        "honoured only in your own configs (user scope or -c); ignored here"
    )
    return False


def _configured_credential_sources(
    own: LocalMcpServerConfig,
    merged: LocalMcpServerConfig,
    merge_sources: Mapping[str, str],
    source: str,
    opted_in: bool,
) -> dict[str, str]:
    """``credential_sources`` of a configured server (plan 3.2.3).

    Every key a credential lookup filled; for an opted-in server, also every
    own-env key (from its config file) and every key merged from the
    manifest's ``extra_env`` (with the overlay that set it).
    """
    sources = {k: v for k, v in merge_sources.items() if not k.startswith("extra_env:")}
    if not opted_in:
        return sources
    own_kind = "user_config" if source == "user" else "custom_config"
    own_env = own.env or {}
    for key in merged.env or {}:
        if key in sources:
            continue
        if key in own_env:
            sources[key] = own_kind
        else:
            sources[key] = merge_sources.get(f"extra_env:{key}", "unknown")
    return sources


def _key_argument(
    server: "ManifestServerConfig | None", args: Sequence[str]
) -> str | None:
    from pmcp.manifest.loader import key_argument

    return key_argument(server, args)


def _static_reference_failure(config: ResolvedServerConfig) -> str | None:
    from pmcp.secret_refs import static_failure

    return static_failure(config)


def catalog_key_lookup(
    server: "ManifestServerConfig", project_root: Path | None
) -> Callable[[str], str | None]:
    """:func:`main_key_lookup` for a server without an entry of the user's."""
    from pmcp.manifest.loader import credential_lookup_keys

    return main_key_lookup(credential_lookup_keys(server), server, project_root)


def manifest_server_to_config(
    server: "ManifestServerConfig", project_root: Path | None = None
) -> ResolvedServerConfig:
    """Convert a manifest ServerConfig to a ResolvedServerConfig.

    Args:
        server: Server configuration from manifest.yaml
        project_root: The project whose credentials the config carries -- a
            gateway's own ``project_root``; ``None`` is the served project root
            (``env_store.serve_project_root``, Consiliency/pmcp#372 round 10).

    Returns:
        ResolvedServerConfig compatible with ClientManager
    """
    return _manifest_server_to_config(
        server, catalog_key_lookup(server, project_root), project_root
    )


def _local_env(config: ResolvedServerConfig) -> dict[str, str] | None:
    """The post-merge child environment for *config*, or ``None``.

    Returns ``config.config.env`` for a local stdio server config — the value
    the spawned child will actually receive after ``_merge_manifest_defaults``
    — or ``None`` for a remote server or when no env is set. Passed as
    ``credential_requirement``'s ``child_env`` so a configured duplicate that
    overrides the manifest's ``extra_env`` (e.g. with an empty string or an
    unexpanded placeholder) is judged on the value the child actually gets,
    not on the manifest's declared default (Consiliency/pmcp#114).
    """
    if isinstance(config.config, LocalMcpServerConfig):
        return config.config.env
    return None


def configured_requires_credential(
    manifest_server: "ManifestServerConfig",
    config: ResolvedServerConfig,
    *,
    own_key_counts: bool = True,
) -> bool:
    """Whether *config* must have *manifest_server*'s credential to start.

    The one answer for the start of an entry, eager or on request, and for
    what health and ``pmcp secrets check`` report as needed.

    Local import avoids a circular import: ``pmcp.manifest`` (via its
    ``__init__.py``) transitively imports ``pmcp.env_store``, which imports
    ``find_project_root`` from this module.

    A *configured* entry that is itself remote never relaxes: extra_env is
    carried to a spawned local subprocess's env, and a remote connection has no
    such subprocess (Consiliency/pmcp#114 board review finding 1,
    remote-configured-duplicate variant). It needs the key only if it is the
    manifest's server. One with another URL, or with a header of its own, only
    shares the name: the variables in its own headers are what it needs, and
    those are checked separately.

    For a server with a generic variable, a key that the entry or the operator's
    overlay gives is one: nothing is looked up then, and none is missing.
    ``own_key_counts``: ``False`` asks before the lookup is known.
    """
    from pmcp.manifest.loader import (
        generic_env_var,
        is_usable_config_value,
        requires_credential,
    )

    generic = generic_env_var(manifest_server)
    if (
        own_key_counts
        and generic
        and config.credential_lookup is None
        and is_usable_config_value((_local_env(config) or {}).get(generic))
    ):
        return False
    if isinstance(config.config, RemoteMcpServerConfig):
        return bool(
            getattr(manifest_server, "requires_api_key", False)
        ) and _runs_the_manifests_server(manifest_server, config)

    return requires_credential(manifest_server, child_env=_local_env(config))


def own_key(
    manifest_server: "ManifestServerConfig", config: ResolvedServerConfig
) -> str | None:
    """What a local entry, or the operator's overlay, itself sets for the variable
    the server reads at run time. It wins over every store. A value under the
    storage name only is none: the server never reads that one."""
    from pmcp.manifest.loader import is_usable_config_value

    env_var = manifest_server.env_var or ""
    value = (_local_env(config) or {}).get(env_var)
    # A value without a source, or with one of these, was not looked up.
    source = config.credential_sources.get(env_var, "shipped_manifest")
    if is_usable_config_value(value) and source in _DEFINITION_KINDS:
        return value
    return None


def is_unresolved_reference(config: ResolvedServerConfig, value: str) -> bool:
    """An ``op://`` text in an entry that has not asked pmcp to resolve it: the
    child gets it as it is."""
    from pmcp.secret_refs import is_reference_shaped

    return is_reference_shaped(value) and not config.resolve_secret_refs


def may_need_stored_key(
    manifest_server: "ManifestServerConfig",
    config: ResolvedServerConfig,
    *,
    auto_started: bool,
) -> bool:
    """Can a local entry need the key of the manifest's server of its name from
    pmcp's stores? For ``pmcp secrets check``.

    "Yes" unless it is certain: a key reported as needed is a nuisance, one left
    out is a server that fails. It is certain when the entry sets the key itself,
    and for a plain ``mcp-remote``, which signs in by OAuth. Launch still skips
    an auto-started one of those without the key, so for that one it is "yes".
    """
    if config.credential_unavailable is not None:
        return True
    value = own_key(manifest_server, config)
    if value is not None and not is_unresolved_reference(config, value):
        return False
    return auto_started or not _is_plain_mcp_remote(manifest_server, config)


def _is_plain_mcp_remote(
    manifest_server: "ManifestServerConfig", config: ResolvedServerConfig
) -> bool:
    """Does the entry run ``mcp-remote`` with no sign of a key: no header, and
    the key's name neither in its arguments nor in its ``env``?"""
    from pmcp.manifest.loader import credential_lookup_keys

    run = config.config
    if not isinstance(run, LocalMcpServerConfig):
        return False
    own_env = [
        name
        for name in run.env or {}
        if config.credential_sources.get(name, "shipped_manifest") in _DEFINITION_KINDS
    ]
    own_env += config.withheld_env  # named there, but with text that is no key
    package = _run_package(run.args) if run.command == "npx" else run.command
    return package == "mcp-remote" and not any(
        name in text
        for name in ("--header", *credential_lookup_keys(manifest_server))
        for text in (*run.args, *own_env)
    )


def manifest_headers_in_use(
    server: "ManifestServerConfig",
    configured: ResolvedServerConfig | None,
    *,
    auto_started: Collection[str],
    provisioned: Collection[str],
    legacy_auto_start: bool = False,
) -> bool:
    """Does the operator use this manifest entry, so that the variables in its
    ``headers`` are needed?

    As :func:`resolve_startup_configs` starts servers. Every manifest entry is
    registered for a first use, so being in the manifest says nothing. One is
    used when it is auto-started or was provisioned. A configured entry of the
    same name replaces the manifest's and sends its own headers: the manifest's
    key counts only where the gateway refuses to start that entry without it.
    A name that ``disableAutoStart`` holds is not in ``auto_started``, and has
    no ``legacy_auto_start``.

    Only for the entries pmcp ships. One from an overlay is there because
    somebody added it for this machine or project, so it always counts.
    """
    if server.entry_origin != "shipped_manifest":
        return True
    if configured is not None:
        if not isinstance(configured.config, RemoteMcpServerConfig):
            return False
        lookup = configured.credential_lookup
        return lookup is not None and lookup.required
    return (
        server.name in auto_started
        or server.name in provisioned
        or (legacy_auto_start and bool(server.auto_start))
    )


def manifest_servers_in_use(
    servers: Iterable["ManifestServerConfig"],
    configs: Iterable[ResolvedServerConfig],
    *,
    project_root: Path | None = None,
    custom_config_path: Path | None = None,
) -> set[str]:
    """The names of the ``servers`` with ``headers`` that the operator uses
    (:func:`manifest_headers_in_use`), as the config files, the ``configs``
    loaded from them and the provisioned registry say now."""
    # The first of a name wins, as at startup.
    configured: dict[str, ResolvedServerConfig] = {}
    for config in configs:
        configured.setdefault(config.name, config)
    disabled = load_disabled_auto_start(
        project_root=project_root, custom_config_path=custom_config_path
    )
    auto_started = (
        load_enabled_auto_start(
            project_root=project_root, custom_config_path=custom_config_path
        )
        - disabled
    )
    provisioned = load_provisioned_registry()
    legacy_auto_start = is_legacy_manifest_auto_start_enabled()
    return {
        server.name
        for server in servers
        if getattr(server, "headers", None)
        and manifest_headers_in_use(
            server,
            configured.get(server.name),
            auto_started=auto_started,
            provisioned=provisioned,
            legacy_auto_start=legacy_auto_start and server.name not in disabled,
        )
    }


def turned_on(project_root: Path | None, custom_config_path: Path | None) -> set[str]:
    """The names in ``autoStart``, without ``disableAutoStart``, and the provisioned."""
    enabled = load_enabled_auto_start(
        project_root=project_root, custom_config_path=custom_config_path
    )
    disabled = load_disabled_auto_start(
        project_root=project_root, custom_config_path=custom_config_path
    )
    return (enabled - disabled) | set(load_provisioned_registry())


def servers_in_use(
    configs: Sequence[ResolvedServerConfig],
    servers: Mapping[str, "ManifestServerConfig"],
    on: Collection[str],
    project_root: Path | None,
) -> tuple[list[ResolvedServerConfig], dict[str, str]]:
    """``configs``, and those of the catalog's ``servers`` without an entry there that
    the user allowed or turned on (``on``: :func:`turned_on`) or a project
    configures, and that have their key. Then why the others of these start nothing:
    held, or a value cannot be read."""
    from pmcp.env_store import CredentialUnavailableError
    from pmcp.server_approvals import server_approvals

    used = set(on)
    with contextlib.suppress(Exception):  # an unreadable list allows nothing
        used |= set(server_approvals(project_root=project_root))
    found = list(configs)
    failed: dict[str, str] = {}
    with contextlib.suppress(Exception):
        used |= {name for name, server in servers.items() if project_decides(server)}
        for name in sorted(used & servers.keys() - {c.name for c in configs}):
            try:
                config = manifest_server_to_config(servers[name], project_root)
            except CredentialUnavailableError as exc:
                failed[name] = exc.reason
                continue
            key = servers[name].env_var
            if key is None or key in (getattr(config.config, "env", None) or {}):
                found.append(config)
    failed |= {
        c.name: c.credential_unavailable for c in found if c.credential_unavailable
    }
    return [config for config in found if config.name not in failed], failed


def resolve_startup_configs(
    configured_configs: Sequence[ResolvedServerConfig],
    manifest_servers: Mapping[str, "ManifestServerConfig"]
    | Iterable["ManifestServerConfig"]
    | None = None,
    enabled_auto_start: Collection[str] = (),
    disabled_auto_start: Collection[str] = (),
    provisioned_server_names: Collection[str] = (),
    is_server_allowed: Callable[[str], bool] = lambda _name: True,
    is_auth_available: Callable[[str], bool] = lambda _env_var: True,
    legacy_manifest_auto_start: bool = False,
    project_root: Path | None = None,
    package_refusal: Callable[["ManifestServerConfig"], str | None] = lambda _s: None,
    running: Collection[str] = (),
) -> StartupResolution:
    """Classify already-loaded server definitions into lazy/eager startup groups.

    ``package_refusal`` gives the remedy for a manifest entry whose package may
    not start, else ``None``. It is asked for an entry that would start now and
    for one that is ``running``; a lazy one is judged when it starts. An entry
    that is refused is skipped, so a refresh stops it. One that is only waiting
    for the user's permission (`ServerOff`) is skipped and lazy.
    """
    manifest_by_name = _coerce_manifest_servers(manifest_servers)
    enabled = set(enabled_auto_start)
    disabled = set(disabled_auto_start)
    provisioned = set(provisioned_server_names)

    lazy_configs: list[ResolvedServerConfig] = []
    eager_configs: list[ResolvedServerConfig] = []
    skipped: list[StartupSkip] = []

    configured_names: set[str] = set()
    classified_names: set[str] = set()
    # A new load cycle: a store that is still refused is reported again
    # (Consiliency/pmcp#367), once, however many lookups follow.
    from pmcp.env_store import begin_store_read_cycle

    begin_store_read_cycle()
    from pmcp.manifest.loader import credential_name
    from pmcp.provision_gate import ServerOff

    remote_header_env_lookup = build_remote_header_env_lookup(project_root)

    from pmcp.env_store import first_party_skills_switch_on
    from pmcp.skills.upstream import is_reserved_server_name

    skills_on = first_party_skills_switch_on()

    def reserved(name: str) -> bool:
        # While the operator's S0 Skills switch is on, a definition whose
        # name case-folds to a reserved first-party ID is dropped before its
        # policy ID is looked up or anything is started for it.
        if skills_on and is_reserved_server_name(name):
            logger.warning(
                "Startup: refused a server definition whose name is reserved "
                "for first-party Skills"
            )
            classified_names.add(name)
            return True
        return False

    def add_config(
        config: ResolvedServerConfig,
        *,
        eager: bool,
        source: Literal["configured", "manifest", "provisioned"],
        manifest_server: "ManifestServerConfig" | None = None,
    ) -> None:
        if reserved(config.name):
            return
        if not is_server_allowed(config.name):
            skipped.append(
                StartupSkip(
                    name=config.name,
                    reason=StartupSkipReason.POLICY_DENIED,
                    source=source,
                )
            )
            classified_names.add(config.name)
            return

        def skip_unavailable(reason: str, env_var: str | None = None) -> None:
            # Kept, typed, and never started (Consiliency/pmcp#342, #487):
            # lazy as well as eager, since a lazily registered entry would be
            # spawned without its credential at its first tool call.
            skipped.append(
                StartupSkip(
                    name=config.name,
                    reason=StartupSkipReason.CREDENTIAL_UNAVAILABLE,
                    source=source,
                    env_var=env_var,
                    credential_reason=reason,
                )
            )
            classified_names.add(config.name)

        if config.credential_unavailable is not None and (
            eager
            or source == "configured"
            or config.credential_unavailable != URL_NOT_SET
        ):  # a catalog server without an address that nobody asked for stays lazy
            skip_unavailable(
                config.credential_unavailable,
                # No key helps an entry that has to be edited.
                credential_name(manifest_server)
                if manifest_server
                and config.credential_unavailable not in HELD_NAME_REASONS
                else None,
            )
            return

        if (
            eager
            and manifest_server
            and configured_requires_credential(manifest_server, config)
        ):
            from pmcp.manifest.loader import (
                child_credential_names,
                credential_lookup_keys,
                is_usable_config_value,
            )
            from pmcp.validation import is_key_name

            env_var = credential_name(manifest_server)
            # Auth is available if the credential is present under any of the
            # server's lookup keys (namespaced storage key or legacy env_var);
            # checking only the runtime env_var would skip a namespaced-only
            # credential as MISSING_AUTH.
            lookup_keys = credential_lookup_keys(manifest_server)
            # is_auth_available only checks process env / PMCP secret stores
            # BY NAME — it cannot see a concrete credential the user wrote
            # directly into a *configured* (.mcp.json) entry's own env block.
            # A usable (non-empty, non-placeholder) literal there satisfies it
            # too (Consiliency/pmcp#114 board review finding 2). Scoped to
            # source == "configured" only: a manifest-only config's env is
            # ALSO populated from os.environ by _manifest_server_to_config
            # (unconditionally, regardless of any is_auth_available mock), so
            # checking it here for manifest-sourced entries would silently
            # re-derive the same os.environ read through a second path and
            # defeat a caller's deliberate is_auth_available override.
            #
            # Checked BEFORE any store lookup: the literal is what the child
            # receives, whatever the store says, so an unreadable user store
            # must not refuse an entry that never depends on it
            # (Consiliency/pmcp#489 round 1, ASTRA-1).
            auth_available = False
            # One about which a project decides is asked for by its config too:
            # by name, the user's stores would answer (:func:`main_key_lookup`).
            # So is one that does not get an address of the project's files.
            asks = all(map(is_key_name, lookup_keys)) or not only_keys_from_project(
                config, project_root
            )
            if source == "configured" or config.project_decides or not asks:
                own_env = _local_env(config) or {}
                auth_available = any(
                    is_usable_config_value(own_env.get(key))
                    for key in child_credential_names(manifest_server)
                )
            own = config.credential_lookup
            if own is not None and own.package is not None:
                stored = _local_env(config) or {}
                missing = [name for name in own.env_vars if name not in stored]
                auth_available = not missing
                env_var = next(iter(missing), env_var)
            # Stops at the first typed answer: a predicate that raises
            # CredentialUnavailableError (an unreadable user store) is
            # contained to this entry, and the legacy key after it is never
            # tried (Consiliency/pmcp#487).
            if not auth_available and asks:
                for key in lookup_keys:
                    try:
                        if is_auth_available(key):
                            auth_available = True
                            break
                    except CredentialUnavailableError as exc:
                        skip_unavailable(exc.reason, env_var)
                        return
            if lookup_keys and not auth_available:
                skipped.append(
                    StartupSkip(
                        name=config.name,
                        reason=StartupSkipReason.MISSING_AUTH,
                        source=source,
                        env_var=env_var,
                    )
                )
                classified_names.add(config.name)
                return

        if eager and (missing := missing_vars(config)):
            skipped.append(
                StartupSkip(
                    name=config.name,
                    reason=StartupSkipReason.MISSING_AUTH,
                    source=source,
                    env_var=missing[0],
                    missing_env_vars=missing,
                    advice=var_hint(config, missing[0]),
                )
            )
            classified_names.add(config.name)
            return

        if eager and isinstance(config.config, RemoteMcpServerConfig):
            resolution = resolve_remote_headers(
                config.config.headers,
                remote_header_env_lookup,
            )
            if resolution.unavailable_env_vars:
                first = sorted(resolution.unavailable_env_vars)[0]
                skip_unavailable(resolution.unavailable_env_vars[first], first)
                return
            if resolution.missing_env_vars:
                skipped.append(
                    StartupSkip(
                        name=config.name,
                        reason=StartupSkipReason.MISSING_AUTH,
                        source=source,
                        env_var=resolution.missing_env_vars[0],
                        missing_env_vars=resolution.missing_env_vars,
                    )
                )
                classified_names.add(config.name)
                return

        if eager:
            eager_configs.append(config)
        else:
            lazy_configs.append(config)
        classified_names.add(config.name)

    for config in configured_configs:
        if config.name in configured_names:
            continue
        configured_names.add(config.name)
        add_config(
            config,
            eager=config.name in enabled and config.name not in disabled,
            source="configured",
            # A .mcp.json entry that duplicates a manifest server must still
            # be credential-gated — omitting manifest_server here let a
            # genuinely-required, credential-less configured duplicate reach
            # eager_configs with no MISSING_AUTH check at all (Consiliency/pmcp#114
            # board review finding 1).
            manifest_server=listed_for(manifest_by_name.get(config.name), config),
        )

    for name, server in manifest_by_name.items():
        if name in configured_names or name in classified_names:
            continue
        if reserved(name):
            continue

        eager = name in enabled and name not in disabled
        if legacy_manifest_auto_start and server.auto_start and name not in disabled:
            eager = True

        # Resolve the credential from os.environ (namespaced storage key first,
        # legacy env_var fallback) so the startup config injects the runtime
        # env_var into the spawned subprocess. Previously this used a lambda that
        # discarded env, relying on _connect_stdio seeding os.environ.copy() to
        # supply the credential — but after namespacing os.environ holds the
        # storage key (BRIGHTDATA_API_TOKEN), not the runtime env_var (API_TOKEN),
        # so eager/lazy/refresh spawns would launch without the credential.
        # Resolving here keeps both this path and the connect path symmetric, so
        # the refresh diff (issue #79) still sees no spurious env change.
        source: Literal["manifest", "provisioned"] = (
            "provisioned" if name in provisioned else "manifest"
        )
        # Before the credential lookup, as at gateway.provision: a refused
        # package is reported as refused, whatever state its key is in.
        off: StartupSkip | None = None
        if (eager or name in running) and is_server_allowed(name):
            try:
                refusal = package_refusal(server)
            except Exception as exc:
                logger.warning(f"Startup: package check failed: {type(exc).__name__}")
                refusal = "The package check failed, so the server was refused."
            if isinstance(refusal, ServerOff):
                eager = False
                off = StartupSkip(
                    name=name,
                    reason=StartupSkipReason.NOT_ALLOWED,
                    source=source,
                    remedy=refusal,
                    remedy_loggable=True,  # only pmcp's own entries are marked
                )
            elif refusal is not None:
                skipped.append(
                    StartupSkip(
                        name=name,
                        reason=StartupSkipReason.POLICY_DENIED,
                        source=source,
                        remedy=refusal,
                        remedy_loggable=server.entry_origin == "shipped_manifest",
                    )
                )
                classified_names.add(name)
                continue
        # One manifest entry must never abort startup or gateway.refresh for
        # every server (Consiliency/pmcp#342). The loader already skips an
        # overlay entry this conversion would reject; this is the second line.
        try:
            config = manifest_server_to_config(server, project_root)
            add_config(config, eager=eager, source=source, manifest_server=server)
        except CredentialUnavailableError as exc:
            # Kept with its typed state rather than dropped, so a manifest-only
            # server such as Bright Data reports it (Consiliency/pmcp#487).
            if is_server_allowed(name):
                skipped.append(
                    StartupSkip(
                        name=name,
                        reason=StartupSkipReason.CREDENTIAL_UNAVAILABLE,
                        source=source,
                        env_var=credential_name(server),
                        credential_reason=exc.reason,
                    )
                )
            else:
                skipped.append(
                    StartupSkip(
                        name=name,
                        reason=StartupSkipReason.POLICY_DENIED,
                        source=source,
                    )
                )
            classified_names.add(name)
        except Exception as exc:
            from pmcp.manifest.loader import _server_label

            logger.warning(
                f"Startup: skipping an unusable manifest entry "
                f"({_server_label(name)}): {type(exc).__name__}"
            )
        if off is not None:
            # Last, so that no key problem hides it. What it is stays known.
            if skipped and skipped[-1].name == name:
                off = replace(off, credential_reason=skipped[-1].credential_reason)
            skipped.append(off)

    known_names = configured_names | set(manifest_by_name)
    for name in sorted(enabled - known_names):
        skipped.append(
            StartupSkip(
                name=name,
                reason=StartupSkipReason.UNKNOWN_AUTO_START,
                source="auto_start",
            )
        )

    for name in sorted(provisioned - known_names):
        skipped.append(
            StartupSkip(
                name=name,
                reason=StartupSkipReason.UNKNOWN_PROVISIONED,
                source="provisioned",
            )
        )

    return StartupResolution(
        lazy_configs=lazy_configs,
        eager_configs=eager_configs,
        skipped=skipped,
    )
