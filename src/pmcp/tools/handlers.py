"""Gateway Tool Implementations."""

from __future__ import annotations

import contextlib
import contextvars
import functools
from dataclasses import dataclass, replace
import logging
import os
import re
import json
import asyncio
import inspect
import time
import platform
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path
from collections.abc import (
    AsyncIterator,
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Iterable,
    Mapping,
)
from contextvars import ContextVar
from types import MappingProxyType
from typing import Any, Literal, TypeVar, cast, NamedTuple

import anyio
from mcp.types import Tool
from pydantic import BaseModel
from pmcp.child_output import detached, kill_tree, release, spawn_owned
from pmcp.argument_errors import describe_value, exception_text, safe_exc_info
from pmcp import __version__ as PMCP_VERSION
from pmcp.auth import (
    UNVERIFIED_URL_CAVEAT,
    is_verified_public_auth_url,
    normalize_auth_metadata,
    parse_url_elicitation_error,
    parse_www_authenticate,
    sanitize_auth_diagnostic,
    sanitize_url_elicitation_url,
)

from pmcp.client.sse_limits import SseEventLimitExceeded
from pmcp.client.result_guard import (
    FILES_META_KEY,
    SUPPORTED_PROTOCOL_VERSIONS,
    GuardReason,
    ResultGuardObservation,
    UnsupportedProtocolVersion,
    sanitize_files_metadata,
)
from pmcp.client.modern_partitions import request_scope
from pmcp.client.modern_adapter import (
    ADAPTER_MESSAGE,
    DOWNSTREAM_PEER_ERROR_MESSAGE,
    AdapterRefused,
    ModernInternalError,
    ModernPeerError,
)
from pmcp.client.manager import (
    DownstreamError,
    RESERVED_NAME_REFUSAL,
    ClientManager,
    StartOvertakenError,
    StartRefusal,
    StartRefusedError,
    TaskCancelCounts,
    _kill_process_tree_now,
    _ManagerAbandoned,
    _reserved_name,
    _retrieve_outcome,
    _spawned_group_pgid,
    _StartDenied,
    _StartSuperseded,
    _terminate_process_tree,
    next_lifecycle_request,
    parse_request_id,
    SupersededEntry,
)
from pmcp.config.guidance import GuidanceConfig
from pmcp.config.modern import ModernPeerConfig, effective_modern_peer
from pmcp.config.loader import (
    LEFT_OUT_NOTE,
    WITHHELD_NOTE,
    begin_config_report_cycle,
    registry_allow_private_from_config,
    StartupObservationSnapshot,
    StartupResolution,
    StartupSkipReason,
    build_startup_observation_snapshot,
    log_startup_skips,
    config_sources_usable,
    configured_requires_credential,
    get_startup_policy,
    is_legacy_manifest_auto_start_enabled,
    load_config_sources,
    load_configs,
    load_disabled_auto_start,
    load_enabled_auto_start,
    load_provisioned_registry,
    only_for_npx,
    manifest_headers_in_use,
    manifest_server_to_config,
    own_key,
    provisioned_registry_path,
    store_hint,
    resolve_startup_configs,
    set_startup_policy,
    has_further_vars,
    lacking_var,
    listed_for,
    main_key_lookup,
    project_decides,
    missing_vars,
    mixes_command_lines,
    has_users_key,
    keys_beside_address,
    keys_not_for_catalog_server,
    only_keys_from_project,
    summarize_startup_resolution,
    var_hint,
    was_looked_up,
    withheld_beside_project,
    withheld_keys,
    with_current_credential,
)
from pmcp.credential_state import (
    CONFIG_CHANGED,
    CONFIG_UNREADABLE,
    HELD_NAME_REASONS,
    OWN_COMMAND_LINE,
    PROJECT_CONFIGURED,
    REASONS,
    VariableReason,
    next_step_for,
    project_entry_step,
    with_next_step,
)
from pmcp.errors import (
    SSE_EVENT_LIMIT_SUGGESTION,
    STDIO_LINE_LIMIT_SUGGESTION,
    ErrorCode,
    GatewayException,
    StdioLineLimitExceeded,
    make_error,
)
from pmcp.home_identity import (
    HOME_UNKNOWN,
    HomeInsideCheckoutError,
    home_is_unknown,
)
from pmcp.env_store import (
    PMCPS_OWN_TOKENS,
    environment_holds,
    CredentialUnavailableError,
    TenantStoreNames,
    bind_project_root,
    check_store_write,
    child_process_env,
    credential_layers,
    credential_unavailable_reason,
    credential_value,
    download_env,
    package_key_values,
    env_origin,
    publish_auth_connect_value,
    read_store_for_update,
    repository_may_supply,
    resolve_scope_path,
    sanitized_subprocess_env,
    scope_store_name,
    set_env_value,
    store_refusal,
    validate_env_entry,
)
from pmcp.feedback_egress import (
    FeedbackProgress,
    browser_issue_url,
    browser_search_url,
    evaluate_feedback_egress,
    submit_feedback_issue,
)
from pmcp.store_lock import StoreLock, store_write_lock_async
from pmcp.validation import (
    discovered_env_var_allowed,
    discovered_env_var_refusal_reason,
    env_var_allowed,
    is_address_name,
    is_key_name,
    is_valid_package_name,
    is_valid_package_version,
)
from pmcp.identity import filter_self_references
from pmcp.manifest.code_patterns_loader import get_code_hint
from pmcp.manifest.environment import CLIInfo, detect_platform, probe_clis
from pmcp.templates.code_snippets_loader import get_code_snippet
from pmcp.manifest.installer import (
    MissingApiKeyError,
    _render_install_argv,
    check_api_key,
    get_job_manager,
    InstallError,
    refusal_in,
)
from pmcp.manifest.loader import (
    _cli_label,
    _server_label,
    load_manifest,
    manifest_candidate_fields,
    normalized_server_name,
    npm_env_may_redirect,
)
from pmcp.manifest.package_identity import PackageIdentity, resolve_package_identity
from pmcp.manifest.matcher import (
    CLIHintMatch,
    _keyword_match_score,
    _manifest_keyword_weights,
    rank_cli_hints,
)
from pmcp.manifest.registry import (
    DEFAULT_REGISTRY_ENDPOINT,
    REGISTRY_PRIVATE_UNUSABLE,
    RegistryCache,
    RegistryPackage,
    RegistryServerEntry,
    effective_registry_endpoint,
    OTHER_NPM,
    fetch_registry_servers,
    lists_package,
    main_package,
    package_registry,
    private_registry_unusable,
    registry_fetch_failed,
    registry_search_words,
    registry_was_cut,
)
from pmcp.manifest.refresher import save_descriptions_cache
from pmcp.manifest.npm_resolver import get_resolver
from pmcp.manifest.version_checker import (
    _docker_image_arg,
    _docker_image_digest,
    _docker_image_tag,
    _npm_package_arg,
    _npm_tag,
    _uvx_package_arg,
    detect_package_type,
    get_package_version,
)
from pmcp.policy.policy import PolicyManager
from pmcp.prompt_content import (
    ToolResultResources,
    decoded_payload,
)
from pmcp.provision_gate import (
    ProvisionDecision,
    ProvisionSource,
    ServerOff,
    _argument_without_values,
    _npm_package,
    catalog_server_off,
    evaluate_provision,
    manifest_refusal,
    npx_selected_command,
    operator_safe,
    server_off,
)
from pmcp.npx_start import npm_login, npx_directory
from pmcp.package_keys import store_key_command
from pmcp.redaction_additive import REDACTED
from pmcp.resource_routing import listed_resource_uris
from pmcp.remote_auth import (
    MissingRemoteHeaderAuthError,
    build_remote_header_env_lookup,
    collect_remote_header_env_vars,
    resolve_remote_headers,
)
from pmcp.uv_command import is_version, uvx_download_args, uvx_run_args
from pmcp.types import (
    ArgInfo,
    AuthState,
    AuthConnectInput,
    AuthConnectOutput,
    AuthEventKind,
    highest_auth_state,
    CancelInput,
    CancelOutput,
    CapabilityCandidate,
    CapabilityCard,
    CapabilityRequestInput,
    CapabilityResolution,
    CatalogSearchInput,
    CatalogSearchOutput,
    CLIResolution,
    ConfigStatusOutput,
    DescribeInput,
    DescriptionsCache,
    EffectiveConfigEntry,
    GatewayAuditEvent,
    GatewayDiagnosticsInfo,
    HealthOutput,
    InvokeInput,
    InvokeOptions,
    InvokeOutput,
    InvokeTemplate,
    ConnectServerInput,
    DisconnectServerInput,
    RestartServerInput,
    LifecycleServerOutput,
    ListPendingInput,
    ListPendingOutput,
    PendingRequestInfo,
    PrebuiltToolInfo,
    ProvisionInput,
    ProvisionJobStatus,
    ProvisionOutput,
    ProvisionStatusInput,
    RefreshInput,
    RefreshOutput,
    RegisterDiscoveredServerInput,
    RegisterDiscoveredServerOutput,
    RiskHint,
    SchemaCard,
    SearchRegistryInput,
    SearchRegistryOutput,
    SearchRegistryPackage,
    SearchRegistryResult,
    ServerHealthInfo,
    ServerStatusEnum,
    StartupPolicyDiagnostic,
    StartupPolicyOperation,
    StartupPolicyOutput,
    StartupPolicyPreview,
    SyncEnvironmentInput,
    SyncEnvironmentOutput,
    SubmitFeedbackInput,
    SubmitFeedbackOutput,
    TasksCancelInput,
    TasksCancelOutput,
    TasksGetInput,
    TasksGetOutput,
    TasksListInput,
    TasksListOutput,
    TasksResultInput,
    TasksResultOutput,
    ToolInfo,
    TraceContextInfo,
    UpdateServerInput,
    UpdateServerOutput,
    LocalMcpServerConfig,
    McpTaskInfo,
    RemoteMcpServerConfig,
    ResolvedServerConfig,
    UrlElicitationInfo,
)

from pmcp.tools.schema import input_schema_for
from pmcp.manifest.loader import (
    Manifest,
    ServerConfig,
    child_credential_names,
    named_variables,
    credential_lookup_keys,
    credential_name,
    credential_storage_key,
    found_server_keys,
    generic_env_var,
    is_usable_config_value,
    without_users_vars,
    is_usable_credential_value,
    markings,
    operator_key,
    own_overlay_key,
    requires_credential,
)
from pmcp.auth_check import SpawnEvidence
from pmcp.secret_refs import (
    apply_health_capability,
    is_op_control_name,
    is_reference_shaped,
    resolve_spawn_env,
    spawn_plan,
    static_failure,
    url_failure,
)
from pmcp.secret_registry import (
    redact_registered,
    redact_registered_in_place,
)
from pmcp.waits import bounded_wait

logger = logging.getLogger(__name__)

#: Fixed refresh error when the client manager could not apply a modern-peer
#: definition change (no consumer detail is echoed).
MODERN_CHANGE_NOT_APPLIED = (
    "Modern downstream peer configuration change was not applied"
)
#: Fixed refusal of a gateway.refresh entered from inside a modern-peer
#: configuration delivery (it would wait on the delivery running it).
MODERN_REFRESH_REENTRANT = (
    "Refresh refused: it was requested while a modern downstream peer "
    "configuration change was being delivered"
)
#: Set while ``on_modern_config_changed`` runs; any refresh entered from that
#: context (directly or through a task it awaits) is refused.
_IN_MODERN_DELIVERY: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "pmcp_in_modern_delivery", default=False
)


def _has_references(config: ResolvedServerConfig) -> bool:
    """Does ``config`` carry a secret reference pmcp resolves (plan 3.5)?

    A static failure counts: the manager reports it typed.
    """
    try:
        return not spawn_plan(config).empty
    except CredentialUnavailableError:
        return True


FEEDBACK_TOKEN_LIMIT = 4000

#: Bound on one registration's registry lookup, end to end. The resolver's own
#: 10 s is a per-socket-operation timeout, not a request bound, and it runs in a
#: worker thread: this is what keeps a slow or hostile registry from holding a
#: gateway tool call open indefinitely.
_REGISTRATION_RESOLVE_TIMEOUT_SECONDS = 20.0

#: Bound on one feedback submission, end to end. A per-socket timeout is not a
#: request bound -- it restarts on every connect/send/recv, so a peer that returns
#: one byte just under the threshold holds the call open forever. The transport
#: runs in a worker thread under this bound, and `feedback_egress`'s per-phase
#: budgets sum below it so nothing *starts* without room to finish inside it. That is
#: the whole claim: a phase that has started can still overrun, because a single socket
#: operation stalling below its own threshold cannot be interrupted from Python. This
#: bounds how long the HANDLER waits, never how long the worker may take.
_FEEDBACK_SUBMIT_TIMEOUT_SECONDS = 20.0

#: What a provisioning refusal says before the gate's remedy, per reason.
_PROVISION_REFUSAL_SUMMARY = {
    "denied": "its package is denied by policy.",
    "unresolvable_identity": "its package has no resolved identity.",
    "unpinned_configured_argv": (
        "its command is not pinned to the package version that was resolved."
    ),
    "not_approved": (
        "its npm package has not been approved by an operator. To approve it, run:"
    ),
    "keys_not_approved": (
        "its npm package is approved, but not for every key it asks for. To approve "
        "it for these, run:"
    ),
}

#: Said after a remedy whose command names keys; a line of its own, so that the
#: command can be copied.
_ASKED_KEYS_NOTE = (
    "\nThe names after --keys are the keys it asks for. It gets only values that "
    "are stored for this package."
)


#: How a refused registration names the registry a package is in. The words are
#: pmcp's own: the type is registry data.
_REGISTRY_LABELS = {
    "pypi": "as a PyPI package",
    "oci": "as a container image",
    "nuget": "as a NuGet package",
    "cargo": "as a Rust crate",
    "mcpb": "as an MCP bundle",
    OTHER_NPM: "as an npm package of another server than registry.npmjs.org",
}
_ONLY_NPM = (
    "only npm packages of registry.npmjs.org can be registered. pmcp did not look "
    "the name up on npm, "
    "and nothing was registered. To use this server, ask the user to add it with "
    "its own command to their .mcp.json."
)
#: An npm package whose listed name differs in upper and lower case only.
_OTHER_CASE = "npm in other letters"
_OTHER_CASE_WORDS = "as an npm package, but in other upper or lower case letters"
_REGISTRY_UNREAD = (
    "pmcp could not read the MCP Registry, or not all of its answer, so servers can "
    "be missing. Try later."
)
_REGISTRY_NO_WORDS = (
    "The query has only common words such as 'server', so none was sent, and pmcp "
    "looked only at the first pages of the registry's list. Search again with a word "
    "that a server name can contain."
)
_REGISTRY_LEFT_OUT = (
    "Part of the query was left out: pmcp takes at most five plain words of 3 to 32 "
    "characters (12 with a digit), and stops at a word with any symbol but a hyphen. "
    "Search again with plain words of letters and digits."
)
_REGISTRY_PRIVATE = (
    "pmcp did not search, and sent nothing to the public registry: a private registry "
    "is switched on (PMCP_REGISTRY_ALLOW_PRIVATE or allowPrivateRegistry), but "
    "PMCP_REGISTRY_PRIVATE_ENDPOINT is not an address pmcp can use (https://, or "
    "http:// for localhost)."
)
_REGISTRY_CUT = (
    "The registry has more matches than pmcp reads for one search, so servers can be "
    "missing. Search again with a more specific word."
)
_REGISTRY_MORE = (
    "More servers match than are shown: use a more specific word, or a higher limit "
    "(at most 20)."
)
_UNLISTED_NOTE = (
    "The part of the MCP Registry that pmcp reads does not list this package; "
    "pmcp took the name as an npm one. "
)
_UNREAD_NOTE = (
    "pmcp could not read the MCP Registry, so it could not check which registry "
    "has this package; it took the name as an npm one. "
)


def _package_refusal(
    verb: str, server_name: str, decision: ProvisionDecision
) -> tuple[str, AuthState]:
    """The message and auth_state for a package-identity gate refusal.

    Shared by `provision` and the lifecycle resolver so the two doors refuse in
    the same words. ``policy_denied`` is reserved for an actual policy denylist
    match; every other refusal is a missing operator decision or an unusable
    identity, not a policy verdict, so it reports ``unknown``.
    """
    if isinstance(decision.remedy, ServerOff):
        return decision.remedy, "unknown"
    summary = _PROVISION_REFUSAL_SUMMARY.get(
        decision.reason, "the provisioning gate refused it."
    )
    message = (
        f"Refused to {verb} {operator_safe(server_name)}: {summary} {decision.remedy}"
        f"{_ASKED_KEYS_NOTE if decision.keys else ''}"
    )
    return message, ("policy_denied" if decision.reason == "denied" else "unknown")


#: What helps against the refusal of a server that is off. The same call again
#: does not, so the error is not retryable.
_TURN_ON = "Ask the user to turn the server on"

#: What the manager leaves in ``last_error`` of a server whose spawn it refused
#: for a failed credential lookup.
_LOOKUP_FAILED = re.compile(
    rf"credential_unavailable \((?:{'|'.join(sorted(REASONS))})\)(?: for .*)?"
)

_OutputT = TypeVar("_OutputT")

#: The audit event the current call emitted last. A context variable, so a
#: concurrent call's event is never taken for this one's.
_LAST_AUDIT: ContextVar[GatewayAuditEvent | None] = ContextVar(
    "pmcp_last_audit", default=None
)


#: Set while a tool call's lazy start is gated: the refusal is then an answer
#: to that call, audited as such, not to a ``gateway.connect_server`` nobody
#: called.
_GATING_TOOL_CALL: ContextVar[bool] = ContextVar("pmcp_gating_tool_call", default=False)


class _LazyStartRefused(StartRefusedError):
    """The server a tool call needs may not be started now; ``output`` says why.

    Its own text is only the state: ``output`` repeats the server name the
    caller sent, and an exception's text is logged where nothing handles it.
    """

    def __init__(
        self, output: LifecycleServerOutput, code: ErrorCode | None = None
    ) -> None:
        super().__init__(f"Lazy start refused: {output.auth_state}")
        self.output = output
        self.code = code or (
            ErrorCode.E401_SERVER_DENIED
            if output.auth_state == "policy_denied"
            else ErrorCode.E201_SERVER_OFFLINE
        )


def _version_news(recorded: str | None, latest: str | None) -> str:
    """What pmcp knows about the version after an update: the newest published
    one, now and when it last looked. Never which one the server runs."""
    if not latest:
        news = (
            "The newest published version could not be looked up, so it is not "
            "known whether the version changed."
        )
    elif not recorded:
        news = (
            f"The newest published version is {latest}. pmcp has no earlier one on "
            "record, so it is not known whether the version changed."
        )
    elif recorded == latest:
        news = f"The newest published version is unchanged: {latest}."
    else:
        news = (
            f"The newest published version is {latest}; it was {recorded} when pmcp "
            "last looked."
        )
    return f"{news} pmcp cannot see which version the server runs."


def _defines(entry: ServerConfig, config: ResolvedServerConfig) -> bool:
    """Would the manifest's ``entry`` start what ``config`` registered? Apart
    from the credential's value."""
    run = config.config
    if isinstance(run, RemoteMcpServerConfig):
        return entry.url == run.url and (entry.headers or {}) == (run.headers or {})
    if config.project_decides:
        entry = without_users_vars(entry)
    env, declared = dict(run.env or {}), dict(entry.extra_env)
    asked = found_server_keys(entry) or ()
    for name in (entry.env_var, generic_env_var(entry) and entry.secret_key, *asked):
        if name:
            env.pop(name, None)
            declared.pop(name, None)
    for name in config.further_vars:
        if was_looked_up(config, name) or not is_usable_config_value(env.get(name)):
            env.pop(name, None)
        if not is_usable_config_value(declared.get(name)):
            declared.pop(name, None)
    lookup = config.credential_lookup
    keys = lookup.keys if lookup else ()
    looked_up = entry.env_var and own_overlay_key(entry) is None
    return (
        not entry.url
        and [entry.command, *entry.args] == [run.command, *run.args]
        and env == declared
        and tuple(credential_lookup_keys(entry) if looked_up else ()) == keys
        and (lookup is None or entry.env_var in lookup.fills)
    )


def _record_as_started(config: ResolvedServerConfig, evidence: SpawnEvidence) -> None:
    """Give the fresh ``config`` the environment its process was started with: a
    key that changed since then is a change that ``gateway.refresh`` sees."""
    given = evidence.config
    if given is None:
        return
    run, started = config.config, given.config
    if isinstance(run, LocalMcpServerConfig) and isinstance(
        started, LocalMcpServerConfig
    ):
        run.env = started.env or None
        config.credential_sources = given.credential_sources


def _looked_up_differently(
    entry: ServerConfig | None, config: ResolvedServerConfig
) -> bool:
    """Was ``config``'s key looked up, or passed on, under other names than the
    manifest's ``entry`` says now?"""
    lookup = config.credential_lookup
    if lookup is None:
        # Given a credential, but not under which keys it was looked up.
        given = config.credential_sources.keys() - config.further_vars.keys()
        return bool(given) and not config.resolve_secret_refs
    if entry is None or entry.env_var is None:
        return False
    if tuple(credential_lookup_keys(entry)) != lookup.keys:
        return True
    # An own entry of another program may get the key only under the specific name.
    only_specific = lookup.env_vars == (entry.secret_key,)
    return entry.env_var not in lookup.fills and not only_specific


def _reports_rejection(
    call: Callable[[Any, dict[str, Any]], Awaitable[_OutputT]],
) -> Callable[[Any, dict[str, Any]], Coroutine[Any, Any, _OutputT]]:
    """Rank a recorded ``credential_rejected`` into ``call``'s own answer
    (Consiliency/pmcp#487 plan 3.8). With none recorded, nothing changes."""

    @functools.wraps(call)
    async def ranked(self: Any, input_data: dict[str, Any]) -> _OutputT:
        _LAST_AUDIT.set(None)
        output = await call(self, input_data)
        self._rank_rejection(output, _LAST_AUDIT.get())
        return output

    return ranked


def _refresh_config_unchanged(
    old: ResolvedServerConfig,
    new: ResolvedServerConfig,
    *,
    header_env_lookup: Callable[[str], str | None] | None = None,
    old_resolved_headers: dict[str, str] | None = None,
) -> bool:
    """Return True if two resolved configs describe the same downstream process.

    Used by gateway.refresh's diff so unchanged servers are left running.

    We compare only the fields that actually affect the spawned process
    (command/args/cwd/env for local, url/headers/transport for remote) rather
    than using full-model equality, for two reasons:

    * ``env`` is compared by its *effective* override only — entries that
      actually differ from ``os.environ``. Both the loader and the connect path
      now resolve a manifest server's credential the same way
      (``_manifest_server_to_config(..., os.environ.get)``), so the same logical
      server yields an identical ``env`` regardless of how it entered the manager
      and the effective-override comparison matches. (Before per-server secret
      namespacing, the loader used ``env=None`` and relied on ``_connect_stdio``
      seeding ``os.environ.copy()`` to supply the runtime credential; that broke
      once the credential moved to a namespaced storage key, so the loader now
      injects the resolved runtime ``env_var`` explicitly — do not revert it to
      ``lambda: None``.) Naively comparing full ``env`` would spuriously tear
      down running provisioned servers on every refresh (issue #79); comparing
      only the genuine override still detects a real env change. (Known
      limitation: rotation of an *ambient* secret that is not an explicit
      override cannot be detected here without a spawn-time env snapshot.)
    * ``source`` is excluded (e.g. ``manifest`` vs the configured source for the
      same effective server).

    Remote ``headers`` are compared *after* resolving ``${VAR}`` placeholders.
    The raw config keeps the same placeholder across a token rotation, so the
    only way to detect rotation is to compare the value the server was actually
    connected with — ``old_resolved_headers`` (captured at connect time) — against
    the freshly-resolved ``new`` headers (via ``header_env_lookup``). Without that
    the remote connection would silently keep stale/revoked auth across a refresh.
    When neither is supplied (e.g. unit tests), the raw headers are compared.
    """
    if old.trust_tool_hints != new.trust_tool_hints:
        return False
    if old.name != new.name:
        return False
    old_cfg, new_cfg = old.config, new.config
    if type(old_cfg) is not type(new_cfg):
        return False
    if isinstance(old_cfg, LocalMcpServerConfig) and isinstance(
        new_cfg, LocalMcpServerConfig
    ):
        withheld = {*old.withheld_env, *new.withheld_env}

        def _effective_env(env: dict[str, str] | None) -> dict[str, str]:
            # Only overrides that actually change the spawned environment.
            # A startup copy of a user-store value is NOT the ambient
            # baseline: a child never inherits it (sanitized_subprocess_env
            # strips it) and it goes stale at the first rotation. Treating it
            # as the baseline made a config that dropped a deleted same-name
            # key (EXA_API_KEY) compare equal to the one that still carried
            # it, so gateway.refresh kept the child running with the deleted
            # credential (Consiliency/pmcp#489 round 1, GROK-B2 / GEMINI-G2).
            return {
                key: value
                for key, value in (env or {}).items()
                if env_origin(key) == "user_store"
                # Never inherited, whatever is exported.
                or key in withheld
                or key.upper() in PMCPS_OWN_TOKENS
                or os.environ.get(key) != value
            }

        return (
            # An entry can set what is exported too, and the same address can now be
            # the user's: then only what the process inherits changes.
            keys_beside_address(old) == keys_beside_address(new)
            and keys_not_for_catalog_server(old) == keys_not_for_catalog_server(new)
            and old_cfg.command == new_cfg.command
            and old_cfg.args == new_cfg.args
            and old_cfg.cwd == new_cfg.cwd
            and _effective_env(old_cfg.env) == _effective_env(new_cfg.env)
            and set(old.withheld_env) == set(new.withheld_env)
            and old.found == new.found
        )
    if isinstance(old_cfg, RemoteMcpServerConfig) and isinstance(
        new_cfg, RemoteMcpServerConfig
    ):
        old_headers: dict[str, str] | None
        new_headers: dict[str, str] | None
        if header_env_lookup is not None:
            new_headers = resolve_remote_headers(
                new_cfg.headers, header_env_lookup
            ).resolved_headers
        else:
            new_headers = new_cfg.headers
        if old_resolved_headers is not None:
            # The value the running server was actually connected with — this is
            # what reveals an env-store token rotation.
            old_headers = old_resolved_headers
        elif header_env_lookup is not None:
            old_headers = resolve_remote_headers(
                old_cfg.headers, header_env_lookup
            ).resolved_headers
        else:
            old_headers = old_cfg.headers
        return (
            old_cfg.url == new_cfg.url
            and old_headers == new_headers
            and old_cfg.type == new_cfg.type
        )
    return False


def _manifest_for(project_root: Path | None) -> Manifest:
    """``load_manifest`` for ``project_root``; ``None`` is the served project.

    The project overlay follows the same root as the credentials
    (Consiliency/pmcp#372 round 12). With no project the call stays
    ``load_manifest()``, which reads the served project's overlay.
    """
    if project_root is None:
        return load_manifest()
    return load_manifest(project_root=project_root)


def _materialised_pin(
    server_name: str,
    resolved: ResolvedServerConfig,
    pinned_to: str,
    project_root: Path | None = None,
) -> str | None:
    """The manifest pin pmcp materialised, if it is what this config runs.

    Consiliency/pmcp#294 piece 1: ``[PINNED]`` only for a ``version:`` /
    ``server_version:`` pin that ``load_manifest`` validated (one exact
    version) and wrote into ``args`` and every ``install`` argv -- and only
    when the config being updated runs exactly that argv (a manifest-sourced
    config, or one that inherits the manifest's command and args) and main's
    own pin reader names the same version -- and only when that config sets
    no cwd (a project's ``.npmrc`` or ``node_modules`` there decides what npm
    runs) and no env key ``npm_env_may_redirect`` cannot prove inert (the
    same rule that gates materialisation, applied to the config's own env).
    Everything else keeps main's reporting unchanged.
    """
    config = resolved.config
    if not isinstance(config, LocalMcpServerConfig):
        return None
    if config.cwd or npm_env_may_redirect(server_name, (config.env or {}).keys()):
        return None
    manifest_server = _manifest_for(project_root).get_server(server_name)
    if manifest_server is None or manifest_server.version is None:
        return None
    if [config.command, *config.args] != [
        manifest_server.command,
        *manifest_server.args,
    ]:
        return None
    return manifest_server.version if pinned_to == manifest_server.version else None


def _without_login(text: str) -> str:
    """Text from an entry or its package manager, without a login or key in it."""
    text = sanitize_auth_diagnostic(text, max_length=None)
    # That reads http addresses only, and pip and uvx take `git+ssh://` too.
    return re.sub(r"://[^/\s]*@", "://", text)


def _command_start(command: str, args: list[str]) -> str:
    """An entry's command for an answer. What follows may hold a key, so of the
    arguments only the first: with a package manager, a subcommand or package."""
    words = [*command.split(), *args]
    # The first may be an address, or a `KEY=value` written before the program.
    shown = [re.sub("=.*", "=...", _without_login(word)) for word in words[:1]]
    rest = words[1:]
    if rest and not rest[0].startswith("-") and shown[0] in _PACKAGE_MANAGERS:
        shown.append(_argument_without_values(rest.pop(0)))
    return " ".join([*shown, "..."] if rest else shown)


_PACKAGE_MANAGERS = frozenset({"npx", "npm", "uvx", "uv", "pip", "cargo", "docker"})


def _detect_effective_version_pin(
    package_type: Literal["npm", "pypi", "cargo", "docker", "unknown"],
    command: str,
    args: list[str],
    env: Mapping[str, str] | None,
    cwd: str | None,
) -> str | None:
    """Return the pinned version/tag *args* explicitly locks to, or ``None``.

    *env* (the server's environment OVERLAY) and *cwd* are threaded through to
    ``_npm_package_arg`` and are REQUIRED for the same reason they are there: on
    the npm path they are identity inputs, and a defaulted ``None`` would let a
    caller that has a server's ``env``/``cwd`` in hand forget to pass them and
    still type-check.

    Used by gateway.update_server: a server pinned to a concrete version
    cannot be moved to ``@latest`` by this tool while the pin stands (the
    README documents pinning a server's version in ``.mcp.json`` as the
    supported configuration channel, e.g. for ``index-it-mcp``).

    npm: reuses ``_npm_package_arg``/``_strip_npm_tag`` (the exact scan
    ``detect_package_type`` itself uses) rather than re-scanning
    independently, so this can never disagree with detect_package_type about
    which arg is "the package". ``@latest`` is not a pin -- it's what
    gateway.update_server would install anyway.

    pypi/uvx: ``detect_package_type`` does not strip anything for uvx, so an
    inline ``pkg==1.2.3`` token already makes the later PyPI lookup fail
    (returning ``latest_version=None``, which the existing "don't write on a
    failed fetch" gate already protects against) -- this check exists only
    to turn that into a clear, specific refusal message instead of an opaque
    "could not fetch latest version" one.

    docker: ``detect_package_type`` strips the ``:tag`` off the image
    reference, so without this branch ``docker run acme/server:1.2.3`` would
    pull ``acme/server:latest``, restart the still-pinned ``1.2.3`` config,
    and then record the latest digest as active -- the same silent
    misreporting the npm branch above exists to prevent (board review round
    3). Uses ``_docker_image_arg``/``_docker_image_tag`` so a registry host
    with a port (``registry:5000/img``) is not misread as a tag.

    cargo: ``cargo install`` pins with a separate ``--version X`` flag rather
    than an inline suffix, so it needs its own scan.
    """
    if package_type == "npm":
        # `command` is passed for the same reason detect_package_type passes
        # it: the scan is shared so the two cannot disagree about which
        # argument is "the package", and it can only be right for both `npm`
        # (subcommand first) and `npx` (package first) if it knows which it is
        # reading. Before this, `npm exec pkg@1.2` scanned to `exec`, whose
        # `_npm_tag` is None, so a REAL pin was reported as unpinned.
        raw = _npm_package_arg(args, command, env, cwd)
        if raw is None:
            return None
        tag = _npm_tag(raw)
        return None if not tag or tag == "latest" else tag
    if package_type == "pypi" and command == "uvx":
        # Shares `_uvx_package_arg` with detect_package_type for the same
        # reason the npm branch shares `_npm_package_arg`: two independent
        # scans disagreeing about which token is "the package" is how a real
        # pin gets missed. The previous scan skipped every `-`-prefixed token
        # and read `==` off the first bare one, which was wrong twice over
        # (Consiliency/pmcp#182): `--from=pkg==1.2.0` is a single `-`-prefixed
        # token, so a REAL pin read as unpinned and update_server would have
        # probed for latest and moved a server the operator had pinned; and
        # `--with requests==2.0 pkg` reported an injected DEPENDENCY's version
        # as the server's own pin, refusing an update that was never pinned.
        raw, _from_flag = _uvx_package_arg(args)
        if raw is not None and "==" in raw:
            _, _, version = raw.partition("==")
            return version or None
        # The other way uvx takes a version: `pkg@1.2.3`.
        # Not of `python@3.12`: uvx runs that Python, and no package.
        name, _, version = (raw or "").partition("@")
        if name != "python" and version != "latest" and is_version(version):
            return version
    if package_type == "docker":
        raw_image = _docker_image_arg(args)
        if raw_image is None:
            return None
        # A DIGEST is the tightest pin docker has -- immutable content
        # identity, stronger than any tag -- so it must be checked first and
        # independently of the tag. `_docker_image_tag` deliberately returns
        # None for a digest-only reference (a digest is not a tag), so reading
        # the tag alone would report `img@sha256:...` as UNPINNED. update_server
        # would then pull `image:latest`, restart the unchanged digest-pinned
        # config, and record the registry's newest digest -- announcing an
        # update while still running the old immutable image (ah board review,
        # red-team seat). `image:latest@sha256:...` is the same trap wearing a
        # tag that the `== "latest"` test would otherwise discard.
        digest = _docker_image_digest(raw_image)
        if digest:
            return digest
        tag = _docker_image_tag(raw_image)
        return None if not tag or tag == "latest" else tag
    if package_type == "cargo":
        for index, arg in enumerate(args):
            if arg.startswith("--version="):
                _, _, version = arg.partition("=")
                return version or None
            if arg == "--version" and index + 1 < len(args):
                return args[index + 1] or None
    return None


# Human-readable label for a ResolvedServerConfig.source, used in messages
# that need to point an operator at the file a pin (or other override) came
# from.
#: Which of `_resolve_lifecycle_target`'s lookups produced a lifecycle config.
_LifecycleLookup = Literal["configured", "manifest", "discovered", "running"]

_CONFIG_SOURCE_LABELS: dict[str, str] = {
    "project": "the project .mcp.json",
    "user": "the user .mcp.json",
    "custom": "the custom MCP config file",
    "manifest": "the manifest entry",
}


# Risk level ordering for filtering
RISK_ORDER = {"low": 1, "medium": 2, "high": 3, "unknown": 4}
TRACE_CONTEXT_KEYS = ("traceparent", "tracestate", "baggage")
TRACE_VALUE_DENY_PATTERN = re.compile(
    r"(bearer\s+|authorization|api[_-]?key|token|password|secret|sk-[A-Za-z0-9_-]{12,})",
    re.I,
)


class _GatewayToolSpec(NamedTuple):
    """One advertised gateway tool: its name, argument model, and description."""

    name: str
    input_model: type[BaseModel] | None
    description: str
    #: Mark the tool with ``ALWAYS_LOAD_META``. Only for the few that every use
    #: of pmcp starts with: each costs context in every Claude Code session.
    always_load: bool = False


#: Claude Code's documented per-tool key: it loads this tool's definition at the
#: start of a session instead of behind its tool search
#: (https://code.claude.com/docs/en/mcp#per-tool-alwaysload).
ALWAYS_LOAD_META = {"anthropic/alwaysLoad": True}


# The single source of each gateway tool's advertised inputSchema is the
# pydantic model its handler validates with (Consiliency/pmcp#236). `None`
# marks the tools dispatched with no arguments (see server.py call_tool).
_GATEWAY_TOOL_SPECS: tuple[_GatewayToolSpec, ...] = (
    _GatewayToolSpec(
        name="gateway.catalog_search",
        input_model=CatalogSearchInput,
        always_load=True,
        description=(
            "Search online tools for compact capability cards. Filter by "
            "server, tags or risk level. Set include_offline=true to include "
            "cached cards for offline servers. With that setting, a query may "
            "also return manifest server candidates separately from tool cards. "
            "Any query may also return cli_hints and registry_candidates. "
            "total_available counts tools before filtering."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.describe",
        input_model=DescribeInput,
        always_load=True,
        description=(
            "Get an argument summary with names, types, required flags and "
            "available tool metadata. This may connect the server. Cached "
            "summaries lack argument schemas. Nested constraints and allowed "
            "values can be missing. Replace template placeholders with actual values."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.invoke",
        input_model=InvokeInput,
        always_load=True,
        description=(
            "Invoke a downstream tool. PMCP checks required argument keys; it "
            "does not fully validate downstream argument or output schemas. "
            "Output is truncated when too large. ok is false when the call or "
            "the tool itself failed; a tool's own error is then in result."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.refresh",
        input_model=RefreshInput,
        description=(
            "Reload MCP server configuration. Use this when servers were added "
            "or changed, or to recover from connection errors. Servers whose "
            "config is unchanged keep running; removed or changed ones are "
            "stopped, and auto-start ones are reconnected. A server added with "
            "gateway.register_discovered_server is also stopped when its "
            "approval is withdrawn, the policy denies it, a key it was started "
            "with is deleted or changed, or it was registered again with a new "
            "version. Refuses while downstream requests or "
            "MCP tasks are active; set force=true to cancel them."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.connect_server",
        input_model=ConnectServerInput,
        description=(
            "Connect or start a known downstream MCP server by name. Resolves configured, provisioned manifest, and registered discovered servers."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.disconnect_server",
        input_model=DisconnectServerInput,
        description=(
            "Disconnect a running downstream MCP server without changing "
            "persistent config. A server from a config file starts again on its "
            "next use. Refuses by default when the server has pending requests "
            "or active MCP tasks; set force=true to cancel them."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.restart_server",
        input_model=RestartServerInput,
        description=(
            "Restart a known downstream MCP server without changing persistent "
            "config. Refuses by default when that server has pending requests "
            "or active MCP tasks; set force=true to cancel them."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.health",
        input_model=None,
        description=(
            "Get the status of the gateway and every server it tracks, "
            "connected or not: status, tool count, startup policy, missing "
            "credentials and next step. last_refresh_ts is when the gateway "
            "started, or last connected or disconnected a server on request; a "
            "server that starts on first use does not change it."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.config_status",
        input_model=None,
        description=(
            "Show read-only effective configuration and startup policy status with source attribution and non-secret diagnostics."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.get_startup_policy",
        input_model=None,
        description=(
            "Return persisted autoStart and legacy disableAutoStart entries grouped by config source."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.set_startup_policy",
        input_model=StartupPolicyOperation,
        description=(
            "Preview or explicitly apply an autoStart add/remove/set operation against one selected config source or path."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.request_capability",
        input_model=CapabilityRequestInput,
        always_load=True,
        description=(
            "Describe a task in plain language, such as 'search Slack messages'. "
            "PMCP can check for local CLIs and suggest servers without starting "
            "those servers. Verify the operation, permissions and existing "
            "connections before considering setup."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.sync_environment",
        input_model=SyncEnvironmentInput,
        description=(
            "Sync environment information from the host. Detects the platform (mac/wsl/linux/windows) and probes for installed CLIs. This information is used to prefer CLIs over MCP servers when matching capabilities."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.provision",
        input_model=ProvisionInput,
        description=(
            "Install and start one MCP server from the manifest or your config. "
            "Use this after reviewing candidates from "
            "gateway.request_capability. A server that is already running, "
            "configured or remote is handled before this returns (status "
            "already_running, complete or failed, no job_id). Otherwise, unless "
            "it fails at once (for example a missing key), it returns status "
            "started and a job_id: poll gateway.provision_status until it "
            "reports complete or a failure, because that poll connects the "
            "server. If you "
            "don't know the server name, use gateway.request_capability. A "
            "server added with gateway.register_discovered_server can also be "
            "started with gateway.connect_server, without a job."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.update_server",
        input_model=UpdateServerInput,
        description=(
            "Look for the latest version of a subordinate MCP server's package and restart the server, so that it can start with it; pmcp cannot see which version the server runs. Call this to check for and apply an update -- the gateway does not volunteer update notices, so nothing will prompt you. Refuses a server whose config pins a version, and a server registered with gateway.register_discovered_server. Refuses to restart by default when the server has pending requests or active MCP tasks; set force=true to cancel them."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.auth_connect",
        input_model=AuthConnectInput,
        description=(
            "Store credentials for a server and make them available to "
            "provisioning. Use this when gateway.provision reports missing "
            "authentication. After completing a URL sign-in, call it with "
            "auth_mode=url_elicitation, elicitation_id and "
            "consent_acknowledged=true instead; that stores no credential."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.submit_feedback",
        input_model=SubmitFeedbackInput,
        description=(
            "Prepare a PMCP feedback issue for GitHub. Returns an exact preview payload and a browser URL an operator can open. pmcp posts nothing itself unless the operator has enabled submission (`pmcp guidance --feedback-submission on`) and exported PMCP_FEEDBACK_TOKEN; confirm_submission=true records the user's consent and is not by itself authority to post."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.provision_status",
        input_model=ProvisionStatusInput,
        description=(
            "Check the status of a running server installation. Use after "
            "gateway.provision returns a job_id. Returns progress percentage, "
            "the last 5 output lines, and the tools when complete. Keep polling "
            "until status is complete, failed, timeout or not_found: the poll "
            "connects the server, and a ready server left unpolled for 10 "
            "minutes is stopped. An npx server counts as ready when it answers "
            "pmcp; it is stopped after 2 minutes without any output, or 10 "
            "minutes in all, without an answer."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.list_pending",
        input_model=ListPendingInput,
        description=(
            "List pending tool invocations with health status. Shows elapsed time, heartbeat age, and current state for each request. Use this to monitor long-running operations before deciding to cancel."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.cancel",
        input_model=CancelInput,
        description=(
            "Cancel a pending tool invocation. By default, refuses to cancel healthy requests (recent heartbeat). Use force=true to cancel anyway. Use gateway.list_pending first to see request IDs and health status."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.tasks_list",
        input_model=TasksListInput,
        description=(
            "List brokered downstream MCP tasks. MCP task IDs are opaque downstream task identifiers, not PMCP request IDs."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.tasks_get",
        input_model=TasksGetInput,
        description=("Get current status for one downstream MCP task."),
    ),
    _GatewayToolSpec(
        name="gateway.tasks_result",
        input_model=TasksResultInput,
        description=(
            "Fetch a downstream MCP task result. options limits and redacts "
            "output as in gateway.invoke; without options the result is "
            "redacted. ok is false when the request or the tool itself failed; "
            "a tool's own error is then in result."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.tasks_cancel",
        input_model=TasksCancelInput,
        description=(
            "Cancel a downstream MCP task by opaque task ID. Only a task PMCP has recorded (from gateway.invoke with task, gateway.tasks_list, gateway.tasks_get or gateway.tasks_result) can be cancelled; an already-finished task is reported without a downstream call. ok is true only when the task is over: status then says how it ended, and status unconfirmed means the server did not confirm the cancel. Use gateway.cancel only for PMCP request IDs from gateway.list_pending."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.search_registry",
        input_model=SearchRegistryInput,
        description=(
            "Search the public MCP Registry for external servers. Use this when "
            "gateway.request_capability returns not_available. The registry "
            "searches server names, not descriptions, so give one to five ordinary "
            "words that a name can contain, never the whole request; they are sent "
            "to the registry. An empty "
            "result does not prove a server is absent: truncated and note say "
            "when servers can be missing. Results may repeat manifest servers. "
            "registry_type says which registry has a result's package; only "
            "npm packages can be registered. Call "
            "gateway.register_discovered_server, then gateway.connect_server to "
            "install and start one. Starting a discovered package needs an "
            "operator to approve its exact version first (pmcp trust "
            "approve-package) unless package policy allows it."
        ),
    ),
    _GatewayToolSpec(
        name="gateway.register_discovered_server",
        input_model=RegisterDiscoveredServerInput,
        description=(
            "Register an externally-discovered MCP server package so it can be "
            "started. Call this after gateway.search_registry to register the "
            "chosen package, then call gateway.connect_server to install and "
            "start it. Only npm packages can be registered: one that the MCP "
            "Registry lists as anything else, or without a type, is refused. "
            "Registration pins the version resolved from npm and "
            "lasts until the gateway restarts; gateway.connect_server refuses "
            "it until an operator approves that exact version (pmcp trust "
            "approve-package) or package policy allows it."
        ),
    ),
)

#: Advertised tool name -> the model its handler validates arguments with.
GATEWAY_TOOL_INPUT_MODELS: dict[str, type[BaseModel] | None] = {
    spec.name: spec.input_model for spec in _GATEWAY_TOOL_SPECS
}


@functools.cache
def _derived_gateway_tools() -> tuple[Tool, ...]:
    """Derive every Tool once per process: ``input_schema_for`` walks 23 model
    schemas (~13 ms), and ``GatewayServer`` looks the list up on every
    ``tools/call`` and ``tools/list``."""
    return tuple(
        Tool(
            name=spec.name,
            description=spec.description,
            input_schema=input_schema_for(spec.input_model),
            _meta=dict(ALWAYS_LOAD_META) if spec.always_load else None,
        )
        for spec in _GATEWAY_TOOL_SPECS
    )


def get_gateway_tool_definitions() -> list[Tool]:
    """Get MCP tool definitions for the gateway, schemas derived from the models."""
    return list(_derived_gateway_tools())


def _summarize_arg_schema(
    prop: dict[str, Any],
) -> tuple[str, dict[str, Any] | None, str]:
    """Summarize one argument's JSON Schema, one level deep.

    Returns ``(type_str, item_schema, placeholder)`` where ``item_schema`` is a
    compact nested summary (or None for scalars) and ``placeholder`` is a JSON
    example string. For array-of-objects the placeholder shows the nested item
    shape (e.g. ``[{"query": "<string>"}]``) so agents can invoke correctly on
    the first try instead of guessing at the bare ``array`` type.
    """
    prop_type = str(prop.get("type", "unknown"))

    def _prop_type(p: dict[str, Any]) -> str:
        return str(p.get("type", "unknown"))

    if prop_type == "array":
        items = prop.get("items")
        if isinstance(items, dict):
            item_type = _prop_type(items)
            if item_type == "object":
                item_props = items.get("properties", {})
                item_required = items.get("required", [])
                properties = {
                    key: _prop_type(value) if isinstance(value, dict) else "unknown"
                    for key, value in item_props.items()
                }
                item_schema: dict[str, Any] = {
                    "type": "object",
                    "required": list(item_required),
                    "properties": properties,
                }
                # Prefer required item fields for the example; fall back to all.
                example_keys = list(item_required) or list(properties)
                example = {
                    key: f"<{properties.get(key, 'unknown')}>" for key in example_keys
                }
                return prop_type, item_schema, json.dumps([example])
            # Array of scalars: record item type only.
            return prop_type, {"type": item_type}, json.dumps([f"<{item_type}>"])
        return prop_type, None, "<required: array>"

    if prop_type == "object":
        obj_props = prop.get("properties")
        if isinstance(obj_props, dict):
            obj_required = prop.get("required", [])
            properties = {
                key: _prop_type(value) if isinstance(value, dict) else "unknown"
                for key, value in obj_props.items()
            }
            item_schema = {
                "required": list(obj_required),
                "properties": properties,
            }
            example = {key: f"<{value}>" for key, value in properties.items()}
            return prop_type, item_schema, json.dumps(example)
        return prop_type, None, "<required: object>"

    # Scalar: no nested schema, caller keeps the existing placeholder form.
    return prop_type, None, ""


_PASCAL_RE = re.compile(r"^[A-Z][a-z]{3,}$")


def _names_an_unknown_service(query: str, server_names: Iterable[str]) -> bool:
    """Whether a non-initial PascalCase word names no known server (issue #56).

    Shared by the category pre-check and the overlay-CLI rule
    (Consiliency/pmcp#342 rev 5), so both read the query the same way.
    """
    known = {
        n.lower().replace("-", "").replace("_", "").replace(" ", "")
        for n in server_names
        if isinstance(n, str)
    }
    return any(
        idx > 0
        and _PASCAL_RE.match(w)
        and w.lower().replace("-", "").replace("_", "") not in known
        for idx, w in enumerate(query.split())
    )


def _log_unusable_manifest_entry(where: str, name: object, exc: BaseException) -> None:
    """One manifest entry a consumer could not use, named safely, no values."""
    logger.warning(
        f"{where}: skipping an unusable manifest entry ({_server_label(name)}): "
        f"{type(exc).__name__}"
    )


# The order in which `request_capability` answers (Consiliency/pmcp#342 rev 7).
# This tuple is the only statement of it: `request_capability` asks each tier in
# turn, through `_capability_tier_<tier>`, and returns the first answer. A CLI an
# overlay added or replaced answers last, after every server tier and after the
# shipped CLIs, so no return path can let it pre-empt a server. A tier added
# later goes before `overlay_cli` and outranks it without further change.
REQUEST_CAPABILITY_TIERS: tuple[str, ...] = (
    "name",  # a manifest server the query names (yields to a colliding shipped CLI)
    "shipped_cli",  # the first available shipped CLI hint (main's precedence)
    "category",  # the base-only category tier
    "configured",  # a .mcp.json server, by keyword
    "registry",  # MCP Registry candidates for an unknown named service
    "overlay_cli",  # the first available overlay CLI hint: always last
)


@dataclass
class _CapabilityRequest:
    """What every `request_capability` tier reads, computed once per request."""

    parsed: CapabilityRequestInput
    manifest: Manifest
    merged_manifest: Manifest
    configured_servers: dict[str, ResolvedServerConfig]
    shipped_cli_match: CLIHintMatch | None
    overlay_cli_match: CLIHintMatch | None
    running_servers: list[str]
    unknown_service: bool


#: Said in ``errors`` and the audit when the tool itself failed. Fixed text: what
#: the tool said is in ``result``, under the output policy.
TOOL_FAILED = (
    "The tool reported a failure (isError: true). Its own answer is in result."
)


def _redacts_patterns(options: InvokeOptions | None, *, task: bool) -> bool:
    """Whether the policy's patterns are applied to a tool's result: as the caller
    says, and else only to the result of a task."""
    asked = options.redact_secrets if options is not None else None
    return task if asked is None else asked


#: What a program says that could not sign in. Only so much of its text is looked at.
_ABOUT_A_LOGIN = re.compile(
    r"\b(?:401|403|unauthori[sz]ed|unauthenticated|forbidden|authenticat\w*"
    r"|credentials?|password|log ?in|sign ?in|api[ _-]?key|(?:access|auth)[ _-]?token)\b",
    re.IGNORECASE,
)
_LOOKED_AT = 4000


def _tool_failed(answer: Any) -> bool:
    """Does a downstream tool's answer say that the tool failed? Asked of the
    answer as it came: the output policy can cut it or take the flag out."""
    return isinstance(answer, dict) and answer.get("isError") is True


def _in_request_scope(method: Any) -> Any:
    """Run a gateway tool in one request's pin scope (reused when the
    upstream handler already opened one): the modern partition a call
    fetches is used for that whole call (v14 MODERN M1c-1b)."""

    @functools.wraps(method)
    async def scoped(self: Any, *args: Any, **kwargs: Any) -> Any:
        with request_scope():
            return await method(self, *args, **kwargs)

    return scoped


class GatewayTools:
    """Gateway tool handler implementations."""

    #: The project this gateway serves; ``None`` means the served project root
    #: (``env_store.serve_project_root``). Every credential lookup here answers
    #: for it (Consiliency/pmcp#372 round 9). A class default so that an
    #: instance made without ``__init__`` reads the served root.
    _project_root: Path | None = None

    def __init__(
        self,
        client_manager: ClientManager,
        policy_manager: PolicyManager,
        project_root: Path | None = None,
        custom_config_path: Path | None = None,
        guidance_config: GuidanceConfig | None = None,
        descriptions_cache: DescriptionsCache | None = None,
        descriptions_cache_path: Path | None = None,
    ) -> None:
        self._client_manager = client_manager
        self._policy_manager = policy_manager
        # The project this object serves, BOUND at construction: the explicit
        # root, else the served one, else the one discovered from the working
        # directory NOW. Everything it loads (configs, endpoints) and every
        # credential it looks up use this one root, so a later chdir cannot
        # pair this project's endpoint with another project's credential
        # (Consiliency/pmcp#372 round 16, board round 15 claude F001).
        self._project_root: Path = bind_project_root(project_root)
        self._custom_config_path = custom_config_path
        self._guidance_config = guidance_config
        self._descriptions_cache = descriptions_cache
        # Where the descriptions cache lives on disk (.mcp-gateway/descriptions.yaml
        # by default). Needed so a successful gateway.update_server can persist the
        # refreshed version, not just patch the in-memory copy -- see update_server().
        self._descriptions_cache_path = descriptions_cache_path
        self._detected_clis: set[str] | None = None
        self._detected_cli_infos: dict[str, CLIInfo] = {}
        self._platform: str | None = None
        self._discovered_server_configs: dict[str, ServerConfig] = {}
        # The packages each MCP Registry server listed when last read, by the
        # server's name: registration refuses one that is not on npm.
        self._registry_listed: dict[str, list[RegistryPackage]] = {}
        # The registry identity each discovered config was pinned to at
        # registration. Written only alongside its config, and only by
        # register_discovered_server; `provision` gates on it (#230).
        self._discovered_server_identities: dict[str, PackageIdentity] = {}
        # provision_status finalization is one-shot per job: the per-job lock
        # serializes the server_ready→adopt handoff (and the complete→refresh)
        # so concurrent polls cannot double-adopt or re-refresh a finished job.
        self._provision_finalize_locks: dict[str, asyncio.Lock] = {}
        self._provision_finalized: set[str] = set()
        self._feedback_events: list[dict[str, Any]] = []
        self._audit_events: deque[GatewayAuditEvent] = deque(maxlen=64)
        self._provisioned_registry: dict[str, str | None] = (
            self._load_provisioned_registry()
        )
        self._startup_observations: StartupObservationSnapshot = {}
        #: Marked servers that were asked for and are, or were, off.
        self._refused_off: set[str] = set()
        # The modern-peer definition last delivered to the client manager's
        # ``on_modern_config_changed`` (IF-M2); ``None`` until an accepted
        # refresh delivers one.
        self._modern_config: ModernPeerConfig | None = None
        # Delivery and commit are serialized; each refresh's config read takes
        # the next generation, and a delivery whose read is older than one
        # that already reached the lock is stale and skipped, so a slow
        # consumer can never let an older read overwrite a newer one.
        self._modern_lock = asyncio.Lock()
        # The accepted refreshes that have not ended, by their request number.
        self._refreshing: dict[int, asyncio.Event] = {}
        # Set when a delivery failed or was cancelled: the manager then holds
        # no modern peer while ``_modern_config`` still names the last value
        # delivered, so the next accepted refresh delivers even when the
        # effective definition is unchanged.
        self._modern_dirty = False
        self._modern_read_generation = 0
        self._modern_seen_generation = 0
        self._transport_diagnostics = GatewayDiagnosticsInfo(
            transport="gateway",
            audit_buffer_size=self._audit_events.maxlen or 0,
        )

    def _build_cli_probe_configs(self, manifest: Manifest) -> dict[str, dict[str, Any]]:
        return {
            name: {
                "check_command": cli.check_command,
                "help_command": cli.help_command,
            }
            for name, cli in manifest.cli_alternatives.items()
        }

    async def _resolve_cli_availability(
        self,
        manifest: Manifest,
        *,
        explicit_available_clis: list[str] | None = None,
    ) -> tuple[set[str], dict[str, CLIInfo]]:
        detected_cli_infos = dict(self._detected_cli_infos)

        if explicit_available_clis is not None:
            detected_clis = set(explicit_available_clis)
            detected_clis.update(detected_cli_infos)
            if self._detected_clis is not None:
                detected_clis.update(self._detected_clis)
            return detected_clis, detected_cli_infos

        if detected_cli_infos:
            detected_clis = set(detected_cli_infos)
            self._detected_clis = detected_clis
            return detected_clis, detected_cli_infos

        if self._detected_clis is not None:
            return set(self._detected_clis), detected_cli_infos

        platform = detect_platform()
        detected_cli_infos = await probe_clis(self._build_cli_probe_configs(manifest))
        detected_clis = set(detected_cli_infos)
        self._detected_cli_infos = detected_cli_infos
        self._detected_clis = detected_clis
        self._platform = platform
        return detected_clis, detected_cli_infos

    def set_startup_observations(
        self, observations: StartupObservationSnapshot
    ) -> None:
        """Replace startup policy observations used by gateway.health."""
        self._startup_observations = dict(observations)

    def set_transport_diagnostics(self, diagnostics: GatewayDiagnosticsInfo) -> None:
        """Replace safe transport diagnostics surfaced by gateway.health."""
        self._transport_diagnostics = diagnostics

    def _safe_trace_value(self, value: Any) -> str | None:
        if not isinstance(value, str) or not value:
            return None
        if len(value) > 1024 or TRACE_VALUE_DENY_PATTERN.search(value):
            return None
        return value

    def _extract_trace_context(
        self, input_data: dict[str, Any]
    ) -> TraceContextInfo | None:
        values: dict[str, str] = {}
        for candidate in (
            input_data.get("_meta"),
            input_data.get("meta"),
            input_data.get("trace_context"),
            input_data.get("traceContext"),
        ):
            if not isinstance(candidate, dict):
                continue
            for key in TRACE_CONTEXT_KEYS:
                if key in values:
                    continue
                safe_value = self._safe_trace_value(candidate.get(key))
                if safe_value is not None:
                    values[key] = safe_value
        if not values:
            return None
        return TraceContextInfo.model_validate(values)

    def record_result_guard(self, observation: ResultGuardObservation) -> None:
        """Record enforcement without replacing the enclosing invocation audit."""
        token = _LAST_AUDIT.set(_LAST_AUDIT.get())
        try:
            self._audit(
                method=observation.method,
                action="result_guard",
                outcome="refused" if observation.result_guard_reason else "success",
                started_at=time.monotonic(),
                protocol_version=observation.protocol_version,
                server_name=observation.server_name,
                dropped_meta_key=observation.dropped_meta_key,
                dropped_meta_count=observation.dropped_meta_count,
                result_guard_reason=observation.result_guard_reason,
            )
        finally:
            _LAST_AUDIT.reset(token)

    def _audit(
        self,
        *,
        method: str,
        action: str,
        outcome: Literal["success", "failure", "refused"],
        started_at: float,
        server_name: str | None = None,
        tool_id: str | None = None,
        task_id: str | None = None,
        protocol_version: str | None = None,
        auth_state: str = "none",
        auth_event: AuthEventKind | None = None,
        error: str | None = None,
        trace_context: TraceContextInfo | None = None,
        dropped_meta_key: Literal["io.modelcontextprotocol/files"] | None = None,
        dropped_meta_count: int | None = None,
        result_guard_reason: GuardReason | None = None,
    ) -> None:
        safe_error = None
        if error:
            safe_error = self._sanitize_error(Exception(error))
        if auth_event is None:
            auth_event = self._auth_event_for_state(auth_state)
        self._audit_events.append(
            GatewayAuditEvent(
                timestamp=time.time(),
                method=method,
                action=action,
                outcome=outcome,
                latency_ms=round((time.monotonic() - started_at) * 1000),
                server_name=server_name,
                tool_id=tool_id,
                task_id=task_id,
                protocol_version=protocol_version,
                auth_state=cast(Any, auth_state),
                auth_event=auth_event,
                error=safe_error,
                trace_present=trace_context is not None,
                dropped_meta_key=dropped_meta_key,
                dropped_meta_count=dropped_meta_count,
                result_guard_reason=result_guard_reason,
            )
        )
        _LAST_AUDIT.set(self._audit_events[-1])

    @staticmethod
    def _sanitize_error(e: Exception) -> str:
        """Return a safe error string: strip absolute paths, truncate to 400 chars."""
        msg = sanitize_auth_diagnostic(e)
        msg = re.sub(r"(/[^\s:,\"']+)", lambda m: os.path.basename(m.group(1)), msg)
        return msg[:400]

    def _auth_metadata_for_server(self, server_config: ServerConfig | None):
        if server_config is None:
            return None
        metadata = normalize_auth_metadata(
            protected_resource_metadata_url=server_config.protected_resource_metadata_url,
            authorization_server_metadata_url=server_config.authorization_server_metadata_url,
            oidc_issuer_url=server_config.oidc_issuer_url,
            oidc_discovery_url=server_config.oidc_discovery_url,
            client_id_metadata_document_url=server_config.client_id_metadata_document_url,
            declared_scopes=server_config.declared_scopes,
        )
        if not any(
            [
                metadata.protected_resource_metadata_url,
                metadata.authorization_server_metadata_url,
                metadata.oidc_issuer_url,
                metadata.oidc_discovery_url,
                metadata.client_id_metadata_document_url,
                metadata.declared_scopes,
            ]
        ):
            return None
        return metadata

    def _auth_challenge_from_message(self, message: str):
        match = re.search(r"WWW-Authenticate(?:\s*[:=]\s*|\s+)(.+)", message, re.I)
        if not match:
            return None
        return parse_www_authenticate(match.group(1))

    @staticmethod
    def _auth_event_for_state(auth_state: str) -> AuthEventKind | None:
        if auth_state == "credential_unavailable":
            return "credential_unavailable"
        if auth_state == "credential_rejected":
            return "credential_rejected"
        if auth_state == "insufficient_scope":
            return "insufficient_scope"
        if auth_state == "elicitation_required":
            return "url_elicitation_required"
        if auth_state == "policy_denied":
            return "policy_denied"
        return None

    def _credential_rejected(self, server_name: str) -> bool:
        """Did the provider reject the credential the server was started with?"""
        probe = getattr(self._client_manager, "credential_rejected", None)
        return callable(probe) and probe(server_name) is True

    def _server_down(self, server_name: str) -> bool:
        """No instance of the server runs (or is starting) now."""
        status = self._client_manager.get_server_status(server_name)
        return status is None or status.status not in (
            ServerStatusEnum.ONLINE,
            ServerStatusEnum.CONNECTING,
        )

    def _left_out_note(self, server_name: str) -> str:
        """What to add to "connected" when the tool limit cut the server's list."""
        probe = getattr(self._client_manager, "tools_left_out", None)
        left_out, limit = probe(server_name) if callable(probe) else (0, 0)
        if not left_out:
            return ""
        return (
            f" pmcp lists at most {limit} tools per server and left out {left_out}. "
            "To see them all, raise limits.max_tools_per_server in the user's policy "
            "file, and in the project's if that sets it, and restart pmcp."
        )

    def _withheld_note(self, server_name: str) -> str | None:
        """What an agent reads if the running server does not get every exported
        variable because of a project's address, else ``None``."""
        connected = getattr(self._client_manager, "get_connected_configs", None)
        running = connected().get(server_name) if callable(connected) else None
        if not isinstance(running, ResolvedServerConfig):
            return None
        withheld = withheld_beside_project(running, self._project_root)
        return WITHHELD_NOTE if withheld else None

    @staticmethod
    def _note_after_failed_start(started: Any) -> str:
        """What an agent reads after the error of a start: of a server's status, or
        of an installation's job."""
        left_out = getattr(started, "keys_left_out", False) is True
        return f" {LEFT_OUT_NOTE}" if left_out else ""

    def _left_out_keys_note(self, server_name: str, answer: Any) -> str | None:
        """What an agent reads if a tool's failed *answer* is about a login, and the
        server did not get every exported key."""
        status = self._client_manager.get_server_status(server_name)
        if getattr(status, "keys_left_out", False) is not True:
            return None
        content = answer.get("content")
        texts = [
            block["text"][:_LOOKED_AT]
            for block in (content[:5] if isinstance(content, list) else ())
            if isinstance(block, dict) and isinstance(block.get("text"), str)
        ]
        return LEFT_OUT_NOTE if any(map(_ABOUT_A_LOGIN.search, texts)) else None

    def _failed_start(self, server_name: str) -> tuple[str, str] | None:
        """``(error, next_step)`` when the last start of a local server failed,
        or a remote one refused the connection, else ``None``
        (Consiliency/pmcp#302). Whether the server lacks a login
        is then not known: ``auth_state`` is ``unknown``, not ``none``."""
        status = self._client_manager.get_server_status(server_name)
        phase = getattr(status, "startup_phase", None)
        if status is None or status.status is not ServerStatusEnum.ERROR:
            return None
        advice = getattr(status, "refusal_advice", None)
        if phase is None and advice is None:
            return None
        connect = f"gateway.connect_server(server_name='{server_name}')"
        if advice is not None:
            next_step = f"{advice} Then {connect}."
        elif phase == "spawn":
            next_step = (
                f"Check that the command configured for '{server_name}' exists and "
                f"that pmcp may run it, then {connect}."
            )
        elif status.last_error == str(UnsupportedProtocolVersion()):
            next_step = (
                "The server and pmcp have no MCP protocol version in common. "
                f"Update the server or pmcp, then {connect}."
            )
        else:
            next_step = (
                "Read what the server wrote to stderr: run pmcp with "
                f"--log-level debug, call {connect} again, then "
                f"`pmcp logs --server {server_name}`."
            )
            next_step += self._note_after_failed_start(status)
        return self._sanitize_error(Exception(status.last_error or "")), next_step

    def _start_needs_login(self, server_name: str) -> bool:
        """Did the last start fail because the server wants a login, or another
        one? Then the user has to act: it is no technical failure."""
        status = self._client_manager.get_server_status(server_name)
        if status is None:
            return False
        said = status.last_error or ""
        return bool(
            status.login_refused
            or self._auth_challenge_from_message(said)
            or parse_url_elicitation_error(said)
        )

    def _rejection_outranks(self, server_name: str, *states: str) -> bool:
        """Is ``credential_rejected`` what to report for the server, when the
        reporting surface computed ``states`` itself (plan 3.8)?

        Not for a server that is down because its credential lookup failed:
        that outranks a rejection and is reported as it always was.
        """
        if not self._credential_rejected(server_name) or (
            highest_auth_state("credential_rejected", *states) != "credential_rejected"
        ):
            return False
        status = self._client_manager.get_server_status(server_name)
        return not (
            self._server_down(server_name)
            and _LOOKUP_FAILED.fullmatch(getattr(status, "last_error", None) or "")
        )

    @staticmethod
    def _credential_rejected_next_step(server_name: str) -> str:
        return (
            "The provider rejected this server's credential. Replace it where "
            "it is kept (the user store, or the 1Password item it references), "
            f"then gateway.restart_server(server_name='{server_name}')."
        )

    def _rank_rejection(self, output: Any, event: GatewayAuditEvent | None) -> None:
        """Report a recorded rejection in ``output`` if it ranks highest there."""
        if getattr(output, "status", None) == "started":
            # An install is under way with the credential of now, which the
            # rejection is not about (Consiliency/pmcp#509).
            return
        invoked = isinstance(output, InvokeOutput)
        name = output.tool_id.split("::", 1)[0] if invoked else output.server
        if not self._credential_rejected(name):
            return
        if (
            output.auth_state == "missing_auth"
            and output.missing_env_vars
            and self._server_down(name)
        ):
            # The credential is absent from every layer and nothing runs with
            # it any more: there is nothing left to be rejected.
            self._client_manager.forget_credential(name)
            return
        # The tool answered. If it failed, that need not be about the key, and the
        # rejection is from an earlier start: it does not explain this answer.
        answered = invoked and (output.ok or output.result is not None)
        if answered or not self._rejection_outranks(name, output.auth_state):
            return
        output.auth_state = "credential_rejected"
        output.next_step = self._credential_rejected_next_step(name)
        if event is not None:
            event.auth_state = "credential_rejected"
            event.auth_event = "credential_rejected"

    def _drop_gone_rejections(self, resolution: Any, removed: set[str]) -> None:
        """At a refresh: a rejection ends with its credential (absent by the
        gate ``connect_server`` uses) or its config entry, unless an instance
        still runs with it (plan 3.8)."""
        kept = {c.name: c for c in resolution.lazy_configs + resolution.eager_configs}
        skips = {skip.name: skip.reason for skip in resolution.skipped}
        names = getattr(self._client_manager, "rejected_names", None)
        for name in names() if callable(names) else []:
            gone = name in removed or skips.get(name) == StartupSkipReason.MISSING_AUTH
            if name in kept:
                gap = self._configured_duplicate_missing_credential(name, kept[name])
                gone = gone or (gap is not None and gap[2] is None)
            elif name not in skips:
                gone = True
            if gone and self._server_down(name):
                self._client_manager.forget_credential(name)

    @staticmethod
    def _auth_event_for_challenge(auth_challenge: Any | None) -> AuthEventKind | None:
        if auth_challenge is None:
            return None
        if getattr(auth_challenge, "missing_scopes", None):
            return "insufficient_scope"
        return "remote_auth_challenge"

    @property
    def _provisioned_registry_path(self) -> Path:
        return provisioned_registry_path()

    def _load_provisioned_registry(self) -> dict[str, str | None]:
        """Load the persisted provisioned-server registry from disk."""
        return load_provisioned_registry()

    def _save_provisioned_registry(self) -> None:
        """Persist the provisioned-server registry to disk."""
        try:
            # Inside the `try`: without a usable home there is no path, and a
            # server that is connected stays provisioned all the same.
            path = self._provisioned_registry_path
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "w") as f:
                json.dump(self._provisioned_registry, f)
        except Exception as e:
            logger.warning(f"Could not save provisioned registry: {exception_text(e)}")

    def _register_provisioned_server(
        self, server_name: str, env_var: str | None
    ) -> None:
        """Record a successfully provisioned server in the registry."""
        self._provisioned_registry[server_name] = env_var
        self._save_provisioned_registry()

    # === Stale Version Indexer ===

    async def _ensure_server_for_tool(self, tool_id: str) -> bool:
        """Ensure server is connected for a tool, triggering lazy-start if needed.

        Args:
            tool_id: Tool ID in format "server::tool_name"

        Returns:
            True if server is ready, False if connection failed

        Raises:
            _LazyStartRefused: the server is not running and may not be
                started now, e.g. because its required credential is missing
        """
        # Parse server name from tool_id
        if "::" not in tool_id:
            return False
        server_name = tool_id.split("::")[0]

        held = self._holds_name_only(server_name)
        if held is not None:
            raise _LazyStartRefused(
                self._credential_unavailable_lifecycle_output(
                    server_name,
                    held,
                    action="connect",
                    prior_status=self._status_value(server_name),
                )
            )

        # Check if server needs lazy-start
        if self._client_manager.is_lazy_server(server_name):
            return await self._start_registered(server_name)

        # Server is either online or in error state
        return self._client_manager.is_server_online(server_name)

    def _holds_name_only(self, server_name: str) -> str | None:
        """Why, at the last load, the name was held while a hosted server must
        not stand in for its entry (``HELD_NAME_REASONS``), or a stored key was
        not for the entry (``PROJECT_CONFIGURED``), else ``None``."""
        observation = self._startup_observations.get(server_name)
        reason = getattr(observation, "credential_reason", None)
        if reason not in (*HELD_NAME_REASONS, PROJECT_CONFIGURED):
            return None
        return None if self._client_manager.is_server_online(server_name) else reason

    async def _start_registered(self, server_name: str) -> bool:
        """Start a lazy server as it was registered, with its credential of now.

        No config file, overlay or manifest is read for WHAT to start: one that
        is half-saved, or edited and not approved, could put a wider definition
        in the registered one's place. Edits take effect at ``gateway.refresh``.

        The gate is synchronous, and runs before the start takes the lifecycle
        lock. Raises :class:`_LazyStartRefused`.
        """
        starting = not self._client_manager.is_server_online(server_name)
        registered = self._registered(server_name) if starting else None
        if registered is not None:
            config, failure = self._check_registered(registered)
            if failure is not None:
                logger.warning(f"Not starting {server_name}: {failure.auth_state}")
                raise _LazyStartRefused(failure)
            self._update_lazy_registration(config)
        logger.info(f"Triggering lazy-start for server: {server_name}")
        checked = False

        async def check(name: str) -> None:
            nonlocal checked
            checked = True
            await self._recheck_lazy_start(name)

        overtaken: str | None = None
        outdated = False
        try:
            connected = await self._client_manager.ensure_connected(
                server_name, check=check
            )
        except StartOvertakenError as ended:
            connected, overtaken = False, ended.entry
            outdated = ended.outdated
        if isinstance(overtaken, StartRefusal):
            # The start would have used a config that took the place of the
            # one judged above.
            gating = _GATING_TOOL_CALL.set(True)
            try:
                raise _LazyStartRefused(
                    self._start_refused_output(server_name, "connect", overtaken)
                )
            finally:
                _GATING_TOOL_CALL.reset(gating)
        if starting and connected and not checked:
            # Another caller's start or connect brought it up.
            await self._recheck_lazy_start(server_name)
        if registered is not None and not connected:
            # A stop asked for since the gate supersedes this start. When the
            # server was stopped because its key was deleted, say that.
            current = self._registered(server_name)
            if current is not None:
                _config, failure = self._check_registered(current, running=True)
                if failure is not None and failure.auth_state == "missing_auth":
                    raise _LazyStartRefused(failure)
        if overtaken is not None:
            output = self._overtaken_start(server_name, overtaken, outdated=outdated)
            # Not a missing tool, so not that code: the call can be made again.
            # Unless the answer would stay the same: then a code that is not
            # retryable.
            raise _LazyStartRefused(
                output,
                ErrorCode.E301_TOOL_NOT_FOUND if outdated else None,
            )
        return connected

    def _start_refused_output(
        self,
        server_name: str,
        action: Literal["connect", "restart"],
        refusal: StartRefusal,
        *,
        prior_status: str | None = None,
        tasks: TaskCancelCounts | None = None,
        cancelled: int = 0,
        active_tasks: int = 0,
    ) -> LifecycleServerOutput:
        """The answer for a start that `start_refusal` stopped: the policy's
        reason, as the gate of the same call would have given it.

        The counts are the caller's to give. Only a restart has any: it deals
        with a running instance, and a connect answer never counts tasks."""
        tasks = tasks or TaskCancelCounts()
        return self._lifecycle_output(
            ok=False,
            server=server_name,
            action=action,
            prior_status=prior_status or self._status_value(server_name),
            cancelled_request_count=cancelled,
            active_task_count=active_tasks,
            cancelled_task_count=tasks.cancelled,
            skipped_task_count=tasks.skipped,
            message=refusal,
            errors=[str(refusal)],
            auth_state=refusal.auth_state,
        )

    def _overtaken_start(
        self, server_name: str, message: str, *, outdated: bool
    ) -> LifecycleServerOutput:
        """The answer to a tool call whose lazy start another request ended,
        with advice that works for the server as it is now."""
        status = self._status_value(server_name)
        if outdated:
            next_step = "Run gateway.refresh, then retry the call."
        elif self._client_manager.is_lazy_server(server_name) or status in {
            ServerStatusEnum.ONLINE.value,
            ServerStatusEnum.CONNECTING.value,
        }:
            next_step = "Retry the call: it starts the server if it is not running."
        else:
            next_step = (
                "Another request stopped or removed the server. If it is still "
                f"configured, gateway.connect_server(server_name='{server_name}') "
                "starts it."
            )
        gating = _GATING_TOOL_CALL.set(True)
        try:
            return self._lifecycle_output(
                ok=False,
                server=server_name,
                action="connect",
                prior_status=status,
                message=message,
                errors=[message],
                next_step=next_step,
            )
        finally:
            _GATING_TOOL_CALL.reset(gating)

    def _registered(self, server_name: str) -> ResolvedServerConfig | None:
        """The config registered for the server's lazy start, if any."""
        lazy_configs = getattr(self._client_manager, "lazy_configs", None)
        config = lazy_configs().get(server_name) if callable(lazy_configs) else None
        return config if isinstance(config, ResolvedServerConfig) else None

    def _starts_as_registered(self, server_name: str) -> bool:
        """For a name no config file has now: would installing the manifest's
        server start something else than what is registered?"""
        config = self._registered(server_name)
        if config is None:
            return False
        _entry, unchanged, _source = self._entry_of(config)
        return config.source != "manifest" or not unchanged

    def _entry_of(
        self, config: ResolvedServerConfig
    ) -> tuple[ServerConfig | None, bool, ProvisionSource]:
        """What a registered server's name finds outside the config files now,
        whether that is what ``config`` registered, and which lookup has it:
        an agent's unless the manifest defines exactly ``config``, so that no
        edit makes an agent's registration count as the manifest's."""
        entry = self._listed(config.name, config)
        if entry is not None and _defines(entry, config):
            return entry, True, "manifest"
        discovered = self._discovered_server_configs.get(config.name)
        if discovered is None:
            return entry, False, "manifest"
        return entry or discovered, _defines(discovered, config), "discovered"

    def _check_registered(
        self, config: ResolvedServerConfig, *, running: bool = False
    ) -> tuple[ResolvedServerConfig, LifecycleServerOutput | None]:
        """A registered config with its credential of now, or why not to start it.

        Policy and package approval are judged on what is registered. The
        credential is looked up under the keys the registration was resolved
        with. ``running``: the server was just started with ``config``, or was
        about to be, so a credential it was given counts as missing too,
        required or not.
        """
        gating = _GATING_TOOL_CALL.set(True)
        try:
            return self._check_registered_now(config, running)
        finally:
            _GATING_TOOL_CALL.reset(gating)

    def _registered_package_refusal(
        self,
        config: ResolvedServerConfig,
        found: tuple[ServerConfig | None, bool, ProvisionSource],
        verb: str,
    ) -> tuple[str, AuthState] | None:
        """Why the package gate forbids starting a registered config: the
        message and auth_state, or ``None``. ``found``: its `_entry_of`."""
        if config.source != "manifest":
            return None
        name = config.name
        entry, unchanged, source = found
        judged = entry if unchanged else None
        if judged is None:
            run, command, args = config.config, "", list[str]()
            if isinstance(run, LocalMcpServerConfig):
                command, args = run.command, run.args
            # With the mark of what was registered: the entry may have changed.
            judged = ServerConfig(name, "", [], {}, command, args, risk=config.risk)
            lookup = config.credential_lookup
            if lookup is not None and lookup.package is not None:
                # And with the keys it asks for.
                judged.entry_origin = "discovered"
                judged.package = lookup.package
                judged.package_env_vars = [*lookup.env_vars]
        decision = evaluate_provision(
            judged,
            self._discovered_server_identities.get(name)
            if source == "discovered"
            else None,
            source=source,
            policy=self._policy_manager,
        )
        if not decision.allowed:
            return self._note_refusal(verb, name, decision)
        if not unchanged and config.risk is None and self._awaits_user(name, {}):
            # An overlay's entry was registered, and the catalog's own counts now.
            # An approval would be for that one, so only a refresh helps. While
            # the overlay is half-saved this is the answer too.
            return (
                f"{operator_safe(name)} is registered from an entry that no longer "
                "counts. Run gateway.refresh, then try again."
            ), "unknown"
        return None

    def _note_refusal(
        self, verb: str, name: str, decision: ProvisionDecision
    ) -> tuple[str, AuthState]:
        """`_package_refusal`, noted for ``gateway.health`` if the server is off."""
        if isinstance(decision.remedy, ServerOff):
            self._refused_off.add(name)
        return _package_refusal(verb, name, decision)

    def _awaits_user(
        self, name: str, configured: Mapping[str, ResolvedServerConfig]
    ) -> bool:
        """Is ``name`` a marked server that the user has not allowed, whatever the
        policy says about it?"""
        entry = None if name in configured else self._read_manifest().get_server(name)
        root = self._policy_manager.project_root
        return entry is not None and server_off(entry, project_root=root) is not None

    def _server_off(
        self, name: str, configured: Mapping[str, ResolvedServerConfig]
    ) -> ServerOff | None:
        """What to tell an agent about ``name`` if it is a marked server that the
        user has not allowed. One in their own ``configured`` entries is on, and
        one that the policy refuses is no question for the user."""
        entry = None if name in configured else self._read_manifest().get_server(name)
        if entry is None or not self._policy_manager.is_server_allowed(name):
            return None
        refusal = self._manifest_refusal(entry)
        return refusal if isinstance(refusal, ServerOff) else None

    async def _stop_installs_of_off_servers(self) -> None:
        """End the ``gateway.provision`` jobs of servers that are off by now."""
        jobs = get_job_manager()
        for job in [job for job in jobs.get_all_jobs() if job.process is not None]:
            name = job.server_name
            try:
                off = self._awaits_user(name, self._load_all_configured_servers())
            except Exception as e:
                # What cannot be judged counts as off, and the refresh goes on.
                off = True
                logger.warning(
                    f"Stopping the install of '{operator_safe(name)}': whether it is "
                    f"allowed could not be checked ({type(e).__name__}). "
                    "It can be started again."
                )
            if off:
                await jobs.cancel_job(job.id)

    def _off_in_use(self) -> dict[str, ServerOff]:
        """The marked servers somebody wanted to start and that are off now:
        never every marked one."""
        wanted = self._refused_off | {
            name
            for name, seen in self._startup_observations.items()
            if seen.startup_skip_reason == StartupSkipReason.NOT_ALLOWED.value
        }
        wanted = {n for n in wanted if not self._client_manager.is_server_online(n)}
        configured = self._load_all_configured_servers() if wanted else {}
        offs = {name: self._server_off(name, configured) for name in wanted}
        return {name: off for name, off in offs.items() if off is not None}

    def start_refusal(self, config: ResolvedServerConfig) -> StartRefusal | None:
        """`ClientManager.set_start_check`: why the policy forbids a start."""
        found: tuple[str, AuthState] | None = None
        if not self._policy_manager.is_server_allowed(config.name):
            found = f"Server '{config.name}' is blocked by policy.", "policy_denied"
        elif config.source == "manifest":
            # "start": it stands for a connect, a restart and a reconnect.
            entry = self._entry_of(config)
            found = self._registered_package_refusal(config, entry, "start")
        if found is None:
            return None
        refusal = StartRefusal(found[0])
        if found[1] == "policy_denied":
            refusal.auth_state = "policy_denied"
        refusal.approve_command = getattr(found[0], "approve_command", None)
        return refusal

    def _check_registered_now(
        self, config: ResolvedServerConfig, running: bool
    ) -> tuple[ResolvedServerConfig, LifecycleServerOutput | None]:
        name = config.name
        status = self._status_value(name)

        def denied(message: str, auth_state: Any) -> LifecycleServerOutput:
            return self._lifecycle_output(
                ok=False,
                server=name,
                action="connect",
                prior_status=status,
                message=message,
                errors=[message],
                auth_state=auth_state,
            )

        def unavailable(reason: str) -> LifecycleServerOutput:
            return self._credential_unavailable_lifecycle_output(
                name, reason, action="connect", prior_status=status
            )

        if not self._policy_manager.is_server_allowed(name):
            message = f"Server '{name}' is blocked by policy."
            return config, denied(message, "policy_denied")
        found_entry = self._entry_of(config)
        entry = found_entry[0]
        refusal = self._registered_package_refusal(config, found_entry, "connect")
        if refusal is not None:
            return config, denied(*refusal)

        lookup = config.credential_lookup
        if _looked_up_differently(entry, config):
            failure = unavailable(CONFIG_CHANGED)
            failure.next_step = (
                "The keys this server's credential is stored under have changed. "
                "Run gateway.refresh, then retry."
            )
            return config, failure
        try:
            current, found = with_current_credential(config, self._project_root)
        except CredentialUnavailableError as exc:
            return config, unavailable(exc.reason)
        reason = (
            current.credential_unavailable
            or self._unavailable_remote_header_reason(current)
        )
        # The server runs with a key that is gone. That is judged before what
        # took the key's place in the config: a reference that cannot be
        # resolved is no reason to leave the server running with it.
        gone = (
            running
            and lookup is not None
            and not found
            and config.credential_sources != current.credential_sources
        )
        if reason is not None and not gone:
            return config, unavailable(reason)
        if lookup is not None and not found:
            # What the gate refuses to start is not left running either: a
            # refresh during the start may have registered it without its key.
            needed = lookup.required or gone
            if lookup.package is not None:
                stored = getattr(current.config, "env", None) or {}
                missing = [name for name in lookup.env_vars if name not in stored]
                return config, self._package_keys_missing_lifecycle_output(
                    name, lookup.package, missing, action="connect", prior_status=status
                )
            if needed:
                options = list(dict.fromkeys(lookup.keys))
                env_names = ", ".join(options)
                return config, self._lifecycle_output(
                    ok=False,
                    server=name,
                    action="connect",
                    prior_status=status,
                    message=(
                        f"Server '{name}' requires authentication. "
                        f"Set one of: {env_names}{self._hidden_key_hint(name, config)}"
                    ),
                    errors=[
                        f"Missing authentication environment variable for '{name}': {env_names}"
                    ],
                    missing_env_vars=options,
                    auth_state="missing_auth",
                    auth_event="missing_credential",
                    auth_methods=self._auth_methods_for_server(name),
                    auth_metadata=self._auth_metadata_for_server(entry),
                    next_step=self._missing_key_next_step(config, entry),
                )
        if reason is not None:
            return config, unavailable(reason)
        missing = self._missing_remote_header_env_vars(current)
        if missing:
            return config, self._remote_header_missing_lifecycle_output(
                current,
                action="connect",
                prior_status=status,
                missing_env_vars=missing,
            )
        gap = self._missing_vars_output(current, action="connect", prior_status=status)
        return (config, gap) if gap is not None else (current, None)

    def _missing_vars_output(
        self,
        config: ResolvedServerConfig,
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
    ) -> LifecycleServerOutput | None:
        """The refusal of a server that has its main key and lacks a further variable
        it cannot start without, else ``None``."""
        missing = missing_vars(config)
        if not missing or action == "disconnect":
            return None
        names = ", ".join(missing)
        hint = var_hint(config, missing[0])
        return self._lifecycle_output(
            ok=False,
            server=config.name,
            action=action,
            prior_status=prior_status,
            message=f"Server '{config.name}' does not start without {names}. {hint}",
            errors=[f"Missing environment variable for '{config.name}': {names}"],
            missing_env_vars=missing,
            auth_state="missing_auth",
            auth_event="missing_credential",
            auth_methods=self._auth_methods_for_server(config.name),
            next_step=hint,
        )

    async def _recheck_lazy_start(self, server_name: str) -> None:
        """Stop what was just started if its key was deleted meanwhile.

        Resolving an ``op://`` reference takes seconds, outside the lifecycle
        lock, and so does the handshake: the start goes ahead with what the
        gate had read. (A stop asked for in that time supersedes the start,
        but a key can be deleted without one.) The shared start itself runs
        this, so no cancelled caller can skip it.
        """
        connected = getattr(self._client_manager, "get_connected_configs", None)
        running = connected().get(server_name) if callable(connected) else None
        if not isinstance(running, ResolvedServerConfig):
            return
        _config, failure = self._check_registered(running, running=True)
        if failure is not None and failure.auth_state == "missing_auth":
            logger.warning(f"Stopping {server_name}: {failure.auth_state}")
            raise _LazyStartRefused(
                await self._stop_without_credential(server_name, failure, force=False)
            )

    async def _recheck_start(
        self, server_name: str, action: Literal["connect", "restart"]
    ) -> LifecycleServerOutput | None:
        """`_recheck_lazy_start` for a start that a connect, restart or refresh
        asked for: the refusal, if the server was stopped.

        Such a start can end a tool call's, which is then not checked: whoever
        begins a start checks it.
        """
        try:
            await self._recheck_lazy_start(server_name)
        except _LazyStartRefused as refused:
            refused.output.action = action
            return refused.output
        return None

    def _update_lazy_registration(self, config: ResolvedServerConfig) -> None:
        """Have the lazy start of ``config``'s server use ``config``.

        Only for a name that is registered, with a different config. A server
        that is connecting keeps the registration that connect is using.
        """
        registered = self._registered(config.name)
        if registered is None or registered == config:
            return
        status = self._client_manager.get_server_status(config.name)
        if status is not None and status.status == ServerStatusEnum.CONNECTING:
            return
        self._client_manager.register_lazy_configs([config])

    def _discovery_hint(self, tool: ToolInfo, *, strict: bool) -> ToolInfo:
        """Derive discovery metadata from raw inference and the serving definition.

        Never infer authority from tool/cache fields or a same-name disk entry.
        Only a connected or lazily registered definition can grant trust,
        and a published replacement supersedes it. Publication alone is
        historical state, not evidence that a definition is still served.
        """
        connected_configs = getattr(self._client_manager, "get_connected_configs", None)
        configs = connected_configs() if callable(connected_configs) else {}
        config = configs.get(tool.server_name)
        if config is None:
            lazy_configs = getattr(self._client_manager, "lazy_configs", None)
            # A client adapter without the config lookup cannot grant trust.
            if callable(lazy_configs):
                config = lazy_configs().get(tool.server_name)
        published_configs = getattr(self._client_manager, "published_configs", None)
        if callable(published_configs):
            if published_configs().get(tool.server_name) != config:
                config = None
        trusted = bool(
            config is not None
            and config.source in ("user", "custom")
            and config.trust_tool_hints is True
        )
        risk = tool.risk_hint
        if strict and not trusted and risk == RiskHint.LOW:
            risk = RiskHint.MEDIUM
        return ToolInfo.model_validate(
            {
                **tool.model_dump(),
                "risk_hint": risk,
                "risk_hint_trusted": trusted,
                "risk_hint_basis": "operator"
                if trusted
                else ("server" if tool.risk_hint_source == "server" else "heuristic"),
            }
        )

    def _provision_card(self, tool: ToolInfo) -> CapabilityCard:
        """Apply the same effective hint and provenance as catalog discovery."""
        from pmcp.env_store import strict_tool_hints_enabled

        tool = self._discovery_hint(tool, strict=strict_tool_hints_enabled())
        return CapabilityCard(
            tool_id=tool.tool_id,
            server=tool.server_name,
            tool_name=tool.tool_name,
            short_description=tool.short_description,
            tags=tool.tags,
            availability="online",
            risk_hint=tool.risk_hint.value,
            risk_hint_source=tool.risk_hint_source,
            risk_hint_trusted=tool.risk_hint_trusted,
            risk_hint_basis=tool.risk_hint_basis,
        )

    def _get_cached_tools_for_offline_servers(self) -> list[ToolInfo]:
        """Get tool info from cache for servers that are not currently online.

        Returns ToolInfo objects for offline servers so they can be
        included in catalog_search results when include_offline=True.
        """
        if not self._descriptions_cache:
            return []

        cached_tools: list[ToolInfo] = []

        for server_name, server_desc in sorted(
            self._descriptions_cache.servers.items()
        ):
            # Skip servers that are already online (live tools take precedence)
            if self._client_manager.is_server_online(server_name):
                continue

            # Check policy allows this server
            if not self._policy_manager.is_server_allowed(server_name):
                continue

            # Convert cached PrebuiltToolInfo to ToolInfo
            for tool in sorted(server_desc.tools, key=lambda item: item.name):
                tool_id = f"{server_name}::{tool.name}"

                # Check policy allows this tool
                if not self._policy_manager.is_tool_allowed(tool_id):
                    continue

                # Convert risk_hint string to RiskHint enum
                risk = RiskHint.UNKNOWN
                if tool.risk_hint == "low":
                    risk = RiskHint.LOW
                elif tool.risk_hint == "medium":
                    risk = RiskHint.MEDIUM
                elif tool.risk_hint == "high":
                    risk = RiskHint.HIGH

                cached_tools.append(
                    ToolInfo(
                        tool_id=tool_id,
                        server_name=server_name,
                        tool_name=tool.name,
                        description=tool.description,
                        short_description=tool.short_description,
                        tags=tool.tags,
                        risk_hint=risk,
                        risk_hint_source=tool.risk_hint_source,
                        input_schema={},  # Not available in cache
                    )
                )

        return cached_tools

    def _get_cached_tool(self, tool_id: str) -> ToolInfo | None:
        """Look up one offline summary using the catalog's visibility rules."""
        return next(
            (
                tool
                for tool in self._get_cached_tools_for_offline_servers()
                if tool.tool_id == tool_id
            ),
            None,
        )

    def _manifest_candidates_for_query(
        self,
        query: str,
        *,
        manifest: Manifest,
        configured_servers: dict[str, ResolvedServerConfig],
        exclude_servers: set[str],
        limit: int = 5,
    ) -> list[CapabilityCandidate]:
        """Match a query against manifest servers and emit provision candidates.

        Surfaces manifest-only servers (never started, so no cached tools are
        represented in catalog_search) so an agent can provision the exact
        server instead of falling back to a plain web search (issue #78).
        Scoring reuses the manifest keyword matcher; a normalized name match is
        also accepted so servers that don't list their own name still surface.
        """
        query = (query or "").strip()
        if not query:
            return []

        query_words = query.lower().replace("-", " ").replace("_", " ").split()
        keyword_weights = _manifest_keyword_weights(manifest)

        scored: list[tuple[float, str, ServerConfig]] = []
        for name, server in manifest.servers.items():
            if name in exclude_servers:
                continue
            if not self._policy_manager.is_server_allowed(name):
                continue

            # One entry must never take down the search (Consiliency/pmcp#342).
            # The loader already skips an overlay entry no consumer can use;
            # this guard is the second line, for any manifest that bypassed it.
            try:
                score = _keyword_match_score(query, server.keywords, keyword_weights)

                # Normalized name match (e.g. "bright data" -> "brightdata").
                norm_name = normalized_server_name(name)
                for window_size in (3, 2, 1):
                    for i in range(len(query_words) - window_size + 1):
                        window = "".join(query_words[i : i + window_size])
                        if window == norm_name:
                            score = max(score, 1.0)
                            break
            except Exception as exc:
                _log_unusable_manifest_entry("catalog_search", name, exc)
                continue

            if score >= 0.2:  # Same minimum threshold as the matcher
                scored.append((score, name, server))

        scored.sort(key=lambda item: (-item[0], item[1]))

        running_servers = {
            s.name
            for s in self._client_manager.get_all_server_statuses()
            if s.status.value == "online"
        }

        candidates: list[CapabilityCandidate] = []
        for score, name, server in scored:
            if len(candidates) >= limit:
                break
            try:
                requires_api_key, env_var, env_instructions = (
                    self._get_server_env_metadata(name, manifest, configured_servers)
                )
                lacks = self._lacking_var(name, configured_servers)
                if lacks is not None:
                    env_var, env_instructions = lacks
                off = self._server_off(name, configured_servers)
                held = self._held_entry(name, configured_servers) is not None
                startable = off is None and not held
                candidate = CapabilityCandidate(
                    name=name,
                    candidate_type="server",
                    relevance_score=min(1.0, score),
                    requires_api_key=requires_api_key,
                    api_key_available=lacks is None
                    and self._has_keys(name, env_var, configured_servers),
                    env_var=env_var,
                    env_instructions=env_instructions,
                    is_running=name in running_servers,
                    source="manifest",
                    provisionable=startable,
                    provision_tool="gateway.provision" if startable else None,
                    request_capability_tool="gateway.request_capability",
                    auth_tool="gateway.auth_connect"
                    if startable and lacks is None
                    else None,
                    needs_user_approval=off is not None,
                    approve_command=off and off.approve_command,
                    **manifest_candidate_fields(server),
                )
            except Exception as exc:
                _log_unusable_manifest_entry("catalog_search", name, exc)
                continue
            candidates.append(candidate)
        return candidates

    async def _ensure_modern(self, method: str = "tools/call") -> None:
        """Fetch (or refresh, when stale) the calling principal's partition
        of the modern catalog before a shared surface reads it (v14 MODERN
        M1c-1b) -- only when route, binding and server policy allow
        ``method``. A manager without the modern adapter does nothing."""
        ensure = getattr(self._client_manager, "ensure_modern_partition", None)
        if callable(ensure):
            pending = ensure(method)
            # A stand-in manager answers something that is not awaitable.
            if inspect.isawaitable(pending):
                await pending

    async def catalog_search(self, input_data: dict[str, Any]) -> CatalogSearchOutput:
        """gateway.catalog_search - Search for available tools."""
        parsed = CatalogSearchInput.model_validate(input_data)
        with request_scope():
            return await self._catalog_search(parsed)

    async def _catalog_search(self, parsed: CatalogSearchInput) -> CatalogSearchOutput:
        server_filter = parsed.filters.server if parsed.filters else None
        modern_entry = getattr(self._client_manager, "modern_entry_name", None)
        if not (
            server_filter and callable(modern_entry) and server_filter != modern_entry()
        ):
            # A search narrowed to another server never fetches the modern
            # partition (#545); its total then counts only what is cached.
            await self._ensure_modern()
        cli_hints = []
        scoped_advisor = self._policy_manager.scoped_advisor_active is True
        query = parsed.query.strip() if parsed.query else ""
        if query and not scoped_advisor:
            manifest = self._read_manifest()
            detected_clis, detected_cli_infos = await self._resolve_cli_availability(
                manifest
            )
            cli_hints = [
                match.hint
                for match in rank_cli_hints(
                    query,
                    manifest,
                    available_clis=detected_clis,
                    detected_cli_infos=detected_cli_infos,
                )
            ]

        tools = self._client_manager.get_all_tools()

        # Filter by policy
        tools = [
            t
            for t in tools
            if self._policy_manager.is_server_allowed(t.server_name)
            and self._policy_manager.is_tool_allowed(t.tool_id)
        ]

        # Filter by server online status OR merge cached tools
        if parsed.include_offline:
            # Merge cached tools for offline servers
            cached_tools = self._get_cached_tools_for_offline_servers()
            # Build set of existing tool_ids to avoid duplicates
            existing_ids = {t.tool_id for t in tools}
            # Add cached tools that aren't already present
            for ct in cached_tools:
                if ct.tool_id not in existing_ids:
                    tools.append(ct)
        else:
            # Default: only online servers
            tools = [
                t for t in tools if self._client_manager.is_server_online(t.server_name)
            ]

        from pmcp.env_store import strict_tool_hints_enabled

        strict = strict_tool_hints_enabled()
        tools = [self._discovery_hint(t, strict=strict) for t in tools]
        total_available = len(tools)

        # Capture servers already represented by online/cached tools BEFORE any
        # narrowing filters, so manifest candidates only cover "never started"
        # servers (no cached tools at all) rather than ones merely filtered out.
        represented_servers = {t.server_name for t in tools}

        # Filter by server name
        if parsed.filters and parsed.filters.server:
            tools = [t for t in tools if t.server_name == parsed.filters.server]

        # Filter by tags
        if parsed.filters and parsed.filters.tags:
            filter_tags = [tag.lower() for tag in parsed.filters.tags]
            tools = [t for t in tools if any(tag in t.tags for tag in filter_tags)]

        # Filter by max risk level
        if parsed.filters and parsed.filters.risk_max:
            max_risk = RISK_ORDER.get(parsed.filters.risk_max, 4)
            tools = [
                t for t in tools if RISK_ORDER.get(t.risk_hint.value, 4) <= max_risk
            ]

        # Text search (if query provided) - word-based matching
        if parsed.query and not scoped_advisor:
            query_words = parsed.query.lower().split()
            tools = [
                t
                for t in tools
                if any(
                    word in t.tool_name.lower()
                    or word in t.short_description.lower()
                    or any(word in tag for tag in t.tags)
                    for word in query_words
                )
            ]

        # Sort by relevance (if query) or alphabetically
        if parsed.query:
            query_lower = parsed.query.lower()

            def sort_key(t: Any) -> tuple[int, int, str, str]:
                exact = t.tool_name.lower() == query_lower
                starts = t.tool_name.lower().startswith(query_lower)
                return (
                    0 if exact else 1,
                    0 if starts else 1,
                    t.server_name,
                    t.tool_id,
                )

            tools.sort(key=sort_key)
        else:
            tools.sort(key=lambda t: (t.server_name, t.tool_id))

        # Apply limit
        registry_candidates: list[CapabilityCandidate] = []
        if parsed.query and not scoped_advisor:
            registry_candidates = await self._registry_candidates_for_query(
                parsed.query, limit=min(5, parsed.limit)
            )

        # Surface manifest-provisionable servers that have never been started
        # (no cached tools) so agents can provision them directly (#78).
        manifest_candidates: list[CapabilityCandidate] = []
        if parsed.include_offline and parsed.query and not scoped_advisor:
            configured_servers = self._load_configured_servers()
            # Also one that is off, whose cached tools are listed: its candidate
            # says who can turn it on.
            represented_servers = {
                name
                for name in represented_servers
                if self._client_manager.is_server_online(name)
                or self._server_off(name, configured_servers) is None
            }
            manifest_candidates = self._manifest_candidates_for_query(
                parsed.query,
                manifest=self._read_manifest(),
                configured_servers=configured_servers,
                exclude_servers=represented_servers,
                limit=min(5, parsed.limit),
            )

        truncated = len(tools) > parsed.limit
        tools = tools[: parsed.limit]

        # Convert to capability cards
        results = []
        for t in tools:
            # Get code hint if guidance enabled
            code_hint = None
            if self._guidance_config and self._guidance_config.include_code_hints:
                code_hint = get_code_hint(t.tool_id, t.tool_name, t.short_description)
                # Trim to max length if configured
                if code_hint and len(code_hint) > self._guidance_config.max_hint_length:
                    code_hint = code_hint[: self._guidance_config.max_hint_length]

            results.append(
                CapabilityCard(
                    tool_id=t.tool_id,
                    server=t.server_name,
                    tool_name=t.tool_name,
                    title=t.title,
                    short_description=t.short_description,
                    tags=t.tags,
                    availability="online"
                    if self._client_manager.is_server_online(t.server_name)
                    else "offline",
                    risk_hint=t.risk_hint.value,
                    risk_hint_source=t.risk_hint_source,
                    risk_hint_trusted=t.risk_hint_trusted,
                    risk_hint_basis=t.risk_hint_basis,
                    icons=t.icons,
                    execution=t.execution,
                    schema_dialect=t.schema_dialect,
                    code_hint=code_hint,
                )
            )

        return CatalogSearchOutput(
            results=results,
            total_available=total_available,
            truncated=truncated,
            cli_hints=cli_hints,
            registry_candidates=registry_candidates,
            manifest_candidates=manifest_candidates,
        )

    async def describe(self, input_data: dict[str, Any]) -> SchemaCard:
        """gateway.describe - Get detailed info about a tool."""
        parsed = DescribeInput.model_validate(input_data)
        is_modern = getattr(self._client_manager, "is_modern_tool", None)
        if callable(is_modern) and is_modern(parsed.tool_id) is True:
            with request_scope():
                # Route and policy before anything reaches the peer.
                if (
                    self._client_manager.modern_route_refusal(
                        parsed.tool_id,
                        tool_allowed=self._policy_manager.is_tool_allowed(
                            parsed.tool_id
                        ),
                        before_fetch=True,
                    )
                    is None
                ):
                    await self._ensure_modern()
                return await self._describe(parsed)
        return await self._describe(parsed)

    async def _describe(self, parsed: DescribeInput) -> SchemaCard:
        # Match invoke: deny before registry lookup or lazy-start side effects.
        if not self._policy_manager.is_tool_allowed(parsed.tool_id):
            raise GatewayException(
                ErrorCode.E402_TOOL_DENIED,
                details={"tool_id": parsed.tool_id},
            )

        tool_info = self._client_manager.get_tool(parsed.tool_id)
        cached_description = False
        refusal: LifecycleServerOutput | None = None
        refusal_code = ErrorCode.E201_SERVER_OFFLINE

        if not tool_info:
            # Tool not in registry - check if from lazy server
            if "::" in parsed.tool_id:
                server_name = parsed.tool_id.split("::")[0]
                if self._client_manager.is_lazy_server(
                    server_name
                ) or self._holds_name_only(server_name):
                    # Connect server to get tool info
                    try:
                        connected = await self._ensure_server_for_tool(parsed.tool_id)
                    except _LazyStartRefused as refused:
                        connected = False
                        refusal, refusal_code = refused.output, refused.code
                    if connected:
                        tool_info = self._client_manager.get_tool(parsed.tool_id)

            if not tool_info:
                cached_description = True
                tool_info = self._get_cached_tool(parsed.tool_id)
            if not tool_info and refusal is not None:
                refused_start = GatewayException(
                    refusal_code,
                    message=refusal.message,
                    details={
                        "tool_id": parsed.tool_id,
                        "auth_state": refusal.auth_state,
                        "missing_env_vars": refusal.missing_env_vars,
                    },
                    suggestion=_TURN_ON
                    if refusal.approve_command
                    else refusal.next_step,
                )
                if refusal.approve_command:
                    refused_start.retryable = False
                raise refused_start
            if not tool_info:
                raise GatewayException(
                    ErrorCode.E301_TOOL_NOT_FOUND,
                    details={"tool_id": parsed.tool_id},
                )

        self._record_feedback_event(
            "invoke_attempt",
            {
                "tool_id": parsed.tool_id,
                "server": tool_info.server_name,
            },
        )

        from pmcp.env_store import strict_tool_hints_enabled

        tool_info = self._discovery_hint(tool_info, strict=strict_tool_hints_enabled())

        # Extract args from schema
        args: list[ArgInfo] = []
        schema = tool_info.input_schema
        properties = schema.get("properties", {})
        required = schema.get("required", [])

        nested_placeholders: dict[str, str] = {}
        for name, prop in properties.items():
            description = prop.get("description", "")
            type_str, item_schema, placeholder = _summarize_arg_schema(prop)
            if item_schema is not None:
                nested_placeholders[name] = placeholder

            args.append(
                ArgInfo(
                    name=name,
                    type=type_str,
                    required=name in required,
                    short_description=description[:200] if description else "",
                    examples=prop.get("examples"),
                    item_schema=item_schema,
                )
            )

        # Generate safety notes based on risk
        safety_notes: list[str] = []
        if cached_description:
            safety_notes.append("Offline cached summary; argument schema unavailable.")
        if refusal is not None:
            note = f"Server not started ({refusal.auth_state}): {refusal.message}"
            if refusal.next_step:
                note = f"{note} Next step: {refusal.next_step}"
            safety_notes.append(note)
        if tool_info.risk_hint.value == "high":
            safety_notes.append("This tool may modify data or have side effects.")

        # Build invoke template for direct invocation
        arg_placeholders: dict[str, str] = {}
        for arg in args:
            if arg.item_schema is not None:
                arg_placeholders[arg.name] = nested_placeholders[arg.name]
            elif arg.required:
                arg_placeholders[arg.name] = f"<required: {arg.type}>"
            else:
                arg_placeholders[arg.name] = f"<optional: {arg.type}>"

        invoke_template = InvokeTemplate(
            tool_id=tool_info.tool_id,
            arguments=arg_placeholders,
        )

        # Get code snippet if guidance enabled
        code_snippet = None
        if self._guidance_config and self._guidance_config.include_code_snippets:
            # Static code-snippet template lookup (None when no template exists)
            code_snippet = get_code_snippet(
                tool_info.tool_id,
                max_lines=self._guidance_config.max_snippet_lines,
                tool_info=tool_info,
            )

        self._record_feedback_event(
            "describe",
            {"tool_id": parsed.tool_id, "server": tool_info.server_name},
        )

        return SchemaCard(
            risk_hint=tool_info.risk_hint.value,
            risk_hint_source=tool_info.risk_hint_source,
            risk_hint_trusted=tool_info.risk_hint_trusted,
            risk_hint_basis=tool_info.risk_hint_basis,
            server=tool_info.server_name,
            tool_name=tool_info.tool_name,
            title=tool_info.title,
            description=tool_info.description,
            icons=tool_info.icons,
            args=args,
            output_schema=tool_info.output_schema,
            annotations=tool_info.annotations,
            execution=tool_info.execution,
            schema_dialect=tool_info.schema_dialect,
            safety_notes=safety_notes if safety_notes else None,
            invoke_template=invoke_template,
            code_snippet=code_snippet,
            # No feedback hint on a SUCCESSFUL describe. `_feedback_hint()`
            # opens with "Technical failure detected", which is false here and
            # was reaching every client on every successful describe. The
            # convention is already correct on invoke's success path (it passes
            # None); this site just did not follow it. Describe's own error
            # paths below still emit it.
            feedback_hint=None,
        )

    def _raise_modern_fault(
        self,
        tool_id: str,
        started_at: float,
        trace_context: Any,
    ) -> None:
        """On the modern route any fault the adapter did not classify --
        before or after dispatch, output processing included, whatever its
        type -- is the bare internal error: audited with fixed text, raised as
        ``ModernInternalError``. The fault's text never becomes a tool
        result. A legacy tool returns, leaving its own handling in place."""
        is_modern = getattr(self._client_manager, "is_modern_tool", None)
        if not (callable(is_modern) and is_modern(tool_id) is True):
            return
        self._audit(
            method="gateway.invoke",
            action="invoke",
            outcome="failure",
            started_at=started_at,
            server_name=self._client_manager.modern_entry_name(),
            tool_id=tool_id,
            error="Modern downstream adapter internal error",
            trace_context=trace_context,
        )
        raise ModernInternalError() from None

    async def admit_modern_invoke(
        self,
        parsed: InvokeInput,
        audit_started_at: float,
        trace_context: TraceContextInfo | None = None,
    ) -> None:
        """Admit route/policy/catalog before HTTP mirror validation or dispatch."""
        # A modern-peer tool takes the contract's stage-2 order before
        # anything else: route, then policy (server and tool), then an
        # installed adapter, then schema exclusion. The first that applies
        # answers -31004 with data.reason through the upstream handler, so a
        # later stage cannot reveal what an earlier one hides. Only a real
        # reason string refuses: a manager without the modern adapter (or a
        # stand-in for one) leaves the legacy path untouched.
        is_modern = getattr(self._client_manager, "is_modern_tool", None)
        if callable(is_modern) and is_modern(parsed.tool_id) is True:
            tool_allowed = self._policy_manager.is_tool_allowed(parsed.tool_id)
            # Route and policy first: a refused call sends nothing to the
            # peer. Only then the caller's own partition, fetched or
            # refreshed on access, and the checks that need it.
            reason = self._client_manager.modern_route_refusal(
                parsed.tool_id, tool_allowed=tool_allowed, before_fetch=True
            )
            if reason is None:
                await self._ensure_modern()
                reason = self._client_manager.modern_route_refusal(
                    parsed.tool_id, tool_allowed=tool_allowed
                )
            if isinstance(reason, str):
                denied = reason == "access_denied"
                self._audit(
                    method="gateway.invoke",
                    action="invoke",
                    outcome="refused",
                    started_at=audit_started_at,
                    # The operator's entry name (the match above), not the
                    # caller's spelling.
                    server_name=self._client_manager.modern_entry_name(),
                    tool_id=parsed.tool_id,
                    auth_state="policy_denied" if denied else "none",
                    auth_event="policy_denied" if denied else None,
                    error=f"{ADAPTER_MESSAGE} ({reason})",
                    trace_context=trace_context,
                )
                raise AdapterRefused(reason)

    @_reports_rejection
    @_in_request_scope
    async def invoke(self, input_data: dict[str, Any]) -> InvokeOutput:
        """gateway.invoke - Call a downstream tool."""
        audit_started_at = time.monotonic()
        trace_context = self._extract_trace_context(input_data)
        parsed = InvokeInput.model_validate(input_data)

        await self.admit_modern_invoke(parsed, audit_started_at, trace_context)

        # Policy denial must happen before registry lookup or lazy-start so an
        # out-of-scope server cannot be started as a side effect of inspection.
        if not self._policy_manager.is_tool_allowed(parsed.tool_id):
            server_name = parsed.tool_id.split("::", 1)[0]
            error = make_error(
                ErrorCode.E402_TOOL_DENIED,
                tool_id=parsed.tool_id,
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                tool_id=parsed.tool_id,
                auth_state="policy_denied",
                auth_event="policy_denied",
                error=error.message,
                trace_context=trace_context,
            )
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=False,
                truncated=False,
                raw_size_estimate=0,
                errors=[error.model_dump_json()],
                auth_state="policy_denied",
            )

        # Check if tool exists in registry
        tool_info = self._client_manager.get_tool(parsed.tool_id)

        if not tool_info:
            # Tool not in registry - check if it might be from a lazy server
            # that hasn't connected yet (no tools indexed)
            if "::" in parsed.tool_id:
                server_name = parsed.tool_id.split("::")[0]
                if self._client_manager.is_lazy_server(
                    server_name
                ) or self._holds_name_only(server_name):
                    # Try to connect the lazy server first
                    try:
                        connected = await self._ensure_server_for_tool(parsed.tool_id)
                    except _LazyStartRefused as refused:
                        refusal = refused.output
                        error = make_error(
                            refused.code,
                            message=refusal.message,
                            # That code's own advice is to look for the tool.
                            # An off server's needs no other text than its own.
                            suggestion=_TURN_ON
                            if refusal.approve_command
                            else refusal.next_step
                            if refused.code == ErrorCode.E301_TOOL_NOT_FOUND
                            else None,
                            tool_id=parsed.tool_id,
                        )
                        if refusal.approve_command:
                            error.retryable = False
                        self._audit(
                            method="gateway.invoke",
                            action="invoke",
                            outcome="refused",
                            started_at=audit_started_at,
                            server_name=server_name,
                            tool_id=parsed.tool_id,
                            auth_state=refusal.auth_state,
                            auth_event=(
                                "missing_credential"
                                if refusal.auth_state == "missing_auth"
                                else None
                            ),
                            error=error.message,
                            trace_context=trace_context,
                        )
                        return InvokeOutput(
                            tool_id=parsed.tool_id,
                            ok=False,
                            truncated=False,
                            raw_size_estimate=0,
                            errors=[error.model_dump_json()],
                            refusal_reason=refusal.refusal_reason,
                            approve_command=refusal.approve_command,
                            missing_env_vars=refusal.missing_env_vars,
                            auth_state=refusal.auth_state,
                            auth_methods=refusal.auth_methods,
                            auth_metadata=refusal.auth_metadata,
                            next_step=refusal.next_step,
                        )
                    except MissingRemoteHeaderAuthError as e:
                        env_names = ", ".join(e.missing_env_vars)
                        error = make_error(
                            ErrorCode.E201_SERVER_OFFLINE,
                            message=(
                                "Missing remote header environment variable(s) "
                                f"for '{server_name}': {env_names}"
                            ),
                            tool_id=parsed.tool_id,
                        )
                        self._audit(
                            method="gateway.invoke",
                            action="invoke",
                            outcome="failure",
                            started_at=audit_started_at,
                            server_name=server_name,
                            tool_id=parsed.tool_id,
                            auth_state="missing_auth",
                            auth_event="missing_credential",
                            error=error.message,
                            trace_context=trace_context,
                        )
                        return InvokeOutput(
                            tool_id=parsed.tool_id,
                            ok=False,
                            truncated=False,
                            raw_size_estimate=0,
                            errors=[error.model_dump_json()],
                            missing_env_vars=e.missing_env_vars,
                            auth_state="missing_auth",
                            auth_methods=self._auth_methods_for_server(server_name),
                            next_step=(
                                f"gateway.auth_connect(server_name='{server_name}')"
                            ),
                        )
                    if connected:
                        # Re-check for tool after connection
                        tool_info = self._client_manager.get_tool(parsed.tool_id)

            if not tool_info:
                error = make_error(
                    ErrorCode.E301_TOOL_NOT_FOUND,
                    tool_id=parsed.tool_id,
                )
                self._audit(
                    method="gateway.invoke",
                    action="invoke",
                    outcome="failure",
                    started_at=audit_started_at,
                    tool_id=parsed.tool_id,
                    error=error.message,
                    trace_context=trace_context,
                )
                # An unknown name is the caller's to correct; a server that
                # failed is why its tools are not there.
                wanted = parsed.tool_id.split("::")[0]
                failed = self._status_value(wanted) == ServerStatusEnum.ERROR.value
                technical = failed and not self._start_needs_login(wanted)
                return InvokeOutput(
                    tool_id=parsed.tool_id,
                    ok=False,
                    truncated=False,
                    raw_size_estimate=0,
                    errors=[error.model_dump_json()],
                    feedback_hint=self._feedback_hint() if technical else None,
                )

        # Pre-dispatch: validate required arguments
        required = (tool_info.input_schema or {}).get("required", [])
        missing = [f for f in required if f not in (parsed.arguments or {})]
        if missing:
            error = make_error(
                ErrorCode.E304_INVALID_ARGUMENTS,
                message=f"Missing required arguments: {', '.join(missing)}",
                tool_id=parsed.tool_id,
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                protocol_version=self._protocol_version(tool_info.server_name),
                error=error.message,
                trace_context=trace_context,
            )
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=False,
                truncated=False,
                raw_size_estimate=0,
                errors=[error.model_dump_json()],
            )

        # Call the tool
        _call_start = time.monotonic()
        timeout_ms = 30000
        if parsed.options:
            timeout_ms = parsed.options.timeout_ms
        try:
            # The reply, and the task record pmcp built from *this* reply on
            # *this* connection (Consiliency/pmcp#338, rev 6). Never a lookup
            # by (server, task_id) after the await: a reconnect may have put
            # another connection's same-id task there.
            if parsed.task is None:
                if trace_context is None:
                    reply = await self._client_manager.call_tool_with_task(
                        parsed.tool_id, parsed.arguments, timeout_ms
                    )
                else:
                    reply = await self._client_manager.call_tool_with_task(
                        parsed.tool_id,
                        parsed.arguments,
                        timeout_ms,
                        trace_context=trace_context,
                    )
            else:
                if trace_context is None:
                    reply = await self._client_manager.call_tool_with_task(
                        parsed.tool_id, parsed.arguments, timeout_ms, task=parsed.task
                    )
                else:
                    reply = await self._client_manager.call_tool_with_task(
                        parsed.tool_id,
                        parsed.arguments,
                        timeout_ms,
                        task=parsed.task,
                        trace_context=trace_context,
                    )

            # The task this reply carries: the record the manager built from
            # this reply, on this connection, and only when this call ran as a
            # task (Consiliency/pmcp#338, rev 6). Never a lookup by key after
            # the await: a reconnect may have put another connection's same-id
            # task there. The manager decides the call's effective task mode
            # (`effective_task_mode`, Consiliency/pmcp#297 rev 17): a call
            # that is not a task gets its answer back as opaque data; a task
            # call gets it reduced to what pmcp could use
            # (`usable_task_response`), and it is sized in that form.
            result = reply.result
            task_info = reply.task
            failed = _tool_failed(result)

            # Process output (truncate, redact)
            max_bytes = None
            if parsed.options and parsed.options.max_output_chars:
                max_bytes = parsed.options.max_output_chars * 4  # Rough bytes estimate

            # Redacted by default when this call produced a task record: a task
            # was requested and the reply carries one. The record is this
            # reply's, stored or not (rev 6).
            redact = _redacts_patterns(parsed.options, task=task_info is not None)

            processed = self._process_tool_result(
                tool_info.server_name, result, redact=redact, max_bytes=max_bytes
            )
            public_task = (
                self._sanitize_task_for_output(task_info, tool_info.server_name)
                if task_info is not None
                else None
            )

            elapsed_ms = round((time.monotonic() - _call_start) * 1000)
            logger.info(
                f"tool_call tool={parsed.tool_id} server={tool_info.server_name} ok={not failed} elapsed_ms={elapsed_ms}"
                + (" reason=tool_error" if failed else "")
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure" if failed else "success",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                task_id=task_info.task_id if task_info else None,
                protocol_version=self._protocol_version(tool_info.server_name),
                error=TOOL_FAILED if failed else None,
                trace_context=trace_context,
            )
            errors = None
            if failed:
                error = make_error(
                    ErrorCode.E302_TOOL_EXECUTION_FAILED,
                    message=TOOL_FAILED,
                    suggestion="Read the tool's answer in result.",
                    tool_id=parsed.tool_id,
                )
                errors = [error.model_dump_json()]
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=not failed,
                result=(
                    None
                    if task_info is not None and not failed
                    else processed["result"]
                ),
                task=public_task,
                truncated=processed["truncated"],
                summary=processed["summary"],
                raw_size_estimate=processed["raw_size"],
                errors=errors,
                next_step=self._left_out_keys_note(tool_info.server_name, result)
                if failed
                else None,
                feedback_hint=None,
            )

        except AdapterRefused as refused:
            # A modern-peer refusal: audited here, answered by the upstream
            # handler as -31004 with data.reason, never as tool output.
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                error=f"{ADAPTER_MESSAGE} ({refused.reason})",
                trace_context=trace_context,
            )
            raise
        except ModernInternalError:
            # A fault on the modern route: answered upstream as the
            # value-free internal error.
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                error="Modern downstream adapter internal error",
                trace_context=trace_context,
            )
            raise
        except ModernPeerError as peer_error:
            # A valid downstream error: answered upstream with its own code.
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                error=f"{DOWNSTREAM_PEER_ERROR_MESSAGE} ({peer_error.code})",
                trace_context=trace_context,
            )
            raise
        except TimeoutError:
            # On the modern route a timeout outside the adapter (the adapter
            # answers its own as request_timeout) is a fault: bare -32603.
            self._raise_modern_fault(parsed.tool_id, audit_started_at, trace_context)
            self._record_feedback_event(
                "invoke_failure",
                {"tool_id": parsed.tool_id, "reason": "timeout"},
            )
            elapsed_ms = round((time.monotonic() - _call_start) * 1000)
            logger.info(
                f"tool_call tool={parsed.tool_id} server={tool_info.server_name} ok=False elapsed_ms={elapsed_ms} reason=timeout"
            )
            error = make_error(
                ErrorCode.E303_TOOL_TIMEOUT,
                tool_id=parsed.tool_id,
                timeout_ms=timeout_ms,
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                protocol_version=self._protocol_version(tool_info.server_name),
                error=error.message,
                trace_context=trace_context,
            )
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=False,
                truncated=False,
                raw_size_estimate=0,
                errors=[error.model_dump_json()],
                feedback_hint=self._feedback_hint(),
            )

        except ConnectionError as e:
            self._raise_modern_fault(parsed.tool_id, audit_started_at, trace_context)
            # `exception_text`: a ConnectionError built from a rejected value
            # is read as its description, never parsed for a challenge
            # (rev 21, round-19 codex F001).
            auth_challenge = self._auth_challenge_from_message(exception_text(e))
            auth_state = "none"
            if auth_challenge:
                auth_state = (
                    "insufficient_scope"
                    if auth_challenge.missing_scopes
                    else "missing_auth"
                )
            self._record_feedback_event(
                "invoke_failure",
                {
                    "tool_id": parsed.tool_id,
                    "reason": "connection_error",
                    "error": self._sanitize_error(e),
                },
            )
            elapsed_ms = round((time.monotonic() - _call_start) * 1000)
            logger.info(
                f"tool_call tool={parsed.tool_id} server={tool_info.server_name} ok=False elapsed_ms={elapsed_ms} reason=connection_error"
            )
            error = make_error(
                ErrorCode.E201_SERVER_OFFLINE,
                message=self._sanitize_error(e),
                tool_id=parsed.tool_id,
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                protocol_version=self._protocol_version(tool_info.server_name),
                auth_state=auth_state,
                auth_event=self._auth_event_for_challenge(auth_challenge),
                error=error.message,
                trace_context=trace_context,
            )
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=False,
                truncated=False,
                raw_size_estimate=0,
                errors=[error.model_dump_json()],
                auth_state=cast(Any, auth_state),
                auth_challenge=auth_challenge,
                next_step="Resolve remote authorization out of band, then retry gateway.invoke."
                if auth_challenge
                else None,
                feedback_hint=None if auth_challenge else self._feedback_hint(),
            )

        except Exception as e:
            self._raise_modern_fault(parsed.tool_id, audit_started_at, trace_context)
            url_elicitations = parse_url_elicitation_error(e)
            if url_elicitations:
                self._record_feedback_event(
                    "invoke_failure",
                    {"tool_id": parsed.tool_id, "reason": "url_elicitation_required"},
                )
                self._audit(
                    method="gateway.invoke",
                    action="invoke",
                    outcome="failure",
                    started_at=audit_started_at,
                    server_name=tool_info.server_name,
                    tool_id=parsed.tool_id,
                    protocol_version=self._protocol_version(tool_info.server_name),
                    auth_state="elicitation_required",
                    auth_event="url_elicitation_required",
                    error="URL-mode elicitation required.",
                    trace_context=trace_context,
                )
                return InvokeOutput(
                    tool_id=parsed.tool_id,
                    ok=False,
                    truncated=False,
                    raw_size_estimate=0,
                    errors=["URL-mode elicitation required."],
                    auth_state="elicitation_required",
                    url_elicitations=url_elicitations,
                    next_step=url_elicitations[0].next_step,
                )
            auth_challenge = self._auth_challenge_from_message(exception_text(e))
            auth_state = "none"
            if auth_challenge:
                auth_state = (
                    "insufficient_scope"
                    if auth_challenge.missing_scopes
                    else "missing_auth"
                )
            self._record_feedback_event(
                "invoke_failure",
                {
                    "tool_id": parsed.tool_id,
                    "reason": "exception",
                    "error": self._sanitize_error(e),
                },
            )
            elapsed_ms = round((time.monotonic() - _call_start) * 1000)
            logger.info(
                f"tool_call tool={parsed.tool_id} server={tool_info.server_name} ok=False elapsed_ms={elapsed_ms} reason=exception"
            )
            needs_login = auth_challenge is not None or (
                isinstance(e, DownstreamError) and e.status_code is not None
            )
            suggestion = None
            if isinstance(e, StdioLineLimitExceeded):
                suggestion = STDIO_LINE_LIMIT_SUGGESTION
            elif isinstance(e, SseEventLimitExceeded):
                suggestion = SSE_EVENT_LIMIT_SUGGESTION
            error = make_error(
                ErrorCode.E302_TOOL_EXECUTION_FAILED,
                message=self._sanitize_error(e),
                suggestion=suggestion,
                tool_id=parsed.tool_id,
            )
            self._audit(
                method="gateway.invoke",
                action="invoke",
                outcome="failure",
                started_at=audit_started_at,
                server_name=tool_info.server_name,
                tool_id=parsed.tool_id,
                protocol_version=self._protocol_version(tool_info.server_name),
                auth_state=auth_state,
                auth_event=self._auth_event_for_challenge(auth_challenge),
                error=error.message,
                trace_context=trace_context,
            )
            return InvokeOutput(
                tool_id=parsed.tool_id,
                ok=False,
                truncated=False,
                raw_size_estimate=0,
                errors=[error.model_dump_json()],
                auth_state=cast(Any, auth_state),
                auth_challenge=auth_challenge,
                next_step="Resolve remote authorization out of band, then retry gateway.invoke."
                if auth_challenge
                else None,
                feedback_hint=None if needs_login else self._feedback_hint(),
            )

    def _manifest_refusal(self, server: ServerConfig) -> str | None:
        """`manifest_refusal` under this gateway's policy. A server that an agent
        registered is judged as one, and never as a catalog server that is off."""
        if server is not self._discovered_server_configs.get(server.name):
            return manifest_refusal(server, self._policy_manager)
        decision = evaluate_provision(
            server,
            self._discovered_server_identities.get(server.name),
            source="discovered",
            policy=self._policy_manager,
        )
        return None if decision.allowed else str(decision.remedy)

    def _found_servers(
        self,
        manifest: Mapping[str, ServerConfig],
        configs: list[ResolvedServerConfig],
    ) -> dict[str, ServerConfig]:
        """The servers that agents registered, without a name that the manifest or
        the user's own ``configs`` define too: that is theirs."""
        taken = {*manifest, *(config.name for config in configs)}
        registered = self._discovered_server_configs.items()
        return {name: entry for name, entry in registered if name not in taken}

    def _starting_configs(self) -> dict[str, ResolvedServerConfig]:
        """The config of each server start in flight, by server name."""
        starting = getattr(self._client_manager, "get_starting_configs", None)
        return starting() if callable(starting) else {}

    def _running_names(self) -> set[str]:
        """The servers that run, or will without being asked for again."""
        connected = self._client_manager.get_connected_configs()
        return {*connected, *self._starting_configs()}

    async def refresh(self, input_data: dict[str, Any]) -> RefreshOutput:
        """gateway.refresh - Reload backend configs and reconnect."""
        audit_started_at = time.monotonic()
        parsed = RefreshInput.model_validate(input_data)
        if _IN_MODERN_DELIVERY.get():
            # Never wait on the delivery lock this context already holds.
            revision_id, _ = self._client_manager.get_registry_meta()
            self._audit(
                method="gateway.refresh",
                action="refresh",
                outcome="refused",
                started_at=audit_started_at,
                error=MODERN_REFRESH_REENTRANT,
            )
            return RefreshOutput(
                ok=False,
                servers_seen=0,
                servers_online=0,
                tools_indexed=0,
                revision_id=revision_id,
                errors=[MODERN_REFRESH_REENTRANT],
            )

        logger.info(f"Refresh requested: {parsed.reason or 'manual refresh'}")
        pending_seen = 0
        pending_cancelled = 0
        active_tasks_seen = 0
        active_tasks_cancelled = 0
        request = 0  # until the refresh is accepted
        finished = asyncio.Event()

        try:
            self.begin_config_generation()
            # Synchronous from here through the read: the generation orders
            # this refresh's read among all others.
            self._modern_read_generation += 1
            modern_generation = self._modern_read_generation
            configs = self._read_configs()

            # Filter out the gateway itself to prevent recursive connection
            # Uses command-based detection, not just name matching
            configs = filter_self_references(configs)
            # The operator's effective modern-peer definition, from this same
            # read; delivered below only if the refresh is accepted.
            modern_current = effective_modern_peer(configs)

            manifest_servers = {}
            try:
                manifest = self._read_manifest()
                manifest_servers = manifest.servers
            except Exception as e:
                # Class only: an error's text can quote overlay input
                # (Consiliency/pmcp#342 rev 5).
                logger.warning(
                    f"Failed to load manifest startup configs: {type(e).__name__}"
                )

            provisioned: dict[str, str | None] = {}
            try:
                provisioned = self._load_provisioned_registry()
            except Exception as e:
                logger.warning(
                    f"Failed to restore provisioned servers: {exception_text(e)}"
                )

            enabled_auto_start = load_enabled_auto_start(
                project_root=self._project_root,
                custom_config_path=self._custom_config_path,
            )
            disabled_auto_start = load_disabled_auto_start(
                project_root=self._project_root,
                custom_config_path=self._custom_config_path,
            )

            def resolve(running: set[str]) -> StartupResolution:
                # Of the servers that agents registered, only those that were
                # started: a registration alone makes none startable, also not
                # when the user's own server of that name was.
                started = self._found_servers(manifest_servers, configs)
                if started:
                    held = {
                        **self._client_manager.lazy_configs(),
                        **self._starting_configs(),
                        **self._client_manager.get_connected_configs(),
                    }
                    started = {
                        name: entry
                        for name, entry in started.items()
                        if name in held and held[name].found
                    }
                return resolve_startup_configs(
                    configs,
                    manifest_servers={**manifest_servers, **started},
                    enabled_auto_start=enabled_auto_start,
                    disabled_auto_start=disabled_auto_start,
                    provisioned_server_names=set(provisioned),
                    is_server_allowed=self._policy_manager.is_server_allowed,
                    is_auth_available=self._credential_present,
                    legacy_manifest_auto_start=(
                        is_legacy_manifest_auto_start_enabled()
                    ),
                    project_root=self._project_root,
                    package_refusal=self._manifest_refusal,
                    running=running,
                )

            judged_running = self._running_names()
            resolution = resolve(judged_running)

            counts = summarize_startup_resolution(resolution)
            logger.info(
                "Refresh policy summary: "
                f"eager={counts['eager']}, lazy={counts['lazy']}, "
                f"skipped={counts['skipped']}, "
                f"policy_denied={counts['policy_denied']}, "
                f"missing_auth={counts['missing_auth']}, "
                f"credential_unavailable={counts['credential_unavailable']}, "
                f"unknown_auto_start={counts['unknown_auto_start']}"
            )
            log_startup_skips(logger, "refresh", resolution.skipped)

            pending_requests = self._client_manager.get_pending_requests()
            pending_seen = len(pending_requests)
            active_tasks = self._client_manager.get_active_tasks()
            active_tasks_seen = len(active_tasks)
            if (pending_seen or active_tasks_seen) and not parsed.force:
                revision_id, _ = self._client_manager.get_registry_meta()
                statuses = self._client_manager.get_all_server_statuses()
                logger.warning(
                    "Refresh refused with "
                    f"{pending_seen} pending downstream requests and "
                    f"{active_tasks_seen} active MCP tasks"
                )
                self._audit(
                    method="gateway.refresh",
                    action="refresh",
                    outcome="refused",
                    started_at=audit_started_at,
                    error="pending requests or active MCP tasks",
                )
                return RefreshOutput(
                    ok=False,
                    servers_seen=len(statuses),
                    servers_online=sum(
                        1 for s in statuses if s.status.value == "online"
                    ),
                    tools_indexed=len(self._client_manager.get_all_tools()),
                    revision_id=revision_id,
                    errors=[
                        "Refresh refused because downstream requests or active MCP tasks are pending. "
                        "Use gateway.list_pending to inspect them or retry with force=true "
                        "to cancel them before refreshing."
                    ],
                    pending_requests_seen=pending_seen,
                    pending_requests_refused=pending_seen,
                    pending_requests_remaining=pending_seen,
                    mcp_tasks_seen=active_tasks_seen,
                    mcp_tasks_refused=active_tasks_seen,
                    mcp_tasks_remaining=active_tasks_seen,
                )

            # This refresh is one lifecycle request, made now: a disconnect or
            # restart asked for while it works outranks each of its calls below
            # (Consiliency/pmcp#359).
            request = next_lifecycle_request()
            self._refreshing[request] = finished
            if pending_seen:
                pending_cancelled = self._client_manager.cancel_all_pending_requests()
                logger.warning(
                    f"Forced refresh cancelled {pending_cancelled} pending downstream requests"
                )
            if active_tasks_seen:
                (
                    active_tasks_cancelled,
                    task_errors,
                ) = await self._client_manager.cancel_active_tasks()
                if task_errors:
                    revision_id, _ = self._client_manager.get_registry_meta()
                    statuses = self._client_manager.get_all_server_statuses()
                    self._audit(
                        method="gateway.refresh",
                        action="refresh",
                        outcome="failure",
                        started_at=audit_started_at,
                        error="; ".join(task_errors),
                    )
                    return RefreshOutput(
                        ok=False,
                        servers_seen=len(statuses),
                        servers_online=sum(
                            1 for s in statuses if s.status.value == "online"
                        ),
                        tools_indexed=len(self._client_manager.get_all_tools()),
                        revision_id=revision_id,
                        errors=task_errors,
                        pending_requests_seen=pending_seen,
                        pending_requests_cancelled=pending_cancelled,
                        mcp_tasks_seen=active_tasks_seen,
                        mcp_tasks_cancelled=active_tasks_cancelled,
                        mcp_tasks_remaining=len(
                            self._client_manager.get_active_tasks()
                        ),
                    )

            modern_errors = await self._deliver_modern_config(
                modern_current, modern_generation
            )

            # A server whose start began since then is judged as well.
            if self._running_names() - judged_running:
                resolution = resolve(judged_running | self._running_names())

            self.set_startup_observations(
                build_startup_observation_snapshot(resolution)
            )

            # Diff-based refresh: leave servers whose resolved config is
            # unchanged connected and running. Only disconnect servers that were
            # removed (or are no longer in the resolved set at all, e.g. now
            # policy-denied/missing-auth) or whose config changed, and only
            # eagerly connect newly-added/changed eager servers. This avoids
            # dropping previously-running lazy/provisioned servers to offline
            # and avoids needlessly respawning unchanged processes (e.g. a live
            # browser) on every refresh.
            #
            # Equality uses _refresh_config_unchanged, which compares the fields
            # that affect the spawned process (command/args/cwd for local,
            # url/headers/transport for remote). The keep-set is the union of
            # eager AND lazy: a lazily-started server (e.g. a provisioned browser
            # put into _clients by ensure_connected) resolves as lazy here, and
            # must NOT be torn down.
            current_configs = self._client_manager.get_connected_configs()
            header_env_lookup = build_remote_header_env_lookup(self._project_root)
            eager_by_name = {config.name: config for config in resolution.eager_configs}
            # A server that the user has not allowed, or no longer allows, is
            # registered for a first use but does not keep running.
            off = {
                skip.name
                for skip in resolution.skipped
                if skip.reason == StartupSkipReason.NOT_ALLOWED
            }
            keep_by_name = {
                config.name: config
                for config in resolution.eager_configs + resolution.lazy_configs
                if config.name not in off
            }
            if modern_current is not None:
                # The opted-in entry never stays on, or returns to, the legacy
                # route -- also when its modern delivery was not applied.
                keep_by_name.pop(modern_current.server_name, None)
                eager_by_name.pop(modern_current.server_name, None)

            def _live_keep(name: str) -> bool:
                # Keep a server connected only if it is actually ONLINE, still in
                # the resolved keep-set, and its (resolved) config is unchanged.
                # A present-but-not-ONLINE entry (e.g. a crashed eager server left
                # in _clients with status ERROR after its reconnect attempts
                # exhausted) is NOT a live keep — it is torn down here and, if
                # eager, reconnected below, so `gateway.refresh` heals it again.
                return (
                    name in keep_by_name
                    and self._client_manager.is_server_online(name)
                    and _refresh_config_unchanged(
                        current_configs[name],
                        keep_by_name[name],
                        header_env_lookup=header_env_lookup,
                        old_resolved_headers=(
                            self._client_manager.get_connected_resolved_headers(name)
                        ),
                    )
                )

            # A running server whose credential lookup now gives a typed
            # failure (an unreadable user store) is left running: nothing new
            # is spawned with an old value, and tearing it down would turn a
            # store problem into an outage (Consiliency/pmcp#487 plan 3.5).
            # Not so the hosted server whose name an entry now holds that has no
            # command or cannot be used: it runs with a key or an account the
            # entry did not name. A file that cannot be read says nothing yet.
            typed_unavailable = {
                skip.name
                for skip in resolution.skipped
                if skip.reason == StartupSkipReason.CREDENTIAL_UNAVAILABLE
                and skip.name not in off
                and skip.credential_reason
                not in HELD_NAME_REASONS - {CONFIG_UNREADABLE}
            }
            to_disconnect = [
                name
                for name in current_configs
                if not _live_keep(name)
                and not (
                    name in typed_unavailable
                    and self._client_manager.is_server_online(name)
                )
            ]
            # A server that is starting may have no client yet. Left alone, its
            # start would bring up what was removed, or the old config.
            to_disconnect += [
                name
                for name, config in self._starting_configs().items()
                if name not in current_configs
                and name not in typed_unavailable
                and not (
                    name in keep_by_name
                    and _refresh_config_unchanged(config, keep_by_name[name])
                )
            ]
            to_connect = [
                config
                for name, config in eager_by_name.items()
                if not (
                    name in current_configs
                    and self._client_manager.is_server_online(name)
                    and _refresh_config_unchanged(
                        current_configs[name],
                        config,
                        header_env_lookup=header_env_lookup,
                        old_resolved_headers=(
                            self._client_manager.get_connected_resolved_headers(name)
                        ),
                    )
                )
            ]

            # Every config this refresh will connect has its secret references
            # resolved BEFORE the disconnect loop (Consiliency/pmcp#487 plan
            # 3.5). A server whose lookup fails is kept running -- nothing new
            # is spawned with an old value -- and reported.
            # Only configs with something to resolve need it; the rest spawn
            # exactly as before.
            # A server that a later request has taken over is left out: preparing
            # it would publish this refresh's older config, and `connect_all`
            # refuses it anyway.
            with_references = [
                config
                for config in to_connect
                if _has_references(config)
                and not self._client_manager.is_outranked(config.name, request)
            ]
            prepared: dict[str, Any] = {}
            prepare_errors: list[str] = []
            prepare_failed: set[str] = set()
            if with_references:
                # The shared pre-teardown discipline (#499 r3 R3-N1): each
                # resolution is checked under the lifecycle lock against the
                # config published now, BEFORE the disconnect loop below; a
                # replaced config is re-resolved once against its replacement.
                # A name held (a lookup failure, or changed twice) keeps its
                # running instance and is not connected.
                validated = await self._client_manager.prepare_validated(
                    with_references
                )
                prepared = validated.secrets
                prepare_errors = validated.errors
                prepare_failed = set(validated.held)
                replacements = {config.name: config for config in validated.configs}
                to_connect = [
                    replacements.get(config.name, config) for config in to_connect
                ]
            if prepare_failed:
                to_disconnect = [
                    name
                    for name in to_disconnect
                    if not (
                        name in prepare_failed
                        and self._client_manager.is_server_online(name)
                    )
                ]
                to_connect = [
                    config for config in to_connect if config.name not in prepare_failed
                ]

            await self._stop_installs_of_off_servers()
            disconnect_errors: list[str] = list(prepare_errors)
            reconnected = {config.name for config in to_connect}
            superseded: set[str] = set()
            for name in to_disconnect:
                # Pending/active work was already gated (and force-cancelled)
                # above, so force the per-server disconnect here. A failure is
                # reported, not dropped: the server is still connected, though
                # it may be removed from config or denied by policy
                # (Consiliency/pmcp#338). A server connected again below is
                # left running if a later restart brought it up meanwhile, and
                # so is one that was only starting, unless it was removed: one
                # that is only removed is always stopped.
                starting_only = name in keep_by_name and name not in current_configs
                (
                    disconnected,
                    _cancelled,
                    error,
                ) = await self._client_manager.disconnect_server(
                    name,
                    force=True,
                    request=request,
                    replacing=name in reconnected or starting_only,
                )
                if isinstance(error, SupersededEntry):
                    superseded.add(name)
                    # One that is to start on first use need not be running.
                    if name in reconnected or self._client_manager.is_server_online(
                        name
                    ):
                        disconnect_errors.append(error)
                elif not disconnected:
                    disconnect_errors.append(
                        f"Server '{name}' could not be disconnected: "
                        f"{error or 'unknown error'}"
                    )

            # Names a config file defined until now and none does any more,
            # read before the registration replaces their published config.
            published = getattr(self._client_manager, "configured_names", None)
            removed = set(published() if callable(published) else ()) - {
                config.name for config in configs
            }
            self._client_manager.register_lazy_configs(resolution.lazy_configs)
            # Preserve same-definition recovery for eager servers too.
            # The connection attempt clears superseded lazy hint authority;
            # discovery uses the published definition even if preparation
            # fails before a new connection can be attempted.
            # Of those that are off, only what was registered just now: an older
            # registration may be of an entry that is gone.
            registered = {config.name for config in resolution.lazy_configs}
            self._client_manager.prune_lazy_configs(
                set(keep_by_name) | (off & registered)
            )

            errors: list[str] = modern_errors + disconnect_errors
            to_connect = [
                config for config in to_connect if config.name not in superseded
            ]
            if to_connect:
                errors += (
                    await self._client_manager.connect_all(
                        to_connect, prepared=prepared, request=request
                    )
                    if prepared
                    else await self._client_manager.connect_all(
                        to_connect, request=request
                    )
                )
                # The keys were read before the disconnects and the starts.
                for config in to_connect:
                    refusal = await self._recheck_start(config.name, "connect")
                    if refusal is not None:
                        running = self._client_manager.is_server_online(config.name)
                        errors.append(
                            f"{refusal.message}. {refusal.next_step}"
                            if running
                            else refusal.message
                        )
            errors = await self._without_reached(
                errors, request, keep_by_name, header_env_lookup
            )
            self._drop_gone_rejections(resolution, removed)
            pending_remaining = len(self._client_manager.get_pending_requests())

            revision_id, _ = self._client_manager.get_registry_meta()
            statuses = self._client_manager.get_all_server_statuses()
            resolved_names = {
                config.name
                for config in resolution.lazy_configs + resolution.eager_configs
            }
            resolved_names.update(skip.name for skip in resolution.skipped)

            output = RefreshOutput(
                ok=len(errors) == 0,
                servers_seen=len(resolved_names),
                servers_online=sum(1 for s in statuses if s.status.value == "online"),
                tools_indexed=len(self._client_manager.get_all_tools()),
                revision_id=revision_id,
                errors=errors if errors else None,
                pending_requests_seen=pending_seen,
                pending_requests_cancelled=pending_cancelled,
                pending_requests_remaining=pending_remaining,
                mcp_tasks_seen=active_tasks_seen,
                mcp_tasks_cancelled=active_tasks_cancelled,
                mcp_tasks_remaining=len(self._client_manager.get_active_tasks()),
            )
            self._audit(
                method="gateway.refresh",
                action="refresh",
                outcome="success" if output.ok else "failure",
                started_at=audit_started_at,
                error="; ".join(errors) if errors else None,
            )
            return output

        except Exception as e:
            self._audit(
                method="gateway.refresh",
                action="refresh",
                outcome="failure",
                started_at=audit_started_at,
                error=exception_text(e),
            )
            return RefreshOutput(
                ok=False,
                servers_seen=0,
                servers_online=0,
                tools_indexed=0,
                revision_id="error",
                errors=[exception_text(e)],
                pending_requests_seen=pending_seen,
                pending_requests_cancelled=pending_cancelled,
                mcp_tasks_seen=active_tasks_seen,
                mcp_tasks_cancelled=active_tasks_cancelled,
            )
        finally:
            finished.set()
            self._refreshing.pop(request, None)

    async def _without_reached(
        self,
        errors: list[str],
        request: int,
        wanted: dict[str, ResolvedServerConfig],
        header_env_lookup: Callable[[str], str | None],
    ) -> list[str]:
        """A refresh's ``errors`` without those for a server that another
        request took over and that now runs what this refresh read.

        Two refreshes after one edit: the later one starts the server for
        both, so the earlier one waits for it to end. A refresh waits only for
        later ones, and holds no lock here, so none waits for itself.
        """
        if not any(isinstance(error, SupersededEntry) for error in errors):
            return errors
        for number, finished in list(self._refreshing.items()):
            if number > request:
                await finished.wait()
        manager = self._client_manager
        running = manager.get_connected_configs()

        def reached(name: str) -> bool:
            return (
                name in wanted
                and name in running
                and manager.is_server_online(name)
                and _refresh_config_unchanged(
                    running[name],
                    wanted[name],
                    header_env_lookup=header_env_lookup,
                    old_resolved_headers=manager.get_connected_resolved_headers(name),
                )
            )

        return [
            error
            for error in errors
            if not (isinstance(error, SupersededEntry) and reached(error.server))
        ]

    async def _deliver_modern_config(
        self, current: ModernPeerConfig | None, generation: int
    ) -> list[str]:
        """Deliver a modern-peer definition change of an accepted refresh.

        Awaits the client manager's ``on_modern_config_changed(previous,
        current)`` once when the effective definition changed; removal and
        project shadowing deliver ``current=None``. Serialized under one lock;
        ``generation`` is this refresh's config-read generation, and a read
        older than one already delivered is skipped. A consumer failure leaves
        the last delivered value in place, so the next accepted refresh
        delivers the change again, and is reported as a fixed error.
        """
        async with self._modern_lock:
            if generation < self._modern_seen_generation:
                # A newer read already reached delivery: this view is stale.
                return []
            self._modern_seen_generation = generation
            previous = self._modern_config
            if current == previous and not self._modern_dirty:
                return []
            # Called directly: a manager without the consumer fails like a
            # failing consumer (fixed error, last delivered value kept),
            # never silently advancing the delivered value.
            token = _IN_MODERN_DELIVERY.set(True)
            delivered = False
            try:
                await self._client_manager.on_modern_config_changed(previous, current)
                delivered = True
            except Exception:
                logger.warning(MODERN_CHANGE_NOT_APPLIED)
                return [MODERN_CHANGE_NOT_APPLIED]
            finally:
                _IN_MODERN_DELIVERY.reset(token)
                # Failed or cancelled (the manager then holds no peer): the
                # next accepted refresh delivers again.
                self._modern_dirty = not delivered
            self._modern_config = current
            return []

    async def seed_modern_config(
        self, configs: list[ResolvedServerConfig]
    ) -> list[str]:
        """Deliver the startup effective modern-peer definition (IF-M2).

        Run once at gateway startup from the same config read the gateway
        connects from, so the last delivered value is the startup definition:
        removing the opt-in before the first refresh then delivers
        ``current=None`` and disables the peer. Takes the next read
        generation like a refresh."""
        self._modern_read_generation += 1
        generation = self._modern_read_generation
        return await self._deliver_modern_config(
            effective_modern_peer(configs), generation
        )

    @staticmethod
    def _apply_credential_observation(info: ServerHealthInfo, observation: Any) -> None:
        """Report a startup ``credential_unavailable`` skip on a health entry."""
        if (
            observation.startup_skip_reason
            != StartupSkipReason.CREDENTIAL_UNAVAILABLE.value
        ):
            return
        reason = getattr(observation, "credential_reason", None) or "unknown"
        info.auth_state = "credential_unavailable"
        info.credential_reason = reason
        info.next_step = (
            "Make ~/.config/pmcp/pmcp.env a readable regular file, then "
            "gateway.refresh or gateway.connect_server."
            if reason == "store_unreadable"
            else next_step_for(reason)
        )

    async def health(self) -> HealthOutput:
        """gateway.health - Get gateway health status."""
        revision_id, last_refresh_ts = self._client_manager.get_registry_meta()
        statuses = self._client_manager.get_all_server_statuses()
        servers: list[ServerHealthInfo] = []

        for status in statuses:
            info = ServerHealthInfo(
                name=status.name,
                status=status.status.value,
                tool_count=status.tool_count,
                protocol_version=status.protocol_version,
                server_capabilities=status.server_capabilities,
                # Exact-value redaction where last_error is surfaced
                # (Consiliency/pmcp#487 plan 3.7).
                error=redact_registered(status.last_error)
                if status.status.value == "error" and status.last_error
                else None,
            )
            observation = self._startup_observations.get(status.name)
            if observation:
                info.startup_policy = observation.startup_policy
                info.startup_source = observation.startup_source
                info.startup_skip_reason = observation.startup_skip_reason
                info.startup_env_var = observation.startup_env_var
                info.missing_env_vars = observation.missing_env_vars or []
                self._apply_credential_observation(info, observation)
                if observation.startup_skip_reason in {
                    StartupSkipReason.MISSING_AUTH.value,
                    StartupSkipReason.POLICY_DENIED.value,
                }:
                    info.auth_state = cast(Any, observation.startup_skip_reason)
                    if (
                        observation.startup_skip_reason
                        == StartupSkipReason.MISSING_AUTH.value
                    ):
                        info.auth_methods = self._auth_methods_for_server(status.name)
                        info.next_step = self._missing_auth_step(status.name)
            observed, observed_step = info.auth_state, info.next_step
            if status.last_error:
                auth_challenge = self._auth_challenge_from_message(status.last_error)
                if auth_challenge:
                    info.auth_challenge = auth_challenge
                    info.auth_state = (
                        "insufficient_scope"
                        if auth_challenge.missing_scopes
                        else "missing_auth"
                    )
                    info.next_step = "Resolve remote authorization out of band, then retry connection."
            failed = self._failed_start(status.name)
            if failed is not None and info.auth_state == "none":
                info.auth_state, info.next_step = "unknown", failed[1]
            if self._rejection_outranks(status.name, observed, info.auth_state):
                info.auth_state = "credential_rejected"
                info.next_step = self._credential_rejected_next_step(status.name)
            elif self._credential_rejected(status.name) and (
                highest_auth_state(observed, info.auth_state) == observed
            ):
                info.auth_state, info.next_step = observed, observed_step
            info.next_step = info.next_step or self._withheld_note(status.name)
            servers.append(info)

        known_names = {s.name for s in servers}

        # Include provisioned servers that are not currently tracked (e.g. after restart)
        provisioned = self._load_provisioned_registry()
        for prov_name in provisioned:
            if prov_name in known_names:
                continue
            info = ServerHealthInfo(name=prov_name, status="offline", tool_count=0)
            observation = self._startup_observations.get(prov_name)
            if observation:
                info.startup_policy = observation.startup_policy
                info.startup_source = observation.startup_source
                info.startup_skip_reason = observation.startup_skip_reason
                info.startup_env_var = observation.startup_env_var
                info.missing_env_vars = observation.missing_env_vars or []
                self._apply_credential_observation(info, observation)
                if observation.startup_skip_reason in {
                    StartupSkipReason.MISSING_AUTH.value,
                    StartupSkipReason.POLICY_DENIED.value,
                }:
                    info.auth_state = cast(Any, observation.startup_skip_reason)
                    if (
                        observation.startup_skip_reason
                        == StartupSkipReason.MISSING_AUTH.value
                    ):
                        info.auth_methods = self._auth_methods_for_server(prov_name)
                        info.next_step = self._missing_auth_step(prov_name)
            servers.append(info)
            known_names.add(prov_name)

        for name, observation in self._startup_observations.items():
            if name in known_names or observation.startup_policy != "skipped":
                continue
            if (
                observation.startup_skip_reason
                == StartupSkipReason.CREDENTIAL_UNAVAILABLE.value
            ):
                info = ServerHealthInfo(
                    name=name,
                    status="offline",
                    tool_count=0,
                    startup_policy=observation.startup_policy,
                    startup_source=observation.startup_source,
                    startup_skip_reason=observation.startup_skip_reason,
                    startup_env_var=observation.startup_env_var,
                    missing_env_vars=observation.missing_env_vars or [],
                )
                self._apply_credential_observation(info, observation)
                servers.append(info)
                continue
            servers.append(
                ServerHealthInfo(
                    name=name,
                    status="offline",
                    tool_count=0,
                    startup_policy=observation.startup_policy,
                    startup_source=observation.startup_source,
                    startup_skip_reason=observation.startup_skip_reason,
                    startup_env_var=observation.startup_env_var,
                    missing_env_vars=observation.missing_env_vars or [],
                    auth_state=cast(
                        Any,
                        observation.startup_skip_reason
                        if observation.startup_skip_reason
                        in {
                            StartupSkipReason.MISSING_AUTH.value,
                            StartupSkipReason.POLICY_DENIED.value,
                        }
                        else "none",
                    ),
                    next_step=(
                        self._missing_auth_step(name)
                        if observation.startup_skip_reason
                        == StartupSkipReason.MISSING_AUTH.value
                        else None
                    ),
                )
            )

        offs = self._off_in_use()
        for info in servers:
            observation = self._startup_observations.get(info.name)
            if info.name in offs:
                info.startup_skip_reason = StartupSkipReason.NOT_ALLOWED.value
                info.next_step = offs[info.name]
                if info.status == ServerStatusEnum.ERROR.value:
                    # A refused reconnect: a tool call does not start it again.
                    info.next_step += (
                        f" Then gateway.connect_server(server_name='{info.name}')"
                        " starts it."
                    )
            elif info.startup_skip_reason == StartupSkipReason.NOT_ALLOWED.value:
                reason = observation and observation.credential_reason
                if (
                    observation is not None
                    and reason
                    and not self._client_manager.is_server_online(info.name)
                ):
                    # Allowed since, but its key could not be read.
                    unavailable = StartupSkipReason.CREDENTIAL_UNAVAILABLE.value
                    info.startup_skip_reason = unavailable
                    self._apply_credential_observation(
                        info,
                        replace(observation, startup_skip_reason=unavailable),
                    )
                else:
                    # Allowed since: the first use starts it.
                    info.startup_policy, info.startup_skip_reason = "lazy", None
            elif observation is not None and observation.remedy is not None:
                info.next_step = info.next_step or observation.remedy

        diagnostics = self._transport_diagnostics.model_copy()
        diagnostics.audit_buffer_size = self._audit_events.maxlen or len(
            self._audit_events
        )
        diagnostics.auth_metadata_present = any(
            server.auth_metadata is not None or server.auth_challenge is not None
            for server in servers
        )
        diagnostics.protocol_version_visible = any(
            server.protocol_version for server in servers
        )
        diagnostics.npm_identity = get_resolver().status_summary()
        # Evaluated now (Consiliency/pmcp#487 plan 3.10): enums only here --
        # the agent-facing tool never lists names.
        diagnostics = apply_health_capability(diagnostics, include_names=False)

        servers.sort(key=lambda server: server.name)
        return HealthOutput(
            revision_id=revision_id,
            servers=servers,
            last_refresh_ts=last_refresh_ts,
            gateway_diagnostics=diagnostics,
            audit_events=list(self._audit_events) or None,
        )

    def _config_source_paths_by_server(self) -> dict[tuple[str, str], str]:
        """The file of each configured server, by name and config source."""
        paths: dict[tuple[str, str], str] = {}
        unusable: dict[tuple[str, str], str] = {}
        for source in load_config_sources(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        ):
            if not source.config:
                continue
            for name in source.config.mcpServers:
                paths.setdefault((name, source.source), str(source.path))
            for name in source.config.unusable_entries:
                unusable.setdefault((name, source.source), str(source.path))
        paths = {**unusable, **paths}
        return paths

    async def config_status(self) -> ConfigStatusOutput:
        """gateway.config_status - Read-only effective config administration."""
        configured = self._read_configs()
        manifest = self._read_manifest().servers
        provisioned = self._load_provisioned_registry()
        discovered = self._discovered_server_configs
        enabled = load_enabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        disabled = load_disabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        # Whether a server is off is judged now: the user's answer counts at once.
        remedies: dict[str, str] = {
            name: observation.remedy
            for name, observation in self._startup_observations.items()
            if observation.remedy is not None
            and not isinstance(observation.remedy, ServerOff)
        }
        remedies.update(self._off_in_use())
        judged = {*self._startup_observations, *self._running_names()}

        def package_refusal(server: ServerConfig) -> str | None:
            # What `health` reports: the last start or refresh decided it, and
            # the next one decides again. Only a server neither of them saw is
            # judged now.
            if server.name in judged:
                return remedies.get(server.name)
            return self._manifest_refusal(server)

        resolution = resolve_startup_configs(
            configured,
            manifest_servers={**manifest, **self._found_servers(manifest, configured)},
            enabled_auto_start=enabled,
            disabled_auto_start=disabled,
            provisioned_server_names=provisioned,
            is_server_allowed=self._policy_manager.is_server_allowed,
            is_auth_available=self._credential_present,
            legacy_manifest_auto_start=is_legacy_manifest_auto_start_enabled(),
            project_root=self._project_root,
            package_refusal=package_refusal,
            running=set(remedies),
        )
        observations = build_startup_observation_snapshot(resolution)
        # The first of a name wins, as at startup.
        by_name = {c.name: c for c in reversed(configured)}
        configured_sources = {name: c.source for name, c in by_name.items()}
        source_paths = self._config_source_paths_by_server()
        health_by_name = {
            server.name: server for server in (await self.health()).servers
        }
        config_sources = load_config_sources(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        known_names = (
            {config.name for config in configured}
            | set(manifest)
            | set(provisioned)
            | set(discovered)
            | set(observations)
        )
        # A typed refusal of an ``auth_check`` outside the shipped manifest.
        refused_auth_checks = {
            **{
                name: server.auth_check_refused
                for name, server in manifest.items()
                if getattr(server, "auth_check_refused", None)
            },
            **{
                config.name: config.auth_check_refused
                for config in configured
                if config.auth_check_refused
            },
        }
        # A name that only autoStart has gets an entry, and is not known.
        undefined = {
            name
            for name, observation in observations.items()
            if observation.startup_skip_reason
            == StartupSkipReason.UNKNOWN_AUTO_START.value
        }
        policy = get_startup_policy(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
            known_server_names=known_names - undefined,
        )
        undefined_messages = {
            diagnostic.server_name: diagnostic.message
            for diagnostic in policy.diagnostics
            if diagnostic.code == "stale_auto_start"
        }
        entries: list[EffectiveConfigEntry] = []
        for name in sorted(known_names):
            observation = observations.get(name)
            health = health_by_name.get(name)
            source_name = configured_sources.get(name)
            source_path = source_paths.get((name, source_name or ""))
            diagnostics: list[str] = []
            auth_state = health.auth_state if health else "none"
            credential_reason = health.credential_reason if health else None
            status = health.status if health else "offline"
            startup_policy = observation.startup_policy if observation else "unknown"
            startup_source = observation.startup_source if observation else None
            skip_reason = observation.startup_skip_reason if observation else None
            env_var = observation.startup_env_var if observation else None
            missing_env_vars = (
                observation.missing_env_vars if observation else []
            ) or []
            # Health repeats the lookup of the last start or refresh. A typed
            # failure is reported as this call's own lookup finds it, as
            # connect, restart and provision do (Consiliency/pmcp#497).
            if skip_reason == StartupSkipReason.CREDENTIAL_UNAVAILABLE.value:
                auth_state = "credential_unavailable"
                credential_reason = (
                    observation.credential_reason if observation else None
                ) or "unknown"
            elif auth_state == "credential_unavailable" and observation is not None:
                auth_state = highest_auth_state(
                    "credential_rejected" if self._credential_rejected(name) else None,
                    skip_reason,
                )
                credential_reason = None
            if skip_reason:
                diagnostics.append(skip_reason)
            if name in undefined_messages:
                diagnostics.append(undefined_messages[name])
            if observation and isinstance(observation.remedy, ServerOff):
                diagnostics.append(observation.remedy)
            if skip_reason == StartupSkipReason.MISSING_AUTH.value and (
                lacks := self._lacking_var(name, by_name)
            ):
                diagnostics.append(lacks[1])
            if credential_reason in (*HELD_NAME_REASONS, PROJECT_CONFIGURED):
                diagnostics.append(next_step_for(credential_reason) or "")
            if health and health.next_step == WITHHELD_NOTE:
                diagnostics.append(WITHHELD_NOTE)
            refused = refused_auth_checks.get(name)
            if refused:
                diagnostics.append(refused)
            if name in enabled and name in disabled:
                diagnostics.append("auto_start_disabled_conflict")
            entries.append(
                EffectiveConfigEntry(
                    name=name,
                    status=status,
                    startup_policy=startup_policy,
                    startup_source=startup_source,
                    source=source_name or startup_source,
                    source_path=source_path,
                    startup_skip_reason=skip_reason,
                    startup_env_var=env_var,
                    missing_env_vars=missing_env_vars,
                    auth_state=auth_state,
                    credential_reason=credential_reason,
                    configured=any(config.name == name for config in configured),
                    manifest=name in manifest,
                    provisioned=name in provisioned,
                    discovered=name in discovered,
                    diagnostics=diagnostics,
                )
            )
        return ConfigStatusOutput(
            entries=entries,
            sources=[source.info() for source in config_sources],
            diagnostics=[diagnostic.message for diagnostic in policy.diagnostics],
        )

    async def get_startup_policy(self) -> StartupPolicyOutput:
        """gateway.get_startup_policy - Read persisted startup policy."""
        configured = self._read_configs()
        manifest = self._read_manifest().servers
        known_names = {config.name for config in configured} | set(manifest)
        return get_startup_policy(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
            known_server_names=known_names,
        )

    async def set_startup_policy(
        self, input_data: dict[str, Any]
    ) -> StartupPolicyPreview:
        """gateway.set_startup_policy - Preview/apply an autoStart mutation."""
        operation = StartupPolicyOperation.model_validate(input_data)
        preview = set_startup_policy(
            operation,
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        # autoStart is no permission: say so for a server that is added and off.
        added = set(preview.after_autoStart) - set(preview.before_autoStart)
        configured = self._load_all_configured_servers() if added else {}
        for name in sorted(added):
            off = self._server_off(name, configured)
            if off is not None:
                preview.diagnostics.append(
                    StartupPolicyDiagnostic(code=off.refusal_reason, message=off)
                )
        return preview

    @_reports_rejection
    async def connect_server(self, input_data: dict[str, Any]) -> LifecycleServerOutput:
        """gateway.connect_server - Connect one known server."""
        parsed = ConnectServerInput.model_validate(input_data)
        server_name = parsed.server_name
        prior_status = self._status_value(server_name)

        config, failure = self._resolve_lifecycle_config(
            server_name, action="connect", prior_status=prior_status
        )
        if failure is not None:
            return await self._stop_without_credential(
                server_name, failure, force=False
            )
        if config is None:
            return self._lifecycle_output(
                ok=False,
                server=server_name,
                action="connect",
                prior_status=prior_status,
                message=f"Server '{server_name}' could not be resolved.",
                errors=[f"Unable to resolve server: {server_name}"],
            )

        if self._client_manager.is_server_online(server_name):
            message = f"Server '{server_name}' is already online."
            next_step = None
            if self._runs_outdated_config(config):
                message = (
                    f"{message} Its configuration or credential changed since it "
                    "was started, and it still uses the old one."
                )
                next_step = f"gateway.restart_server(server_name='{server_name}')"
            return self._lifecycle_output(
                ok=True,
                server=server_name,
                action="connect",
                prior_status=prior_status,
                message=message,
                next_step=next_step,
            )

        errors = await self._client_manager.connect_server(config)
        if errors and isinstance(errors[0], StartRefusal):
            return self._start_refused_output(
                server_name, "connect", errors[0], prior_status=prior_status
            )
        if not errors:
            refusal = await self._recheck_start(server_name, "connect")
            if refusal is not None:
                refusal.prior_status = prior_status
                return refusal
        url_elicitations = parse_url_elicitation_error("; ".join(errors))
        if url_elicitations:
            return self._lifecycle_output(
                ok=False,
                server=server_name,
                action="connect",
                prior_status=prior_status,
                message="URL-mode elicitation required.",
                errors=["URL-mode elicitation required."],
                auth_state="elicitation_required",
                next_step=url_elicitations[0].next_step,
                url_elicitations=url_elicitations,
            )
        auth_challenge = self._auth_challenge_from_message("; ".join(errors))
        auth_state = "none"
        if auth_challenge:
            auth_state = (
                "insufficient_scope"
                if auth_challenge.missing_scopes
                else "missing_auth"
            )
        failed = self._failed_start(server_name) if errors else None
        if failed is not None and auth_challenge is None:
            auth_state = "unknown"
        return self._lifecycle_output(
            ok=not errors,
            server=server_name,
            action="connect",
            prior_status=prior_status,
            message=f"Server '{server_name}' connected."
            + self._left_out_note(server_name)
            + (f" {withheld}" if (withheld := self._withheld_note(server_name)) else "")
            if not errors
            else f"Server '{server_name}' could not be connected.",
            errors=errors or None,
            auth_state=auth_state,
            auth_event=self._auth_event_for_challenge(auth_challenge),
            auth_challenge=auth_challenge,
            next_step=(
                "Resolve remote authorization out of band, then retry connection."
                if auth_challenge
                else failed[1]
                if failed is not None
                else None
            ),
        )

    async def disconnect_server(
        self, input_data: dict[str, Any]
    ) -> LifecycleServerOutput:
        """gateway.disconnect_server - Disconnect one known server."""
        parsed = DisconnectServerInput.model_validate(input_data)
        server_name = parsed.server_name
        prior_status = self._status_value(server_name)

        _config, failure = self._resolve_lifecycle_config(
            server_name, action="disconnect", prior_status=prior_status
        )
        if failure is not None:
            return failure

        tasks = TaskCancelCounts()
        disconnected, cancelled, error = await self._client_manager.disconnect_server(
            server_name, force=parsed.force, task_counts=tasks
        )
        active_tasks_after = len(self._client_manager.get_active_tasks(server_name))
        if not disconnected:
            return self._lifecycle_output(
                ok=False,
                server=server_name,
                action="disconnect",
                prior_status=prior_status,
                cancelled_request_count=cancelled,
                active_task_count=active_tasks_after,
                cancelled_task_count=tasks.cancelled,
                skipped_task_count=tasks.skipped,
                message=error or f"Server '{server_name}' could not be disconnected.",
                errors=[error] if error else None,
            )

        return self._lifecycle_output(
            ok=True,
            server=server_name,
            action="disconnect",
            prior_status=prior_status,
            cancelled_request_count=cancelled,
            active_task_count=active_tasks_after,
            cancelled_task_count=tasks.cancelled,
            skipped_task_count=tasks.skipped,
            message=f"Server '{server_name}' disconnected.",
        )

    @_reports_rejection
    async def restart_server(self, input_data: dict[str, Any]) -> LifecycleServerOutput:
        """gateway.restart_server - Restart one known server."""
        parsed = RestartServerInput.model_validate(input_data)
        server_name = parsed.server_name
        prior_status = self._status_value(server_name)

        config, failure = self._resolve_lifecycle_config(
            server_name, action="restart", prior_status=prior_status
        )
        if failure is not None:
            return await self._stop_without_credential(
                server_name, failure, force=parsed.force
            )
        if config is None:
            return self._lifecycle_output(
                ok=False,
                server=server_name,
                action="restart",
                prior_status=prior_status,
                message=f"Server '{server_name}' could not be resolved.",
                errors=[f"Unable to resolve server: {server_name}"],
            )

        return await self._restart_resolved_server(
            server_name, config, force=parsed.force, prior_status=prior_status
        )

    def _runs_outdated_config(self, config: ResolvedServerConfig) -> bool:
        """Would ``gateway.refresh`` restart the running server for ``config``?"""
        running = self._client_manager.get_connected_configs().get(config.name)
        return running is not None and not _refresh_config_unchanged(
            running,
            config,
            header_env_lookup=build_remote_header_env_lookup(self._project_root),
            old_resolved_headers=(
                self._client_manager.get_connected_resolved_headers(config.name)
            ),
        )

    async def _stop_without_credential(
        self,
        server_name: str,
        failure: LifecycleServerOutput,
        *,
        force: bool,
    ) -> LifecycleServerOutput:
        """Stop a running server whose required credential is now MISSING.

        A key deleted from the user store, with nothing left in the tenant
        store, the project files or the legacy key, resolves ``missing_auth``.
        A freshly started gateway would not run that server, so ``connect``
        and ``restart`` stop the running instance and spawn nothing
        (Consiliency/pmcp#487 plan 3.6, #489 round 1 GROK-B1). Its lazy
        registration is dropped too: it still holds the config resolved
        before the deletion, and ``ensure_connected`` would respawn it with
        that old value; the next ``gateway.refresh`` registers it again.

        ``disconnect_server`` is called whatever the status says: a start or
        an adoption that has not registered its client yet does not show
        there. It waits for the lifecycle lock behind the work queued before
        it, cancels a start still queued, and finishes the teardown when it is
        cancelled itself. With no client it leaves the lazy registration, so
        a server that was not running stays as it was.

        Only ``missing_auth``: a typed ``credential_unavailable`` (an
        unreadable store) leaves the running instance up (plan 3.5), and a
        policy or package refusal is not a credential answer.
        """
        if failure.auth_state != "missing_auth":
            return failure
        # Read before the wait: the result does not say what there was to stop.
        # A server that a start queued ahead brings up is stopped as well, but
        # is not reported as an instance that was running.
        running = self._is_running(server_name)
        tasks = TaskCancelCounts()
        disconnected, cancelled, error = await self._client_manager.disconnect_server(
            server_name, force=force, task_counts=tasks
        )
        if disconnected and running:
            # This server's registration only: pruning to "every other lazy
            # name" also reached the start of a server that is no longer a
            # lazy name (Consiliency/pmcp#491, PR 515 round 5 I2).
            self._client_manager.drop_lazy_config(server_name)
            failure.message = (
                f"{failure.message} The running instance was stopped: its "
                "credential is no longer available."
            )
        elif not disconnected:
            failure.errors = [
                *(failure.errors or []),
                error or f"Server '{server_name}' could not be disconnected.",
            ]
            if not force:
                failure.next_step = (
                    "The running instance still uses the removed credential. Stop "
                    "it, cancelling its active work, with gateway.disconnect_server"
                    f"(server_name='{server_name}', force=true) or "
                    f"gateway.restart_server(server_name='{server_name}', force=true)."
                )
        failure.cancelled_request_count = cancelled
        failure.cancelled_task_count = tasks.cancelled
        failure.skipped_task_count = tasks.skipped
        failure.new_status = self._status_value(server_name)
        return failure

    def _is_running(self, server_name: str) -> bool:
        """Is there an instance of the server, connected or being replaced?"""
        status = self._client_manager.get_server_status(server_name)
        if status is not None and status.status == ServerStatusEnum.ONLINE:
            return True
        connected = getattr(self._client_manager, "get_connected_configs", None)
        return callable(connected) and server_name in connected()

    async def _restart_resolved_server(
        self,
        server_name: str,
        config: ResolvedServerConfig,
        *,
        force: bool,
        prior_status: str,
    ) -> LifecycleServerOutput:
        """Restart a server whose config the caller has ALREADY resolved.

        Split out of ``restart_server`` so ``update_server`` can restart onto
        the exact config object it probed and verified, instead of triggering a
        second independent resolve across the probe's 60-second await
        (Consiliency/pmcp#151).

        Every safety check -- policy, remote-header env vars, credential gaps --
        lives in ``_resolve_lifecycle_config``, which the caller runs to obtain
        ``config``. This helper deliberately holds none of them, so calling it
        with an unresolved or unverified config would bypass all three.
        """
        tasks = TaskCancelCounts()
        ok, cancelled, errors = await self._client_manager.restart_server(
            config, force=force, task_counts=tasks
        )
        if ok:
            refusal = await self._recheck_start(server_name, "restart")
            if refusal is not None:
                refusal.prior_status = prior_status
                refusal.cancelled_request_count += cancelled
                refusal.cancelled_task_count += tasks.cancelled
                refusal.skipped_task_count += tasks.skipped
                return refusal
        # Read after the last await, like the answer's new status: what is active
        # now. A restart refused before its teardown leaves the instance, and
        # its tasks, as they were.
        active_tasks_after = len(self._client_manager.get_active_tasks(server_name))
        if errors and isinstance(errors[0], StartRefusal):
            return self._start_refused_output(
                server_name,
                "restart",
                errors[0],
                prior_status=prior_status,
                tasks=tasks,
                cancelled=cancelled,
                active_tasks=active_tasks_after,
            )
        failed = None if ok else self._failed_start(server_name)
        return self._lifecycle_output(
            ok=ok,
            server=server_name,
            action="restart",
            prior_status=prior_status,
            cancelled_request_count=cancelled,
            active_task_count=active_tasks_after,
            cancelled_task_count=tasks.cancelled,
            skipped_task_count=tasks.skipped,
            message=f"Server '{server_name}' restarted."
            if ok
            else f"Server '{server_name}' could not be restarted.",
            errors=errors or None,
            auth_state="none" if failed is None else "unknown",
            next_step=None if failed is None else failed[1],
        )

    def _check_api_key_available(self, env_var: str | None) -> bool:
        """Is a credential available under ``env_var``? Never raises.

        The one gate (``env_store.credential_value``): the environment, the
        CURRENT user store, then the served project's files. The reload of the
        user store into ``os.environ`` that used to follow a miss is gone
        (Consiliency/pmcp#487): the lookup reads the store itself, so a key
        added after startup is seen without planting a copy that would
        outlive its rotation. A typed failure (an unreadable store) answers
        "not available". This boolean cannot tell "missing" from "cannot be
        read": a caller that reports an auth state must ask
        :meth:`_credential_unavailable_reason` first and report
        ``credential_unavailable`` for a typed answer, never ``missing_auth``.
        """
        if not env_var:
            return False
        try:
            return bool(credential_value(env_var, root=self._project_root))
        except CredentialUnavailableError:
            return False

    def _listed(
        self, name: str, config: ResolvedServerConfig | None
    ) -> ServerConfig | None:
        """The manifest's entry as it counts for ``config``, the configured one."""
        return listed_for(self._read_manifest().get_server(name), config)

    def _credential_present(self, env_var: str) -> bool:
        """``is_auth_available`` for ``resolve_startup_configs``: raises a typed failure.

        The resolver contains a :class:`CredentialUnavailableError` to the
        entry that asked and reports it as ``credential_unavailable``
        (Consiliency/pmcp#342, #487).
        """
        return bool(credential_value(env_var, root=self._project_root))

    def _ask_for_key(
        self, server_name: str, server: ServerConfig | None, decides: bool
    ) -> str:
        if not decides:
            return f"gateway.auth_connect(server_name='{server_name}')"
        name = credential_storage_key(server) if server else None
        if name and is_address_name(name):  # `auth_connect` may not take it
            if has_users_key(server_name, self._project_root):
                return project_entry_step(name)
            return store_hint(name, "project")
        return f"gateway.auth_connect(server_name='{server_name}', scope='project')"

    @staticmethod
    def _key_instructions(text: str | None, decides: bool) -> str | None:
        """The catalog's ``env_instructions``, which may say to store the key for the
        user. A server that a project configures gets nothing from there."""
        if not text or not decides:
            return text
        return (
            f"{text.rstrip().rstrip('.')}. A project configures this server, so what is "
            "stored with `--scope user` does not count: do what the next_step of "
            "gateway.provision says."
        )

    def _check_any_api_key_available(
        self,
        env_vars: list[str],
        of: ServerConfig | ResolvedServerConfig | None = None,
    ) -> bool:
        """Is any of ``env_vars``, the names of the key of the server ``of``,
        available, in order? Never raises.

        Stops at the first typed answer: an unreadable store makes the
        credential unavailable, and the legacy key after it is never tried
        (Consiliency/pmcp#487).
        """
        find = main_key_lookup(env_vars, of, self._project_root)
        for env_var in env_vars:
            try:
                if find(env_var):
                    return True
            except CredentialUnavailableError:
                return False
        return False

    def _has_keys(
        self,
        server_name: str,
        env_var: str | None,
        configured: Mapping[str, ResolvedServerConfig],
    ) -> bool:
        """Is a key there, and every further variable the server cannot do without?"""
        entry = configured.get(server_name)
        server = self._listed(server_name, entry)
        if not self._check_any_api_key_available(
            self._auth_env_options(server_name, env_var, entry), entry or server
        ):
            return False
        if server is None or not has_further_vars(server_name):
            return True
        try:
            config = entry or manifest_server_to_config(server, self._project_root)
            return config.credential_unavailable is None and not missing_vars(config)
        except CredentialUnavailableError:
            return False

    def _lacking_var(
        self, server_name: str, configured: Mapping[str, ResolvedServerConfig]
    ) -> tuple[str, str] | None:
        """The further variable a server lacks although its own key is there, or that
        key if it is not for a server a project configures, and what the user does
        about it. ``gateway.auth_connect`` is not what to ask for then."""
        config, reason = configured.get(server_name), None
        server = self._listed(server_name, config)
        decides = self._project_decides(server, config)
        if server is None or not (decides or has_further_vars(server_name)):
            return None
        try:
            config = config or manifest_server_to_config(server, self._project_root)
            reason = config.credential_unavailable
        except CredentialUnavailableError as exc:
            reason = exc.reason
        if reason != PROJECT_CONFIGURED and not self._main_key_there(server, config):
            return None
        return lacking_var(config, reason)

    def _main_key_there(
        self, server: ServerConfig, config: ResolvedServerConfig | None
    ) -> bool:
        """Is the server's own key in its entry or stored, or does it have none?"""
        env = getattr(config and config.config, "env", None) or {}
        return (
            server.env_var is None
            or is_usable_config_value(env.get(server.env_var))
            or self._check_any_api_key_available(
                self._auth_env_options(server.name, server.env_var, config),
                config or server,
            )
        )

    @staticmethod
    def _project_decides(
        server: ServerConfig | None, config: ResolvedServerConfig | None
    ) -> bool:
        """Does a project say more about the server than its name?"""
        return project_decides(server) if config is None else config.project_decides

    def _missing_auth_step(self, server_name: str) -> str:
        """What to do now about a start that was skipped for ``missing_auth``. A
        value may have been stored since then."""
        configured = self._load_all_configured_servers()
        server = self._listed(server_name, configured.get(server_name))
        decides = self._project_decides(server, configured.get(server_name))
        ask = self._ask_for_key(server_name, server, decides)
        if server is None or not (decides or has_further_vars(server_name)):
            return ask
        lacks = self._lacking_var(server_name, configured)
        if lacks is not None:
            return lacks[1]
        try:
            config = configured.get(server_name) or manifest_server_to_config(
                server, self._project_root
            )
        except CredentialUnavailableError:
            return ask
        # Such a server is not asked for a main key that is there.
        if (
            any(server.further_vars.values())
            and isinstance(config.config, LocalMcpServerConfig)
            and config.credential_unavailable is None
            and self._main_key_there(server, config)
        ):
            return "Nothing is missing now. Run gateway.refresh."
        return ask

    def _credential_unavailable_reason(
        self,
        env_vars: list[str],
        of: ServerConfig | ResolvedServerConfig | None = None,
    ) -> str | None:
        """The typed reason ``env_vars``' lookup fails with, or ``None``. ``of``: as
        for :meth:`_check_any_api_key_available`."""
        find = main_key_lookup(env_vars, of, self._project_root)
        return credential_unavailable_reason(
            env_vars, root=self._project_root, lookup=find
        )

    def _credential_unavailable_provision_output(
        self, server_name: str, reason: str
    ) -> ProvisionOutput:
        self._record_feedback_event(
            "provision_failure",
            {"server": server_name, "reason": "credential_unavailable"},
        )
        return ProvisionOutput(
            ok=False,
            server=server_name,
            status="failed",
            message=self._credential_unavailable_message(server_name, reason),
            auth_state="credential_unavailable",
            credential_reason=reason,
            next_step=(
                "Make ~/.config/pmcp/pmcp.env a readable regular file, then retry."
                if reason == "store_unreadable"
                else next_step_for(reason)
            ),
        )

    @staticmethod
    def _credential_unavailable_message(server_name: str, reason: str) -> str:
        if reason in (*HELD_NAME_REASONS, PROJECT_CONFIGURED):
            return with_next_step(
                f"Server '{server_name}' was not started: credential_unavailable "
                f"({reason})",
                reason,
            )
        if reason == "store_unreadable":
            detail = (
                "the user credential store (~/.config/pmcp/pmcp.env) exists but "
                "cannot be read"
            )
        elif isinstance(reason, VariableReason):
            detail = f"pmcp cannot resolve the op:// reference in {reason.variable}"
        else:
            detail = "its credential cannot be determined"
        return (
            f"Server '{server_name}' was not started: credential_unavailable "
            f"({reason}) -- {detail}. pmcp does not start it without its "
            "credential or with a fallback value."
        )

    def _credential_unavailable_lifecycle_output(
        self,
        server_name: str,
        reason: str,
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
    ) -> LifecycleServerOutput:
        message = self._credential_unavailable_message(server_name, reason)
        output = self._lifecycle_output(
            ok=False,
            server=server_name,
            action=action,
            prior_status=prior_status,
            message=message,
            errors=[message],
            auth_state="credential_unavailable",
            auth_event="credential_unavailable",
            next_step=(
                "Make ~/.config/pmcp/pmcp.env a readable regular file, then retry."
                if reason == "store_unreadable"
                else next_step_for(reason)
            ),
        )
        output.credential_reason = reason
        return output

    def _auth_env_options(
        self,
        server_name: str,
        env_var: str | None,
        config: ResolvedServerConfig | None = None,
    ) -> list[str]:
        """Return acceptable secret-store keys for a server.

        Includes the server's namespaced storage key (``secret_key``) ahead of
        the runtime ``env_var`` legacy fallback so availability checks stay
        correct after a credential is migrated to the namespaced key. A generic
        ``env_var`` is never one, whoever passes it: it may be another
        service's key.
        """
        options: list[str] = []
        manifest_server = self._listed(server_name, config)
        if env_var in {marking.generic for marking in markings(manifest_server)}:
            env_var = None
        for key in credential_lookup_keys(manifest_server):
            if key not in options:
                options.append(key)
        if env_var and env_var not in options:
            options.append(env_var)
        return options

    def _has_own_key(self, server_name: str) -> bool:
        """Does the server have a key that wins over the store: in its MCP config
        entry, or in the operator's overlay?"""
        configured = self._load_configured_servers().get(server_name)
        server = self._listed(server_name, configured)
        if server is None:
            return False
        if configured is not None and own_key(server, configured) is not None:
            return True
        marked = markings(server)
        if not marked:
            return False
        if configured is None:
            if generic_env_var(server) is None:
                # Its other name is then a variable of its own, which the stored
                # key replaces, as for any server.
                generics = {marking.generic for marking in marked}
                env = {k: v for k, v in server.extra_env.items() if k in generics}
                server = replace(server, extra_env=env)
            return operator_key(server) is not None
        run = configured.config
        lookup = configured.credential_lookup
        # Of the names the catalog's program reads, those no lookup fills.
        own = [
            marking.generic
            for marking in marked
            if lookup is None
            or (
                marking.generic in configured.withheld_env
                and marking.generic not in lookup.fills
            )
        ]
        return isinstance(run, LocalMcpServerConfig) and any(
            is_usable_config_value((run.env or {}).get(name)) for name in own
        )

    @staticmethod
    def _package_key_gap(
        server_config: ServerConfig,
    ) -> tuple[list[str], str | None] | None:
        """The keys that a server which an agent registered still needs, and why
        they cannot be read; ``None`` for any other server. Only what is stored for
        its npm package counts."""
        asked = found_server_keys(server_config)
        if asked is None:
            return None
        try:
            stored = package_key_values(server_config.package or "", asked)
        except CredentialUnavailableError as exc:
            return [], exc.reason
        return [name for name in asked if name not in stored], None

    @staticmethod
    def _package_keys_missing_message(
        server_name: str, package: str, missing: list[str]
    ) -> str:
        commands = "; ".join(
            f"`{store_key_command(package, name)}`" for name in missing
        )
        return (
            f"Server {operator_safe(server_name)} requires authentication. It needs "
            f"keys that are stored for its npm package {operator_safe(package)}: "
            f"{', '.join(missing)}. A key that is stored for another server or "
            "exported does not count. Ask the user to run this in their own "
            f"terminal, it asks for the value: {commands}. Then try again."
        )

    @staticmethod
    def _package_key_next_step(server_name: str, missing: list[str]) -> str:
        return (
            f"gateway.auth_connect(server_name='{server_name}', "
            f"env_var='{missing[0]}') if the user gives you the key. If the server "
            "works without one of its keys, register it again with "
            "gateway.register_discovered_server and only the env_vars it needs."
        )

    def _package_keys_missing_lifecycle_output(
        self,
        server_name: str,
        package: str,
        missing: list[str],
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
    ) -> LifecycleServerOutput:
        message = self._package_keys_missing_message(server_name, package, missing)
        return self._lifecycle_output(
            ok=False,
            server=server_name,
            action=action,
            prior_status=prior_status,
            message=message,
            errors=[message],
            missing_env_vars=missing,
            auth_state="missing_auth",
            auth_event="missing_credential",
            auth_methods=["api_key"],
            next_step=self._package_key_next_step(server_name, missing),
        )

    def _hidden_key_hint(
        self, server_name: str, config: ResolvedServerConfig | None = None
    ) -> str:
        """Said where a server has no key, and a value in pmcp's own environment,
        which is none, hides one that is set below it."""
        server = self._listed(server_name, config)
        for key in credential_lookup_keys(server):
            # Only a remote server's header is ever answered from a tenant's store.
            tenants = None if getattr(server, "url", None) else TenantStoreNames()
            first, *hidden = credential_layers(
                key, root=self._project_root, tenants=tenants
            ) or [""]
            if hidden and first.startswith("environment"):
                return (
                    f". {key} is set in pmcp's own environment (or ~/.env) to a "
                    "value that is no key, which hides the stored one: remove it "
                    "there and restart pmcp"
                )
        return ""

    def _auth_methods_for_server(self, server_name: str) -> list[str]:
        """Return supported auth methods for UX hints."""
        return ["api_key"]

    def _configured_duplicate_missing_credential(
        self, server_name: str, configured: ResolvedServerConfig
    ) -> tuple[ServerConfig, list[str], str | None] | None:
        """Credential gate for a *configured* (.mcp.json) entry that also
        matches a manifest server.

        A `.mcp.json` entry duplicating a manifest server was previously
        never credential-checked at all here — `manifest_server` was always
        `None` for this path, so a genuinely-required server with no
        credential reached `ensure_connected`/`connect_server` unauthenticated
        (Consiliency/pmcp#114 board review finding 1). Returns
        `(manifest_server, auth_env_options, unavailable)` when the credential
        is still required and unavailable, else `None`. ``unavailable`` is the
        typed reason (``store_unreadable``) when the lookup failed rather than
        found nothing, so a caller reports ``credential_unavailable`` and never
        collapses it into ``missing_auth`` (Consiliency/pmcp#489 round 1).
        """
        manifest_server = self._listed(server_name, configured)
        if not manifest_server or not manifest_server.env_var:
            return None

        # The rule startup uses: a remote entry never relaxes, and needs the
        # key only when it is the manifest's server, not one of the same name.
        if not configured_requires_credential(manifest_server, configured):
            return None

        auth_env_options = self._auth_env_options(
            server_name, manifest_server.env_var, configured
        )
        child_names = [*auth_env_options, *child_credential_names(manifest_server)]

        # The store lookups only check process env and the PMCP secret stores
        # BY VARIABLE NAME — they cannot see a concrete credential the user
        # wrote directly into the configured entry's own `env` block (board
        # review finding 2). An empty string or unexpanded `${VAR}`
        # placeholder does NOT satisfy it — same usability rule as a relaxer
        # value. Checked first: the literal is what the child receives, so an
        # unreadable user store must not refuse it (Consiliency/pmcp#489).
        if (
            isinstance(configured.config, LocalMcpServerConfig)
            and configured.config.env
        ):
            for key in child_names:
                if is_usable_config_value(configured.config.env.get(key)):
                    return None

        unavailable = self._credential_unavailable_reason(auth_env_options, configured)
        if unavailable is not None:
            return (manifest_server, auth_env_options, unavailable)
        if self._check_any_api_key_available(auth_env_options, configured):
            return None

        return (manifest_server, auth_env_options, None)

    #: The variables remote headers use, of every load of this config
    #: generation, and which loads failed (:meth:`remote_header_names`).
    #: Rebound, never mutated.
    _header_names: frozenset[str] = frozenset()
    _header_names_failed: frozenset[str] = frozenset()
    #: The catalog's own entries with headers, the configured entries, and the
    #: auto-start lists of this generation, all by name: which catalog entries
    #: are in use (:meth:`_unused_catalog_remotes`). Rebound, never mutated.
    _catalog_remotes: Mapping[str, ServerConfig] = MappingProxyType({})
    _noted_configs: Mapping[str, ResolvedServerConfig] = MappingProxyType({})
    _auto_started: frozenset[str] = frozenset()
    _auto_start_disabled: frozenset[str] = frozenset()

    def begin_config_generation(self) -> None:
        """A startup or ``gateway.refresh`` load begins: what its remote
        servers use in headers is collected anew (:meth:`remote_header_names`).

        A config source that cannot be read in full makes the answer unknown
        until the next generation.
        """
        begin_config_report_cycle()
        self._header_names = frozenset()
        self._catalog_remotes, self._noted_configs = {}, {}
        disabled = load_disabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        enabled = load_enabled_auto_start(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        self._auto_started = frozenset(enabled - disabled)
        self._auto_start_disabled = frozenset(disabled)
        failed, self._header_names_failed = self._header_names_failed, frozenset()
        if not config_sources_usable(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        ):
            self._header_names_failed = failed  # its warning was given
            self.note_load_failed("config")

    def note_load_failed(self, what: Literal["config", "manifest"]) -> None:
        """A load failed: the names are unknown. One warning per failure."""
        if what not in self._header_names_failed:
            self._header_names_failed |= {what}
            logger.warning(
                f"A server {what} could not be loaded in full: the names remote "
                "servers use in headers are not reported, so `pmcp secrets "
                "migrate-op` refuses until a load succeeds"
            )

    def _note_headers(
        self, what: Literal["config", "manifest"], entries: Callable[[], Iterable[Any]]
    ) -> bool:
        """Add the names the entries' headers use. An entry that cannot be
        judged makes the names unknown; it never breaks the caller's load."""
        try:
            found = {
                name
                for entry in entries()
                for name in collect_remote_header_env_vars(
                    getattr(entry, "headers", None)
                )
            }
        except Exception:  # noqa: BLE001 - unknown, never incomplete
            self.note_load_failed(what)
            return False
        self._header_names = self._header_names.union(found)
        return True

    def note_configs(self, configs: Iterable[ResolvedServerConfig]) -> None:
        """Every configured entry a load found, also one its policy skips."""
        configs = list(configs)
        if self._note_headers("config", lambda: [config.config for config in configs]):
            # The first of a name wins, as at startup.
            found = {config.name: config for config in reversed(configs)}
            self._noted_configs = {**self._noted_configs, **found}

    def note_manifest(self, manifest: Manifest) -> None:
        """Every manifest entry a load found: any of them can be published.

        The catalog's own are kept apart. They count only while they are in
        use, which :meth:`remote_header_names` decides."""

        def others() -> list[ServerConfig]:
            shipped = {
                name: server
                for name, server in manifest.servers.items()
                if server.entry_origin == "shipped_manifest"
            }
            self._catalog_remotes = {
                **self._catalog_remotes,
                **{name: s for name, s in shipped.items() if s.headers},
            }
            return [s for n, s in manifest.servers.items() if n not in shipped]

        noted = self._note_headers("manifest", others)
        if not noted or getattr(manifest, "incomplete", False) is True:
            self.note_load_failed("manifest")
        else:
            self._header_names_failed -= {"manifest"}

    def _read_manifest(self) -> Manifest:
        """THE manifest read of these tools: whatever it finds can be published
        (provision, connect, restart, install), so it is noted first."""
        try:
            manifest = _manifest_for(self._project_root)
        except Exception:
            self.note_load_failed("manifest")
            raise
        self.note_manifest(manifest)
        return manifest

    def _read_configs(self) -> list[ResolvedServerConfig]:
        """THE config read of these tools; see :meth:`_read_manifest`."""
        try:
            configs = load_configs(
                project_root=self._project_root,
                custom_config_path=self._custom_config_path,
            )
        except Exception:
            self.note_load_failed("config")
            raise
        self.note_configs(configs)
        return configs

    def remote_header_names(self) -> list[str] | None:
        """The variables remote servers' headers use: names, never values.

        For the ``secret_refs`` report (Consiliency/pmcp#487 plan 3.2.7): a
        reference under such a name would be refused in the header. ``None``
        when a load failed, so the list would be incomplete.

        One set that only grows within a config generation -- filled by every
        config and manifest read, before anything of it is published -- plus
        the manager's live configs (running, lazy, published) and the
        registered servers. A server removed from its config stays listed
        while the manager holds its config: until the gateway restarts.

        A catalog entry nobody uses is not counted, though the manager holds it
        for a first use: a start with a reference in its header is refused.
        """
        if self._header_names_failed:
            return None
        names = set(self._header_names)
        running = {
            **self._client_manager.get_connected_configs(),
            **self._client_manager.get_starting_configs(),
        }
        unused = self._unused_catalog_remotes(running)
        for name, server in self._catalog_remotes.items():
            if name not in unused:
                names.update(collect_remote_header_env_vars(server.headers))
        for live in (
            self._client_manager.published_configs(),
            self._client_manager.lazy_configs(),
            running,
        ):
            for name, config in live.items():
                if name in unused and config.source == "manifest":
                    continue
                names.update(
                    collect_remote_header_env_vars(
                        getattr(config.config, "headers", None)
                    )
                )
        for server in self._discovered_server_configs.values():
            names.update(collect_remote_header_env_vars(server.headers))
        return sorted(names)

    def _unused_catalog_remotes(self, running: Collection[str]) -> set[str]:
        """The catalog's remote entries that neither run nor are in use."""
        legacy = is_legacy_manifest_auto_start_enabled()
        return {
            name
            for name, server in self._catalog_remotes.items()
            if name not in running
            and not manifest_headers_in_use(
                server,
                self._noted_configs.get(name),
                auto_started=self._auto_started,
                provisioned=self._provisioned_registry,
                legacy_auto_start=legacy and name not in self._auto_start_disabled,
            )
        }

    def _auth_connect_reference_refusal(
        self, scope: str, key: str, value: str
    ) -> str | None:
        """Why ``gateway.auth_connect`` must not store this, or ``None``.

        Value-free (Consiliency/pmcp#487 plan 3.1, 3.2.5): a 1Password control
        name (``OP_SERVICE_ACCOUNT_TOKEN``, ...) is never stored; a
        reference-shaped credential is refused -- values written by
        ``auth_connect`` are never a trusted reference source; and a store
        entry that already holds a reference is never overwritten (the
        operator wrote it with ``pmcp secrets set``).
        """
        if is_op_control_name(key):
            return (
                f"Refusing to store {key}: the 1Password service account is "
                "configured by its credential file, never through pmcp's stores."
            )
        if is_reference_shaped(value):
            return (
                f"Refusing to store {key}: gateway.auth_connect does not accept "
                "a secret reference (op://...). An operator writes references "
                "with `pmcp secrets set --scope user`."
            )
        try:
            path = resolve_scope_path(scope, self._project_root)
            existing = read_store_for_update(scope, path).get(key)
        except (OSError, ValueError):
            return None  # the write below reports the store's own refusal
        if existing is not None and is_reference_shaped(existing):
            return (
                f"Refusing to overwrite {key}: the store entry holds a secret "
                "reference the operator wrote. Change it with `pmcp secrets set`."
            )
        return None

    def _write_secret(
        self, scope: str, key: str, value: str, held: StoreLock | None = None
    ) -> Path:
        """Persist a secret in PMCP env storage (``held``: the writer lock)."""
        return set_env_value(scope, key, value, self._project_root, held=held)

    @contextlib.asynccontextmanager
    async def _auth_connect_lock(self, scope: str) -> AsyncIterator[StoreLock | None]:
        """The user store's writer lock, waited for without blocking the loop.

        ``None`` for the project store (``env_store.scope_write_lock``).
        """
        if scope != "user":
            yield None
            return
        path = resolve_scope_path("user")
        async with store_write_lock_async(path) as lock:
            yield lock

    def _normalize_token(self, value: str) -> str:
        """Normalize user query tokens for matching/discovery."""
        return re.sub(r"[^a-z0-9]+", " ", value.lower()).strip()

    async def _load_registry_candidates(self, *search: str) -> RegistryCache:
        """Read the MCP Registry, or its first pages kept in memory.

        Only `search`, the words of a gateway.search_registry call, is sent.
        """
        # The private-registry opt-in has two sources (#139): the env var and
        # the `allowPrivateRegistry` config field. Resolve the config half here,
        # where the config paths are known, rather than reaching for global
        # state inside registry.py.
        private = registry_allow_private_from_config(
            project_root=self._project_root,
            custom_config_path=self._custom_config_path,
        )
        endpoint = effective_registry_endpoint(config_value=private)
        if private_registry_unusable(endpoint, private):
            return RegistryCache(
                "registry-cache.v1", "", "", diagnostics=[REGISTRY_PRIVATE_UNUSABLE]
            )
        # Draft-schema tolerance applies only when actually using a private
        # endpoint, so enabling the flag never changes public-registry results.
        return await fetch_registry_servers(
            endpoint,
            allow_draft_schema=endpoint != DEFAULT_REGISTRY_ENDPOINT,
            search=search,
        )

    async def _read_registry(self, *search: str) -> RegistryCache:
        """The registry's answer, noting which packages each server lists."""
        cache = await self._load_registry_candidates(*search)
        listed: dict[str, list[RegistryPackage]] = {}
        for entry in cache.servers:
            listed.setdefault(entry.name, []).extend(entry.packages)
        self._registry_listed.update(listed)
        return cache

    async def _registry_type_refusal(
        self, package: str, stated: str | None
    ) -> tuple[str | None, str]:
        """Why a package is not to be looked up on npm, or ``None``, and what
        the answer to a registration is to say about its listing.

        What an earlier search showed counts too, for the registry may not
        answer now. A name it does not list is taken as an npm one, as
        `package` is documented to be: pmcp reads only the first pages of the
        registry, and npm packages need not be in it.
        """
        stated = None if stated is None else stated.strip().lower()
        if stated not in (None, "npm"):
            return "registry_type is not npm, and " + _ONLY_NPM, ""
        read = False
        try:
            # The whole list, never a search: the name is not sent.
            read = bool((await self._read_registry()).servers)
        except Exception as exc:  # the packages listed earlier still count
            logger.warning("MCP Registry lookup failed: %s", exception_text(exc))
        found = [
            kinds
            for packages in self._registry_listed.values()
            if (
                kinds := {
                    _OTHER_CASE
                    if (kind := package_registry(listed)) == "npm"
                    and listed.identifier != package
                    else kind
                    for listed in packages
                    if lists_package(listed, package)
                }
            )
        ]
        others = [kinds for kinds in found if "npm" not in kinds]
        if not others:
            return None, "" if found else _UNLISTED_NOTE if read else _UNREAD_NOTE
        name = operator_safe(package)
        kind = min(others[0], key=str)
        if kind == _OTHER_CASE:
            what = _OTHER_CASE_WORDS
            why = (
                "npm can have another package under each. Nothing was registered. "
                "Repeat the call with the name as the MCP Registry writes it."
            )
        else:
            what = (
                "without saying which package registry it is in"
                if kind is None
                else _REGISTRY_LABELS.get(kind, "in a package registry other than npm")
            )
            why = _ONLY_NPM
        if len(others) == len(found):
            return f"the MCP Registry lists {name} {what}, and {why}", ""
        if stated == "npm":
            return None, (
                f"The MCP Registry also lists this name {what}, for another "
                "server; pmcp took the npm package. "
            )
        return (
            f"the MCP Registry lists {name} for more than one server, once as an "
            f"npm package and once {what}. If you chose the npm one, repeat the "
            "call with registry_type='npm'. Nothing was registered."
        ), ""

    async def _registry_matches(
        self, query: str, *, limit: int = 8
    ) -> list[RegistryServerEntry]:
        if not self._normalize_token(query):
            return []
        servers = (await self._read_registry()).servers
        return self._rank_registry(query, servers)[:limit]

    def _rank_registry(
        self,
        query: str,
        servers: list[RegistryServerEntry],
        words: tuple[str, ...] = (),
    ) -> list[RegistryServerEntry]:
        """The servers that match, best first. `words` were searched for in
        names, so they count as part of a longer word too, and once more in
        the server's own part of its name; the rest of the query counts for
        nothing then. Of two equal servers, the one with the word that fewer
        servers have comes first."""
        normalized = self._normalize_token(" ".join(words) or query)
        if not normalized:
            return []
        query_words = set(normalized.split())
        parts = [self._normalize_token(word) for word in words]
        having: Counter[str] = Counter()
        scored: list[tuple[int, list[str], RegistryServerEntry]] = []
        for entry in servers:
            package_text = " ".join(pkg.identifier for pkg in entry.packages)
            remote_text = " ".join(remote.url or "" for remote in entry.remotes)
            haystack = self._normalize_token(
                " ".join(
                    [
                        entry.name,
                        entry.description,
                        package_text,
                        remote_text,
                        " ".join(entry.declared_capabilities),
                    ]
                )
            )
            hay_words = set(haystack.split())
            score = len(query_words & hay_words)
            own_name = self._normalize_token(entry.name.rpartition("/")[2])
            present = [part for part in parts if part in haystack]
            having.update(present)
            score += sum(1 + (part in own_name) for part in present)
            if normalized in haystack:
                score += 3
            if score:
                scored.append((score, present, entry))
        scored.sort(
            key=lambda item: (
                -item[0],
                min((having[part] for part in item[1]), default=0),
                item[2].name,
            )
        )
        return [entry for _, _, entry in scored]

    def _registry_package_off(
        self, package: RegistryPackage | None
    ) -> ServerOff | None:
        """The refusal of the catalog server that a listed npm package belongs to,
        if that server is off and the policy lets the user turn it on."""
        if package is None or package_registry(package) != "npm":
            return None
        entry = ServerConfig("", "", [], {}, "", [], package=package.identifier)
        found = catalog_server_off(entry, self._policy_manager)
        if found is None or not self._policy_manager.is_server_allowed(found[0].name):
            return None
        refusal = self._manifest_refusal(found[0])  # its package can be denied too
        return refusal if isinstance(refusal, ServerOff) else None

    def _registry_candidate_for_entry(
        self, entry: RegistryServerEntry, *, score: float = 0.7
    ) -> CapabilityCandidate | None:
        package = main_package(entry)
        remote = entry.remotes[0] if entry.remotes else None
        if package is None and remote is None:
            return None
        if not self._policy_manager.is_server_allowed(entry.name):
            return None
        env_vars = package.env_vars if package is not None else []
        remote_headers = remote.headers if remote is not None else []
        auth_vars = env_vars or remote_headers
        catalog_entry = self._read_manifest().get_server(entry.name)
        generic_names = {marking.generic for marking in markings(catalog_entry)}
        if generic_names.intersection(auth_vars):
            # The catalog's server of this name: its key has one name.
            auth_vars = [
                (credential_name(catalog_entry) or name)
                if name in generic_names
                else name
                for name in auth_vars
            ]
        env_var = auth_vars[0] if auth_vars else None
        # Include the server's namespaced storage key (when the registry entry
        # name matches a manifest server declaring a secret_key) so a credential
        # stored under the namespaced key reads as available, not "api key needed".
        availability_keys = list(auth_vars)
        for key in self._auth_env_options(entry.name, env_var):
            if key not in availability_keys:
                availability_keys.append(key)
        available = self._check_any_api_key_available(availability_keys)
        if catalog_entry is None and package_registry(package) == "npm" and package:
            # Registered, it gets only what is stored for its package.
            try:
                stored = package_key_values(package.identifier, env_vars)
            except CredentialUnavailableError:
                stored = {}
            available = bool(env_vars) and set(env_vars) <= set(stored)
        off = self._registry_package_off(package)
        return CapabilityCandidate(
            name=entry.name,
            candidate_type="server",
            relevance_score=score,
            needs_user_approval=off is not None,
            approve_command=off and off.approve_command,
            reasoning=entry.description or "MCP Registry candidate",
            requires_api_key=bool(auth_vars),
            api_key_available=available,
            env_var=env_var,
            is_running=False,
            source="registry",
            transport=(
                remote.transport
                if remote is not None
                else package.transport
                if package is not None
                else None
            ),
            url=(
                remote.url
                if remote is not None
                else package.url
                if package is not None
                else None
            ),
            remote_headers=remote_headers,
            package=package.identifier if package is not None else None,
            registry_type=package_registry(package),
            server_card_url=entry.server_card_url,
            protected_resource_metadata_url=entry.protected_resource_metadata_url,
            authorization_server_metadata_url=entry.authorization_server_metadata_url,
            declared_scopes=entry.declared_scopes,
            declared_capabilities=entry.declared_capabilities,
        )

    async def _registry_candidates_for_query(
        self, query: str, *, limit: int = 5
    ) -> list[CapabilityCandidate]:
        candidates: list[CapabilityCandidate] = []
        for entry in await self._registry_matches(query, limit=limit):
            candidate = self._registry_candidate_for_entry(entry)
            if candidate is not None:
                candidates.append(candidate)
        return candidates

    def _load_configured_servers(self) -> dict[str, ResolvedServerConfig]:
        """Load user/project-configured servers that are allowed by policy."""
        configs = self._read_configs()
        configs = filter_self_references(configs)

        configured: dict[str, ResolvedServerConfig] = {}
        for config in configs:
            if self._policy_manager.is_server_allowed(config.name):
                configured[config.name] = config
        return configured

    def _load_all_configured_servers(self) -> dict[str, ResolvedServerConfig]:
        """Load user/project-configured servers before policy filtering."""
        configs = self._read_configs()
        configs = filter_self_references(configs)
        return {config.name: config for config in configs}

    def _status_value(self, server_name: str) -> str:
        """Return a public status string for a server, or unknown."""
        status = self._client_manager.get_server_status(server_name)
        if status is None:
            return "unknown"
        return str(status.status.value)

    def _protocol_version(self, server_name: str | None) -> str | None:
        if server_name is None:
            return None
        status = self._client_manager.get_server_status(server_name)
        protocol_version = getattr(status, "protocol_version", None) if status else None
        return protocol_version if isinstance(protocol_version, str) else None

    def _lifecycle_output(
        self,
        *,
        ok: bool,
        server: str,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
        message: str,
        cancelled_request_count: int = 0,
        active_task_count: int = 0,
        cancelled_task_count: int = 0,
        skipped_task_count: int = 0,
        errors: list[str] | None = None,
        missing_env_vars: list[str] | None = None,
        auth_state: str = "none",
        auth_event: AuthEventKind | None = None,
        next_step: str | None = None,
        auth_methods: list[str] | None = None,
        auth_metadata: Any | None = None,
        auth_challenge: Any | None = None,
        url_elicitations: list[Any] | None = None,
    ) -> LifecycleServerOutput:
        if not _GATING_TOOL_CALL.get():
            self._audit(
                method=f"gateway.{action}_server",
                action=action,
                outcome="success" if ok else "refused",
                started_at=time.monotonic(),
                server_name=server,
                protocol_version=self._protocol_version(server),
                auth_state=auth_state,
                auth_event=auth_event,
                error="; ".join(errors) if errors else None,
            )
        approve_command = getattr(message, "approve_command", None)
        return LifecycleServerOutput(
            refusal_reason=ServerOff.refusal_reason if approve_command else None,
            approve_command=approve_command,
            ok=ok,
            server=server,
            action=action,
            prior_status=prior_status,
            new_status=self._status_value(server),
            cancelled_request_count=cancelled_request_count,
            active_task_count=active_task_count,
            cancelled_task_count=cancelled_task_count,
            skipped_task_count=skipped_task_count,
            message=message,
            errors=errors,
            missing_env_vars=missing_env_vars or [],
            auth_state=cast(Any, auth_state),
            next_step=next_step,
            auth_methods=auth_methods,
            auth_metadata=auth_metadata,
            auth_challenge=auth_challenge,
            url_elicitations=url_elicitations,
        )

    def _unavailable_remote_header_reason(
        self,
        config: ResolvedServerConfig,
    ) -> str | None:
        """The typed reason a remote header variable's lookup failed with, or ``None``."""
        if not isinstance(config.config, RemoteMcpServerConfig):
            return None
        resolution = resolve_remote_headers(
            config.config.headers,
            build_remote_header_env_lookup(self._project_root),
        )
        if not resolution.unavailable_env_vars:
            return None
        return resolution.unavailable_env_vars[
            sorted(resolution.unavailable_env_vars)[0]
        ]

    def _missing_remote_header_env_vars(
        self,
        config: ResolvedServerConfig,
    ) -> list[str]:
        if not isinstance(config.config, RemoteMcpServerConfig):
            return []
        resolution = resolve_remote_headers(
            config.config.headers,
            build_remote_header_env_lookup(self._project_root),
        )
        return resolution.missing_env_vars

    def _remote_header_missing_lifecycle_output(
        self,
        config: ResolvedServerConfig,
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
        missing_env_vars: list[str],
    ) -> LifecycleServerOutput:
        env_names = ", ".join(missing_env_vars)
        return self._lifecycle_output(
            ok=False,
            server=config.name,
            action=action,
            prior_status=prior_status,
            message=(
                f"Server '{config.name}' requires remote header authentication. "
                f"Set missing environment variable(s): {env_names}"
            ),
            errors=[
                f"Missing remote header environment variable(s) for '{config.name}': {env_names}"
            ],
            missing_env_vars=missing_env_vars,
            auth_state="missing_auth",
            auth_event="missing_credential",
            auth_methods=self._auth_methods_for_server(config.name),
            next_step=f"gateway.auth_connect(server_name='{config.name}')",
        )

    def _resolve_lifecycle_config(
        self,
        server_name: str,
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
    ) -> tuple[ResolvedServerConfig | None, LifecycleServerOutput | None]:
        """Resolve a lifecycle target or return a structured failure output."""
        config, failure, _lookup = self._resolve_lifecycle_target(
            server_name, action=action, prior_status=prior_status
        )
        return (config, failure)

    def _resolve_lifecycle_target(
        self,
        server_name: str,
        *,
        action: Literal["connect", "disconnect", "restart"],
        prior_status: str,
    ) -> tuple[
        ResolvedServerConfig | None,
        LifecycleServerOutput | None,
        _LifecycleLookup | None,
    ]:
        """`_resolve_lifecycle_config`, plus WHICH lookup matched.

        The lookup is returned rather than read back off the config because
        the config cannot say: `manifest_server_to_config` stamps a discovered
        config ``source="manifest"`` too, and every other field on a discovered
        config was composed from agent input. ``None`` when nothing matched.
        """
        if _reserved_name(server_name):
            # A name reserved for first-party Skills (S0 switch on) is never
            # looked up, policy-checked, started or stopped as a peer.
            return (
                None,
                self._lifecycle_output(
                    ok=False,
                    server=server_name,
                    action=action,
                    prior_status=prior_status,
                    message=RESERVED_NAME_REFUSAL,
                    errors=[RESERVED_NAME_REFUSAL],
                    auth_state="policy_denied",
                ),
                None,
            )
        configured_servers = self._load_all_configured_servers()
        if server_name in configured_servers:
            if not self._policy_manager.is_server_allowed(server_name):
                return (
                    None,
                    self._lifecycle_output(
                        ok=False,
                        server=server_name,
                        action=action,
                        prior_status=prior_status,
                        message=f"Server '{server_name}' is blocked by policy.",
                        errors=[f"Server '{server_name}' is blocked by policy."],
                        auth_state="policy_denied",
                    ),
                    "configured",
                )
            configured = configured_servers[server_name]
            if action == "disconnect":
                # Disconnect spawns nothing and needs no credential: refusing
                # it for a missing or unreadable one would strand a running
                # server (Consiliency/pmcp#489 round 1, GROK-B1).
                return (configured, None, "configured")
            if configured.credential_unavailable is not None:
                return (
                    None,
                    self._credential_unavailable_lifecycle_output(
                        server_name,
                        configured.credential_unavailable,
                        action=action,
                        prior_status=prior_status,
                    ),
                    "configured",
                )
            unavailable = self._unavailable_remote_header_reason(configured)
            if unavailable is not None:
                return (
                    None,
                    self._credential_unavailable_lifecycle_output(
                        server_name,
                        unavailable,
                        action=action,
                        prior_status=prior_status,
                    ),
                    "configured",
                )
            missing_env_vars = self._missing_remote_header_env_vars(configured)
            if missing_env_vars:
                return (
                    None,
                    self._remote_header_missing_lifecycle_output(
                        configured,
                        action=action,
                        prior_status=prior_status,
                        missing_env_vars=missing_env_vars,
                    ),
                    "configured",
                )
            # Same class of bug as the provision() and startup-resolution
            # fixes (Consiliency/pmcp#114 board review finding 1): a
            # configured duplicate of a manifest server was never
            # credential-gated here at all.
            credential_gap = self._configured_duplicate_missing_credential(
                server_name, configured
            )
            if credential_gap:
                manifest_server, auth_env_options, gap_unavailable = credential_gap
                if gap_unavailable is not None:
                    return (
                        None,
                        self._credential_unavailable_lifecycle_output(
                            server_name,
                            gap_unavailable,
                            action=action,
                            prior_status=prior_status,
                        ),
                        "configured",
                    )
                env_names = ", ".join(auth_env_options)
                return (
                    None,
                    self._lifecycle_output(
                        ok=False,
                        server=server_name,
                        action=action,
                        prior_status=prior_status,
                        message=(
                            f"Server '{server_name}' requires authentication. "
                            f"Set one of: {env_names}"
                            f"{self._hidden_key_hint(server_name, configured)}"
                        ),
                        errors=[
                            f"Missing authentication environment variable for '{server_name}': {env_names}"
                        ],
                        missing_env_vars=auth_env_options,
                        auth_state="missing_auth",
                        auth_event="missing_credential",
                        auth_methods=self._auth_methods_for_server(server_name),
                        auth_metadata=self._auth_metadata_for_server(manifest_server),
                        next_step=self._ask_for_key(
                            server_name,
                            manifest_server,
                            configured.project_decides,
                        ),
                    ),
                    "configured",
                )
            further = self._missing_vars_output(
                configured, action=action, prior_status=prior_status
            )
            return (None if further else configured, further, "configured")

        manifest = self._read_manifest()
        server_config = manifest.get_server(server_name)
        # As in `provision`: the gate's source is which lookup matched.
        source: ProvisionSource = "manifest"
        identity: PackageIdentity | None = None
        if server_config is None:
            server_config = self._discovered_server_configs.get(server_name)
            source = "discovered"
            identity = self._discovered_server_identities.get(server_name)

        if server_config is not None:
            if not self._policy_manager.is_server_allowed(server_name):
                return (
                    None,
                    self._lifecycle_output(
                        ok=False,
                        server=server_name,
                        action=action,
                        prior_status=prior_status,
                        message=f"Server '{server_name}' is blocked by policy.",
                        errors=[f"Server '{server_name}' is blocked by policy."],
                        auth_state="policy_denied",
                    ),
                    source,
                )

            # Package identity gate (IF-0-PKGID-1), the second door to it.
            # connect and restart spawn the config's argv, and update_server
            # resolves here before its probe spawns `npx <pkg>`, so without this
            # a registered-but-unapproved package runs with no `provision` call
            # at all. Before the credential check, so a refused package never
            # prompts for auth. Both lookups: a manifest hit is exempt by rule 2
            # and can be refused only by rule 1, a packages.denylist naming one
            # of its packages -- nothing else about manifest lifecycle changes.
            # Not for disconnect: it spawns nothing, and refusing it would strand
            # a server that is running.
            if action != "disconnect":
                decision = evaluate_provision(
                    server_config,
                    identity,
                    source=source,
                    policy=self._policy_manager,
                )
                if not decision.allowed:
                    message, refusal_auth_state = self._note_refusal(
                        action, server_name, decision
                    )
                    logger.warning(message)
                    return (
                        None,
                        self._lifecycle_output(
                            ok=False,
                            server=server_name,
                            action=action,
                            prior_status=prior_status,
                            message=message,
                            errors=[message],
                            auth_state=refusal_auth_state,
                        ),
                        source,
                    )

            gap = self._package_key_gap(server_config)
            if gap is not None:
                missing, unavailable = gap
                if action != "disconnect" and unavailable is not None:
                    return (
                        None,
                        self._credential_unavailable_lifecycle_output(
                            server_name,
                            unavailable,
                            action=action,
                            prior_status=prior_status,
                        ),
                        source,
                    )
                if action != "disconnect" and missing:
                    return (
                        None,
                        self._package_keys_missing_lifecycle_output(
                            server_name,
                            server_config.package or "",
                            missing,
                            action=action,
                            prior_status=prior_status,
                        ),
                        source,
                    )
            elif requires_credential(server_config) and server_config.env_var:
                auth_env_options = self._auth_env_options(
                    server_name, server_config.env_var
                )
                unavailable = url_failure(
                    server_config.url
                ) or self._credential_unavailable_reason(
                    auth_env_options, server_config
                )
                if unavailable is not None:
                    if action != "disconnect":
                        return (
                            None,
                            self._credential_unavailable_lifecycle_output(
                                server_name,
                                unavailable,
                                action=action,
                                prior_status=prior_status,
                            ),
                            source,
                        )
                elif action != "disconnect" and not self._check_any_api_key_available(
                    auth_env_options, server_config
                ):
                    # Disconnect is exempt, as it is from the typed failure
                    # above (Consiliency/pmcp#489 round 1, GROK-B1).
                    env_names = ", ".join(auth_env_options)
                    return (
                        None,
                        self._lifecycle_output(
                            ok=False,
                            server=server_name,
                            action=action,
                            prior_status=prior_status,
                            message=(
                                f"Server '{server_name}' requires authentication. "
                                f"Set one of: {env_names}"
                                f"{self._hidden_key_hint(server_name)}"
                            ),
                            errors=[
                                f"Missing authentication environment variable for '{server_name}': {env_names}"
                            ],
                            missing_env_vars=auth_env_options,
                            auth_state="missing_auth",
                            auth_event="missing_credential",
                            auth_methods=self._auth_methods_for_server(server_name),
                            auth_metadata=self._auth_metadata_for_server(server_config),
                            next_step=self._ask_for_key(
                                server_name,
                                server_config,
                                project_decides(server_config),
                            ),
                        ),
                        source,
                    )

            try:
                resolved = manifest_server_to_config(server_config, self._project_root)
            except CredentialUnavailableError as exc:
                if action != "disconnect":
                    return (
                        None,
                        self._credential_unavailable_lifecycle_output(
                            server_name,
                            exc.reason,
                            action=action,
                            prior_status=prior_status,
                        ),
                        source,
                    )
                # Disconnect spawns nothing: a config without the credential
                # names the server well enough to stop it.
                resolved = ResolvedServerConfig(
                    name=server_name,
                    source="manifest",
                    config=LocalMcpServerConfig(
                        command=server_config.command, args=server_config.args
                    ),
                )
            if resolved.credential_unavailable is not None and action != "disconnect":
                # A host reason stored at load (#499 r2): looked up again now.
                current = static_failure(resolved)
                if current is not None:
                    return (
                        None,
                        self._credential_unavailable_lifecycle_output(
                            server_name,
                            current,
                            action=action,
                            prior_status=prior_status,
                        ),
                        source,
                    )
                resolved.credential_unavailable = None
            unavailable = self._unavailable_remote_header_reason(resolved)
            if unavailable is not None and action != "disconnect":
                return (
                    None,
                    self._credential_unavailable_lifecycle_output(
                        server_name,
                        unavailable,
                        action=action,
                        prior_status=prior_status,
                    ),
                    source,
                )
            missing_env_vars = self._missing_remote_header_env_vars(resolved)
            if missing_env_vars and action != "disconnect":
                return (
                    None,
                    self._remote_header_missing_lifecycle_output(
                        resolved,
                        action=action,
                        prior_status=prior_status,
                        missing_env_vars=missing_env_vars,
                    ),
                    source,
                )

            further = self._missing_vars_output(
                resolved, action=action, prior_status=prior_status
            )
            return (None if further else resolved, further, source)

        if action == "disconnect" and self._client_manager.get_server_status(
            server_name
        ):
            return (
                ResolvedServerConfig(
                    name=server_name,
                    source="custom",
                    config=LocalMcpServerConfig(command=""),
                ),
                None,
                "running",
            )

        return (
            None,
            self._lifecycle_output(
                ok=False,
                server=server_name,
                action=action,
                prior_status=prior_status,
                message=f"Server '{server_name}' is not known to PMCP.",
                errors=[f"Unknown server: {server_name}"],
            ),
            None,
        )

    def _missing_key_next_step(
        self, config: ResolvedServerConfig, entry: ServerConfig | None
    ) -> str:
        """Store the key, or declare that it is not needed.

        A ``servers:`` entry of an overlay replaces the whole manifest entry,
        so what it must hold depends on who supplies the command: an entry in
        an MCP config usually has its own.
        """
        name = config.name
        next_step = self._ask_for_key(name, entry, config.project_decides)
        if config.credential_lookup is None or entry is None:
            return next_step
        if entry.api_key_optional_when and not entry.url:
            variable = entry.api_key_optional_when[0]
            declaration = f"`server_env: {{{name}: {{{variable}: <value>}}}}`"
        elif config.source != "manifest":
            declaration = (
                f"`servers: {{{name}: {{requires_api_key: false}}}}` (with command "
                "and args too if your MCP config entry has no command)"
            )
        else:
            declaration = (
                f"a `servers:` entry for {name} with `requires_api_key: false` and "
                f"the server's {'url' if entry.url else 'command and args'}"
            )
        return (
            f"{next_step}. If the server works without the key, declare that in "
            f"~/.pmcp/manifest.yaml: {declaration}. Then run gateway.refresh."
        )

    def _keywords_for_config_server(self, config: ResolvedServerConfig) -> list[str]:
        """Build lightweight keywords for a configured server entry."""
        keywords: list[str] = [config.name, "mcp", "server"]
        name_words = config.name.replace("-", " ").replace("_", " ").split()
        keywords.extend(name_words)
        if name_words:
            keywords.append(" ".join(name_words))
        if " ".join(name_words).lower() == "tenant code mode":
            keywords.extend(
                [
                    "code execution",
                    "sandbox execution",
                    "mobile code mode",
                    "task runs",
                    "logs",
                    "artifacts",
                    "hosted sandbox",
                ]
            )
        if isinstance(config.config, LocalMcpServerConfig):
            if config.config.command:
                keywords.append(config.config.command)
            keywords.extend(config.config.args)
        elif isinstance(config.config, RemoteMcpServerConfig):
            keywords.extend(["remote", "sse", "http", "api"])
            keywords.append(config.config.url)

        # Deduplicate while preserving order
        deduped: list[str] = []
        seen: set[str] = set()
        for keyword in keywords:
            keyword_str = str(keyword).strip().lower()
            if keyword_str and keyword_str not in seen:
                seen.add(keyword_str)
                deduped.append(keyword_str)
        return deduped

    def _build_manifest_with_config_servers(
        self,
        manifest: Manifest,
        configured_servers: dict[str, ResolvedServerConfig],
    ) -> Manifest:
        """Create a manifest view that includes config-only server entries."""
        merged_servers = dict(manifest.servers)

        for name, config in configured_servers.items():
            if name in merged_servers:
                continue

            command = ""
            args: list[str] = []
            description = f"User-configured MCP server '{name}'"

            if isinstance(config.config, LocalMcpServerConfig):
                command = config.config.command
                args = list(config.config.args)
                if command:
                    description += f" (local command: {command})"
            elif isinstance(config.config, RemoteMcpServerConfig):
                description += f" (remote URL: {config.config.url})"

            merged_servers[name] = ServerConfig(
                name=name,
                description=description,
                keywords=self._keywords_for_config_server(config),
                install={},
                command=command,
                args=args,
                requires_api_key=False,
                transport=config.config.type
                if isinstance(config.config, RemoteMcpServerConfig)
                else "local",
                url=config.config.url
                if isinstance(config.config, RemoteMcpServerConfig)
                else None,
                headers=config.config.headers
                if isinstance(config.config, RemoteMcpServerConfig)
                else None,
            )

        return Manifest(
            version=manifest.version,
            cli_alternatives=dict(manifest.cli_alternatives),
            servers=merged_servers,
            discovery_queue_path=manifest.discovery_queue_path,
            base_keyword_weights=manifest.base_keyword_weights,
            base_category_keywords=manifest.base_category_keywords,
            overlay_cli_names=manifest.overlay_cli_names,
        )

    @staticmethod
    def _held_entry(
        server_name: str, configured_servers: Mapping[str, ResolvedServerConfig]
    ) -> str | None:
        """Why the configured entry of this name starts nothing, whatever keys
        there are (``HELD_NAME_REASONS``), else ``None``."""
        configured = configured_servers.get(server_name)
        reason = configured.credential_unavailable if configured else None
        return reason if reason in HELD_NAME_REASONS else None

    def _get_server_env_metadata(
        self,
        server_name: str,
        manifest: Manifest,
        configured_servers: dict[str, ResolvedServerConfig],
    ) -> tuple[bool, str | None, str | None]:
        """Get API-key metadata for a server candidate.

        The first element is the *effective* requirement
        (``requires_credential``), not the raw declared ``requires_api_key`` —
        a relaxed server reports no key required here even though it still
        carries ``env_var``/``env_instructions`` unchanged, so
        ``gateway.auth_connect`` still works for an operator who later wants a
        real key (IF-0-P5-3).

        A server name present in *configured_servers* is a configured
        duplicate: the child env it will actually receive is that entry's
        ``config.env``, not the manifest's bare ``extra_env`` — passed as
        ``child_env`` so an override (e.g. an empty or placeholder value in
        ``.mcp.json``) is judged correctly instead of always reading the
        manifest default (Consiliency/pmcp#114 board review finding 1). A
        configured duplicate that is itself REMOTE never relaxes, and needs the
        manifest's key only when it is the manifest's server
        (``configured_requires_credential``). For an entry that is only held no
        key is asked: none would start it.
        """
        if self._held_entry(server_name, configured_servers) is not None:
            return (False, None, None)
        configured = configured_servers.get(server_name)
        manifest_server = listed_for(manifest.get_server(server_name), configured)
        if manifest_server:
            requires_api_key = (
                requires_credential(manifest_server)
                if configured is None
                else configured_requires_credential(manifest_server, configured)
            )
            return (
                requires_api_key,
                credential_name(manifest_server),
                self._key_instructions(
                    manifest_server.env_instructions,
                    self._project_decides(manifest_server, configured),
                ),
            )

        # No explicit API key metadata for plain .mcp.json entries.
        return (False, None, None)

    def _get_server_config_for_update(self, server_name: str) -> ServerConfig | None:
        """Resolve server config from manifest or discovered candidates."""
        manifest = self._read_manifest()
        server_config = manifest.get_server(server_name)
        if server_config:
            return server_config
        return self._discovered_server_configs.get(server_name)

    async def _run_update_probe_command(
        self,
        command: list[str],
        env: dict[str, str] | None = None,
        cwd: str | None = None,
        only_for_npx: Mapping[str, str] | None = None,
    ) -> tuple[bool, str]:
        """Run an update probe command and return (ok, output).

        ``env`` should be sanitized (this probe runs the downstream server's own
        package code, e.g. ``npx <pkg> --help``, so it must not inherit other
        servers' credentials from the gateway's environment). ``only_for_npx``: what
        ``env`` lacks and npx may have (``config.loader.only_for_npx``).
        """
        # start_new_session makes the child a process-group leader, so a probe
        # that hangs can be reaped as a TREE. Without it the timeout below
        # abandoned the child: `wait_for` cancels the `communicate()` await but
        # never signals the process, so a probe like `npx <pkg> --help` against a
        # package that ignores the flag and runs as a server left its whole
        # process tree alive -- including grandchildren such as the Chrome that
        # @playwright/mcp launches, which then holds the profile SingletonLock
        # and breaks the next launch.
        #
        # The probe fetches and runs a package by construction (npx/uvx
        # `--help`, cargo install, docker pull), so it is an install spawn
        # (EC-PKGID-4): log the rendered, secret-safe argv at WARNING first, so
        # a spawn that raises still leaves the record.
        logger.warning(f"Running update probe: {_render_install_argv(command)}")
        probe_env = child_process_env(base=env)
        cwd = npx_directory(command, cwd, probe_env, only_for_npx)
        process = await spawn_owned(
            lambda: asyncio.create_subprocess_exec(
                *command,
                # stdin closed: an HTTP gateway's stdin may be the operator's
                # terminal (Consiliency/pmcp#388 round 5).
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=probe_env,
                cwd=cwd,
                **detached(),
            )
        )
        # The spawn contract: `start_new_session=True` makes the probe a group
        # leader, so its pgid IS its pid -- not looked up, since a probe that
        # exits at once may already be reaped (Consiliency/pmcp#324, codex
        # rounds 5 and 6). A grandchild can outlive it.
        group_pgid = _spawned_group_pgid(process)
        try:
            stdout, stderr = await bounded_wait(process.communicate(), timeout=60.0)
        except TimeoutError as exc:
            await _terminate_process_tree(
                process, "update-probe", group_pgid=group_pgid
            )
            # `bounded_wait` raises without a message: give it one.
            raise TimeoutError("update probe timed out after 60 seconds") from exc
        finally:
            # Every exit -- a cancellation (re-raised unchanged: it is not a
            # timeout), an error, success: the probe and whatever it left
            # running are killed before anything propagates. Synchronously:
            # an await here could itself be cancelled (loop shutdown) and skip
            # the kill (Consiliency/pmcp#324; round 8, codex F003). After the
            # timeout path above it is a probe of an empty group.
            _kill_process_tree_now(process, group_pgid=group_pgid)
        output = (
            stdout.decode("utf-8", errors="replace")
            + "\n"
            + stderr.decode("utf-8", errors="replace")
        ).strip()
        return (process.returncode == 0, output)

    def _telemetry_enabled(self) -> bool:
        """Whether feedback telemetry workflow is enabled."""
        if self._guidance_config is None:
            return True
        return self._guidance_config.enable_telemetry

    def _feedback_hint(self) -> str | None:
        """Guidance for agentic frameworks on feedback submission flow.

        Only for a technical failure. An answer that refuses the call and says
        what the caller or the user has to do -- the server is off, the policy
        denies it, a key or a sign-in is missing, the name is unknown -- leaves
        ``feedback_hint`` out.
        """
        if not self._telemetry_enabled():
            return None
        return (
            "Technical failure detected. If your framework supports ask-user/question tools, "
            "ask consent before submission. Then call gateway.submit_feedback with the exact "
            "title/description payload you will send and show it verbatim to the user first. "
            "It returns the payload and a browser URL; confirm_submission=true is the "
            "user's consent and is not what lets pmcp post, which an operator enables "
            "with `pmcp guidance --feedback-submission on` plus an exported "
            "PMCP_FEEDBACK_TOKEN. "
            "Warning: submission may use model tokens and sends technical data to GitHub. "
            "Do not include personal data, credentials, or secrets."
        )

    def _record_feedback_event(self, event_type: str, details: dict[str, Any]) -> None:
        """Record compact event history for feedback telemetry context."""

        def sanitize_value(value: Any) -> Any:
            if isinstance(value, str):
                return sanitize_auth_diagnostic(value)
            if isinstance(value, dict):
                return {str(k): sanitize_value(v) for k, v in value.items()}
            if isinstance(value, list):
                return [sanitize_value(v) for v in value]
            return value

        event = {
            "ts": int(time.time()),
            "event_type": event_type,
            "details": sanitize_value(details),
        }
        self._feedback_events.append(event)
        if len(self._feedback_events) > 12:
            self._feedback_events = self._feedback_events[-12:]

    def _truncate_token_text(
        self, text: str, token_limit: int = FEEDBACK_TOKEN_LIMIT
    ) -> str:
        """Approximate token truncation using whitespace-delimited tokens."""
        tokens = text.split()
        if len(tokens) <= token_limit:
            return text
        return " ".join(tokens[:token_limit])

    def _scrub_sensitive_text(self, text: str) -> str:
        """Remove obvious secrets and personal identifiers from feedback text."""
        # Resolved secrets exactly, first (Consiliency/pmcp#487 plan 3.7).
        scrubbed = self._policy_manager.redact_secrets(redact_registered(text))
        # Starts only where a local part can start: without the lookbehind
        # every position of a long run of local-part characters is tried, each
        # to the run's end -- quadratic in a caller's text (round 1 codex
        # F001's audit: ~1000 s at 1 MiB). It matches the same spans.
        return re.sub(
            r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
            "[REDACTED_EMAIL]",
            scrubbed,
        )

    def _build_feedback_issue(
        self,
        parsed: SubmitFeedbackInput,
        issue_repo: str,
    ) -> tuple[str, str]:
        """Build issue title/body with telemetry template."""
        safe_description = self._truncate_token_text(
            self._scrub_sensitive_text(parsed.description)
        )
        events_json = json.dumps(
            {
                "feedback_events": self._feedback_events[-6:],
                "audit_events": [
                    event.model_dump(mode="json", exclude_none=True)
                    for event in list(self._audit_events)[-6:]
                ],
            },
            indent=2,
        )
        # All caller-supplied fields land in a potentially public GitHub issue,
        # so scrub each the same way as the description — not just description.
        subordinate = (
            self._scrub_sensitive_text(parsed.subordinate_server)
            if parsed.subordinate_server
            else "unknown"
        )
        failed_call = (
            self._scrub_sensitive_text(parsed.failed_tool_call)
            if parsed.failed_tool_call
            else "unknown"
        )

        title_prefix = (
            "[Feedback][Bug]" if parsed.issue_type == "bug" else "[Feedback][Feature]"
        )
        issue_title = (
            f"{title_prefix} {self._scrub_sensitive_text(parsed.title.strip())}"
        )
        issue_title = issue_title[:160]

        body = (
            "## Privacy Notice\n"
            "- Technical data only. No personal data should be included.\n"
            "- Data is submitted to GitHub and may be publicly visible depending on repository settings.\n"
            "- Payload is limited to approximately 4000 tokens.\n\n"
            "## User Report\n"
            f"{safe_description}\n\n"
            "## Telemetry\n"
            f"- pmcp_version: {PMCP_VERSION}\n"
            # Not `platform.platform()`: it unpacks `uname()`, whose
            # `processor` runs `uname -p` -- a child with pmcp's stdin, not
            # detached (Consiliency/pmcp#388 round 10, the spawn audit).
            f"- platform: {platform.system()}-{platform.release()}-{platform.machine()}\n"
            f"- python_version: {platform.python_version()}\n"
            f"- subordinate_server: {subordinate}\n"
            f"- failed_tool_call: {failed_call}\n"
            f"- target_repository: {issue_repo}\n\n"
            "## Recent PMCP Events\n"
            "```json\n"
            f"{events_json}\n"
            "```\n"
        )
        return issue_title, body

    def _use_cli_resolution(self, hint: Any) -> CapabilityResolution:
        """The `use_cli` resolution for one CLI hint (shared by both CLI tiers)."""
        return CapabilityResolution(
            status="use_cli",
            message=(
                f"Use Bash/direct CLI with '{hint.name}'. PMCP is recommending "
                "the native command here; it is not executing the command or "
                "provisioning an MCP server for this path."
            ),
            cli=CLIResolution(
                name=hint.name,
                path=hint.path,
                description=hint.description,
                available=hint.available,
                check_command=hint.check_command,
                help_command=hint.help_command,
                examples=hint.examples,
                prefer_mcp_for=hint.prefer_mcp_for,
                reason=hint.reason,
            ),
            recommendation=(
                f"Run '{hint.name}' directly via Bash/direct CLI. "
                "Use gateway.request_capability again only if you need an MCP server."
            ),
        )

    async def request_capability(
        self, input_data: dict[str, Any]
    ) -> CapabilityResolution:
        """gateway.request_capability - Request a capability by natural language.

        Returns ranked candidates for Claude Code to choose from.
        Use gateway.provision to actually install/start the chosen server.
        """
        parsed = CapabilityRequestInput.model_validate(input_data)
        self._record_feedback_event("capability_request", {"query": parsed.query})

        # Load manifest
        manifest = self._read_manifest()
        configured_servers = self._load_configured_servers()

        merged_manifest = self._build_manifest_with_config_servers(
            manifest, configured_servers
        )

        # Get detected CLIs (from input, cached probe metadata, or a bounded probe).
        detected_clis, detected_cli_infos = await self._resolve_cli_availability(
            manifest,
            explicit_available_clis=parsed.available_clis,
        )
        cli_hint_matches = rank_cli_hints(
            parsed.query,
            manifest,
            available_clis=detected_clis,
            detected_cli_infos=detected_cli_infos,
        )
        if cli_hint_matches:
            logger.debug(
                "Matched CLI hints for future response plumbing: %s",
                ", ".join(
                    _cli_label(match.hint.name) for match in cli_hint_matches[:3]
                ),
            )
        # Shipped and overlay CLIs are separate tiers (Consiliency/pmcp#342):
        # `REQUEST_CAPABILITY_TIERS` puts the overlay one last.
        shipped_cli_match = next(
            (
                match
                for match in cli_hint_matches
                if match.hint.available
                and match.hint.name not in manifest.overlay_cli_names
            ),
            None,
        )
        overlay_cli_match = next(
            (
                match
                for match in cli_hint_matches
                if match.hint.available
                and match.hint.name in manifest.overlay_cli_names
            ),
            None,
        )
        request = _CapabilityRequest(
            parsed=parsed,
            manifest=manifest,
            merged_manifest=merged_manifest,
            configured_servers=configured_servers,
            shipped_cli_match=shipped_cli_match,
            overlay_cli_match=overlay_cli_match,
            running_servers=[
                s.name
                for s in self._client_manager.get_all_server_statuses()
                if s.status.value == "online"
            ],
            # Detect unknown named services (Fix C, issue #56): a PascalCase
            # word (not the first word of the sentence) that is NOT a known
            # server name skips the category tier and goes to the registry.
            unknown_service=_names_an_unknown_service(
                parsed.query, merged_manifest.servers
            ),
        )
        for tier in REQUEST_CAPABILITY_TIERS:
            answer = await getattr(self, f"_capability_tier_{tier}")(request)
            if answer is not None:
                return cast(CapabilityResolution, answer)

        # --- Tier 3: no match ---
        logger.info(f"Unmatched capability request: {parsed.query}")
        self._record_feedback_event(
            "capability_unmatched", {"query": parsed.query, "path": "no_match"}
        )
        return CapabilityResolution(
            status="not_available",
            message=f"No matching capability found for: {parsed.query}",
            logged_for_discovery=True,
            search_guidance=(
                "Call gateway.search_registry with a few key words that the name of "
                "such a server can contain, not the whole request, to search the "
                "MCP Registry for external servers; the words are sent there. "
                "Then call gateway.register_discovered_server and gateway.connect_server to install."
            ),
        )

    async def _capability_tier_name(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `name`: a manifest server whose normalised name is in the query.

        Match by normalizing server names and query word groups (strips hyphens,
        underscores, spaces) so "bright data" → "brightdata", "brave-search" →
        "bravesearch", etc. Does NOT use keywords to avoid matching generic
        capability words like "browser" or "search".
        """
        parsed = request.parsed
        manifest = request.manifest
        configured_servers = request.configured_servers
        query_lower = parsed.query.lower()
        query_words = query_lower.split()
        norm_to_server: dict[str, str] = {}
        for n in request.merged_manifest.servers:
            # One unusable name never takes down the name tier (Consiliency/pmcp#342).
            try:
                # First wins: base (shipped) names come first in the merged
                # dict, so an overlay name that normalises alike
                # (`play_wright`) cannot take a shipped name's slot
                # (Consiliency/pmcp#342 rev 4).
                norm_to_server.setdefault(normalized_server_name(n), n)
            except Exception as exc:
                _log_unusable_manifest_entry("request_capability", n, exc)
        name_match: str | None = None
        for window_size in (3, 2, 1):
            for i in range(len(query_words) - window_size + 1):
                window = (
                    "".join(query_words[i : i + window_size])
                    .replace("-", "")
                    .replace("_", "")
                )
                if window in norm_to_server:
                    name_match = norm_to_server[window]
                    break
            if name_match:
                break

        explicit_mcp_intent = any(
            word in query_words
            for word in ("mcp", "server", "servers", "provision", "install", "start")
        )
        name_match_collides_with_cli = (
            request.shipped_cli_match is not None
            and request.shipped_cli_match.hint.name == name_match
        )

        if not (
            name_match
            and self._policy_manager.is_server_allowed(name_match)
            and (explicit_mcp_intent or not name_match_collides_with_cli)
        ):
            return None
        held = self._held_entry(name_match, configured_servers)
        if held is not None:
            return self._held_resolution({name_match: held})
        # An unusable entry is no name match, not a failed request
        # (Consiliency/pmcp#342).
        try:
            requires_api_key, env_var, env_instructions = self._get_server_env_metadata(
                name_match, manifest, configured_servers
            )
            api_key_available = self._has_keys(name_match, env_var, configured_servers)
            lacks = self._lacking_var(name_match, configured_servers)
            if lacks is not None:
                api_key_available = False
                env_var, env_instructions = lacks
            candidate = CapabilityCandidate(
                name=name_match,
                candidate_type="server",
                relevance_score=1.0,
                reasoning=f"Explicit name match for '{name_match}' in query.",
                requires_api_key=requires_api_key,
                api_key_available=api_key_available,
                env_var=env_var,
                env_instructions=env_instructions,
                is_running=name_match in request.running_servers,
            )
            off = self._server_off(name_match, configured_servers)
        except Exception as exc:
            _log_unusable_manifest_entry("request_capability", name_match, exc)
            return None

        msg = f"Matched '{name_match}' by name."
        if off is not None:
            candidate.needs_user_approval = True
            candidate.approve_command = off.approve_command
            return CapabilityResolution(
                status="candidates",
                message=f"{msg} {off}",
                candidates=[candidate],
                recommendation=(
                    f"Ask the user whether to turn on '{name_match}'. When they "
                    f"have, call gateway.provision(server_name='{name_match}')"
                ),
            )
        if lacks is not None:
            msg += f" Does not start without {env_var}. {lacks[1]}"
        elif requires_api_key:
            if api_key_available:
                msg += f" API key ({env_var}) is already set — ready to provision."
            else:
                msg += (
                    f" Requires API key ({env_var}). "
                    f"Set it or call gateway.auth_connect, then gateway.provision."
                )
        else:
            msg += " No API key required. Call gateway.provision to install."
        return CapabilityResolution(
            status="candidates",
            message=msg,
            candidates=[candidate],
            recommendation=f"Call gateway.provision(server_name='{name_match}')",
        )

    def _held_resolution(self, held: Mapping[str, str]) -> CapabilityResolution:
        """Every match is an entry that must be edited: say so, ask for no key."""
        return CapabilityResolution(
            status="not_available",
            message=" ".join(
                self._credential_unavailable_message(name, reason)
                for name, reason in held.items()
            ),
        )

    async def _capability_tier_shipped_cli(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `shipped_cli`: the first available shipped CLI hint."""
        if request.shipped_cli_match is None:
            return None
        return self._use_cli_resolution(request.shipped_cli_match.hint)

    async def _capability_tier_category(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `category`: category keyword match, from the base statistics."""
        if request.unknown_service:
            return None
        manifest = request.manifest
        configured_servers = request.configured_servers
        category_result = manifest.get_servers_in_category(request.parsed.query)
        if not category_result:
            return None
        cat_name, cat_servers = category_result
        all_candidates: list[CapabilityCandidate] = []
        held: dict[str, str] = {}
        lacking: dict[str, str] = {}
        # Build enriched candidates for every server in the category
        for scfg in cat_servers:
            if not self._policy_manager.is_server_allowed(scfg.name):
                continue
            reason = self._held_entry(scfg.name, configured_servers)
            if reason is not None:
                held[scfg.name] = reason
                continue
            # One category server never takes down the tier (Consiliency/pmcp#342).
            try:
                requires_api_key, env_var, env_instructions = (
                    self._get_server_env_metadata(
                        scfg.name, manifest, configured_servers
                    )
                )
                api_key_available = self._has_keys(
                    scfg.name, env_var, configured_servers
                )
                lacks = self._lacking_var(scfg.name, configured_servers)
                if lacks is not None:
                    api_key_available = False
                    env_var, env_instructions = lacks
                    lacking[scfg.name] = lacks[1]
                category_candidate = CapabilityCandidate(
                    name=scfg.name,
                    candidate_type="server",
                    relevance_score=1.0,
                    reasoning=scfg.description,
                    requires_api_key=requires_api_key,
                    api_key_available=api_key_available,
                    env_var=env_var,
                    env_instructions=env_instructions,
                    is_running=scfg.name in request.running_servers,
                )
                off = self._server_off(scfg.name, configured_servers)
                if off is not None:
                    category_candidate.needs_user_approval = True
                    category_candidate.approve_command = off.approve_command
            except Exception as exc:
                _log_unusable_manifest_entry("request_capability", scfg.name, exc)
                continue
            all_candidates.append(category_candidate)

        if not all_candidates:
            return self._held_resolution(held) if held else None

        # Sort: no-key-required first, then key-available, then key-missing, and
        # last those that only the user can turn on
        def _sort_key(c: CapabilityCandidate) -> int:
            if c.needs_user_approval:
                return 3
            if not c.requires_api_key:
                return 0
            if c.api_key_available:
                return 1
            return 2

        all_candidates.sort(key=_sort_key)

        # Build a human-readable message grouping the three tiers
        off_names = [c.name for c in all_candidates if c.needs_user_approval]
        startable = [c for c in all_candidates if not c.needs_user_approval]
        lacking_one = [c for c in startable if c.name in lacking]
        startable = [c for c in startable if c.name not in lacking]
        free = [c for c in startable if not c.requires_api_key]
        key_ready = [c for c in startable if c.requires_api_key and c.api_key_available]
        key_missing = [
            c for c in startable if c.requires_api_key and not c.api_key_available
        ]

        parts: list[str] = [f"{len(all_candidates)} options in '{cat_name}' category."]
        if startable or lacking_one:
            parts.append(
                "Review and call gateway.provision(server_name='...') with your choice."
            )
        if free:
            names = ", ".join(c.name for c in free)
            parts.append(f"No API key required: {names}.")
        if key_ready:
            names = ", ".join(f"{c.name} ({c.env_var} ✓)" for c in key_ready)
            parts.append(f"API key already set — ready to provision: {names}.")
        if key_missing:
            names = ", ".join(f"{c.name} (needs {c.env_var})" for c in key_missing)
            parts.append(
                f"Requires API key (not set): {names}. "
                "Provide the key or call gateway.auth_connect first."
            )
        for c in lacking_one:
            hint = lacking[c.name].removesuffix(".")
            parts.append(f"{c.name} needs {c.env_var}. {hint}.")
        if off_names:
            parts.append(
                f"Off until the user turns them on: {', '.join(off_names)}. For one "
                "of these, ask the user to run its approve_command in their own "
                "terminal first. Do not run it yourself."
            )
        if held:
            names = ", ".join(f"{name} ({reason})" for name, reason in held.items())
            parts.append(
                f"Not started because of the MCP config: {names}. "
                "gateway.health says what to edit."
            )

        return CapabilityResolution(
            status="pick_from_category",
            message=" ".join(parts),
            candidates=all_candidates,
            category_name=cat_name,
            recommendation=(
                "Ask the user which of these to turn on. When they have, call "
                "gateway.provision(server_name='<chosen>')."
                if not (startable or lacking_one)
                else "Choose based on your needs and API key availability. "
                "Call gateway.provision(server_name='<chosen>') to install"
                + (" one that is on." if off_names else ".")
            ),
        )

    async def _capability_tier_configured(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `configured`: a `.mcp.json` server, by keyword."""
        manifest = request.manifest
        configured_servers = request.configured_servers
        query_norm = request.parsed.query.lower().replace("-", " ").replace("_", " ")
        configured_query_words = set(query_norm.split())
        generic_config_keywords = {"mcp", "server", "remote", "sse", "http", "api"}
        configured_keyword_matches: list[tuple[str, ServerConfig, list[str]]] = []
        for server_name in configured_servers:
            if not self._policy_manager.is_server_allowed(server_name):
                continue
            server_config = request.merged_manifest.servers.get(server_name)
            if not server_config:
                continue
            matched_keywords = []
            for keyword in server_config.keywords:
                keyword_norm = keyword.lower().replace("-", " ").replace("_", " ")
                keyword_words = set(keyword_norm.split())
                if (
                    keyword_norm in generic_config_keywords
                    or keyword_norm.startswith("http")
                    or not keyword_words
                ):
                    continue
                if keyword_norm in query_norm or keyword_words.issubset(
                    configured_query_words
                ):
                    matched_keywords.append(keyword)
            if matched_keywords:
                configured_keyword_matches.append(
                    (server_name, server_config, matched_keywords)
                )

        if not configured_keyword_matches:
            return None
        configured_keyword_matches.sort(key=lambda item: (-len(item[2]), item[0]))
        held = {
            name: reason
            for name, _config, _words in configured_keyword_matches
            if (reason := self._held_entry(name, configured_servers)) is not None
        }
        usable = [item for item in configured_keyword_matches if item[0] not in held]
        if not usable:
            return self._held_resolution(held)
        server_name, _server_config, matched_keywords = usable[0]
        requires_api_key, env_var, env_instructions = self._get_server_env_metadata(
            server_name, manifest, configured_servers
        )
        api_key_available = self._has_keys(server_name, env_var, configured_servers)
        lacks = self._lacking_var(server_name, configured_servers)
        if lacks is not None:
            api_key_available = False
            env_var, env_instructions = lacks
        return CapabilityResolution(
            status="candidates",
            message=(
                f"Matched configured MCP server '{server_name}' by keywords. "
                "Call gateway.provision to start it when needed."
            ),
            candidates=[
                CapabilityCandidate(
                    name=server_name,
                    candidate_type="server",
                    relevance_score=min(1.0, len(matched_keywords) / 3),
                    reasoning=(
                        "Keyword match for configured server: "
                        f"{', '.join(matched_keywords[:3])}"
                    ),
                    requires_api_key=requires_api_key,
                    api_key_available=api_key_available,
                    env_var=env_var,
                    env_instructions=env_instructions,
                    is_running=server_name in request.running_servers,
                )
            ],
            recommendation=f"Call gateway.provision(server_name='{server_name}')",
        )

    async def _capability_tier_registry(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `registry`: MCP Registry candidates for an unknown named service."""
        if not request.unknown_service:
            return None
        registry_candidates = await self._registry_candidates_for_query(
            request.parsed.query
        )
        if not registry_candidates:
            return None
        off = any(c.needs_user_approval for c in registry_candidates)
        return CapabilityResolution(
            status="candidates",
            message=(
                "Found MCP Registry candidates. PMCP will not install or connect "
                "them until you explicitly choose and register one."
            ),
            candidates=registry_candidates,
            recommendation=(
                "Review the registry metadata, then call "
                "gateway.register_discovered_server for the selected package. "
                "Only a package with registry_type npm can be registered."
                + (
                    " Do not register one with needs_user_approval: it belongs to a "
                    "server of pmcp's own catalog that is off. Ask the user to run "
                    "its approve_command, then call gateway.provision with the name "
                    "in that command."
                    if off
                    else ""
                )
            ),
        )

    async def _capability_tier_overlay_cli(
        self, request: _CapabilityRequest
    ) -> CapabilityResolution | None:
        """Tier `overlay_cli`: the first available overlay CLI hint (always last)."""
        if request.overlay_cli_match is None:
            return None
        return self._use_cli_resolution(request.overlay_cli_match.hint)

    @_reports_rejection
    async def provision(self, input_data: dict[str, Any]) -> ProvisionOutput:
        """gateway.provision - Start background installation of an MCP server."""
        parsed = ProvisionInput.model_validate(input_data)
        server_name = parsed.server_name
        if _reserved_name(server_name):
            # Refused before any lookup, policy check or spawn: a name
            # reserved for first-party Skills is never provisioned.
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=RESERVED_NAME_REFUSAL,
                auth_state="policy_denied",
            )
        self._record_feedback_event("provision_attempt", {"server": server_name})

        configured_servers = self._load_configured_servers()

        if not self._policy_manager.is_server_allowed(server_name):
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=f"Server '{server_name}' is blocked by policy.",
                auth_state="policy_denied",
            )

        # Check if already running
        if self._client_manager.is_server_online(server_name):
            tools = [
                t
                for t in self._client_manager.get_all_tools()
                if t.server_name == server_name
            ]
            return ProvisionOutput(
                ok=True,
                server=server_name,
                status="already_running",
                message=f"Server '{server_name}' is already running with {len(tools)} tools.",
                new_tools=[self._provision_card(t) for t in tools[:10]],
                feedback_hint=None,
            )

        # User/project configured servers are lazy-started via ClientManager.
        if server_name in configured_servers:
            configured = configured_servers[server_name]
            # The same typed checks as _resolve_lifecycle_target, before any
            # missing-auth answer and before ensure_connected: a typed lookup
            # failure is credential_unavailable, never missing_auth, and never
            # spawns (Consiliency/pmcp#489 round 1, GEMINI-G1 / CLAUDE-C2).
            if configured.credential_unavailable is not None:
                return self._credential_unavailable_provision_output(
                    server_name, configured.credential_unavailable
                )
            unavailable = self._unavailable_remote_header_reason(configured)
            if unavailable is not None:
                return self._credential_unavailable_provision_output(
                    server_name, unavailable
                )
            missing_env_vars = self._missing_remote_header_env_vars(configured)
            if missing_env_vars:
                env_names = ", ".join(missing_env_vars)
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=(
                        f"Server '{server_name}' requires remote header authentication. "
                        f"Set missing environment variable(s): {env_names}"
                    ),
                    missing_env_vars=missing_env_vars,
                    auth_state="missing_auth",
                    auth_methods=self._auth_methods_for_server(server_name),
                    next_step=f"gateway.auth_connect(server_name='{server_name}')",
                )
            credential_gap = self._configured_duplicate_missing_credential(
                server_name, configured
            )
            if credential_gap:
                manifest_server, auth_env_options, gap_unavailable = credential_gap
                if gap_unavailable is not None:
                    return self._credential_unavailable_provision_output(
                        server_name, gap_unavailable
                    )
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=(
                        f"Server '{server_name}' requires authentication. "
                        f"Set one of: {', '.join(auth_env_options)}"
                        f"{self._hidden_key_hint(server_name, configured)}"
                    ),
                    needs_api_key=True,
                    env_var=credential_name(manifest_server),
                    env_instructions=self._key_instructions(
                        manifest_server.env_instructions, configured.project_decides
                    ),
                    auth_required=True,
                    auth_mode="api_key",
                    auth_methods=self._auth_methods_for_server(server_name),
                    alternative_env_vars=auth_env_options,
                    missing_env_vars=auth_env_options,
                    auth_state="missing_auth",
                    auth_metadata=self._auth_metadata_for_server(manifest_server),
                    next_step=self._ask_for_key(
                        server_name,
                        manifest_server,
                        configured.project_decides,
                    ),
                )

        if server_name in configured_servers or self._starts_as_registered(server_name):
            try:
                connected = await self._start_registered(server_name)
            except ValueError:
                connected = False
            except _LazyStartRefused as refused:
                refusal = refused.output
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=refusal.message,
                    refusal_reason=refusal.refusal_reason,
                    approve_command=refusal.approve_command,
                    missing_env_vars=refusal.missing_env_vars,
                    auth_methods=refusal.auth_methods,
                    auth_state=refusal.auth_state,
                    auth_metadata=refusal.auth_metadata,
                    credential_reason=refusal.credential_reason,
                    next_step=refusal.next_step,
                )
            except Exception as e:
                url_elicitations = parse_url_elicitation_error(e)
                if url_elicitations:
                    return ProvisionOutput(
                        ok=False,
                        server=server_name,
                        status="failed",
                        message="URL-mode elicitation required.",
                        auth_required=True,
                        auth_mode="url_elicitation",
                        auth_methods=self._auth_methods_for_server(server_name),
                        auth_state="elicitation_required",
                        next_step=url_elicitations[0].next_step,
                        url_elicitations=url_elicitations,
                    )
                raise

            if connected:
                tools = [
                    t
                    for t in self._client_manager.get_all_tools()
                    if t.server_name == server_name
                ]
                return ProvisionOutput(
                    ok=True,
                    server=server_name,
                    status="complete",
                    message=(
                        f"Server '{server_name}' started "
                        f"{'from .mcp.json configuration' if server_name in configured_servers else 'as registered'}"
                        f" with {len(tools)} tools."
                    ),
                    new_tools=[self._provision_card(t) for t in tools[:10]],
                    feedback_hint=None,
                )

            failed = self._failed_start(server_name)
            needs_login = self._start_needs_login(server_name)
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=(
                    f"Server '{server_name}' is configured but could not be started. "
                    "Run gateway.refresh and check gateway.health for connection errors."
                    + ("" if failed is None else f" Last error: {failed[0]}")
                ),
                auth_state="unknown",
                next_step=None if failed is None else failed[1],
                feedback_hint=None if needs_login else self._feedback_hint(),
            )

        # Load manifest
        manifest = self._read_manifest()
        server_config = manifest.get_server(server_name)
        # The gate's `source` is WHICH LOOKUP found the config -- never a field
        # on it, since a discovered config is composed from agent input.
        source: ProvisionSource = "manifest"
        identity: PackageIdentity | None = None

        if not server_config:
            server_config = self._discovered_server_configs.get(server_name)
            source = "discovered"
            identity = self._discovered_server_identities.get(server_name)

        if not server_config:
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=(
                    f"Server '{server_name}' not found in manifest or .mcp.json configuration."
                ),
            )

        # Package identity gate (IF-0-PKGID-1): nothing below may connect or
        # spawn for a config the gate refuses. Ahead of the credential check,
        # as in the lifecycle resolver: an agent must not be asked for a secret
        # for a package that will then be refused.
        decision = evaluate_provision(
            server_config, identity, source=source, policy=self._policy_manager
        )
        if not decision.allowed:
            message, refusal_auth_state = self._note_refusal(
                "provision", server_name, decision
            )
            off = decision.remedy if isinstance(decision.remedy, ServerOff) else None
            logger.warning(message)
            self._record_feedback_event(
                "provision_failure",
                {"server": server_name, "reason": decision.reason},
            )
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=message,
                refusal_reason=off and off.refusal_reason,
                approve_command=off and off.approve_command,
                auth_state=refusal_auth_state,
            )

        if mixes_command_lines(server_config):
            return self._credential_unavailable_provision_output(
                server_name, OWN_COMMAND_LINE
            )

        # Check API key if required
        gap = self._package_key_gap(server_config)
        if gap is not None:
            missing, unavailable = gap
            if unavailable is not None:
                return self._credential_unavailable_provision_output(
                    server_name, unavailable
                )
            if missing:
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=self._package_keys_missing_message(
                        server_name, server_config.package or "", missing
                    ),
                    needs_api_key=True,
                    env_var=missing[0],
                    auth_required=True,
                    auth_mode="api_key",
                    auth_methods=["api_key"],
                    missing_env_vars=missing,
                    auth_state="missing_auth",
                    next_step=self._package_key_next_step(server_name, missing),
                )
        elif requires_credential(server_config) and server_config.env_var:
            auth_env_options = self._auth_env_options(
                server_name, server_config.env_var
            )
            unavailable = url_failure(
                server_config.url
            ) or self._credential_unavailable_reason(auth_env_options, server_config)
            if unavailable is not None:
                return self._credential_unavailable_provision_output(
                    server_name, unavailable
                )
            if not self._check_any_api_key_available(auth_env_options, server_config):
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=(
                        f"Server '{server_name}' requires authentication. "
                        f"Set one of: {', '.join(auth_env_options)}"
                        f"{self._hidden_key_hint(server_name)}"
                    ),
                    needs_api_key=True,
                    env_var=credential_name(server_config),
                    env_instructions=self._key_instructions(
                        server_config.env_instructions, project_decides(server_config)
                    ),
                    auth_required=True,
                    auth_mode="api_key",
                    auth_methods=self._auth_methods_for_server(server_name),
                    alternative_env_vars=auth_env_options,
                    missing_env_vars=auth_env_options,
                    auth_state="missing_auth",
                    auth_metadata=self._auth_metadata_for_server(server_config),
                    next_step=self._ask_for_key(
                        server_name,
                        server_config,
                        project_decides(server_config),
                    ),
                )

        # Remote manifest entries do not install packages; connect them directly.
        if server_config.url:
            try:
                resolved_config = manifest_server_to_config(
                    server_config, self._project_root
                )
                unavailable = (
                    resolved_config.credential_unavailable
                    or self._unavailable_remote_header_reason(resolved_config)
                )
                if unavailable is not None:
                    return self._credential_unavailable_provision_output(
                        server_name, unavailable
                    )
                missing_env_vars = self._missing_remote_header_env_vars(resolved_config)
                if missing_env_vars:
                    env_names = ", ".join(missing_env_vars)
                    return ProvisionOutput(
                        ok=False,
                        server=server_name,
                        status="failed",
                        message=(
                            f"Server '{server_name}' requires remote header authentication. "
                            f"Set missing environment variable(s): {env_names}"
                        ),
                        missing_env_vars=missing_env_vars,
                        auth_state="missing_auth",
                        auth_methods=self._auth_methods_for_server(server_name),
                        auth_metadata=self._auth_metadata_for_server(server_config),
                        next_step=f"gateway.auth_connect(server_name='{server_name}')",
                    )
                errors = await self._client_manager.connect_all([resolved_config])
                if errors:
                    message = "; ".join(errors)
                    url_elicitations = parse_url_elicitation_error(message)
                    if url_elicitations:
                        self._record_feedback_event(
                            "provision_failure",
                            {
                                "server": server_name,
                                "reason": "url_elicitation_required",
                            },
                        )
                        return ProvisionOutput(
                            ok=False,
                            server=server_name,
                            status="failed",
                            message="URL-mode elicitation required.",
                            auth_required=True,
                            auth_mode="url_elicitation",
                            auth_methods=self._auth_methods_for_server(server_name),
                            auth_state="elicitation_required",
                            auth_metadata=self._auth_metadata_for_server(server_config),
                            next_step=url_elicitations[0].next_step,
                            url_elicitations=url_elicitations,
                        )
                    auth_challenge = self._auth_challenge_from_message(message)
                    failed = self._failed_start(server_name)
                    needs_login = self._start_needs_login(server_name)
                    auth_state = "missing_auth" if auth_challenge else "unknown"
                    if auth_challenge and auth_challenge.missing_scopes:
                        auth_state = "insufficient_scope"
                    self._record_feedback_event(
                        "provision_failure",
                        {
                            "server": server_name,
                            "reason": "remote_connect_error",
                            "error": self._sanitize_error(Exception(message)),
                        },
                    )
                    return ProvisionOutput(
                        ok=False,
                        server=server_name,
                        status="failed",
                        message=self._sanitize_error(Exception(message)),
                        auth_state=cast(Any, auth_state),
                        auth_challenge=auth_challenge,
                        auth_metadata=self._auth_metadata_for_server(server_config),
                        next_step=(
                            "Resolve remote authorization out of band, then retry gateway.provision."
                            if auth_challenge
                            else failed[1]
                            if failed is not None
                            else "Check the error and the server's URL, then retry gateway.provision."
                        ),
                        feedback_hint=None
                        if auth_challenge or needs_login
                        else self._feedback_hint(),
                    )

                self._register_provisioned_server(
                    server_name,
                    credential_name(server_config),
                )
                tools = [
                    t
                    for t in self._client_manager.get_all_tools()
                    if t.server_name == server_name
                ]
                return ProvisionOutput(
                    ok=True,
                    server=server_name,
                    status="complete",
                    message=f"Remote server '{server_name}' connected with {len(tools)} tools."
                    + self._left_out_note(server_name),
                    new_tools=[self._provision_card(t) for t in tools[:10]],
                    feedback_hint=None,
                )

            except MissingRemoteHeaderAuthError as e:
                env_names = ", ".join(e.missing_env_vars)
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=(
                        f"Server '{server_name}' requires remote header authentication. "
                        f"Set missing environment variable(s): {env_names}"
                    ),
                    missing_env_vars=e.missing_env_vars,
                    auth_state="missing_auth",
                    auth_metadata=self._auth_metadata_for_server(server_config),
                    next_step=f"gateway.auth_connect(server_name='{server_name}')",
                )

            except Exception as e:
                url_elicitations = parse_url_elicitation_error(e)
                if url_elicitations:
                    return ProvisionOutput(
                        ok=False,
                        server=server_name,
                        status="failed",
                        message="URL-mode elicitation required.",
                        auth_required=True,
                        auth_mode="url_elicitation",
                        auth_methods=self._auth_methods_for_server(server_name),
                        auth_state="elicitation_required",
                        auth_metadata=self._auth_metadata_for_server(server_config),
                        next_step=url_elicitations[0].next_step,
                        url_elicitations=url_elicitations,
                    )
                logger.error(
                    f"Failed to connect remote server {server_name}: {exception_text(e)}"
                )
                self._record_feedback_event(
                    "provision_failure",
                    {
                        "server": server_name,
                        "reason": "remote_connect_exception",
                        "error": self._sanitize_error(e),
                    },
                )
                return ProvisionOutput(
                    ok=False,
                    server=server_name,
                    status="failed",
                    message=f"Failed to connect remote server '{server_name}': {self._sanitize_error(e)}",
                    auth_state="unknown",
                    auth_metadata=self._auth_metadata_for_server(server_config),
                    feedback_hint=self._feedback_hint(),
                )

        # Start background installation
        platform = getattr(self, "_platform", None) or detect_platform()
        job_manager = get_job_manager()

        try:
            job_id = await job_manager.start_install(
                server_config, platform, self._project_root
            )

            return ProvisionOutput(
                ok=True,
                server=server_name,
                status="started",
                job_id=job_id,
                message=f"Installation started for '{server_name}'. Poll gateway.provision_status('{job_id}') for progress.",
                feedback_hint=None,
            )

        except CredentialUnavailableError as e:
            # check_api_key and build_install_child_env refuse the spawn with
            # the typed state; nothing was started (Consiliency/pmcp#487).
            return self._credential_unavailable_provision_output(server_name, e.reason)

        except MissingApiKeyError as e:
            lacks = e.next_step and f"does not start without {e.env_var}. {e.next_step}"
            self._record_feedback_event(
                "provision_failure",
                {
                    "server": server_name,
                    "reason": "missing_api_key",
                    "env_var": e.env_var,
                },
            )
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=f"Server '{server_name}' {lacks or 'requires API key.'}",
                needs_api_key=True,
                env_var=e.env_var,
                missing_env_vars=[e.env_var],
                env_instructions=self._key_instructions(
                    e.env_instructions, project_decides(server_config)
                ),
                auth_required=True,
                auth_mode="api_key",
                auth_methods=self._auth_methods_for_server(server_name),
                auth_state="missing_auth",
                next_step=e.next_step
                or self._ask_for_key(
                    server_name, server_config, project_decides(server_config)
                ),
                auth_metadata=self._auth_metadata_for_server(server_config),
            )

        except InstallError as e:
            self._record_feedback_event(
                "provision_failure",
                {
                    "server": server_name,
                    "reason": "install_error",
                    "error": self._sanitize_error(e),
                },
            )
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=self._sanitize_error(e),
                feedback_hint=self._feedback_hint(),
            )

        except Exception as e:
            logger.error(
                f"Failed to start provisioning {server_name}: {exception_text(e)}"
            )
            self._record_feedback_event(
                "provision_failure",
                {
                    "server": server_name,
                    "reason": "exception",
                    "error": self._sanitize_error(e),
                },
            )
            return ProvisionOutput(
                ok=False,
                server=server_name,
                status="failed",
                message=f"Failed to start provisioning '{server_name}': {self._sanitize_error(e)}",
                feedback_hint=self._feedback_hint(),
            )

    def _start_tool(self, server_name: str) -> str:
        """The tool a reply names for starting ``server_name``.

        For one that an agent registered it is ``gateway.connect_server``, which
        needs no poll.
        """
        if server_name in self._discovered_server_configs:
            return "gateway.connect_server"
        return "gateway.provision"

    async def auth_connect(self, input_data: dict[str, Any]) -> AuthConnectOutput:
        """gateway.auth_connect - Store auth credentials for a server."""
        audit_started_at = time.monotonic()
        parsed = AuthConnectInput.model_validate(input_data)
        server_name = parsed.server_name
        start_tool = self._start_tool(server_name)

        if parsed.auth_mode == "url_elicitation":
            if parsed.credential:
                self._audit(
                    method="gateway.auth_connect",
                    action="auth_connect",
                    outcome="refused",
                    started_at=audit_started_at,
                    server_name=server_name,
                    auth_state="elicitation_required",
                    auth_event="url_elicitation_required",
                    error="URL-mode elicitation does not accept credentials.",
                )
                return AuthConnectOutput(
                    ok=False,
                    server=server_name,
                    message=(
                        "URL-mode elicitation does not accept credentials, OAuth "
                        "codes, or third-party secrets through gateway.auth_connect."
                    ),
                    auth_state="elicitation_required",
                )
            if not parsed.elicitation_id or not parsed.consent_acknowledged:
                self._audit(
                    method="gateway.auth_connect",
                    action="auth_connect",
                    outcome="refused",
                    started_at=audit_started_at,
                    server_name=server_name,
                    auth_state="elicitation_required",
                    auth_event="url_elicitation_required",
                    error="URL-mode elicitation acknowledgement is incomplete.",
                )
                return AuthConnectOutput(
                    ok=False,
                    server=server_name,
                    message=(
                        "URL-mode elicitation requires elicitation_id and "
                        "consent_acknowledged=true after completing the URL flow."
                    ),
                    auth_state="elicitation_required",
                    next_step=(
                        "Complete the provider URL flow, then call "
                        "gateway.auth_connect with auth_mode='url_elicitation', "
                        "elicitation_id, and consent_acknowledged=true."
                    ),
                )
            url_elicitation = None
            if parsed.elicitation_url:
                try:
                    # Operator provenance: this URL was typed into
                    # gateway.auth_connect, not relayed from a server. Local
                    # OAuth redirects to http://127.0.0.1, so loopback HTTP
                    # stays allowed here and only here (#211).
                    safe_url = sanitize_url_elicitation_url(
                        parsed.elicitation_url, provenance="operator"
                    )
                except ValueError as e:
                    self._audit(
                        method="gateway.auth_connect",
                        action="auth_connect",
                        outcome="refused",
                        started_at=audit_started_at,
                        server_name=server_name,
                        auth_state="elicitation_required",
                        auth_event="url_elicitation_required",
                        error=exception_text(e),
                    )
                    return AuthConnectOutput(
                        ok=False,
                        server=server_name,
                        message=exception_text(e),
                        auth_state="elicitation_required",
                    )
                retry_step = f"Retry {start_tool}(server_name='{server_name}') or gateway.invoke."
                url_verified = is_verified_public_auth_url(parsed.elicitation_url)
                url_elicitation = UrlElicitationInfo(
                    elicitation_id=parsed.elicitation_id,
                    url=safe_url,
                    url_verified=url_verified,
                    next_step=retry_step
                    if url_verified
                    else f"{UNVERIFIED_URL_CAVEAT} {retry_step}",
                )
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="success",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="elicitation_required",
                auth_event="url_elicitation_acknowledged",
            )
            return AuthConnectOutput(
                ok=True,
                server=server_name,
                message=(
                    f"Recorded URL-mode elicitation acknowledgement for '{server_name}'. "
                    "PMCP did not store third-party credentials."
                ),
                next_step=f"Retry {start_tool}(server_name='{server_name}') or gateway.invoke.",
                auth_state="elicitation_required",
                url_elicitation=url_elicitation,
            )

        configured = self._load_all_configured_servers()
        held = self._held_entry(server_name, configured)
        if held is not None:
            # A stored key would start nothing now, and be the hosted server's
            # once the entry is gone.
            message = self._credential_unavailable_message(server_name, held)
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="credential_unavailable",
                auth_event="credential_unavailable",
                error=message,
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=f"No key was stored. {message}",
                auth_state="credential_unavailable",
                next_step=next_step_for(held),
            )

        if not parsed.credential:
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="missing_credential",
                error="API-key auth requires a credential value.",
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message="API-key auth requires a credential value.",
                auth_state="missing_auth",
            )

        manifest = self._read_manifest()
        entry = configured.get(server_name)
        server_config = listed_for(manifest.get_server(server_name), entry)
        found = self._discovered_server_configs.get(server_name)
        if (
            found is not None
            and server_config is None
            and server_name not in configured
        ):
            return await self._store_package_key(
                parsed, found, parsed.credential, audit_started_at
            )
        declared_env_var = server_config.env_var if server_config else None
        declared_storage_key = (
            credential_storage_key(server_config) if server_config else None
        )
        header_vars = collect_remote_header_env_vars(
            getattr(entry.config if entry else server_config, "headers", None)
        )
        if entry and header_vars and declared_storage_key not in header_vars:
            # Your own server with a catalog's name does not read that one's key.
            declared_env_var = declared_storage_key = None
        # Persist under the (optionally namespaced) storage key so generic runtime
        # names like API_TOKEN do not collide in the flat secret store. An explicit
        # override that names the runtime env_var (following env_instructions like
        # "Set API_TOKEN") is normalized to the storage key so it still lands
        # namespaced; any other override is honored for discovered/advanced flows.
        env_var: str | None
        if (
            parsed.env_var
            and declared_storage_key is not None
            and parsed.env_var
            in {
                declared_env_var,
                declared_storage_key,
            }
        ):
            env_var = declared_storage_key
        else:
            env_var = parsed.env_var or declared_storage_key or declared_env_var

        if not env_var:
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="missing_credential",
                error="No auth env var is known.",
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=(
                    f"No auth env var is known for server '{server_name}'. "
                    "Pass env_var explicitly or add auth metadata to manifest."
                ),
                auth_state="missing_auth",
            )

        # A caller-chosen key is written into process env and the persistent
        # .env, then read back when the subprocess is provisioned. Only the
        # server's declared storage key (or a credential-shaped name when none is
        # declared) is permitted; loader-influencing variables such as
        # LD_PRELOAD / NODE_OPTIONS / PATH / PYTHON* are refused outright.
        #
        # The same rule a repository file is held to (env_store.
        # repository_may_supply) applies on top: the value lands in a store pmcp
        # loads into its own environment, so pmcp's own variables, `*_proxy` in
        # any case and the package-manager families are refused here too
        # (Consiliency/pmcp#372 round 5).
        further = server_config.further_vars if server_config else {}
        decides = self._project_decides(server_config, entry)
        refused = self._further_var_refusal(
            server_config,
            env_var,
            parsed.scope,
            declared_storage_key,
            decides,
            only_keys_from_project(entry or server_config, self._project_root),
        )
        if (
            refused is not None
            or not env_var_allowed(
                env_var, env_var if env_var in further else declared_storage_key
            )
            or not repository_may_supply(env_var)
        ):
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="policy_denied",
                error=refused
                or (
                    f"Env var ({describe_value(env_var)}) is not permitted for "
                    "this server."
                ),
            )
            expected = (
                f" Expected '{declared_storage_key}'." if declared_storage_key else ""
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=refused
                or (
                    f"Env var ({describe_value(env_var)}) is not permitted for "
                    f"server '{server_name}'.{expected} Refusing to store it."
                ),
                auth_state="missing_auth",
                # Not echoed: the caller's rejected value (rev 12).
                env_var=None,
            )

        reference_refusal = self._auth_connect_reference_refusal(
            parsed.scope, env_var, parsed.credential
        )
        if reference_refusal is not None:
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="policy_denied",
                error=reference_refusal,
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=reference_refusal,
                auth_state="missing_auth",
                env_var=env_var,
            )

        expands = "${" in parsed.credential
        if expands or not is_usable_credential_value(parsed.credential, env_var):
            # The store is loaded with python-dotenv's expansion, so a stored
            # `${GITHUB_TOKEN}` would become the operator's secret under this
            # server's name at the next start. Value-free refusal.
            message = f"Refusing to store {env_var}: " + (
                "the value contains '${', which pmcp would expand from your "
                "environment when it loads the store."
                if expands
                else "the value is blank or an unfilled placeholder, which is no key."
            )
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="policy_denied",
                error=message,
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=message,
                auth_state="missing_auth",
                env_var=env_var,
            )

        try:
            # The user store's writer lock (Consiliency/pmcp#487 plan 3.10);
            # nothing inside it awaits. The stored entry is judged again
            # under it: `pmcp secrets set` or `migrate-op` may have written a
            # reference there since the check above, and one is never
            # overwritten. The environment write below is in the same step.
            # Judged first, so a refused write creates no lock file.
            validate_env_entry(env_var, parsed.credential)
            unused = self._has_own_key(server_name)
            if env_var in further:
                own = getattr(entry.config, "env", None) if entry else None
                unused = bool(entry and env_var in (own or {})) and not was_looked_up(
                    cast(ResolvedServerConfig, entry), env_var
                )
            check_store_write(
                parsed.scope,
                resolve_scope_path(parsed.scope, self._project_root),
                {env_var: parsed.credential},
            )
            async with self._auth_connect_lock(parsed.scope) as lock:
                reference_refusal = self._auth_connect_reference_refusal(
                    parsed.scope, env_var, parsed.credential
                )
                if reference_refusal is None:
                    path = self._write_secret(
                        parsed.scope, env_var, parsed.credential, lock
                    )
                    shadowed = not publish_auth_connect_value(
                        parsed.scope, env_var, parsed.credential
                    )
        except (ValueError, OSError) as exc:
            # OSError: the store write failed or was refused -- a project
            # `.env.pmcp` that is a symlink leaving the project (pmcp.atomic_write),
            # a directory at the path, a loop, no permission. Reported as a
            # value-free refusal naming only the store's file, never raised.
            # A store that is not UTF-8 (a UnicodeDecodeError, a ValueError)
            # is reported without its bytes; other ValueErrors are input
            # validation messages and stay as they were.
            # Named from the scope alone: re-resolving the path here could
            # raise the very error being reported.
            store_name = scope_store_name(parsed.scope)
            if isinstance(exc, HomeInsideCheckoutError) and home_is_unknown():
                # Its errno only says "Operation not permitted".
                message = f"refusing to write {store_name}: {HOME_UNKNOWN}"
            elif isinstance(exc, (OSError, UnicodeDecodeError)):
                message = store_refusal(Path(store_name), exc)
            else:
                message = exception_text(exc)
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="missing_credential",
                error=message,
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=message,
                auth_state="missing_auth",
                # Not echoed: the caller's rejected value (rev 12).
                env_var=None,
            )
        if reference_refusal is not None:
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=audit_started_at,
                server_name=server_name,
                auth_state="missing_auth",
                auth_event="policy_denied",
                error=reference_refusal,
            )
            return AuthConnectOutput(
                ok=False,
                server=server_name,
                message=reference_refusal,
                auth_state="missing_auth",
                env_var=env_var,
            )
        # Recorded in the SAME statement group as the write, with no await between:
        # no other task may observe the environment write without the record. Store
        # membership is not durable evidence: the entry can vanish while the variable
        # it planted stays here. NOT by the route this comment used to name -- a later
        # `auth_connect` whose read-modify-write silently drops the key is not
        # reproducible, because every unreadable-store shape raises rather than
        # rewriting. By these instead: a writer that does not take the store's writer
        # lock (an editor; a project-scope write in another process) loses an update;
        # an operator deletes the store; or a previous process wrote the key
        # and this one never saw it. (`write_env_file`'s old truncate-then-write route
        # is closed -- it is now atomic, Consiliency/pmcp#248.) See
        # `env_store.record_pmcp_introduced_keys` (Consiliency/pmcp#230).
        # `publish_auth_connect_value` records it, and never overwrites a value
        # the operator's environment or ~/.env supplied (Consiliency/pmcp#487).

        self._audit(
            method="gateway.auth_connect",
            action="auth_connect",
            outcome="success",
            started_at=audit_started_at,
            server_name=server_name,
            auth_state="none",
            auth_event="credential_stored",
        )
        # Storing starts nothing, so it is allowed for a server that is off.
        off = self._server_off(server_name, configured)
        lacks = self._lacking_var(server_name, self._load_all_configured_servers())
        message = f"Stored credential for '{server_name}' in {parsed.scope} scope"
        next_step = f"{start_tool}(server_name='{server_name}')"
        if unused:
            message += (
                ", but the server does not use it: your MCP config entry or manifest "
                "overlay sets a key, which wins over the store. Change or remove "
                "that one, then run gateway.refresh."
            )
        elif decides and parsed.scope == "user" and lacks is None:
            message += (
                ", but the server does not use it: a project configures this server. "
                "The key of the project, or an exported one, stays in use."
            )
        elif shadowed and not (decides and environment_holds(env_var) != "external"):
            message += (
                f", but {env_var} is also set in the gateway's own "
                "environment (or ~/.env), which takes precedence over pmcp's "
                "stores: the stored value is not used until that is removed "
                "and the gateway restarted."
            )
        elif off is not None:
            message += "."
        elif lacks:
            message += f". The server does not start without {lacks[0]}. {lacks[1]}"
            next_step = lacks[1]
        elif env_var in (
            header_vars
            if entry and isinstance(entry.config, RemoteMcpServerConfig)
            else (declared_storage_key, *header_vars, *further)
        ) and self._client_manager.is_server_online(server_name):
            message += (
                ". The server still runs with the key it was started with. Call "
                "gateway.restart_server to use the new one."
            )
            next_step = f"gateway.restart_server(server_name='{server_name}')"
        else:
            message += f". You can now call {start_tool}."
        if off is not None:
            # Also for one that was revoked and still runs: no restart is allowed.
            message += f" The server does not start with it yet: {off}"
            next_step = f"Ask the user to run: {off.approve_command}"
        return AuthConnectOutput(
            ok=True,
            server=server_name,
            message=message,
            approve_command=off and off.approve_command,
            env_var=env_var,
            env_path=str(path),
            next_step=next_step,
        )

    def _further_var_refusal(
        self,
        server: ServerConfig | None,
        env_var: str,
        scope: str,
        main: str | None,
        decides: bool,
        only_keys: bool = False,
    ) -> str | None:
        """Why ``gateway.auth_connect`` does not store ``env_var`` for a server with
        further variables, else ``None``. ``main``: the name its own key has.
        ``decides``: a project configures it, so its values belong to the project.
        ``only_keys``: it takes nothing else from the project's files.

        The value comes from an agent. One that is no key, such as an address, can
        decide who gets the user's keys, so only the user sets it.
        """
        further = server.further_vars if server is not None else {}
        keys = list(filter(is_key_name, further))
        if env_var in keys and scope != "user" and not decides:
            return (
                f"{env_var} is read from the user's own store only: call "
                "gateway.auth_connect again with scope='user'."
            )
        why = None
        if env_var in further and env_var not in keys:
            why = f"{env_var} is not a key"
        elif env_var == main and is_address_name(env_var):
            sent = next(filter(self._check_api_key_available, keys), None)
            why = sent and f"{env_var} decides where {sent}, already set, is sent"
        if not why and env_var == main and scope != "user" and only_keys:
            if not is_key_name(env_var):
                why = f"The server does not use {env_var} from a project"
        if why and decides and only_keys:
            return f"{why}, so pmcp does not take it. {project_entry_step(env_var)}"
        return why and (
            f"{why}, so pmcp does not take it here. Ask the user to run `pmcp secrets "
            f"set {env_var} --scope {'project' if decides else 'user'}` in their own "
            "terminal."
        )

    async def _store_package_key(
        self,
        parsed: AuthConnectInput,
        server: ServerConfig,
        credential: str,
        started_at: float,
    ) -> AuthConnectOutput:
        """``gateway.auth_connect`` for a server that an agent registered.

        The key is stored for the server's npm package, under one of the names
        the registration declared. What is stored or exported under the plain
        name is neither read nor written.
        """
        name = parsed.server_name
        package = server.package or ""
        asked = found_server_keys(server) or {}
        variable = parsed.env_var or (next(iter(asked)) if len(asked) == 1 else None)

        def refuse(message: str, env_var: str | None = None) -> AuthConnectOutput:
            self._audit(
                method="gateway.auth_connect",
                action="auth_connect",
                outcome="refused",
                started_at=started_at,
                server_name=name,
                auth_state="missing_auth",
                auth_event="policy_denied",
                error=message,
            )
            return AuthConnectOutput(
                ok=False,
                server=name,
                message=message,
                auth_state="missing_auth",
                env_var=env_var,
            )

        shown = f"Server {operator_safe(name)} (npm package {operator_safe(package)})"
        if not asked:
            return refuse(
                f"{shown} was registered without env_vars, so it gets no key. If it "
                "needs one, register it again with its name in env_vars."
            )
        if variable is None or variable not in asked:
            # The caller's rejected value is described, not echoed (rev 12).
            what = (
                "asks for more than one key; pass env_var"
                if variable is None
                else f"does not ask for that env var ({describe_value(variable)}); "
                "nothing was stored. Pass one of these as env_var"
            )
            return refuse(f"{shown} {what}: {', '.join(asked)}.")
        command = store_key_command(package, variable)
        if parsed.scope != "user":
            return refuse(
                f"Refusing to store {variable}: a key for a server that was found and "
                "registered is stored only in the user's store. Use scope='user', or "
                f"ask the user to run `{command}`.",
                variable,
            )
        if (
            is_reference_shaped(credential)
            or "${" in credential
            or not is_usable_credential_value(credential, variable)
        ):
            return refuse(
                f"Refusing to store {variable}: a server that was found and registered "
                "gets no secret reference (op://...), no unfilled placeholder and no "
                f"value with '${{'. Ask the user to store the key itself with `{command}`.",
                variable,
            )
        try:
            stored_as = asked[variable]
            validate_env_entry(stored_as, credential)
            check_store_write(
                "user", resolve_scope_path("user"), {stored_as: credential}
            )
            async with self._auth_connect_lock("user") as lock:
                path = self._write_secret("user", stored_as, credential, lock)
            missing, _unavailable = self._package_key_gap(server) or ([], None)
        except (ValueError, OSError) as exc:
            return refuse(store_refusal(Path(scope_store_name("user")), exc))
        self._audit(
            method="gateway.auth_connect",
            action="auth_connect",
            outcome="success",
            started_at=started_at,
            server_name=name,
            auth_state="none",
            auth_event="credential_stored",
        )
        message = (
            f"Stored {variable} for the npm package {operator_safe(package)}. Only a "
            "server that runs this package gets it."
        )
        if missing:
            message += f" Still missing: {', '.join(missing)}."
            next_step = self._package_key_next_step(name, missing)
        elif self._client_manager.is_server_online(name):
            message += (
                " The server still runs with the key it was started with. Call "
                "gateway.restart_server to use the new one."
            )
            next_step = f"gateway.restart_server(server_name='{name}')"
        else:
            message += " You can now call gateway.connect_server."
            next_step = f"gateway.connect_server(server_name='{name}')"
        return AuthConnectOutput(
            ok=True,
            server=name,
            message=message,
            env_var=variable,
            env_path=str(path),
            next_step=next_step,
        )

    async def submit_feedback(self, input_data: dict[str, Any]) -> SubmitFeedbackOutput:
        """gateway.submit_feedback - Prepare/submit PMCP feedback issue.

        The outbound-action gate is consulted before anything else, and it resolves the
        destination first, so no unvalidated repository can appear in *any* output --
        a refusal included, and the browser URL the agent is told to open included.
        There is no ambient-credential fallback and no `gh` fallback: both authenticate
        from whatever identity the host happens to be carrying, and a post pmcp cannot
        attribute is one this gateway will not make (Consiliency/pmcp#230).
        """
        parsed = SubmitFeedbackInput.model_validate(input_data)

        warning = (
            "Submission sends technical telemetry to GitHub and may consume model tokens. "
            "Send technical data only; never include personal data or secrets."
        )

        decision = evaluate_feedback_egress(
            telemetry_enabled=self._telemetry_enabled(),
            submission_enabled=bool(
                self._guidance_config
                and self._guidance_config.enable_feedback_submission
            ),
            confirm_submission=parsed.confirm_submission,
            environ=os.environ,
            project_root=self._project_root,
        )
        repository = decision.repository
        remedy = decision.remedy or ""

        # Refusals that build NO payload and record NO event. Each one refuses to
        # discuss this submission at all, so there is nothing to preview and nowhere to
        # point; `repository_visibility` is "unknown" because no request was made, and
        # a claim about a repository pmcp did not ask about is not a fact.
        refusals = {
            "untrusted_repository_override": (
                "Refused to submit: the feedback destination was introduced by pmcp "
                "itself rather than exported by you."
            ),
            "invalid_repository": (
                "Refused to submit: the feedback destination is not owner/repo shaped."
            ),
            "telemetry_disabled": (
                "Feedback telemetry is disabled in guidance config "
                "(enable_telemetry=false)."
            ),
            "untrusted_token": (
                "Refused to submit: the feedback credential was introduced by pmcp "
                "itself rather than exported by you."
            ),
            "gate_error": (
                "Refused to submit: pmcp could not establish this submission's "
                "authority."
            ),
        }
        if decision.reason in refusals:
            return SubmitFeedbackOutput(
                ok=False,
                submitted=False,
                repository=repository,
                repository_visibility="unknown",
                issue_title=parsed.title,
                issue_body=parsed.description,
                warning=warning,
                message=f"{refusals[decision.reason]} {remedy}".strip(),
            )

        issue_title, issue_body = self._build_feedback_issue(parsed, repository)

        if not decision.submit_allowed:
            # submission_not_enabled / not_confirmed / no_feedback_token: pmcp will not
            # post, but the payload and where to put it are exactly what the operator
            # needs, so both are built and the prepare event is recorded. The word
            # "consent" stays in the submission_not_enabled text deliberately.
            previews = {
                "submission_not_enabled": (
                    "Preview generated; pmcp will not post it. Ask the user for "
                    "consent using your question tool, show this exact issue payload, "
                    "and open issue_url to submit it by hand. To let pmcp submit, an "
                    "operator runs:"
                ),
                "not_confirmed": "Preview generated.",
                "no_feedback_token": (
                    "Preview generated; pmcp has no operator-supplied credential to "
                    "post with, so open issue_url to submit it by hand."
                ),
            }
            self._record_feedback_event(
                "feedback_prepare",
                {
                    "issue_type": parsed.issue_type,
                    "subordinate_server": parsed.subordinate_server,
                    "failed_tool_call": parsed.failed_tool_call,
                },
            )
            return SubmitFeedbackOutput(
                ok=True,
                submitted=False,
                repository=repository,
                repository_visibility="unknown",
                issue_title=issue_title,
                issue_body=issue_body,
                issue_url=browser_issue_url(repository, issue_title, issue_body),
                warning=warning,
                message=f"{previews[decision.reason]} {remedy}".strip(),
            )

        # Allowed. `token` is populated on exactly this branch.
        assert decision.token is not None
        progress = FeedbackProgress()
        deadline = time.monotonic() + _FEEDBACK_SUBMIT_TIMEOUT_SECONDS
        try:
            with anyio.fail_after(_FEEDBACK_SUBMIT_TIMEOUT_SECONDS):
                result = await anyio.to_thread.run_sync(
                    functools.partial(
                        submit_feedback_issue,
                        repository=decision.repository,
                        token=decision.token,
                        title=issue_title,
                        body=issue_body,
                        labels=[
                            "pmcp-feedback",
                            "authenticated-feedback",
                            parsed.issue_type,
                        ],
                        deadline=deadline,
                        progress=progress,
                    ),
                    abandon_on_cancel=True,
                )
        except TimeoutError:
            # Atomically closes the state; exactly one of abandon/claim_dispatch wins.
            # `latest()` here instead would be the R1 race: it can answer
            # not_dispatched with a compose URL while the worker goes on to post.
            result = progress.abandon()
        except anyio.get_cancelled_exc_class():
            # The THIRD exit, and the one the two arms around it both miss. A
            # cancellation -- the caller disconnected, the surrounding task group is
            # unwinding -- is a `BaseException`, so neither `except TimeoutError` nor
            # `except Exception` catches it. Without this arm `abandon()` never ran, and
            # a worker parked before `claim_dispatch` still found `pending` with the
            # handler apparently listening, won the claim, and POSTed after the caller
            # had gone: the R1 race reached through a different door.
            #
            # Asked by class rather than by name so it holds under trio as well as
            # asyncio, where the cancellation exception is a different type.
            #
            # A `try/finally` that abandoned on every exit would be shorter and is
            # wrong: `abandon()` is NOT idempotent. The first call from `pending`
            # returns `not_dispatched`; a second finds state `abandoned` -- neither
            # `terminal` nor `pending` -- and falls through to `dispatched_unconfirmed`,
            # so a `finally` after the `TimeoutError` arm would silently convert a
            # certain "nothing was sent" into "it may already exist" and send the
            # operator hunting for an issue that does not exist. The success path must
            # not abandon at all. Three arms, each abandoning exactly once.
            #
            # RE-RAISED, never swallowed: answering normally here would tell the
            # surrounding task group this call completed and hand a result to a caller
            # that has already stopped listening.
            progress.abandon()
            raise
        except Exception as exc:
            # A transport that raises instead of returning an outcome is a bug, not a
            # second door. Give up the same way, so the worker can never afterwards be
            # granted permission to send.
            logger.warning("Feedback submission raised: %s", exception_text(exc))
            result = progress.abandon()

        # FeedbackProgress is constructed with no destination, so the snapshots IT
        # authors carry `issue_url=None`: the handler renders the COMPOSE url where
        # nothing was sent and the SEARCH url where something may have been -- handing
        # back a compose url after a possible success is how a duplicate gets filed.
        # Snapshots the transport authors already carry the right one.
        issue_url = result.issue_url
        if issue_url is None:
            issue_url = (
                browser_search_url(repository, issue_title)
                if result.outcome == "dispatched_unconfirmed"
                else browser_issue_url(repository, issue_title, issue_body)
            )

        if result.outcome == "created":
            self._record_feedback_event(
                "feedback_submitted",
                {
                    "repository": repository,
                    "issue_url": issue_url,
                    "authenticated": True,
                },
            )
            return SubmitFeedbackOutput(
                ok=True,
                submitted=True,
                repository=repository,
                repository_visibility=result.repository_visibility,
                issue_title=issue_title,
                issue_body=issue_body,
                issue_url=issue_url,
                issue_number=result.issue_number,
                authenticated=True,
                warning=warning,
                message=(
                    "Feedback issue submitted successfully. "
                    "Share issue_url with the user so they can review/delete it if desired."
                ),
                submission_outcome="created",
            )

        # `submitted=False` here means "pmcp did not observe a submission", which is
        # not the same claim for all three: only `refused` is a genuine negative.
        outcomes = {
            "refused": (
                "GitHub refused the submission, so nothing was created. Open "
                "issue_url to submit it by hand."
            ),
            "not_dispatched": "Nothing was sent. Open issue_url to submit it by hand.",
            "dispatched_unconfirmed": (
                "The request was sent and pmcp never saw the answer, so the issue "
                "may already exist. Open issue_url to look for it before submitting "
                "it again."
            ),
        }
        return SubmitFeedbackOutput(
            ok=False,
            submitted=False,
            repository=repository,
            repository_visibility="unknown",
            issue_title=issue_title,
            issue_body=issue_body,
            issue_url=issue_url,
            warning=warning,
            message=outcomes[result.outcome],
            submission_outcome=result.outcome,
        )

    def _discovered_update_refusal(self, server_name: str) -> UpdateServerOutput:
        """Why `update_server` will not move a discovered server, and what will."""
        message = (
            f"Refused to update {operator_safe(server_name)}: it is a discovered "
            "server, and a discovered server's package approval is for one exact "
            "version, so gateway.update_server will not fetch another. To move it "
            "to a newer version, call gateway.register_discovered_server again "
            "with the same server_name and package -- registration resolves and "
            "pins the current version -- then have an operator approve that "
            "version with pmcp trust approve-package before connecting it."
        )
        logger.warning(message)
        return UpdateServerOutput(
            ok=False, server=server_name, package_type="unknown", message=message
        )

    async def update_server(self, input_data: dict[str, Any]) -> UpdateServerOutput:
        """gateway.update_server - Update a subordinate MCP package and restart it.

        A server that has variables of its own, such as a key, is not run by the
        probe: that only downloads the newest version, without those variables
        (``env_store.download_env``), and the restart is its first start. Any
        other server's program is run once with ``--help``.

        The probe below is a 60-second await, and the config is re-resolved
        after it before anything restarts. Two DIFFERENT things happen to the
        child environment across that window, and they must not be described as
        one:

        1. A CONFIG-DRIVEN environment change is REFUSED. This includes every
           manifest credential -- ``_manifest_server_to_config`` resolves it
           into ``LocalMcpServerConfig.env`` at load time, so rotating it during
           the probe makes the recheck's child environment differ from the one
           resolved before it, and this tool returns ``ok=False`` without
           restarting: the package is fetched but NOT activated and no version
           is recorded. The guarantee is "the config restarted onto is the config
           that was probed" (Consiliency/pmcp#151), so the operator's rotation
           applies on the next update.

        2. A GENUINELY AMBIENT variable is LIVE at spawn. Both sides of the
           guard below derive from ONE ``stripped_base``, so an ambient change
           affects them equally and cancels out -- it can never cause a refusal.
           ``sanitized_subprocess_env`` then calls ``os.environ.copy()`` at
           spawn time, the same read ``connect``, ``refresh`` and
           auto-reconnect reach, so the restarted server gets the value in force
           when it is spawned, not the one in force when the update began.

        Freezing the ambient environment across the update is deliberately NOT
        done here; it would mean threading a frozen env through ClientManager,
        which is a separate concern from this TOCTOU.
        """
        parsed = UpdateServerInput.model_validate(input_data)
        answer = await self._update_server(parsed)
        # A package given as an address may hold a login. Only here, on the way
        # out: the update itself and the descriptions cache need the name.
        name = answer.package_name
        if name is not None:
            answer.package_name = _without_login(name)
            answer.message = answer.message.replace(name, answer.package_name)
        return answer

    def _recorded_version(self, server_name: str, package_name: str) -> str | None:
        """The newest version of ``package_name`` when pmcp last looked it up,
        or ``None``. The refresher records a failed lookup as ``unknown``."""
        cache = self._descriptions_cache
        entry = cache.servers.get(server_name) if cache is not None else None
        if entry is None or entry.package != package_name:
            return None
        return entry.version if entry.version != "unknown" else None

    async def _update_server(self, parsed: UpdateServerInput) -> UpdateServerOutput:
        """`update_server`, with the package's name as the entry has it."""
        server_name = parsed.server_name

        # Resolve the server's EFFECTIVE config through the exact same
        # function -- and therefore the exact same .mcp.json-over-manifest
        # precedence -- gateway.restart_server itself uses below. Board
        # review: this tool previously resolved the probe target through
        # _get_server_config_for_update, which only ever consults the
        # manifest/discovered servers and never .mcp.json. For a server
        # configured in both places (README documents pinning a server's
        # version via .mcp.json as the supported override channel), that
        # meant probing one command while restarting a different one --
        # structurally capable of probing/installing upstream @latest while
        # restarting onto a completely different, e.g. pinned, config.
        # Resolving through restart_server's own resolver makes that
        # divergence impossible for a STABLE configuration: both reads are the
        # same lookup, so identical inputs cannot produce different answers.
        # They are still two separate reads of a file that can change between
        # them, which is why the restart below re-resolves and verifies rather
        # than assuming this one still holds (Consiliency/pmcp#151).
        prior_status = self._status_value(server_name)
        # Answered here, so that nothing is noted: `pmcp update --all` asks for
        # every server, and the status answers name only those somebody uses.
        off = self._server_off(server_name, self._load_all_configured_servers())
        if off is not None:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type="unknown",
                message=off,
                refusal_reason=off.refusal_reason,
                approve_command=off.approve_command,
            )
        resolved_config, resolve_failure, lookup = self._resolve_lifecycle_target(
            server_name, action="restart", prior_status=prior_status
        )
        if resolve_failure is not None:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type="unknown",
                message=resolve_failure.message,
                refusal_reason=resolve_failure.refusal_reason,
                approve_command=resolve_failure.approve_command,
            )
        if resolved_config is None:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type="unknown",
                message=f"Server '{server_name}' could not be resolved.",
            )
        # A discovered server is never moved by this tool, whatever its argv
        # looks like. Its approval is for one exact version, and the probe
        # below runs `<pkg>@latest` -- a version nobody approved. Pin detection
        # refuses a registered (pinned) argv today, but nothing ties the two
        # together, so a miss there would run unapproved code. Decided by the
        # lookup that matched, never by a field on the config
        # (Consiliency/pmcp#230).
        if lookup == "discovered":
            return self._discovered_update_refusal(server_name)

        if isinstance(resolved_config.config, LocalMcpServerConfig):
            command = resolved_config.config.command
            args = resolved_config.config.args
            # `LocalMcpServerConfig` is the type that carries a `cwd`, and its
            # `env` is this server's own declared OVERLAY -- exactly what the
            # npm identity gate needs. (`sanitized_subprocess_env` merges this
            # overlay onto `os.environ` for the probe below; the merged result
            # must NOT be passed here, since every process has PATH and HOME and
            # the gate would refuse every npm server.)
            # Key NAMES with empty values (Consiliency/pmcp#487 plan 3.5): the
            # gate checks names only, never needs a secret's value, and never
            # sees a reference string or calls op; every declared key still
            # reaches it, so it still fails closed.
            server_env: Mapping[str, str] | None = (
                None
                if resolved_config.config.env is None
                else {key: "" for key in resolved_config.config.env}
            )
            server_cwd = resolved_config.config.cwd
        else:
            # Remote servers have no local package for this tool to update.
            command, args = "", []
            server_env, server_cwd = None, None

        package_type, package_name = detect_package_type(
            command, args, server_env, server_cwd
        )
        is_uvx = command == "uvx"
        uvx_args, unread = uvx_run_args(args) if is_uvx else ([], None)
        if package_type == "unknown" or not package_name or (is_uvx and not uvx_args):
            # Name the start of the command line. Without it, a server launched as
            # `npm run mcp` reads "could not determine package manager" and
            # then "Supported managers: npm (npx)" -- which looks like a
            # contradiction, since npm plainly IS supported. The real reason is
            # narrower: that command line names no *registry package* to update
            # (a package.json script is not one), so there is nothing for this
            # tool to fetch (ah board review, correctness seat).
            invocation = _command_start(command, args)
            detail = f" from `{invocation}`" if invocation else ""
            if uvx_args:
                # Short options that share a dash, or `-p3.12`, hide the package.
                unread = next(
                    (a for a in uvx_args if re.fullmatch("-[^-=][^=]+", a)), None
                )
            if unread is not None:
                option = _argument_without_values(unread)
                detail += f": pmcp cannot read its option `{option}`"
            elif is_uvx and not uvx_args:
                detail += ": it names nothing to run"
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type="unknown",
                message=(
                    f"Could not determine a registry package to update for "
                    f"'{server_name}'{detail}. Supported managers: npm (npx), "
                    "pypi (uvx/pip), cargo, docker."
                ),
            )

        pinned_to = _detect_effective_version_pin(
            package_type, command, args, server_env, server_cwd
        )
        if pinned_to is not None:
            source_desc = _CONFIG_SOURCE_LABELS.get(
                resolved_config.source, f"the {resolved_config.source} config"
            )
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                pinned_version=_materialised_pin(
                    server_name, resolved_config, pinned_to, self._project_root
                ),
                message=(
                    f"'{server_name}' is pinned to '{_without_login(pinned_to)}' in "
                    f"{source_desc}. gateway.update_server will not move a pinned "
                    "server to the latest version -- edit or remove the pin in that "
                    "config to allow updates."
                ),
            )

        if server_cwd is not None and not os.path.isdir(server_cwd):
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message=(
                    f"'{server_name}' was not updated: the folder that its entry "
                    "names as cwd does not exist, or pmcp may not open it. Nothing "
                    "was run. Create the folder or correct cwd, then try again."
                ),
            )

        # A server with variables of its own is not tried out: its program might
        # stop, or wait, only because they are missing, and is restarted whether
        # it does or not. Its package is downloaded, and only `node` or `python`
        # runs with it.
        own_env = getattr(resolved_config.config, "env", None)
        listed = self._listed(server_name, resolved_config)
        named = named_variables(listed) if listed is not None else set()
        named.update(resolved_config.further_vars)
        env_file = is_uvx and (
            "UV_ENV_FILE" in os.environ
            or any(arg.split("=")[0] == "--env-file" for arg in uvx_args)
        )
        only_download = bool(
            own_env or named or resolved_config.credential_lookup or env_file
        )
        if package_type == "npm":
            latest = f"{package_name}@latest"
            # `npx -p <package> <command>`: keep both. npx cannot choose for
            # itself when the package has several executables, or one that is
            # not named after it.
            run = npx_selected_command(args) if command == "npx" else None
            if only_download:
                update_cmd = ["npx", "-y", "-p", latest, "node", "--version"]
            elif run is None:
                update_cmd = ["npx", "-y", latest, "--help"]
            else:
                update_cmd = ["npx", "-y", "-p", latest, run, "--help"]
        elif package_type == "cargo":
            update_cmd = ["cargo", "install", package_name]
        elif package_type == "docker":
            update_cmd = ["docker", "pull", f"{package_name}:latest"]
        else:
            # As the entry starts it: `--with`, `--python` or `--from` decide
            # whether it runs at all. uvx refuses a second `--refresh`.
            run_args = uvx_args or [package_name]
            refresh = ["--refresh"] if "--refresh" not in run_args else []
            tail = (
                uvx_download_args(run_args) if only_download else [*run_args, "--help"]
            )
            update_cmd = ["uvx", *refresh, *tail]

        try:
            # References are resolved for the package managers' settings, and to
            # leave out copies (Consiliency/pmcp#487 plan 3.5). One that cannot be
            # would stop the restart below, so nothing is fetched for it.
            # resolved_config.config.env is never mutated, so the post-probe check
            # below still compares reference strings.
            try:
                resolved_secrets = await resolve_spawn_env(resolved_config)
            except CredentialUnavailableError as exc:
                return UpdateServerOutput(
                    ok=False,
                    server=server_name,
                    package_type=package_type,
                    package_name=package_name,
                    message=with_next_step(
                        "Update probe not started: "
                        f"credential_unavailable ({exc.reason})",
                        exc.reason,
                    ),
                )
            # The policy, and whether the user allows the server, once more: the
            # steps above took time, and what follows downloads and runs code.
            _config, refusal, _lookup = self._resolve_lifecycle_target(
                server_name,
                action="restart",
                prior_status=self._status_value(server_name),
            )
            if refusal is not None:
                return UpdateServerOutput(
                    ok=False,
                    server=server_name,
                    package_type=package_type,
                    package_name=package_name,
                    message=refusal.message,
                    refusal_reason=refusal.refusal_reason,
                    approve_command=refusal.approve_command,
                )
            keys = withheld_keys(resolved_config, self._project_root)
            probe_env = (
                download_env(
                    resolved_config, resolved_secrets, named, self._project_root
                )
                if only_download
                else sanitized_subprocess_env(None, self._project_root)
            )
            probe_env = {k: v for k, v in probe_env.items() if k not in keys}
            del resolved_secrets
            run_probe = self._run_update_probe_command
            npxs = only_for_npx(resolved_config, keys)
            if login := npm_login(update_cmd, server_cwd, probe_env, npxs):
                run_probe = functools.partial(run_probe, only_for_npx=login)
            if server_cwd is not None:
                # As a start does: an option may name a file or folder there.
                run_probe = functools.partial(run_probe, cwd=server_cwd)
            ok, output = await run_probe(update_cmd, env=probe_env)
        except TimeoutError:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message="Update probe timed out after 60 seconds.",
            )
        except Exception as e:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message=f"Failed to run update probe: {redact_registered(exception_text(e))}",
            )

        if not ok:
            # Exact-value redaction BEFORE the slice (plan 3.7): a cut value
            # must not survive half-shown.
            # uvx may name an index or git address of the entry, with its login.
            short_output = _without_login(output)[-300:] or "no output"
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message=f"Update command failed: {short_output}",
            )

        # Consiliency/pmcp#151: the probe above is a 60-second await, and the
        # config loaders re-read from disk on every call, so the configuration
        # backing this update may have changed since it was resolved. Verify
        # BEFORE going any further.
        #
        # This check must precede refresh(). refresh() is itself a diff-based
        # config reconcile: it re-reads the config and disconnects/reconnects
        # servers whose definition changed, which means it can ACTIVATE the
        # freshly-fetched package on its own, via disconnect_server +
        # connect_all rather than restart_server. Checking after it would let
        # this tool report "fetched but not activated" after activation had
        # already happened -- a false statement, and one that a test asserting
        # "restart_server was never called" would not catch (ah board review).
        #
        # The guarantee is "the config restarted onto is the config that was
        # probed" -- NOT "the config on disk when the restart completes". An
        # edit landing after this check applies on the next update.
        recheck_config, recheck_failure, recheck_lookup = (
            self._resolve_lifecycle_target(
                server_name,
                action="restart",
                prior_status=self._status_value(server_name),
            )
        )
        if recheck_lookup == "discovered":
            return self._discovered_update_refusal(server_name)
        if recheck_failure is not None or recheck_config is None:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message=(
                    f"'{server_name}' could no longer be resolved after the update "
                    f"was fetched, so it was not activated: "
                    f"{recheck_failure.message if recheck_failure else 'server not found'}"
                ),
            )
        # Two-part check. _refresh_config_unchanged covers command/args/cwd and
        # is the right predicate for process identity -- it ignores `source`
        # (the same effective server can arrive as manifest or as a configured
        # entry) and compares `env` by effective override only, because naive
        # full-env comparison caused spurious teardowns in #79 and here would
        # cause spurious refusals of legitimate updates.
        #
        # But it is NOT sufficient on its own for this decision (ah board
        # review). It discards an explicit env entry whose value equals the
        # ambient value, while sanitized_subprocess_env strips every
        # PMCP-managed key and restores only explicit entries. So dropping
        # `env={"KEY": <same value as os.environ>}` compares "unchanged" yet
        # silently removes KEY from the spawned process -- and the reverse edit
        # newly exposes a managed credential. That is a material change to what
        # gets launched, which is exactly what this guard exists to catch.
        # Verified empirically, not inferred.
        #
        # This is not a defect in _refresh_config_unchanged for refresh()'s own
        # purpose (deciding whether to tear down a running server); the stakes
        # differ here, where we are deciding whether the thing we probed is the
        # thing we are about to launch.
        #
        # Scope, stated precisely: this detects a CONFIG-driven change to the
        # child environment. It does not freeze the ambient environment across
        # the update -- an os.environ or secret-store change during the probe
        # affects both sides equally and cancels out by construction. Holding
        # the probe's exact environment all the way to the spawn would mean
        # threading a frozen env through ClientManager, which is a separate
        # concern from this TOCTOU (tracked separately).
        #
        # Derive BOTH sides from ONE stripped base. Calling
        # sanitized_subprocess_env twice would re-read the credential files
        # twice (managed_secret_keys hits disk per call), so a write landing
        # between the two reads could make identical configs compare unequal --
        # a spurious refusal on the only update path pmcp has (ah board
        # review, second pass). One read, one base, no window.
        stripped_base = sanitized_subprocess_env(None, self._project_root)

        def _child_env(candidate: ResolvedServerConfig) -> dict[str, str]:
            own = (
                candidate.config.env
                if isinstance(candidate.config, LocalMcpServerConfig)
                else None
            )
            inherited = {
                key: value
                for key, value in stripped_base.items()
                if key not in candidate.withheld_env
            }
            return {**inherited, **(own or {})}

        probe_child_env = _child_env(resolved_config)
        restart_child_env = _child_env(recheck_config)
        if (
            not _refresh_config_unchanged(resolved_config, recheck_config)
            or probe_child_env != restart_child_env
        ):
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                message=(
                    f"Configuration for '{server_name}' changed while the update "
                    f"was being fetched. The package was fetched but NOT activated, "
                    f"and no version was recorded. Re-run "
                    f"gateway.update_server(server_name='{server_name}') to update "
                    f"against the current configuration."
                ),
            )

        recorded_version = self._recorded_version(server_name, package_name)
        refresh_result = await self.refresh({"reason": f"update_server:{server_name}"})
        latest_version, _ = await get_package_version(
            command, args, server_env, server_cwd, timeout=5.0
        )

        # gateway.refresh() is a diff-based reconcile (_refresh_config_unchanged):
        # it deliberately leaves a server whose command/args are unchanged
        # connected and running, so a version-only update like `npx pkg@latest`
        # never changes argv and refresh() alone never respawns the process --
        # the OLD package keeps serving requests despite the probe having
        # installed the new one. Explicitly restart the target server, reusing
        # the same resolve+disconnect+connect machinery gateway.restart_server
        # already exercises, so the freshly-fetched package is what's actually
        # running.
        #
        # Resolved once more: the refresh and the version lookup took time, and
        # restarting with what was read before them would bring a deleted or
        # replaced key back.
        restart_config, refusal, _lookup = self._resolve_lifecycle_target(
            server_name,
            action="restart",
            prior_status=self._status_value(server_name),
        )
        if refusal is not None:
            refusal = await self._stop_without_credential(
                server_name, refusal, force=parsed.force
            )
            not_restarted = refusal.message
            if refusal.next_step:
                not_restarted += f" Next step: {refusal.next_step}"
        elif restart_config is None or not _refresh_config_unchanged(
            recheck_config, restart_config
        ):
            not_restarted = (
                "Its configuration or credential changed meanwhile. Use "
                f"gateway.restart_server(server_name='{server_name}') to start it "
                "with the current one."
            )
        else:
            not_restarted = None
        if not_restarted is not None or restart_config is None:
            return UpdateServerOutput(
                ok=False,
                server=server_name,
                package_type=package_type,
                package_name=package_name,
                refreshed=refresh_result.ok,
                latest_version=latest_version,
                cancelled_request_count=(
                    refusal.cancelled_request_count if refusal is not None else 0
                ),
                cancelled_task_count=(
                    refusal.cancelled_task_count if refusal is not None else 0
                ),
                skipped_task_count=(
                    refusal.skipped_task_count if refusal is not None else 0
                ),
                message=(
                    f"Looked for an update for '{server_name}' "
                    f"({package_type}:{package_name}), but did not restart the "
                    f"server: {not_restarted}"
                ),
            )
        restart_result = await self._restart_resolved_server(
            server_name,
            restart_config,
            force=parsed.force,
            prior_status=self._status_value(server_name),
        )

        # `desc.version` is an upstream snapshot from the last `pmcp
        # refresh`/describe pass, NOT the installed version -- pmcp cannot
        # observe which artifact a running server executes, which is why the
        # automatic update notices were removed (Consiliency/pmcp#150). It is
        # still recorded here so the descriptions cache reflects what this
        # update fetched, and only once the server has actually been restarted
        # onto the new package: a failed or refused restart means the gateway
        # is still serving the old version.
        if restart_result.ok:
            if latest_version:
                if (
                    self._descriptions_cache is not None
                    and server_name in self._descriptions_cache.servers
                ):
                    desc_entry = self._descriptions_cache.servers[server_name]
                    if desc_entry.package != package_name:
                        # A genuine PACKAGE change, not an update of this
                        # entry. Every field describes a different package, so
                        # patching them one by one leaves a permanently MIXED
                        # entry: `capability_summary` is deliberately preserved
                        # on a version bump (see below), but once `package` and
                        # `version` are both rewritten the freshness
                        # short-circuit CONFIRMS identity and never regenerates
                        # the entry -- so the old package's summary would be
                        # served under the new package's label forever, not
                        # merely one refresh cycle behind. Drop it and let the
                        # next refresh rebuild it wholesale: this phase's own
                        # rule applied here -- cannot confirm the cache
                        # describes this package -> refresh, never patch around
                        # it (ah board review, red-team seat).
                        del self._descriptions_cache.servers[server_name]
                    else:
                        desc_entry.version = latest_version
                        # Re-label the entry with the package it now describes, not
                        # just the version. This is a THIRD write site for package
                        # identity alongside refresh_server's constructor and
                        # save_descriptions_cache's dict, and omitting it re-opens
                        # the exact defect the identity gate closes: an entry whose
                        # `package` still names the OLD package while its version
                        # and tools come from the NEW one. `_same_package` would
                        # then CONFIRM identity against the stale label and the
                        # short-circuit would serve the new package's descriptions
                        # under the old package's name. It also strands a legacy
                        # entry as permanently unverifiable, since `package_type`
                        # would stay None even though we have just classified it.
                        # Both are in scope from detect_package_type above, which
                        # already refused an unclassifiable package.
                        desc_entry.package = package_name
                        desc_entry.package_type = package_type
                        # The restart just gave us a live, freshly-connected tool
                        # list for this server -- regenerate `tools`/`generated_at`
                        # from it too, not just `version`. Otherwise the entry
                        # would claim tools were "generated" for a version they
                        # weren't (GeneratedServerDescriptions.version is
                        # documented as "Package version when generated"), and a
                        # package update that changed tool signatures/descriptions
                        # or added/removed tools would keep serving the pre-update
                        # tool list to offline catalog_search. This regenerates
                        # from the connection `restart_server` already made --
                        # no extra stdio round-trip, unlike refresher.refresh_server.
                        # `capability_summary` is deliberately left as-is: it only
                        # feeds GatewayServer.initialize()'s startup MCP-instructions
                        # text (computed once, not read live by catalog_search or
                        # invoke), so leaving it one refresh cycle behind is a much
                        # smaller, non-functional gap than a stale `tools` list was.
                        live_tools = [
                            t
                            for t in self._client_manager.get_all_tools()
                            if t.server_name == server_name
                        ]
                        desc_entry.tools = [
                            PrebuiltToolInfo(
                                name=t.tool_name,
                                description=t.description,
                                short_description=t.short_description,
                                tags=t.tags,
                                risk_hint=t.risk_hint.value,
                                risk_hint_source=t.risk_hint_source,
                            )
                            for t in live_tools
                        ]
                        desc_entry.generated_at = datetime.now(timezone.utc).isoformat()
                    if self._descriptions_cache_path is not None:
                        try:
                            save_descriptions_cache(
                                self._descriptions_cache, self._descriptions_cache_path
                            )
                        except Exception as e:
                            # The package update + restart already succeeded; a
                            # bookkeeping failure here shouldn't flip the
                            # reported result to failed.
                            logger.warning(
                                f"Failed to persist descriptions cache after updating "
                                f"'{server_name}': {exception_text(e)}"
                            )

            message = (
                f"Restarted '{server_name}' ({package_type}:{package_name}) after "
                f"looking for an update. {_version_news(recorded_version, latest_version)}"
            )
            if not refresh_result.ok:
                message += (
                    " Some other servers failed to reconnect during the gateway "
                    "refresh; inspect gateway.health."
                )
        else:
            restart_errors = (
                "; ".join(restart_result.errors)
                if restart_result.errors
                else restart_result.message
            )
            message = (
                f"Looked for an update for '{server_name}' "
                f"({package_type}:{package_name}), but could not restart the server: "
                f"{restart_errors.rstrip('.')}. "
            )
            if self._client_manager.is_server_online(server_name):
                message += (
                    "The server is still running as before the update. Retry "
                    f"gateway.update_server(server_name='{server_name}') or "
                    f"gateway.restart_server(server_name='{server_name}', force=true)."
                )
            else:
                next_step = restart_result.next_step or (
                    "Correct the cause, then start it with "
                    f"gateway.connect_server(server_name='{server_name}')."
                )
                message += f"The server is not running now. {next_step}"

        return UpdateServerOutput(
            ok=restart_result.ok,
            server=server_name,
            package_type=package_type,
            package_name=package_name,
            refreshed=refresh_result.ok,
            restarted=restart_result.ok,
            latest_version=latest_version,
            cancelled_request_count=restart_result.cancelled_request_count,
            cancelled_task_count=restart_result.cancelled_task_count,
            skipped_task_count=restart_result.skipped_task_count,
            message=message,
        )

    async def search_registry(self, input_data: dict[str, Any]) -> SearchRegistryOutput:
        """gateway.search_registry - Search public MCP Registry for external servers."""
        parsed = SearchRegistryInput.model_validate(input_data)
        self._record_feedback_event("registry_search", {"query": parsed.query})

        results: list[SearchRegistryResult] = []
        seen_identities: set[tuple[str | None, str]] = set()
        # A value registered as a secret becomes a marker, which is no word.
        words, left_out = registry_search_words(redact_registered(parsed.query))
        registry = await self._read_registry(*words)
        if REGISTRY_PRIVATE_UNUSABLE in registry.diagnostics:
            raise GatewayException(
                ErrorCode.E102_CONFIG_INVALID,
                _REGISTRY_PRIVATE,
                suggestion="Ask the user to correct the address of the private "
                "registry, or to switch it off",
            )
        more = False
        off: dict[str, str] = {}
        for entry in self._rank_registry(parsed.query, registry.servers, words):
            package = main_package(entry)
            registry_type = package_registry(package)
            remote = entry.remotes[0] if entry.remotes else None
            identity = (
                package.identifier
                if package is not None
                else remote.url
                if remote is not None and remote.url is not None
                else entry.name
            )
            if not identity or (registry_type, identity) in seen_identities:
                continue
            if len(results) >= parsed.limit:
                more = True
                break
            seen_identities.add((registry_type, identity))
            refusal = self._registry_package_off(package)
            # The name alone: the rest of an identifier is the registry's text.
            off_name = _npm_package(identity) if refusal is not None else None
            if refusal is not None and off_name is not None:
                off[off_name] = refusal.approve_command
            env_vars = package.env_vars if package is not None else []
            remote_headers = remote.headers if remote is not None else []
            results.append(
                SearchRegistryResult(
                    name=entry.name,
                    package=identity,
                    registry_type=registry_type,
                    packages=[
                        SearchRegistryPackage(
                            package=listed.identifier,
                            registry_type=package_registry(listed),
                        )
                        for listed in entry.packages
                    ],
                    description=entry.description,
                    transport=(
                        remote.transport
                        if remote is not None
                        else package.transport
                        if package is not None
                        else None
                    ),
                    env_vars=env_vars,
                    url=(
                        remote.url
                        if remote is not None
                        else package.url
                        if package is not None
                        else None
                    ),
                    remotes=[remote.raw for remote in entry.remotes],
                    remote_headers=remote_headers,
                    registry_status=entry.registry_meta.status,
                    is_latest=entry.registry_meta.is_latest,
                    server_card_url=entry.server_card_url,
                    protected_resource_metadata_url=entry.protected_resource_metadata_url,
                    authorization_server_metadata_url=entry.authorization_server_metadata_url,
                    declared_scopes=entry.declared_scopes,
                    declared_capabilities=entry.declared_capabilities,
                    diagnostics=entry.diagnostics,
                )
            )

        cut = registry_was_cut(registry)
        notes = []
        if registry_fetch_failed(registry):
            notes.append(_REGISTRY_UNREAD)
        elif words and cut:
            notes.append(_REGISTRY_CUT)
        elif not words and not left_out:
            notes.append(_REGISTRY_NO_WORDS)
        if left_out:
            notes.append(_REGISTRY_LEFT_OUT)
        if more:
            notes.append(_REGISTRY_MORE)
        return SearchRegistryOutput(
            query=parsed.query,
            results=results,
            searched_words=list(words),
            truncated=cut or more or left_out,
            note=" ".join(notes) or None,
            next_step=(
                "For a result with registry_type npm, call "
                "gateway.register_discovered_server(package=<package>, "
                "registry_type=<registry_type>, server_name=<name>) then "
                "gateway.connect_server(server_name=<name>) to install and start "
                "it. Other packages and remote servers cannot be registered: ask "
                "the user to add them to their .mcp.json."
                + (
                    " Do not register these: they belong to servers of pmcp's own "
                    "catalog that are off until the user allows them. Ask the user to "
                    "run the command in their own terminal, then call "
                    "gateway.provision with the name in it: "
                    + "; ".join(f"{name}: `{command}`" for name, command in off.items())
                    if off
                    else ""
                )
            ),
        )

    async def register_discovered_server(
        self, input_data: dict[str, Any]
    ) -> RegisterDiscoveredServerOutput:
        """gateway.register_discovered_server - Register an external server for provisioning."""
        parsed = RegisterDiscoveredServerInput.model_validate(input_data)
        server_name = parsed.server_name
        package = parsed.package

        # A name reserved for first-party Skills (S0 switch on) is refused
        # before resolution, registration or any later provisioning.
        if _reserved_name(server_name):
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=RESERVED_NAME_REFUSAL,
            )

        # Defense in depth: the pydantic field validator already rejects unsafe
        # identifiers, but re-check here before the package is baked into an
        # install command that gateway.provision will exec as list-argv.
        if not is_valid_package_name(package):
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=(
                    f"Refused to register '{server_name}': "
                    f"unsafe package identifier ({describe_value(package)})."
                ),
            )

        # A discovered server may declare only credential-shaped names outside
        # the package-manager and runtime families. Each declared name is what
        # auth_connect stores and build_install_child_env injects into the
        # pinned spawn, so `npm_config_registry` would point an approved
        # `npx -y name@version` at a registry serving other bytes. Checked
        # before resolution: a refused registration touches neither the
        # registry nor the discovered-server tables.
        disallowed = [
            name for name in parsed.env_vars if not discovered_env_var_allowed(name)
        ]
        if disallowed:
            reasons: dict[str, int] = {}
            for name in disallowed:
                reason = discovered_env_var_refusal_reason(name)
                reasons[reason] = reasons.get(reason, 0) + 1
            # The rule each name broke, never the name (rev 12, §14).
            names = "; ".join(
                f"{count} {reason}" for reason, count in sorted(reasons.items())
            )
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=(
                    f"Refused to register {operator_safe(server_name)}: a "
                    f"discovered server may not declare the environment "
                    f"variable(s) {names}. Only credential-shaped names (ending "
                    "in _TOKEN, _KEY, _SECRET(S), _PASSWORD, _CREDENTIAL(S), "
                    "_PAT, _DSN or _AUTH) are accepted, and never one that configures "
                    "a package manager or runtime (NPM_CONFIG_*, NODE_*, "
                    "COREPACK_*, YARN_*, PNPM_*, BUN_*) or loads code. Nothing "
                    "was registered."
                ),
            )

        not_npm, listing_note = await self._registry_type_refusal(
            package, parsed.registry_type
        )
        if not_npm is not None:
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=f"Refused to register {operator_safe(server_name)}: {not_npm}",
            )

        # Resolve and pin (EC-PKGID-5). `resolve_package_identity` is synchronous
        # network I/O, so it runs in a worker thread under a handler-level bound:
        # called directly it would stall the whole gateway's event loop.
        timed_out = False
        resolved: PackageIdentity | None = None
        try:
            with anyio.fail_after(_REGISTRATION_RESOLVE_TIMEOUT_SECONDS):
                resolved = await anyio.to_thread.run_sync(
                    resolve_package_identity, package, abandon_on_cancel=True
                )
        except TimeoutError:
            timed_out = True
        except Exception as exc:  # resolution fails closed; see package_identity
            logger.warning(
                "Package identity lookup raised for %r: %s",
                package,
                exception_text(exc),
            )

        if resolved is None:
            reason = (
                f"timed out after {_REGISTRATION_RESOLVE_TIMEOUT_SECONDS:g}s"
                if timed_out
                else "did not resolve to one exact version"
            )
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=(
                    f"Refused to register {operator_safe(server_name)}: the npm "
                    f"registry lookup for {operator_safe(package)} {reason}. "
                    "Nothing was registered; check the package name and retry."
                ),
            )

        # Registry data is semi-trusted and about to become argv: validate the
        # resolved name and version before composing them.
        if (
            resolved.name != package
            or not is_valid_package_name(resolved.name)
            or not is_valid_package_version(resolved.resolved_version)
        ):
            return RegisterDiscoveredServerOutput(
                ok=False,
                server_name=server_name,
                registered=False,
                message=(
                    f"Refused to register {operator_safe(server_name)}: the npm "
                    f"registry returned an identity for {operator_safe(package)} "
                    "that is not one exact, valid version of that package. "
                    "Nothing was registered."
                ),
            )

        spec = f"{resolved.name}@{resolved.resolved_version}"
        # Pinned in BOTH argv: `install` is what start_install runs, `args` is
        # what the client manager spawns on every later start. Pinning only one
        # would approve this version and run `latest`.
        install_command = ["npx", "-y", spec]

        asked = list(dict.fromkeys(parsed.env_vars))

        server_config = ServerConfig(
            name=server_name,
            description=parsed.description or f"Discovered MCP package: {package}",
            keywords=["mcp", "discovered", server_name, package],
            install={
                "mac": list(install_command),
                "linux": list(install_command),
                "wsl": list(install_command),
                "windows": list(install_command),
            },
            command="npx",
            args=["-y", spec],
            requires_api_key=bool(asked),
            env_var=asked[0] if asked else None,
            package_env_vars=asked,
            package=package,
            declared_capabilities=["discovered"],
            discovery_diagnostics=[
                "registered_discovery_metadata_is_read_only_until_provisioned"
            ],
            # Agent-registered: it gets only the keys stored for its package, and
            # never a resolved op:// reference (Consiliency/pmcp#487, #499 r1 N3).
            entry_origin="discovered",
        )
        self._discovered_server_configs[server_name] = server_config
        self._discovered_server_identities[server_name] = resolved

        self._record_feedback_event(
            "server_registered",
            {"server_name": server_name, "package": spec},
        )

        # Tell the agent now, not at provision time, if an operator must act.
        preview = evaluate_provision(
            server_config,
            resolved,
            source="discovered",
            policy=self._policy_manager,
        )
        approval_note = (
            ""
            if preview.allowed
            else f" Provisioning will be refused until an operator acts: {preview.remedy}"
            f"{_ASKED_KEYS_NOTE if preview.keys else ''}"
        )

        return RegisterDiscoveredServerOutput(
            ok=True,
            server_name=server_name,
            registered=True,
            message=(
                f"Registered {operator_safe(server_name)} (package: {spec}, "
                "version resolved from the npm registry). "
                f"{listing_note}"
                f"gateway.connect_server will run: {' '.join(install_command)}."
                f"{approval_note}"
            ),
            install_command=install_command,
            next_step=f"gateway.connect_server(server_name='{server_name}')",
        )

    async def provision_status(self, input_data: dict[str, Any]) -> ProvisionJobStatus:
        """gateway.provision_status - Check status of a running installation."""
        import time

        # Outside the `try`: its arm logs a traceback and renders `str(e)`,
        # and a `ValidationError`'s text carries the rejected value. Raised,
        # it is described without it (Consiliency/pmcp#297).
        parsed = ProvisionStatusInput.model_validate(input_data)
        job_id = parsed.job_id
        try:
            job_manager = get_job_manager()
            job = job_manager.get_job(job_id)

            if not job:
                return ProvisionJobStatus(
                    job_id=job_id,
                    server="unknown",
                    status="not_found",
                    progress=0,
                    message=f"Job '{job_id}' not found. It may have expired.",
                )

            # Copy job state to avoid race conditions with monitor task
            job_status = job.status
            job_progress = job.progress
            job_error = job.error
            job_server_name = job.server_name
            job_output_lines = list(job.output_lines)  # Copy the list
            elapsed = time.time() - job.started_at

            logger.debug(
                f"provision_status: job={job_id} status={job_status} progress={job_progress}"
            )

            # server_ready → adopt the process; complete (non-npx) → refresh.
            # Both are one-shot per job: serialize on a per-job lock and re-read
            # the live status inside it so two concurrent polls cannot
            # double-adopt or re-refresh a job another poll already finalized.
            # `adopting` too (round 10): a poll that arrives mid-handoff waits
            # for it on the lock and reports its result, as before.
            if job_status in ("server_ready", "adopting", "complete"):
                finalize_lock = self._provision_finalize_locks.setdefault(
                    job_id, asyncio.Lock()
                )
                async with finalize_lock:
                    if job_id in self._provision_finalized:
                        return self._build_finalized_status(job, job_id, elapsed)
                    live_status = job.status
                    if live_status == "server_ready":
                        return await self._finalize_server_ready(job, job_id, elapsed)
                    if live_status == "complete":
                        return await self._finalize_complete(job, job_id, elapsed)
                    # Live status changed under us (e.g. failed); fall through
                    # and report it below using refreshed snapshots.
                    job_status = live_status
                    job_progress = job.progress
                    job_error = job.error

            # For other statuses, return current state
            note = self._note_after_failed_start(job)
            status_messages = {
                "pending": f"Preparing to install '{job_server_name}'...",
                "installing": f"Installing '{job_server_name}'... ({job_progress}%)",
                "server_ready": f"Server '{job_server_name}' starting, connecting...",
                "adopting": f"Server '{job_server_name}' connecting...",
                "failed": f"Installation failed: {job_error}{note}",
                "timeout": f"Installation timed out: {job_error}{note}",
            }

            return ProvisionJobStatus(
                job_id=job_id,
                server=job_server_name,
                # `adopting` is internal (the handoff in progress, round 10):
                # reported as the `server_ready` the tool's contract names.
                status="server_ready" if job_status == "adopting" else job_status,
                progress=job_progress,
                message=status_messages.get(job_status, f"Status: {job_status}"),
                output_tail=job_output_lines[-5:],
                elapsed_seconds=elapsed,
                error=job_error,
            )

        except Exception as e:
            logger.error(
                f"provision_status handler failed: {exception_text(e)}",
                exc_info=safe_exc_info(e),
            )
            # Return a safe error response instead of crashing
            return ProvisionJobStatus(
                job_id=job_id,
                server="unknown",
                status="failed",
                progress=0,
                message=f"Error checking status: {self._sanitize_error(e)}",
                error=self._sanitize_error(e),
            )

    async def _finalize_server_ready(
        self, job: Any, job_id: str, elapsed: float
    ) -> ProvisionJobStatus:
        """Adopt a server_ready job's process into ClientManager exactly once.

        The caller must hold the job's finalize lock and have confirmed the job
        is not already finalized.
        """
        job_server_name = job.server_name
        job_progress = job.progress
        job_output_lines = list(job.output_lines)

        process = job.process
        deadline = getattr(job, "_handoff_deadline", None)
        if deadline is not None:
            # The handoff decides this server's fate from here, whatever it
            # is: the job's deadline must not (round 10).
            deadline.cancel()
        if not process or process.returncode is not None:
            # Process died before handoff. Whatever it started -- an npx
            # leader that exited while its node server lives on -- is killed
            # with its group: nothing will adopt it (round 9, grok F001).
            if process is not None:
                kill_tree(process)
                release(process)
                job.process = None
            said = refusal_in(getattr(job, "answered", None))
            why = f": {said}" if said else ""
            job.spawn_evidence = None
            job.answered = None
            job.status = "failed"
            job.error = f"Server process exited before handoff{why}"
            job.report_failed_start()
            return ProvisionJobStatus(
                job_id=job_id,
                server=job_server_name,
                status="failed",
                progress=job_progress,
                message=f"Server process for '{job_server_name}' exited unexpectedly{why}"
                f"{self._note_after_failed_start(job)}",
                output_tail=job_output_lines[-5:],
                elapsed_seconds=elapsed,
                error=f"Process exited before handoff{why}",
            )

        # Ownership moves to ClientManager here, before any await (round 10,
        # claude F001 = grok F001): the job stops owning the process -- its
        # deadline is cancelled above and `adopting` is not a state it
        # kills -- and ClientManager's own timeouts govern the handshake.
        # On a failure, ClientManager tears down what it registered; this
        # path kills only a process nothing tore down.
        job.status = "adopting"
        job.process = None
        # What the process was really started with (plan 3.8).
        evidence = getattr(job, "spawn_evidence", None)
        job.spawn_evidence = None
        answered = getattr(job, "answered", None)
        job.answered = None
        if not isinstance(evidence, SpawnEvidence):
            evidence = None
        refused: str | None = None
        handed_over = False
        try:
            started: ServerConfig | None = getattr(job, "server_config", None)
            registered = started and started.entry_origin == "discovered"
            # Build config from manifest
            manifest = self._read_manifest()
            server_config = manifest.get_server(job_server_name)
            if started and registered:
                self._refuse_if_replaced(started)
                server_config = started
            if not server_config:
                raise ValueError(f"Server '{job_server_name}' not found in manifest")

            # The key may have been deleted since the process was started with
            # it. Until now only the job knew of the process, so no lifecycle
            # call could stop it; adopted, it would run without a credential
            # `provision` requires. As in `_stop_without_credential`, only a
            # MISSING one: an unreadable store is left to the calls below.
            # Nothing awaits between here and the adoption queueing for the
            # lifecycle lock, so a stop asked for after this runs after it.
            if server_config.env_var:
                with contextlib.suppress(CredentialUnavailableError):
                    await check_api_key(server_config, self._project_root)

            resolved_config = manifest_server_to_config(
                server_config, self._project_root
            )

            if registered:
                # Policy, approval and keys may have changed during the install.
                _config, refusal = self._check_registered(resolved_config)
                if refusal is not None:
                    refused = refusal.message
                    raise _LazyStartRefused(refusal)

            if evidence is not None:
                _record_as_started(resolved_config, evidence)

            # Adopt the process into ClientManager
            known: dict[str, Any] = {}
            if evidence is not None:
                known["evidence"] = evidence
            if answered is not None:
                known["answered"] = answered
            handed_over = True
            await self._client_manager.adopt_process(
                job_server_name, process, resolved_config, **known
            )
            evidence = None
            known.clear()

            # Mark job complete and clear process reference
            job.status = "complete"
            job.process = None
            self._provision_finalized.add(job_id)

            # Persist to provisioned registry so refresh() can reconnect it. Not
            # one that an agent registered: a registration ends with the gateway.
            if not registered:
                self._register_provisioned_server(
                    job_server_name, credential_name(server_config)
                )

            # Get the new tools
            tools = [
                t
                for t in self._client_manager.get_all_tools()
                if t.server_name == job_server_name
            ]

            return ProvisionJobStatus(
                job_id=job_id,
                server=job_server_name,
                status="complete",
                progress=100,
                message=f"Server '{job_server_name}' installed and connected with {len(tools)} tools.",
                output_tail=job_output_lines[-5:],
                elapsed_seconds=elapsed,
                new_tools=[self._provision_card(t) for t in tools[:10]]
                if tools
                else None,
            )

        except asyncio.CancelledError:
            # ClientManager's two cancellation arms (before the lock, and
            # after registration) kill the process synchronously; this kill
            # is the backstop for any await between them (round 11): after
            # them it only probes an empty group. The job records the end
            # rather than staying `adopting`.
            job.status = "failed"
            job.error = "Handoff cancelled"
            kill_tree(process)
            release(process)
            raise
        except Exception as e:
            # A typed credential failure (the user store became unreadable
            # during the install) is a state, not a crash: no traceback
            # (Consiliency/pmcp#487). So is a refusal, whose message is complete:
            # it can name commands to run.
            if refused is not None or isinstance(
                e, (CredentialUnavailableError, MissingApiKeyError)
            ):
                logger.error(
                    f"Handoff failed for {job_server_name}: {exception_text(e)}"
                )
            else:
                logger.error(
                    f"Handoff failed for {job_server_name}: {exception_text(e)}",
                    exc_info=safe_exc_info(e),
                )
            job.status = "failed"
            job.error = f"Handoff failed: {refused or exception_text(e)}"
            # The group, unconditionally (round 10): a refusal before
            # registration -- the leader exited during the handoff -- leaves
            # its descendants to this path alone; after ClientManager's own
            # teardown the group is empty and forgotten, so this only probes.
            if process is not None:
                kill_tree(process)  # its whole group (round 7)
            release(process)
            job.process = None
            stopped = (_ManagerAbandoned, _StartDenied, _StartSuperseded)
            if handed_over and not isinstance(e, stopped):
                job.report_failed_start()

            return ProvisionJobStatus(
                job_id=job_id,
                server=job_server_name,
                status="failed",
                progress=job_progress,
                message=f"Failed to connect to '{job_server_name}': "
                f"{refused or self._sanitize_error(e)}"
                f"{self._note_after_failed_start(job)}",
                output_tail=job_output_lines[-5:],
                elapsed_seconds=elapsed,
                error=refused or self._sanitize_error(e),
            )

    def _refuse_if_replaced(self, started: ServerConfig) -> None:
        """Raise unless its name still stands for ``started``, which an agent
        registered and an installation runs: the process is of no other server."""
        name = started.name
        now = self._discovered_server_configs.get(name)
        if (
            name in self._load_all_configured_servers()
            or self._read_manifest().get_server(name) is not None
            or now is None
            or now.args != started.args
            or set(now.package_env_vars) != set(started.package_env_vars)
        ):
            raise ValueError(
                "since the installation started, this name stands for another "
                "server, package version or list of keys, so the installed server "
                "was stopped. Start it again with gateway.connect_server."
            )

    async def _finalize_complete(
        self, job: Any, job_id: str, elapsed: float
    ) -> ProvisionJobStatus:
        """Refresh once for a completed (non-npx) install job.

        The caller must hold the job's finalize lock and have confirmed the job
        is not already finalized. Marks the job finalized before refreshing so a
        racing poll cannot trigger a second full refresh.
        """
        job_server_name = job.server_name
        job_output_lines = list(job.output_lines)
        self._provision_finalized.add(job_id)

        tools = []
        refresh_error = None
        try:
            await self.refresh({"reason": f"Provisioned {job_server_name}"})
            # Get the new tools
            tools = [
                t
                for t in self._client_manager.get_all_tools()
                if t.server_name == job_server_name
            ]
        except Exception as e:
            logger.error(f"Failed to refresh after install: {exception_text(e)}")
            refresh_error = self._sanitize_error(e)

        message = f"Server '{job_server_name}' installed"
        if tools:
            message += f" and connected with {len(tools)} tools."
        elif refresh_error:
            message += f" but refresh failed: {refresh_error}"
        else:
            message += " but no tools found. Try gateway.refresh manually."

        return ProvisionJobStatus(
            job_id=job_id,
            server=job_server_name,
            status="complete",
            progress=100,
            message=message,
            output_tail=job_output_lines[-5:],
            elapsed_seconds=elapsed,
            new_tools=[self._provision_card(t) for t in tools[:10]] if tools else None,
            error=refresh_error,
        )

    def _build_finalized_status(
        self, job: Any, job_id: str, elapsed: float
    ) -> ProvisionJobStatus:
        """Read-only terminal status for a job already finalized by another poll.

        Reports the connected tools without re-adopting or re-refreshing.
        """
        job_server_name = job.server_name
        job_output_lines = list(job.output_lines)
        tools = [
            t
            for t in self._client_manager.get_all_tools()
            if t.server_name == job_server_name
        ]
        return ProvisionJobStatus(
            job_id=job_id,
            server=job_server_name,
            status="complete",
            progress=100,
            message=f"Server '{job_server_name}' installed and connected with {len(tools)} tools.",
            output_tail=job_output_lines[-5:],
            elapsed_seconds=elapsed,
            new_tools=[self._provision_card(t) for t in tools[:10]] if tools else None,
        )

    async def sync_environment(
        self, input_data: dict[str, Any]
    ) -> SyncEnvironmentOutput:
        """gateway.sync_environment - Sync environment info from host."""
        parsed = SyncEnvironmentInput.model_validate(input_data)

        # Use provided or detect platform
        if parsed.platform:
            platform = parsed.platform
        else:
            platform = detect_platform()

        manifest = self._read_manifest()

        # Use provided or probe CLIs
        if parsed.detected_clis:
            detected_clis = set(parsed.detected_clis)
            detected_cli_infos = {
                name: info
                for name, info in self._detected_cli_infos.items()
                if name in detected_clis
            }
        else:
            detected_cli_infos = await probe_clis(
                self._build_cli_probe_configs(manifest)
            )
            detected_clis = set(detected_cli_infos.keys())

        # Store for future use
        self._platform = platform
        self._detected_clis = detected_clis
        self._detected_cli_infos = detected_cli_infos

        return SyncEnvironmentOutput(
            platform=platform,
            detected_clis=list(detected_clis),
            message=f"Environment synced: {platform} with {len(detected_clis)} CLIs detected.",
        )

    async def list_pending(self, input_data: dict[str, Any]) -> ListPendingOutput:
        """gateway.list_pending - List pending tool invocations with health status."""
        import time
        from datetime import datetime, timezone

        parsed = ListPendingInput.model_validate(input_data)

        # Per caller: another caller's in-flight modern requests are not
        # listed (v14 MODERN M1c-2a).
        pending_requests = self._client_manager.get_pending_requests(
            parsed.server, caller=True
        )
        now = time.time()

        requests: list[PendingRequestInfo] = []
        for req in pending_requests:
            state = self._client_manager.get_request_state(req)
            requests.append(
                PendingRequestInfo(
                    request_id=f"{req.server_name}::{req.request_id}",
                    server_name=req.server_name,
                    tool_id=req.tool_id,
                    started_at_iso=datetime.fromtimestamp(
                        req.started_at, tz=timezone.utc
                    ).isoformat(),
                    elapsed_seconds=now - req.started_at,
                    timeout_ms=req.timeout_ms,
                    state=state.value,
                    last_heartbeat_seconds_ago=now - req.last_heartbeat,
                    task_id=getattr(req, "task_id", None),
                    task_status=getattr(req, "task_status", None),
                )
            )

        return ListPendingOutput(
            requests=requests,
            total_pending=len(requests),
        )

    async def _list_server_tasks(
        self, server_name: str, parsed: TasksListInput
    ) -> dict[str, Any] | None:
        """One server's answer for `tasks_list`, or ``None`` when the server
        went away while it was asked and the caller did not name it: it
        disconnected, or its request was cancelled for it (a forced
        disconnect). An error the server answered with is raised, also when it
        went away right after. So is an answer over the event size limit: pmcp
        closes the connection for it, and only the error says which setting to
        raise. Any other failure of a connected server is raised too.

        The request runs in a task of its own. A forced disconnect cancels the
        request, and in this task that would look like the cancellation of
        this call; the wait below raises only the latter.
        """
        listing = asyncio.ensure_future(
            self._client_manager.list_tasks(
                server_name,
                parsed.cursor,
                requestor_context=parsed.requestor_context,
            )
        )
        listing.add_done_callback(_retrieve_outcome)
        try:
            await asyncio.wait({listing})
        finally:
            listing.cancel()  # no effect unless this call was cancelled
        if listing.cancelled():
            if parsed.server_name:
                raise ConnectionError(f"The request to {server_name} was cancelled")
            return None
        failure = listing.exception()
        if failure is None:
            return listing.result()
        # A write to a server that just exited can fail before its status says
        # so.
        gone = isinstance(
            failure,
            (ConnectionError, anyio.ClosedResourceError, anyio.BrokenResourceError),
        ) or not self._client_manager.can_list_tasks(server_name)
        answered = isinstance(failure, (DownstreamError, SseEventLimitExceeded))
        if parsed.server_name or answered or not gone:
            raise failure
        return None

    async def tasks_list(self, input_data: dict[str, Any]) -> TasksListOutput:
        """gateway.tasks_list - List downstream MCP tasks."""
        audit_started_at = time.monotonic()
        parsed = TasksListInput.model_validate(input_data)
        if parsed.server_name and not self._policy_manager.is_server_allowed(
            parsed.server_name
        ):
            message = f"Server '{parsed.server_name}' is blocked by policy."
            self._audit(
                method="gateway.tasks_list",
                action="tasks_list",
                outcome="refused",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                auth_state="policy_denied",
                error=message,
            )
            return TasksListOutput(ok=False, errors=[message])
        try:
            server_names: list[str]
            if parsed.server_name:
                server_names = [parsed.server_name]
            else:
                discovered_servers = {
                    status.name
                    for status in self._client_manager.get_all_server_statuses()
                }
                discovered_servers.update(
                    tool.server_name for tool in self._client_manager.get_all_tools()
                )
                server_names = [
                    server_name
                    for server_name in sorted(discovered_servers)
                    if self._policy_manager.is_server_allowed(server_name)
                ]

            tasks: list[McpTaskInfo] = []
            next_cursor = None
            for server_name in server_names:
                # Without a server_name, a server that is not connected or has
                # no task support has no tasks to list; it does not fail the
                # others (Consiliency/pmcp#354). A caller that names it is told.
                if not parsed.server_name and not self._client_manager.can_list_tasks(
                    server_name
                ):
                    continue
                result = await self._list_server_tasks(server_name, parsed)
                if result is None:
                    continue
                next_cursor = result.get("nextCursor") or next_cursor
                for task in result.get("tasks", []):
                    if not isinstance(task, dict) or not isinstance(
                        task.get("task_id"), str
                    ):
                        continue
                    task_server = task.get("server_name", server_name)
                    if not isinstance(task_server, str):
                        continue
                    if not self._policy_manager.is_server_allowed(task_server):
                        continue
                    # The listed entry is the record list_tasks built from this
                    # reply. Never re-read by key after the await (rev 6).
                    tasks.append(
                        self._sanitize_task_for_output(McpTaskInfo(**task), task_server)
                    )
            output = TasksListOutput(
                ok=True,
                tasks=tasks,
                next_cursor=next_cursor,
            )
            self._audit(
                method="gateway.tasks_list",
                action="tasks_list",
                outcome="success",
                started_at=audit_started_at,
                server_name=parsed.server_name,
            )
            return output
        except Exception as e:
            self._audit(
                method="gateway.tasks_list",
                action="tasks_list",
                outcome="failure",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                error=exception_text(e),
            )
            return TasksListOutput(ok=False, errors=[self._sanitize_error(e)])

    async def tasks_get(self, input_data: dict[str, Any]) -> TasksGetOutput:
        """gateway.tasks_get - Get a downstream MCP task."""
        audit_started_at = time.monotonic()
        parsed = TasksGetInput.model_validate(input_data)
        if not self._policy_manager.is_server_allowed(parsed.server_name):
            message = f"Server '{parsed.server_name}' is blocked by policy."
            self._audit(
                method="gateway.tasks_get",
                action="tasks_get",
                outcome="refused",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                auth_state="policy_denied",
                error=message,
            )
            return TasksGetOutput(ok=False, errors=[message])
        try:
            task = await self._client_manager.get_task(
                parsed.server_name,
                parsed.task_id,
                requestor_context=parsed.requestor_context,
            )
            self._audit(
                method="gateway.tasks_get",
                action="tasks_get",
                outcome="success",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
            )
            return TasksGetOutput(
                ok=True, task=self._sanitize_task_for_output(task, parsed.server_name)
            )
        except Exception as e:
            self._audit(
                method="gateway.tasks_get",
                action="tasks_get",
                outcome="failure",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                error=exception_text(e),
            )
            return TasksGetOutput(ok=False, errors=[self._sanitize_error(e)])

    async def tasks_result(self, input_data: dict[str, Any]) -> TasksResultOutput:
        """gateway.tasks_result - Fetch a downstream MCP task result."""
        audit_started_at = time.monotonic()
        parsed = TasksResultInput.model_validate(input_data)
        if not self._policy_manager.is_server_allowed(parsed.server_name):
            message = f"Server '{parsed.server_name}' is blocked by policy."
            self._audit(
                method="gateway.tasks_result",
                action="tasks_result",
                outcome="refused",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                auth_state="policy_denied",
                error=message,
            )
            return TasksResultOutput(ok=False, errors=[message])
        try:
            # The reply, and the record built from it (rev 6): never a
            # lookup by key after the await.
            reply = await self._client_manager.get_task_result_with_task(
                parsed.server_name,
                parsed.task_id,
                requestor_context=parsed.requestor_context,
            )
            result = reply.result
            task = reply.task
            # A tool result that failed is not a wrapper, whatever member it has.
            failed = _tool_failed(result)
            result_payload = (
                result.get("result", result)
                if isinstance(result, dict) and not failed
                else result
            )
            result_payload = decoded_payload(result_payload)
            failed = failed or _tool_failed(result_payload)
            result_payload, dropped = sanitize_files_metadata(result_payload)
            if dropped:
                status = self._client_manager.get_server_status(parsed.server_name)
                version = status.protocol_version if status is not None else None
                self.record_result_guard(
                    ResultGuardObservation(
                        method="tasks/result",
                        protocol_version=version
                        if version in SUPPORTED_PROTOCOL_VERSIONS
                        else None,
                        server_name=parsed.server_name,
                        dropped_meta_count=dropped,
                        dropped_meta_key=FILES_META_KEY,
                    )
                )
            max_bytes = None
            if parsed.options and parsed.options.max_output_chars:
                max_bytes = parsed.options.max_output_chars * 4
            redact = _redacts_patterns(parsed.options, task=True)
            processed = self._process_tool_result(
                parsed.server_name, result_payload, redact=redact, max_bytes=max_bytes
            )
            output = TasksResultOutput(
                ok=not failed,
                task=self._sanitize_task_for_output(task, parsed.server_name)
                if task is not None
                else None,
                result=processed["result"],
                truncated=processed["truncated"],
                summary=processed["summary"],
                raw_size_estimate=processed["raw_size"],
                errors=[TOOL_FAILED] if failed else None,
            )
            self._audit(
                method="gateway.tasks_result",
                action="tasks_result",
                outcome="failure" if failed else "success",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                error=TOOL_FAILED if failed else None,
            )
            return output
        except Exception as e:
            self._audit(
                method="gateway.tasks_result",
                action="tasks_result",
                outcome="failure",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                error=exception_text(e),
            )
            return TasksResultOutput(ok=False, errors=[self._sanitize_error(e)])

    def _withhold_resources(
        self, server_name: str, result: Any
    ) -> tuple[Any, ToolResultResources]:
        """A downstream answer without the embedded resources the policy
        denies, and the resources that are left in it."""

        def may_read(uri: str, listed: bool) -> bool:
            return self._policy_manager.may_read_resource(
                server_name, uri, listed=listed
            )

        resources = ToolResultResources(
            server_name,
            lambda: listed_resource_uris(self._client_manager.get_all_resources()),
            may_read,
        )
        admitted = resources.withhold(result)
        if resources.withheld:
            logger.warning(
                f"[{server_name}] withheld {resources.withheld} embedded "
                "resource(s) of a tool result: the policy denies them"
            )
        return admitted, resources

    def _process_tool_result(
        self, server_name: str, result: Any, *, redact: bool, max_bytes: int | None
    ) -> dict[str, Any]:
        """`process_output` for the answer of a downstream tool, whose
        resources pass the policy and get their gateway URIs."""
        policy = self._policy_manager
        admitted, resources = self._withhold_resources(server_name, result)
        processed = policy.process_output(admitted, redact=redact, max_bytes=max_bytes)
        if not resources.uris:
            return processed
        if processed["truncated"] and not redact:
            # Only exact values are redacted, and `address` does that for each
            # URI, so the result can be cut with its gateway URIs in it.
            return policy.process_output(
                resources.address(admitted), redact=False, max_bytes=max_bytes
            )
        for instead in (None, REDACTED, ""):
            addressed = resources.address(processed["result"], instead)
            if policy.output_fits(addressed, max_bytes):
                processed["result"] = addressed
                break
        return processed

    def _sanitize_task_for_output(
        self, task: McpTaskInfo, server_name: str
    ) -> McpTaskInfo:
        # Exact-value redaction of resolved secrets FIRST, over the whole
        # task -- every string, keys and values, recursively -- before the
        # pattern rules (Consiliency/pmcp#487 plan 3.7, #499 r1 A1/F2): a
        # child may echo its credential into statusMessage or raw.
        task_data = task.model_dump(mode="json")
        # `raw` is the whole answer when the server put the task's members
        # beside the tool result, so it can hold that result.
        task_data["raw"], resources = self._withhold_resources(
            server_name, task_data.get("raw", {})
        )
        redact_registered_in_place(task_data)
        if isinstance(task_data.get("status_message"), str):
            task_data["status_message"] = self._policy_manager.redact_secrets(
                task_data["status_message"]
            )
        clean = self._policy_manager.redact_fields(task_data.get("raw", {}))
        task_data["raw"] = resources.address(clean) if resources.uris else clean
        return McpTaskInfo.model_validate(task_data)

    async def tasks_cancel(self, input_data: dict[str, Any]) -> TasksCancelOutput:
        """gateway.tasks_cancel - Cancel a downstream MCP task."""
        audit_started_at = time.monotonic()
        parsed = TasksCancelInput.model_validate(input_data)
        if not self._policy_manager.is_server_allowed(parsed.server_name):
            message = f"Server '{parsed.server_name}' is blocked by policy."
            self._audit(
                method="gateway.tasks_cancel",
                action="tasks_cancel",
                outcome="refused",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                auth_state="policy_denied",
                error=message,
            )
            return TasksCancelOutput(
                ok=False,
                status="policy_denied",
                message=message,
                errors=[message],
            )
        try:
            ok, task, message = await self._client_manager.cancel_task(
                parsed.server_name,
                parsed.task_id,
                parsed.force,
                requestor_context=parsed.requestor_context,
            )
            # Sanitized like every other task surface, before it is audited
            # (#499 r1 A1/F2, r2 R2-3).
            if task is not None:
                task = self._sanitize_task_for_output(task, parsed.server_name)
            message = redact_registered(message)
            self._audit(
                method="gateway.tasks_cancel",
                action="tasks_cancel",
                # No task: nothing was sent. A task: the server did not
                # confirm the cancel.
                outcome="success" if ok else "refused" if task is None else "failure",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                error=None if ok else message,
            )
            return TasksCancelOutput(
                ok=ok,
                task=task,
                status=(
                    "not_found"
                    if task is None
                    else task.status
                    if ok
                    else "unconfirmed"
                ),
                message=message,
                errors=None if ok else [message],
            )
        except Exception as e:
            message = self._sanitize_error(e)
            self._audit(
                method="gateway.tasks_cancel",
                action="tasks_cancel",
                outcome="failure",
                started_at=audit_started_at,
                server_name=parsed.server_name,
                task_id=parsed.task_id,
                error=message,
            )
            return TasksCancelOutput(
                ok=False,
                status="error",
                message=message,
                errors=[message],
            )

    async def cancel(self, input_data: dict[str, Any]) -> CancelOutput:
        """gateway.cancel - Cancel a pending tool invocation."""
        audit_started_at = time.monotonic()
        parsed = CancelInput.model_validate(input_data)

        (
            status,
            message,
            was_stalled,
            elapsed,
        ) = await self._client_manager.cancel_request(parsed.request_id, parsed.force)

        outcome: Literal["success", "failure", "refused"] = "success"
        if status in {"cancelled", "already_complete"}:
            outcome = "success"
        elif status == "refused":
            outcome = "refused"
        else:
            outcome = "failure"
        # A request id `cancel_request` rejected for its format is the
        # caller's rejected value: neither the response nor the audit event
        # copies it, or any part of it (rev 13, round-12 B1; the auth_connect
        # rule of rev 12). A well-formed id is accepted; a lookup that then
        # misses names it, as every lookup miss does (Consiliency/pmcp#315).
        parsed_id = parse_request_id(parsed.request_id)
        server_name = parsed_id[0] if parsed_id is not None else None
        self._audit(
            method="gateway.cancel",
            action="cancel",
            outcome=outcome,
            started_at=audit_started_at,
            server_name=server_name,
            error=None if outcome == "success" else message,
        )

        return CancelOutput(
            request_id=parsed.request_id if parsed_id is not None else None,
            status=status,
            message=message,
            was_stalled=was_stalled,
            elapsed_seconds=elapsed,
        )
